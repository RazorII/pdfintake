"""The release benchmark: one released pdfintake, installed as a user installs it, read on the public corpus.

    python tools/bench_release.py render --out DIR [--pack ID ...]
    python tools/bench_release.py run --version X.Y.Z --inputs DIR --scratch DIR [--pack ID ...]
                                      [--variant standard|thorough] [--deps release-day|today]
                                      [--thorough-from CACHE] [--packs-from CACHE] [--out FILE] [--date YYYY-MM-DD]
                                      [--sensors CMD] [--sensors-label TEXT] [--gate S]
                                      [--series CSV] [--no-conditions]
    python tools/bench_release.py record --run FILE --mac-id ID [--mac-description TEXT] [--history FILE]
    python tools/bench_release.py no-run --version X.Y.Z --date YYYY-MM-DD --reason TEXT [--history FILE]
    python tools/bench_release.py table [--check]

**render** draws every pack's bench pages once with the kit (``pdfintake kit render``: the texts each
``packs/<id>/corpus.json`` pins, the pinned fonts, seed 0, the three conditions ``clean``, ``scan`` and
``small``) into DIR, and writes ``inputs.json``: the SHA-256 of every page image, the corpus pin of
every pack, and the dataset revision those pins make. The page truth is corpus text, so DIR stays
outside the repo. Every version is then read from the same bytes: ``run`` checks each page against
``inputs.json`` before it reads anything. The pages for the mixed-script sweep and the scanned book pages
aren't part of this benchmark: they are neither copied nor read, and neither is their text.

**run** measures one release:

1. It asks GitHub (anonymously) for the release. From 0.5.1 a release carries its wheel: that is
   downloaded and checked against the asset's SHA-256 digest. An older release is installed from its
   tag (``GIT_URL@vX.Y.Z``). Either way ``uv tool install --python 3.14``
   into a fresh ``UV_TOOL_DIR`` (uv otherwise takes the machine's newest Python). ``--deps release-day``
   (the default) resolves the dependencies as they stood when the release was published
   (``--exclude-newer``); ``--deps today`` takes what a user installing it today gets.
2. It reads the installed command's ``run --help`` and uses only the flags that version has. Without
   ``--force-lang`` and ``--fetch`` a version can't be measured the same way, and the run says so.
3. One untimed run per pack, in a first cache, fetches the pack from that release's own index
   (``--fetch auto``) and sets the cache up. A candidate's own packs aren't published yet, so
   ``--packs-from`` clones them from a cache instead (``--fetch never``; the release checks every hash
   and runs each canary, as it would after a download). Then the measured cache gets a copy of ``packs/``,
   ``tessdata/``, ``canary/`` (and ``thorough/``) and an empty ``work/``, so no page is read from a cache.
4. Every page runs alone, one ``pdfintake run`` at a time (``python -I -m pdfintake``,
   ``ORT_DISABLE_TELEMETRY=1``, a scratch ``HOME``), with ``--force-lang <language> --fetch never`` and
   ``--no-thorough`` (``--thorough`` for the thorough variant). Its wall time is the time to the end of
   that process. The language is the page's own (``page_lang``): the pack's id for a pack of one language.
5. The output's text layer (pdfium, here, the same for every version) is scored against the page's
   truth: character accuracy is 1 - CER (Levenshtein distance over the truth's length, whitespace runs
   folded to one space, NFC), digit accuracy the same over the digits alone (any script's digits as
   ASCII), each page's errors capped at its length. A page that fails reads as empty.

6. The run records the conditions it ran under (``scripts/bench_conditions.py``, vendored byte for
   byte): after the install it waits until the Mac is cool and idle (``--gate`` seconds at most), then
   samples the machine every 2 s while the pages are read and writes a ``conditions`` block into the
   run file: the Mac, its power and energy settings, whether it started cool and idle, temperatures,
   fans and power from ``--sensors`` (a command; "not recorded" without one), energy per page, the
   tool's peak memory, and every reason the run isn't clean. The seconds of a run that isn't clean stay
   in the run file but out of ``history.json`` and the tables.
   A run file under ``docs/benchmarks`` is published, so it keeps a reduced block (``public_conditions``):
   the start date with no time of day, other busy processes as a count, no failure messages and no room
   temperature. ``run`` writes it reduced there, and ``record`` reduces one that isn't.
   Without ``--date`` the run is dated the day those conditions start on, which is after the wait.

Per pack, the figures are pooled over its pages (errors over characters; mean seconds and KB). The
release's figures, the ones ``history.json`` gets, are the plain mean of the per-pack figures, so
each pack counts the same whatever its page count. The run file (``docs/benchmarks/<name>.json``)
keeps every pack's figures by condition and by page kind, and each page's scores; never any text.
Bilingual pages count in none of these figures or page counts: they get a block of their own per pack,
``bilingual``, so adding them moves no average. The conditions block is about the whole run, so its
energy per 100 pages covers every page read, bilingual ones included.

**record** adds a run to ``docs/benchmarks/history.json`` (then run ``scripts/bench_history.py render``).
It refuses a run that didn't read every pack in ``packs/``, unless it read an older set of pages in full:
its dataset is in the history already, and it read the packs of that entry's run. So a release can be
recorded twice, on its own pages and on the ones before them, and the older line on the chart goes on.
**no-run** adds a release that has no run, with the reason. **table** redraws the per-pack table in ``docs/benchmarks.md`` (between
``<!-- bench-packs:start -->`` and ``<!-- bench-packs:end -->``) from the newest release's runs in
``history.json``; ``--check`` only says whether it is current.

Stdlib only, apart from pypdfium2 (a pdfintake dependency) to read the text layers. Run it with a
Python that has pdfintake[kit] for ``render``; ``run`` needs uv on PATH (or ``UV``).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
SLUG = "RazorII/pdfintake"
API = f"https://api.github.com/repos/{SLUG}/releases/tags/"
GIT_URL = "git+https://github.com/RazorII/pdfintake"   # releases before 0.5.1 carry no wheel
PYTHON = "3.14"                  # the newest the range allows (>=3.11,<3.15); uv must be told
VARIANTS = ("standard", "thorough")
DEPS = ("release-day", "today")
CONDITIONS = ("clean", "scan", "small")
KINDS = ("prose", "form", "microprint", "mixed_script")
# The kinds of page that count in no average (the kit's KINDS_APART). Bilingual pages are read and get figures of
# their own; the other two aren't part of this benchmark, so neither the pages nor their text are used.
KINDS_APART = ("bilingual", "mixed_sweep", "scan")
KINDS_UNREAD = tuple(k for k in KINDS_APART if k != "bilingual")
CACHE_PARTS = ("packs", "tessdata", "canary")
RUN_TIMEOUT_S = 1800.0
INPUTS_FILE = "inputs.json"
HISTORY = ROOT / "docs" / "benchmarks" / "history.json"
VERSION_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
FLAG_RE = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*")
NEEDED_FLAGS = ("--force-lang", "--fetch", "--json")
# history.json's metrics. A metric keeps its name, unit, direction and label for life.
METRICS: Mapping[str, tuple[str, str, str, int]] = {
    "char_acc": ("Character accuracy", "%", "higher", 2),
    "digit_acc": ("Digit accuracy", "%", "higher", 2),
    "sec_per_page": ("Seconds per page", "s", "lower", 2),
    "kb_per_page": ("Output size per page", "KB", "lower", 1),
}


class BenchError(Exception):
    """A stop: the message says why. Exit 1."""


# --------------------------------------------------------------------------- text and scores

# pdfium marks a hyphen that ends a line with one of these (or drops it).
_PDFIUM_HYPHENS = {"\ufffe": "-", "\x02": "-"}
_WS = re.compile(r"\s+")


def normalize(text: str) -> str:
    """NFC, pdfium's hyphen marks as hyphens, every run of whitespace as one space, trimmed."""
    text = "".join(_PDFIUM_HYPHENS.get(ch, ch) for ch in unicodedata.normalize("NFC", text))
    return _WS.sub(" ", text).strip()


def digits(text: str) -> str:
    """The decimal digits of ``text`` in order, any script's as ASCII."""
    out = []
    for ch in text:
        d = unicodedata.decimal(ch, None)
        if d is not None:
            out.append(str(d))
    return "".join(out)


def levenshtein(a: str, b: str) -> int:
    """Edit distance (insert, delete, substitute; each costs 1). Myers' bit-vector algorithm
    (Hyyrö's form for the global distance), so a whole page compares in a moment."""
    if len(a) < len(b):
        a, b = b, a
    m = len(b)
    if m == 0:
        return len(a)
    peq: dict[str, int] = {}
    for i, ch in enumerate(b):
        peq[ch] = peq.get(ch, 0) | (1 << i)
    mask = (1 << m) - 1
    high = 1 << (m - 1)
    pv, mv, score = mask, 0, m
    for ch in a:
        eq = peq.get(ch, 0)
        xv = eq | mv
        xh = (((eq & pv) + pv) ^ pv) | eq
        ph = mv | ~(xh | pv)
        mh = pv & xh
        if ph & high:
            score += 1
        elif mh & high:
            score -= 1
        ph = (ph << 1) | 1
        mh = mh << 1
        pv = (mh | ~(xv | ph)) & mask
        mv = ph & xv & mask
    return score


def score_page(truth: str, read: str) -> dict[str, int]:
    """Characters and digits in the truth, and the errors of the read against each, capped at the
    truth's length so one runaway page can't take another page's credit."""
    t, r = normalize(truth), normalize(read)
    td, rd = digits(t), digits(r)
    return {"chars": len(t), "char_errors": min(levenshtein(t, r), len(t)),
            "digits": len(td), "digit_errors": min(levenshtein(td, rd), len(td))}


def pooled(pages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One group's figures: accuracies pooled over its pages, mean seconds and KB per page."""
    chars = sum(p["chars"] for p in pages)
    digs = sum(p["digits"] for p in pages)
    sizes = [p["bytes"] for p in pages if p.get("bytes")]
    return {
        "pages": len(pages),
        "failed": sum(1 for p in pages if not p.get("ok")),
        "char_acc": None if not chars else 1.0 - sum(p["char_errors"] for p in pages) / chars,
        "digit_acc": None if not digs else 1.0 - sum(p["digit_errors"] for p in pages) / digs,
        "sec_per_page": None if not pages else sum(p["seconds"] for p in pages) / len(pages),
        "kb_per_page": None if not sizes else sum(sizes) / len(sizes) / 1024.0,
    }


# The figures a run file keeps, to these places: enough that history.json's (METRICS) and the docs' tables round
# them as they would the full float (fewer places round twice and can move a figure by its last digit). A float's
# full repr would publish long digit runs (a mean of byte counts over 1024 is a binary fraction a dozen digits
# long) that carry nothing and can match an identifier by chance.
RUN_PLACES: Mapping[str, int] = {"char_acc": 8, "digit_acc": 8, "sec_per_page": 6, "kb_per_page": 4}


def rounded(obj: Any) -> Any:
    """``obj`` with every figure named in RUN_PLACES rounded, at any depth; everything else as it is."""
    if isinstance(obj, Mapping):
        return {k: round(v, RUN_PLACES[k]) if k in RUN_PLACES and isinstance(v, float) else rounded(v)
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [rounded(v) for v in obj]
    return obj


def _mean(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def summarize(pages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per pack (overall, by condition, by page kind), and the release's figures: the plain mean of
    the per-pack figures, so every pack counts the same. The kinds in KINDS_APART are in none of these;
    a pack's bilingual pages are pooled in its own block, ``bilingual``."""
    packs: dict[str, Any] = {}
    counted = [p for p in pages if p["kind"] not in KINDS_APART]
    for pid in sorted({p["pack"] for p in pages if p["kind"] not in KINDS_UNREAD}):
        mine = [p for p in counted if p["pack"] == pid]
        both = [p for p in pages if p["pack"] == pid and p["kind"] == "bilingual"]
        packs[pid] = {
            "summary": pooled(mine),
            "by_condition": {c: pooled([p for p in mine if p["cond"] == c])
                             for c in CONDITIONS if any(p["cond"] == c for p in mine)},
            "by_kind": {k: pooled([p for p in mine if p["kind"] == k])
                        for k in KINDS if any(p["kind"] == k for p in mine)},
            **({"bilingual": pooled(both)} if both else {}),
        }
    overall: dict[str, Any] = {name: _mean(packs[p]["summary"][name] for p in packs) for name in METRICS}
    overall["pages"] = len(counted)
    overall["failed"] = sum(1 for p in counted if not p.get("ok"))
    overall["packs"] = sorted(packs)
    overall["aggregation"] = "mean of the per-pack figures; within a pack, pooled over its pages"
    return {"summary": overall, "packs": packs}


# --------------------------------------------------------------------------- the corpus pin

def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def dataset_pin(refs: Mapping[str, str]) -> dict[str, str]:
    """history.json's dataset: the corpus id every pack pins, and one revision for all the pins."""
    ids = sorted({ref.split("@", 1)[0] for ref in refs.values()})
    if len(ids) != 1:
        raise BenchError(f"the packs pin different corpora ({', '.join(ids)}); one benchmark reads one corpus")
    lines = "".join(f"{pid} {refs[pid]}\n" for pid in sorted(refs))
    return {"id": ids[0], "revision": hashlib.sha256(lines.encode("utf-8")).hexdigest()[:16]}


def inputs_digest(pages: Sequence[Mapping[str, Any]]) -> str:
    lines = "".join(f"{p['pack']}/{p['id']} {p['sha256']}\n" for p in sorted(pages, key=lambda p: (p["pack"], p["id"])))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def corpus_refs(packs_dir: Path, pack_ids: Sequence[str] | None = None) -> dict[str, str]:
    """``<corpus_id>@<sha256 of the canonical corpus.json>`` per pack, as ``kit render`` names it."""
    sys.path.insert(0, str(ROOT / "src"))
    from pdfintake.kit import corpus as C          # noqa: E402  (a kit install, or this checkout)

    ids = pack_ids or sorted(p.name for p in packs_dir.iterdir() if (p / C.CORPUS_FILE).is_file())
    return {pid: C.corpus_ref(C.load(packs_dir / pid / C.CORPUS_FILE)) for pid in ids}


def cmd_render(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    packs_dir = Path(args.packs_dir).resolve()
    all_refs = corpus_refs(packs_dir)
    ids = args.pack or sorted(all_refs)
    unknown = sorted(set(ids) - set(all_refs))
    if unknown:
        raise BenchError(f"no corpus.json for {', '.join(unknown)} in {packs_dir}")
    work = out / "kit-work"
    pages: list[dict[str, Any]] = []
    kit_version = None
    for pid in ids:
        proc = subprocess.run([sys.executable, "-I", "-m", "pdfintake", "kit", "render", pid, "--packs", str(packs_dir),
                               "--work", str(work), "--json"], capture_output=True, text=True,
                              env={**os.environ, "ORT_DISABLE_TELEMETRY": "1"})
        try:
            res = json.loads(proc.stdout)
        except ValueError:
            res = {}
        if proc.returncode != 0 or not res.get("ok"):
            raise BenchError(f"kit render {pid} failed (exit {proc.returncode}): {proc.stderr.strip()[-400:]}")
        if res.get("corpus") != all_refs[pid]:
            raise BenchError(f"kit render {pid} drew {res.get('corpus')}, but corpus.json pins {all_refs[pid]}")
        src = Path(res["folder"])
        dest = out / pid
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        index = json.loads((src / "pages.json").read_text(encoding="utf-8"))
        index["pages"] = [p for p in index["pages"] if p["kind"] not in KINDS_UNREAD]
        for p in index["pages"]:
            shutil.copy2(src / p["png"], dest / p["png"])
            pages.append({"pack": pid, "id": p["id"], "cond": p["cond"], "kind": p["kind"],
                          "png": f"{pid}/{p['png']}", "sha256": file_sha256(dest / p["png"]),
                          "truth_sha256": hashlib.sha256(p["truth"].encode("utf-8")).hexdigest(),
                          **({"languages": list(p["languages"])} if p.get("languages") else {})})
        (dest / "pages.json").write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        kit_version = kit_version or _kit_version()
    data = {"schema": 1, "dataset": dataset_pin(all_refs), "corpora": all_refs, "packs": ids,
            "kit": kit_version, "seed": 0, "digest": inputs_digest(pages), "pages": pages}
    (out / INPUTS_FILE).write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    shutil.rmtree(work, ignore_errors=True)
    print(f"{len(pages)} pages of {len(ids)} pack(s) in {out}; dataset {data['dataset']['id']}"
          f"@{data['dataset']['revision']}, inputs {data['digest'][:16]}")
    print(page_counts(pages))
    return 0


def page_counts(pages: Sequence[Mapping[str, Any]]) -> str:
    """How many pages each pack has, the bilingual ones apart, in one line."""
    def said(some: Sequence[Mapping[str, Any]]) -> str:
        both = sum(p["kind"] == "bilingual" for p in some)
        return f"{len(some) - both}" + (f" and {both} bilingual" if both else "")
    each = [f"{pid} {said([p for p in pages if p['pack'] == pid])}" for pid in dict.fromkeys(p["pack"] for p in pages)]
    return f"pages per pack: {', '.join(each)}; in all {said(pages)}"


def _kit_version() -> str | None:
    try:
        sys.path.insert(0, str(ROOT / "src"))
        from pdfintake.kit import bench as B       # noqa: E402

        return str(B.KIT_VERSION)
    except Exception:                                # pragma: no cover - only for the record
        return None


def load_inputs(folder: Path, packs: Sequence[str] | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """inputs.json and the pages to read, each checked against its hash, with its truth. An entry names the page's
    ``languages`` when its pack has several, or the page is bilingual."""
    data = json.loads((folder / INPUTS_FILE).read_text(encoding="utf-8"))
    want = list(packs or data["packs"])
    missing = sorted(set(want) - set(data["packs"]))
    if missing:
        raise BenchError(f"the inputs hold no pages for {', '.join(missing)}")
    truths: dict[str, dict[str, str]] = {}
    for pid in want:
        index = json.loads((folder / pid / "pages.json").read_text(encoding="utf-8"))
        truths[pid] = {p["id"]: p["truth"] for p in index["pages"]}
    pages = []
    for p in data["pages"]:
        if p["pack"] not in want or p["kind"] in KINDS_UNREAD:
            continue
        png = folder / p["png"]
        if file_sha256(png) != p["sha256"]:
            raise BenchError(f"{p['png']} isn't the page inputs.json pins; render the inputs again")
        truth = truths[p["pack"]][p["id"]]
        if hashlib.sha256(truth.encode("utf-8")).hexdigest() != p["truth_sha256"]:
            raise BenchError(f"{p['pack']}/{p['id']}: its truth isn't the one inputs.json pins")
        pages.append({**p, "path": png, "truth": truth})
    return data, pages


# --------------------------------------------------------------------------- the release

def _http_get(url: str, *, accept: str | None = None, cap: int = 64 << 20) -> bytes:
    """An anonymous GET (tests replace it)."""
    headers = {"User-Agent": "pdfintake-bench"}
    if accept:
        headers["Accept"] = accept
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as resp:
        body = resp.read(cap + 1)
    if len(body) > cap:
        raise BenchError(f"{url} is larger than {cap} bytes")
    return body


def release_info(version: str) -> dict[str, Any]:
    try:
        body = _http_get(API + "v" + version, accept="application/vnd.github+json", cap=4 << 20)
    except Exception as exc:
        raise BenchError(f"GitHub has no published release v{version} ({type(exc).__name__}: {exc})") from None
    rel = json.loads(body.decode("utf-8"))
    if rel.get("draft") or rel.get("tag_name") != "v" + version:
        raise BenchError(f"v{version} isn't a published release")
    return rel


def install_source(rel: Mapping[str, Any], version: str) -> dict[str, Any]:
    """The release's wheel with its digest when it carries one, else its tag."""
    name = f"pdfintake-{version}-py3-none-any.whl"
    for a in rel.get("assets") or []:
        if a.get("name") == name:
            digest = str(a.get("digest") or "")
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise BenchError(f"{name} carries no SHA-256 digest on the release; can't check it")
            return {"kind": "wheel", "name": name, "url": a["browser_download_url"], "sha256": digest[7:]}
    return {"kind": "git", "url": f"{GIT_URL}@v{version}"}


def candidate_source(path: Path, version: str) -> dict[str, Any]:
    """A wheel built for a release that isn't published yet (``--candidate``), so a release can be measured
    before it is tagged. It names the URL the release will give it and its own SHA-256; the file's path stays out
    of the run file."""
    name = f"pdfintake-{version}-py3-none-any.whl"
    if path.name != name or not path.is_file():
        raise BenchError(f"--candidate must be a file named {name}, got {path.name!r}")
    return {"kind": "candidate", "name": name, "sha256": file_sha256(path),
            "url": f"https://github.com/{SLUG}/releases/download/v{version}/{name}"}


def candidates_by_version(paths: Sequence[str] | None) -> dict[str, Path]:
    """``--candidate`` files by the version their name carries."""
    found: dict[str, Path] = {}
    for raw in paths or []:
        path = Path(raw).expanduser().resolve()
        m = re.fullmatch(r"pdfintake-(.+)-py3-none-any\.whl", path.name)
        if not m or not VERSION_RE.fullmatch(m.group(1)) or m.group(1) in found:
            raise BenchError(f"--candidate must name one pdfintake-X.Y.Z-py3-none-any.whl per version, got {path.name!r}")
        found[m.group(1)] = path
    return found


def fetch_wheel(src: Mapping[str, Any], folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / src["name"]
    data = _http_get(src["url"])
    got = hashlib.sha256(data).hexdigest()
    if got != src["sha256"]:
        raise BenchError(f"{src['name']} downloaded with SHA-256 {got}; the release's digest is {src['sha256']}")
    dest.write_bytes(data)
    return dest


def install_spec(src: Mapping[str, Any], wheel: Path | None, variant: str) -> str:
    target = wheel.as_uri() if wheel is not None else src["url"]
    if variant == "thorough":
        return f"pdfintake[thorough] @ {target}"
    return str(wheel) if wheel is not None else target


def uv_command(spec: str, *, exclude_newer: str | None) -> list[str]:
    uv = os.environ.get("UV") or shutil.which("uv") or "uv"
    cmd = [uv, "tool", "install", "--python", PYTHON]
    if exclude_newer:
        cmd += ["--exclude-newer", exclude_newer]
    return cmd + [spec]


def run_flags(help_text: str) -> set[str]:
    return set(FLAG_RE.findall(help_text))


def unfair_reason(flags: set[str], variant: str) -> str | None:
    """Why this version's CLI can't be measured the same way as the others, or None."""
    missing = [f for f in NEEDED_FLAGS if f not in flags]
    if variant == "thorough" and "--thorough" not in flags:
        missing.append("--thorough")
    if missing:
        return "its run command has no " + ", ".join(missing)
    return None


def page_lang(page: Mapping[str, Any]) -> str:
    """What ``--force-lang`` gets for a page: its own languages (``sv``; ``hu,de`` for a bilingual page, the pack's
    first, which picks the pack), or the pack's id where the inputs name none. An id that is no language would pick
    the pack too, but leave the page's language to detection, and ``hu`` alone would leave out the repair a
    bilingual page is there for. A release before 0.6.0 refuses ``nb``; it is measured only on the pages used until
    0.5.9, which name no languages."""
    return ",".join(page.get("languages") or ()) or str(page["pack"])


def page_command(py: str, png: Path, out: Path, lang: str, variant: str, flags: set[str], *, fetch: str) -> list[str]:
    cmd = [py, "-I", "-m", "pdfintake", "run", str(png), "-o", str(out), "--force-lang", lang, "--fetch", fetch]
    if variant == "thorough":
        cmd.append("--thorough")
    elif "--no-thorough" in flags:
        cmd.append("--no-thorough")
    return cmd + ["--json"]


def tool_env(home: Path, cache: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PDFINTAKE_", "PYTHON", "UV_")) and k not in {"VIRTUAL_ENV"}}
    env.update(HOME=str(home), PDFINTAKE_CACHE=str(cache), ORT_DISABLE_TELEMETRY="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def mac_description() -> str:
    def sysctl(name: str) -> str:
        try:
            return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()
        except OSError:
            return ""
    chip, model, mem = sysctl("machdep.cpu.brand_string"), sysctl("hw.model"), sysctl("hw.memsize")
    gb = f"{int(mem) // (1 << 30)} GB" if mem.isdigit() else ""
    return ", ".join(x for x in (model, chip, gb) if x) or platform.machine()


def page_text(pdf: Path) -> str:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf))
    try:
        parts = []
        for i in range(len(doc)):
            page = doc[i]
            tp = page.get_textpage()
            parts.append(tp.get_text_range())
            tp.close()
            page.close()
        return "\n".join(parts)
    finally:
        doc.close()


def _clone_tree(src: Path, dst: Path) -> None:
    """A copy-on-write clone on APFS (cp -c), a plain copy elsewhere."""
    if sys.platform == "darwin":
        subprocess.run(["cp", "-cR", str(src), str(dst)], check=True)
    else:
        shutil.copytree(src, dst)


# Run under a --wrap prefix, a page's own command is timed from inside, so a wait the prefix adds (for a lock,
# say) isn't counted: this runs the command, then writes its wall time to stderr on a line of its own.
_TIMER = ("import subprocess, sys, time\n"
          "t = time.perf_counter()\n"
          "rc = subprocess.call(sys.argv[1:])\n"
          "sys.stderr.write('\\nbench-seconds %.6f\\n' % (time.perf_counter() - t))\n"
          "sys.exit(rc)\n")
_TIMED = re.compile(r"^bench-seconds ([0-9]+\.[0-9]+)$", re.M)


class Runner:
    """Runs one installed version; tests replace ``call`` to run nothing."""

    wrap: Sequence[str] = ()

    def __init__(self, scratch: Path, version: str, variant: str) -> None:
        self.root = scratch / f"v{version}" / variant
        self.tools = self.root / "uv-tools"
        self.home = self.root / "home"
        self.base = self.root / "cache-setup"
        self.cache = self.root / "cache-page"   # made afresh for each page
        self.out = self.root / "out"
        self.py = str(self.tools / "pdfintake" / "bin" / "python")

    def call(self, cmd: Sequence[str], env: Mapping[str, str], timeout: float = RUN_TIMEOUT_S) -> tuple[int, str, str, float]:
        t0 = time.perf_counter()
        proc = subprocess.run(list(cmd), env=dict(env), capture_output=True, text=True, timeout=timeout,
                              cwd=str(self.root))
        return proc.returncode, proc.stdout, proc.stderr, time.perf_counter() - t0

    def read(self, cmd: Sequence[str], env: Mapping[str, str]) -> tuple[int, str, str, float]:
        """A pdfintake run: under the ``wrap`` prefix when there is one, timed without the prefix's own wait."""
        if not self.wrap:
            return self.call(cmd, env)
        rc, out, err, _ = self.call([*self.wrap, self.py, "-I", "-c", _TIMER, *cmd], env)
        found = _TIMED.findall(err)
        if not found:
            raise BenchError(f"the --wrap command didn't run pdfintake (exit {rc}): {err.strip()[-300:]}")
        return rc, out, err, float(found[-1])


def _record(stdout: str) -> dict[str, Any]:
    try:
        recs = json.loads(stdout).get("records") or []
    except (ValueError, AttributeError):
        return {}
    return recs[0] if recs else {}


def prepare(version: str, inputs: Mapping[str, Any], pages: Sequence[Mapping[str, Any]], r: Runner, *,
            variant: str = "standard", deps: str = "release-day", thorough_from: str | None = None,
            date: str | None = None, resume: bool = False, candidate: Path | None = None,
            packs_from: str | None = None, log: Callable[[str], None] = print) -> dict[str, Any]:
    """Install ``version``, read its flags and set its cache up (untimed): the version's set-up, also
    written to ``<root>/setup.json``. With ``resume``, a set-up that finished before is used as it is; one made
    for other pages is refused, because the pages scored so far go by their names and would be mixed up."""
    saved = r.root / "setup.json"
    if resume and saved.is_file():
        setup = json.loads(saved.read_text(encoding="utf-8"))
        if (setup.get("inputs") or {}).get("digest") != inputs["digest"]:
            raise BenchError(f"the scratch folder holds a run of v{version} on other pages; give this one another "
                             "folder with --scratch")
        if setup.get("ready") and setup.get("version") == version and (
                "no_run" in setup or Path(r.py).exists()):
            return setup
    if r.root.exists():
        shutil.rmtree(r.root)
    for d in (r.home, r.base, r.out):
        d.mkdir(parents=True, exist_ok=True)
    if candidate is not None:
        # Not published yet: its release day is today, so the dependencies are as they stand now.
        src = candidate_source(candidate, version)
        published = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (r.root / "download").mkdir(parents=True, exist_ok=True)
        wheel = r.root / "download" / src["name"]
        shutil.copyfile(candidate, wheel)
        if file_sha256(wheel) != src["sha256"]:
            raise BenchError(f"{src['name']} changed while it was copied")
    else:
        rel = release_info(version)
        src = install_source(rel, version)
        published = str(rel.get("published_at") or "")
        wheel = fetch_wheel(src, r.root / "download") if src["kind"] == "wheel" else None
    exclude = published if deps == "release-day" else None
    uv_env = {k: v for k, v in os.environ.items() if not k.startswith("UV_TOOL")}
    uv_env.update(UV_TOOL_DIR=str(r.tools), UV_TOOL_BIN_DIR=str(r.root / "uv-bin"))
    log(f"installing v{version} from {src['kind']} ({'deps as of ' + exclude if exclude else 'deps as of today'})")
    rc, out, err, _ = r.call(uv_command(install_spec(src, wheel, variant), exclude_newer=exclude), uv_env)
    if rc != 0:
        raise BenchError(f"v{version}: uv tool install failed (exit {rc}): {err.strip()[-600:]}")
    env_setup = tool_env(r.home, r.base)
    rc, out, err, _ = r.call([r.py, "-I", "-m", "pdfintake", "--version"], env_setup, 120)
    if rc != 0 or version not in out:
        raise BenchError(f"the installed command reports {out.strip() or err.strip()[-200:]!r}, not {version}")
    rc, help_text, err, _ = r.call([r.py, "-I", "-m", "pdfintake", "run", "--help"], env_setup, 120)
    flags = run_flags(help_text)
    packs = sorted({pg["pack"] for pg in pages})
    setup: dict[str, Any] = {
        "schema": 1, "tool": "pdfintake", "version": version, "variant": variant,
        "date": date or _dt.date.today().isoformat(), "dataset": dict(inputs["dataset"]),
        "inputs": {"digest": inputs["digest"], "kit": inputs.get("kit"), "seed": inputs.get("seed"),
                   "corpora": {p: inputs["corpora"][p] for p in packs}},
        "install": {"source": src["kind"], "url": src["url"], "sha256": src.get("sha256"), "python": PYTHON,
                    "deps": deps, "exclude_newer": exclude, "packages": _packages(r)},
        "flags": sorted(flags)}
    reason = unfair_reason(flags, variant)
    if reason:
        log(f"v{version} can't be measured the same way: {reason}")
        setup.update(no_run=reason, ready=True)
        saved.write_text(json.dumps(setup, indent=1) + "\n", encoding="utf-8")
        return setup
    if variant == "thorough":
        _thorough_setup(r, env_setup, thorough_from, log)
    if packs_from:
        _clone_packs(r, packs_from)
    # Untimed: fetch each pack the release's own way and let the first run set the cache up.
    warm = r.root / "warmup"
    warm.mkdir(exist_ok=True)
    for pid in packs:
        first = next(p for p in pages if p["pack"] == pid)
        log(f"v{version}: setting up {pid}")
        rc, out, err, _ = r.read(page_command(r.py, first["path"], warm / f"{pid}.pdf", page_lang(first), variant,
                                              flags, fetch="never" if packs_from else "auto"), env_setup)
        if rc != 0:
            raise BenchError(f"v{version}: the set-up run for {pid} failed (exit {rc}): {(err or out).strip()[-600:]}")
    shutil.rmtree(warm, ignore_errors=True)
    setup["ready"] = True
    saved.write_text(json.dumps(setup, indent=1) + "\n", encoding="utf-8")
    return setup


def read_page(r: Runner, setup: Mapping[str, Any], page: Mapping[str, Any], *,
              text_of: Callable[[Path], str] = page_text) -> tuple[dict[str, Any], dict[str, Any]]:
    """One page, timed, in a cache of its own: what the set-up installed and an empty ``work/``, so
    nothing is read from an earlier page. The scored row and the record's engines. The output is
    deleted once it is scored (its size is kept)."""
    variant, flags = setup["variant"], set(setup["flags"])
    cache = r.cache
    if cache.exists():
        shutil.rmtree(cache)
    cache.mkdir(parents=True)
    for part in CACHE_PARTS + (("thorough",) if variant == "thorough" else ()):
        if (r.base / part).exists():
            _clone_tree(r.base / part, cache / part)
    (cache / "work").mkdir()
    dest = r.out / page["pack"] / f"{page['id']}.pdf"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    rc, out, _err, secs = r.read(page_command(r.py, page["path"], dest, page_lang(page), variant, flags, fetch="never"),
                                 tool_env(r.home, cache))
    rec = _record(out)
    ok = rc == 0 and dest.is_file() and rec.get("status") in (None, "done")
    read = text_of(dest) if ok else ""
    row = {"pack": page["pack"], "id": page["id"], "cond": page["cond"], "kind": page["kind"], "ok": ok, "exit": rc,
           "seconds": round(secs, 3), "bytes": dest.stat().st_size if ok else None, **score_page(page["truth"], read)}
    dest.unlink(missing_ok=True)
    shutil.rmtree(cache, ignore_errors=True)
    return row, dict((rec.get("tool") or {}).get("engines") or {})


def finish(setup: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], engines: Mapping[str, Any],
           mac: str, **method: Any) -> dict[str, Any]:
    """The run file: the set-up's record, the method, the figures and each page's scores."""
    base = {k: setup[k] for k in ("schema", "tool", "version", "variant", "date", "dataset", "inputs", "install")}
    if "no_run" in setup:
        return {**base, "no_run": setup["no_run"]}
    flags = set(setup["flags"])
    switch = "--thorough" if setup["variant"] == "thorough" else "--no-thorough" if "--no-thorough" in flags else ""
    return {**base, "mac": {"description": mac}, "engines": dict(engines),
            "method": {"command": " ".join(x for x in ("pdfintake run PAGE -o OUT --force-lang LANG --fetch never",
                                                         switch, "--json") if x),
                       "pages_at_once": 1, "fresh_cache": "per page",
                       "text": "pdfium text of the output, scored against the drawn lines", **method},
            **rounded(summarize(rows)), "pages": list(rows)}


def _wrap(args: argparse.Namespace) -> list[str]:
    import shlex

    return shlex.split(getattr(args, "wrap", None) or "")


def _wrap_note(r: Runner) -> dict[str, Any]:
    # The prefix itself can hold a path, so the run file only says there was one.
    return {"wrapped": "each read ran under a command prefix; its own wait isn't counted"} if r.wrap else {}


def measure(args: argparse.Namespace, *, runner: Runner | None = None,
            text_of: Callable[[Path], str] = page_text, log: Callable[[str], None] = lambda s: print(s, file=sys.stderr),
            recorder: Any = None) -> dict[str, Any]:
    """One version, page after page (``run``)."""
    version = args.version.lstrip("v")
    if not VERSION_RE.fullmatch(version):
        raise BenchError(f"--version must be X.Y.Z, got {args.version!r}")
    inputs, pages = load_inputs(Path(args.inputs), args.pack)
    cand = candidates_by_version(getattr(args, "candidate", None))
    if set(cand) - {version}:
        raise BenchError(f"--candidate is for {', '.join(sorted(cand))}, not {version}")
    packs_from = getattr(args, "packs_from", None)
    if packs_from and not cand:
        raise BenchError("--packs-from is for a --candidate; a published release fetches its own packs")
    r = runner or Runner(Path(args.scratch).resolve(), version, args.variant)
    r.wrap = _wrap(args)
    setup = prepare(version, inputs, pages, r, variant=args.variant, deps=args.deps,
                    thorough_from=getattr(args, "thorough_from", None), date=args.date,
                    candidate=cand.get(version), packs_from=packs_from, log=log)
    if "no_run" in setup:
        return finish(setup, [], {}, "")
    rows: list[dict[str, Any]] = []
    engines: dict[str, Any] = {}
    if recorder is not None:
        log("waiting for the Mac to be cool and idle")
        recorder.wait_until_cool(max_wait=getattr(args, "gate", 5400))
    with recorder if recorder is not None else contextlib.nullcontext():
        for n, p in enumerate(pages, 1):
            row, eng = read_page(r, setup, p, text_of=text_of)
            engines = engines or eng
            rows.append(row)
            log(f"[{n}/{len(pages)}] {p['pack']}/{p['id']}: {row['seconds']:.1f} s, char errors "
                f"{row['char_errors']}/{row['chars']}" + ("" if row["ok"] else f", FAILED exit {row['exit']}"))
    result = finish(setup, rows, engines, mac_description(), order="one version", **_wrap_note(r))
    if recorder is not None:
        result["conditions"] = recorder.result(work={"pages": len(rows)})
        result["date"] = args.date or _started(result) or result["date"]
    return result


def _started(run: Mapping[str, Any]) -> str | None:
    """The day a run's conditions start on, from the full block or the published one; None when it has none."""
    cond = run.get("conditions")
    start = cond.get("start") if isinstance(cond, Mapping) else None
    day = str(start.get("date") or start.get("time") or "")[:10] if isinstance(start, Mapping) else ""
    return day or None


# --------------------------------------------------------------------------- several versions, interleaved

def rotation(versions: Sequence[str], n: int) -> list[str]:
    """The order the versions read page ``n`` in: each page starts one version later."""
    k = n % len(versions)
    return [*versions[k:], *versions[:k]]


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _rows(path: Path) -> list[dict[str, Any]]:
    """A version's scored pages so far (a line cut short by a stop is dropped)."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def backfill(args: argparse.Namespace, *, runners: Mapping[str, Runner] | None = None,
             text_of: Callable[[Path], str] = page_text, log: Callable[[str], None] = lambda s: print(s, file=sys.stderr),
             clock: Callable[[], float] = time.time) -> dict[str, dict[str, Any]]:
    """Several versions on the same pages, interleaved: every version reads page n, back to back,
    before any reads page n + 1, and the version that goes first moves on by one each page, so load
    from anything else on the Mac falls on every version alike. All installs and set-ups come first.
    Each scored page is appended to ``<scratch>/results/<version>.jsonl`` at once, so a rerun picks up
    where a stop left off; ``<scratch>/progress.json`` says how far it is. Returns the run files."""
    versions = [v.lstrip("v") for v in args.versions]
    bad = [v for v in versions if not VERSION_RE.fullmatch(v)]
    if bad or len(set(versions)) != len(versions):
        raise BenchError(f"--versions must be distinct X.Y.Z, got {', '.join(args.versions)}")
    cand = candidates_by_version(getattr(args, "candidate", None))
    if set(cand) - set(versions):
        raise BenchError(f"--candidate names {', '.join(sorted(set(cand) - set(versions)))}, which --versions doesn't")
    scratch = Path(args.scratch).resolve()
    inputs, pages = load_inputs(Path(args.inputs), args.pack)
    results = scratch / "results"
    results.mkdir(parents=True, exist_ok=True)
    progress_path = scratch / "progress.json"
    started = clock()
    progress: dict[str, Any] = {"state": "installing", "variant": args.variant, "pages": len(pages),
                                "total": len(pages) * len(versions), "done": 0, "failed": 0,
                                "started": _stamp(started), "updated": _stamp(started), "finish_estimate": None,
                                "last": None, "versions": {v: {"state": "waiting", "done": 0, "total": len(pages),
                                                                "failed": 0} for v in versions}}
    _write_json(progress_path, progress)
    run = {v: (runners or {}).get(v) or Runner(scratch, v, args.variant) for v in versions}
    for r in run.values():
        r.wrap = _wrap(args)
    setups: dict[str, dict[str, Any]] = {}
    for v in versions:
        progress["versions"][v]["state"] = "installing"
        _write_json(progress_path, progress)
        setups[v] = prepare(v, inputs, pages, run[v], variant=args.variant, deps=args.deps,
                            thorough_from=getattr(args, "thorough_from", None), date=args.date, resume=True,
                            candidate=cand.get(v), log=log)
        progress["versions"][v]["state"] = "no run" if "no_run" in setups[v] else "ready"
        progress["updated"] = _stamp(clock())
        _write_json(progress_path, progress)
    live = [v for v in versions if "no_run" not in setups[v]]
    done: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for v in versions:
        done[v] = {(row["pack"], row["id"]): row for row in _rows(results / f"{v}.jsonl")}
        progress["versions"][v].update(done=len(done[v]), failed=sum(1 for x in done[v].values() if not x["ok"]))
    progress["state"] = "measuring"
    measured_here, spent = 0, 0.0
    for n, page in enumerate(pages):
        for slot, v in enumerate(rotation(live, n)):
            key = (page["pack"], page["id"])
            if key in done[v]:
                continue
            t0 = clock()
            row, eng = read_page(run[v], setups[v], page, text_of=text_of)
            row["slot"] = slot
            if eng and "engines" not in setups[v]:
                setups[v]["engines"] = eng
                _write_json(run[v].root / "setup.json", setups[v])
            with open(results / f"{v}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            done[v][key] = row
            measured_here += 1
            spent += clock() - t0
            pv = progress["versions"][v]
            pv.update(state="measuring", done=len(done[v]), failed=pv["failed"] + (0 if row["ok"] else 1))
            remaining = sum(len(pages) - len(done[x]) for x in live)
            now = clock()
            progress.update(done=sum(len(done[x]) for x in versions),
                            failed=sum(progress["versions"][x]["failed"] for x in versions),
                            updated=_stamp(now), last=f"v{v} {page['pack']}/{page['id']}",
                            finish_estimate=_stamp(now + remaining * spent / measured_here) if remaining else _stamp(now))
            _write_json(progress_path, progress)
            log(f"[{progress['done']}/{progress['total']}] v{v} {page['pack']}/{page['id']}: {row['seconds']:.1f} s, "
                f"char errors {row['char_errors']}/{row['chars']}" + ("" if row["ok"] else f", FAILED exit {row['exit']}"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    mac = mac_description()
    files = {}
    for v in versions:
        rows = [done[v][(p["pack"], p["id"])] for p in pages if (p["pack"], p["id"]) in done[v]]
        files[v] = finish(setups[v], rows, setups[v].get("engines", {}), mac,
                          order=f"interleaved with {', '.join(x for x in live if x != v) or 'nothing'}, page by page, "
                                "the first version moving on by one each page", **_wrap_note(run[v]))
        name = out_dir / run_name(files[v])
        if _of_other_pages(name, files[v]["dataset"]):
            raise BenchError(f"{name} is a run on other pages; name another folder with --out-dir")
        _write_json(name, files[v])
        progress["versions"][v]["state"] = "no run" if "no_run" in setups[v] else "done"
    progress.update(state="done", updated=_stamp(clock()), out_dir=str(out_dir))
    _write_json(progress_path, progress)
    return files


def _stamp(t: float) -> str:
    return _dt.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def cmd_backfill(args: argparse.Namespace) -> int:
    files = backfill(args)
    for v, run in files.items():
        s = run.get("summary")
        print(f"v{v}: " + (f"character accuracy {_pct(s['char_acc'])}, digit accuracy {_pct(s['digit_acc'])}, "
                           f"{s['sec_per_page']:.2f} s and {s['kb_per_page']:.0f} KB per page, {s['failed']} of "
                           f"{s['pages']} pages failed" if s else f"no run ({run['no_run']})"))
    print(f"wrote the run files to {args.out_dir}")
    return 0


def _packages(r: Runner) -> dict[str, str]:
    """The installed tool's environment, name to version (for the record; empty if uv can't say)."""
    uv = os.environ.get("UV") or shutil.which("uv") or "uv"
    try:
        rc, out, _err, _ = r.call([uv, "pip", "list", "--python", r.py, "--format", "json"], os.environ, 120)
        return {d["name"]: d["version"] for d in json.loads(out)} if rc == 0 else {}
    except Exception:
        return {}


def _thorough_setup(r: Runner, env: Mapping[str, str], clone_from: str | None, log: Callable[[str], None]) -> None:
    """Thorough mode needs dots.mocr in the cache: a verified copy cloned in (``--thorough-from``, a
    cache holding ``thorough/``), else ``pdfintake thorough enable`` downloads it (4.4 GB)."""
    if clone_from:
        src = Path(clone_from) / "thorough"
        if not src.is_dir():
            raise BenchError(f"{clone_from} holds no thorough/ folder")
        _clone_tree(src, r.base / "thorough")
    rc, out, err, _ = r.call([r.py, "-I", "-m", "pdfintake", "thorough", "status", "--json"], env, 600)
    status = json.loads(out) if out.strip().startswith("{") else {}
    if not (status.get("ready") or (status.get("thorough") or {}).get("ready")):
        log("thorough: enabling (downloads and checks the model)")
        rc, out, err, _ = r.call([r.py, "-I", "-m", "pdfintake", "thorough", "enable", "--json"], env, 7200)
        if rc != 0:
            raise BenchError(f"pdfintake thorough enable failed (exit {rc}): {(err or out).strip()[-600:]}")


def _clone_packs(r: Runner, clone_from: str) -> None:
    """The packs of a cache (``--packs-from``) cloned into the set-up's, for a candidate whose packs aren't
    published yet. Its canary results stay behind, so the set-up runs every canary itself."""
    if not (Path(clone_from) / "packs").is_dir():
        raise BenchError(f"{clone_from} holds no packs/ folder")
    for part in ("packs", "tessdata"):
        if (Path(clone_from) / part).is_dir():
            _clone_tree(Path(clone_from) / part, r.base / part)


def _bench_conditions():
    import importlib.util

    spec = importlib.util.spec_from_file_location("bench_conditions", ROOT / "scripts" / "bench_conditions.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def recorder_for(args: argparse.Namespace) -> Any:
    """The conditions recorder ``run`` uses, or None with ``--no-conditions``."""
    if getattr(args, "no_conditions", False):
        return None
    return _bench_conditions().Recorder(interval=2, sensors=args.sensors, sensors_label=args.sensors_label,
                                        series=args.series)


def clean(run: Mapping[str, Any]) -> bool:
    """Whether a run's timed figures may be published: a run with no conditions block predates them."""
    cond = run.get("conditions")
    return not isinstance(cond, Mapping) or bool(cond.get("clean"))


def public_conditions(c: Mapping[str, Any]) -> dict[str, Any]:
    """The conditions block as a published run file shows it: ``bench_conditions.public`` (the start date only,
    other busy processes as a count, no failure messages). Idempotent."""
    return _bench_conditions().public(dict(c))


def _publishes(path: str | Path) -> bool:
    return (ROOT / "docs" / "benchmarks") in Path(path).resolve().parents


def run_name(run: Mapping[str, Any]) -> str:
    return f"run-{run['version']}-{run['variant']}-{run['date']}.json"


def _of_other_pages(path: Path, dataset: Mapping[str, Any]) -> bool:
    """Whether ``path`` is a run file already, of another dataset."""
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(old, dict) and "dataset" in old and old["dataset"] != dict(dataset)


def cmd_run(args: argparse.Namespace) -> int:
    folder = ROOT / "docs" / "benchmarks"
    # Asked before the install as well: a run takes hours, and its name is known but for a change of day.
    plan = {"version": args.version.lstrip("v"), "variant": args.variant,
            "date": args.date or _dt.date.today().isoformat()}
    dataset = json.loads((Path(args.inputs) / INPUTS_FILE).read_text(encoding="utf-8"))["dataset"]
    name = args.out or str(folder / run_name(plan))
    if _of_other_pages(Path(name), dataset):
        raise BenchError(f"{name} is a run on other pages; name another file with --out")
    result = measure(args, recorder=recorder_for(args))
    name = args.out or str(folder / run_name(result))
    if _of_other_pages(Path(name), result["dataset"]):
        kept = Path(args.scratch) / f"{result['dataset']['revision']}-{run_name(result)}"
        kept.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        raise BenchError(f"{name} is a run on other pages; this one is in {kept}: move it to a name of its own "
                         "(--out names the file next time)")
    Path(name).parent.mkdir(parents=True, exist_ok=True)
    if _publishes(name) and isinstance(result.get("conditions"), Mapping):
        result["conditions"] = public_conditions(result["conditions"])
    Path(name).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    s = result.get("summary")
    if s:
        print(f"v{result['version']} {result['variant']}: character accuracy {_pct(s['char_acc'])}, digit accuracy "
              f"{_pct(s['digit_acc'])}, {s['sec_per_page']:.2f} s and {s['kb_per_page']:.0f} KB per page, "
              f"{s['failed']} of {s['pages']} pages failed; wrote {name}")
    else:
        print(f"v{result['version']}: no run ({result['no_run']}); wrote {name}")
    return 0


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.2f}%"


# --------------------------------------------------------------------------- history.json

def _bench_history():
    import importlib.util

    spec = importlib.util.spec_from_file_location("bench_history", ROOT / "scripts" / "bench_history.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _load_history(path: Path) -> dict[str, Any]:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"schema": 1, "tool": "pdfintake", "entries": []}


def _check_history(path: Path, data: dict[str, Any]) -> None:
    bh = _bench_history()
    data["entries"].sort(key=lambda e: (bh.version_key(e["version"]), e.get("variant", ""), e.get("mac", {}).get("id", "")))
    bh.validate_data(data, str(path.parents[2]))        # <root>/docs/benchmarks/history.json; runs must exist


def _save_history(path: Path, data: dict[str, Any]) -> None:
    _check_history(path, data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def history_entry(run: Mapping[str, Any], run_path: str, mac_id: str, mac_description: str) -> dict[str, Any]:
    if "no_run" in run:
        return {"version": run["version"], "date": run["date"], "no_run": run["no_run"]}
    s = run["summary"]
    metrics = {}
    for name, (label, unit, better, places) in METRICS.items():
        v = s.get(name)
        if v is None or (name == "sec_per_page" and not clean(run)):
            continue                              # a run that wasn't clean publishes no seconds
        value = 100.0 * v if unit == "%" else v
        metrics[name] = {"label": label, "value": round(value, places), "unit": unit, "better": better}
    entry = {"version": run["version"], "date": run["date"], "mac": {"id": mac_id, "description": mac_description},
             "dataset": dict(run["dataset"]), "run": run_path, "metrics": metrics}
    if run.get("variant") and run["variant"] != "standard":
        entry["variant"] = run["variant"]
    return entry


def cmd_record(args: argparse.Namespace) -> int:
    run_file = Path(args.run).resolve()
    run = json.loads(run_file.read_text(encoding="utf-8"))
    started = _started(run)
    if started and "no_run" not in run and run.get("date") != started:
        raise BenchError(f"the run file is dated {run.get('date')} but its conditions say it started on {started}; "
                         "a run is dated the day it ran (leave --date out of run)")
    history = Path(args.history).resolve()
    root = history.parent.parent.parent
    try:
        rel = run_file.relative_to(root).as_posix()
    except ValueError:
        raise BenchError(f"{run_file} isn't under {root / 'docs' / 'benchmarks'}") from None
    data = _load_history(history)
    lacks: list[str] = []
    if "no_run" not in run and not args.partial and set(run["packs"]) != set(_all_packs()):
        if not _older_pages_in_full(run, rel, data, root):
            raise BenchError("the run read " + ", ".join(sorted(run["packs"])) + ", not every pack; a partial run "
                             "isn't a release figure (--partial records it anyway, for a scratch history)")
        lacks = sorted(set(_all_packs()) - set(run["packs"]))
    known = next((e["mac"]["description"] for e in data["entries"] if e.get("mac", {}).get("id") == args.mac_id), None)
    desc = args.mac_description or known or (run.get("mac") or {}).get("description") or mac_description()
    entry = history_entry(run, rel, args.mac_id, desc)
    data["entries"] = [e for e in data["entries"] if not _same_series(e, entry)]
    data["entries"].append(entry)
    _check_history(history, data)
    # Nothing is written before every check has passed: a refused run file stays as it is.
    if isinstance(run.get("conditions"), Mapping) and run["conditions"].get("published") != "reduced":
        run["conditions"] = public_conditions(run["conditions"])     # the run file is published: reduce it first
        run_file.write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"reduced the conditions block in {run_file} to what a published run shows")
    _save_history(history, data)
    print(f"recorded v{entry['version']} in {history}; now run scripts/bench_history.py render")
    if lacks:
        print(f"this run is on older pages, without {', '.join(lacks)}")
        if not _has_run_with(lacks, entry, data, root):
            print(f"no run of v{entry['version']} with {', '.join(lacks)} is recorded yet "
                  f"({entry.get('variant', 'standard')} readers): a release that has {'them' if lacks[1:] else 'it'} "
                  "also needs its run on its own pages")
    return 0


def _has_run_with(packs: Sequence[str], entry: Mapping[str, Any], history: Mapping[str, Any], root: Path) -> bool:
    """Whether the history has a run of ``entry``'s version and variant that read all of ``packs``."""
    return any("run" in e and (e["version"], e.get("variant")) == (entry["version"], entry.get("variant"))
               and set(packs) <= set(json.loads((root / e["run"]).read_text(encoding="utf-8")).get("packs") or ())
               for e in history["entries"])


def _older_pages_in_full(run: Mapping[str, Any], rel: str, history: Mapping[str, Any], root: Path) -> bool:
    """Whether ``run`` read a set of pages from before the newest pack in full: an entry has its dataset, and that
    entry's run file has the same packs. The dataset alone doesn't say so, because a run on some of the packs
    (``--pack``) names it too. An entry for this very file (``rel``) proves nothing."""
    for e in history["entries"]:
        if e.get("dataset") != run["dataset"] or e["run"] == rel:
            continue
        try:
            before = json.loads((root / e["run"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if set(before.get("packs") or ()) == set(run["packs"]):
            return True
    return False


def _all_packs() -> list[str]:
    return sorted(p.name for p in (ROOT / "packs").iterdir() if (p / "corpus.json").is_file())


def _same_series(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    if a["version"] != b["version"]:
        return False
    if "no_run" in a or "no_run" in b:
        return "no_run" in a and "no_run" in b
    return (a["mac"]["id"], a["dataset"], a.get("variant")) == (b["mac"]["id"], b["dataset"], b.get("variant"))


def cmd_no_run(args: argparse.Namespace) -> int:
    version = args.version.lstrip("v")
    entry = {"version": version, "date": args.date, "no_run": args.reason}
    history = Path(args.history).resolve()
    data = _load_history(history)
    data["entries"] = [e for e in data["entries"] if e["version"] != version] + [entry]
    _save_history(history, data)
    print(f"recorded v{version} as no run in {history}")
    return 0


# --------------------------------------------------------------------------- the per-pack table

PAGE = ROOT / "docs" / "benchmarks.md"
TABLE_START = "<!-- bench-packs:start -->"
TABLE_END = "<!-- bench-packs:end -->"


def _cell(v: float | None, unit: str) -> str:
    if v is None:
        return "–"
    return f"{100 * v:.2f}" if unit == "%" else f"{v:.2f}" if unit == "s" else f"{v:.0f}"


def _pages_named(runs: Sequence[Mapping[str, Any]], key: Callable[[str], Any]) -> list[tuple[Mapping[str, Any], str]]:
    """Every dataset the runs read, the newest first, with words for its pages: the newest by the first version that
    read it, an older one by the last version before the next dataset came. Two that came with one version get
    their revision instead."""
    versions: list[tuple[Mapping[str, Any], list[str]]] = []
    for e in sorted(runs, key=lambda e: key(e["version"])):
        mine = next((v for d, v in versions if d == e["dataset"]), None)
        if mine is None:
            mine = []
            versions.append((e["dataset"], mine))
        mine.append(e["version"])
    named = []
    for n, (dataset, mine) in enumerate(versions):
        words = f"on the pages of {mine[0]}"
        if n + 1 < len(versions):
            before = [v for v in mine if key(v) < key(versions[n + 1][1][0])]
            words = f"on the pages used until {before[-1]}" if before else f"on the pages `{dataset['revision'][:12]}`"
        named.append((dataset, words))
    return named[::-1]


def packs_table(history: Mapping[str, Any], root: Path) -> str:
    """The newest release's runs, one table per run (pages, Mac, variant), a row per pack. The head says which
    pages a run read when the release was measured on more than one dataset."""
    bh = _bench_history()
    runs = [e for e in history.get("entries", []) if "run" in e]
    if not runs:
        return "No release has been measured yet."
    newest = max(bh.version_key(e["version"]) for e in runs)
    blocks = []
    latest = [e for e in runs if bh.version_key(e["version"]) == newest]
    named = _pages_named(runs, bh.version_key)
    order = [d for d, _words in named]
    several = any(e["dataset"] != latest[0]["dataset"] for e in latest)
    for e in sorted(latest, key=lambda e: (order.index(e["dataset"]), e["mac"]["id"], e.get("variant", ""))):
        run = json.loads((root / e["run"]).read_text(encoding="utf-8"))
        pages = f"{named[order.index(e['dataset'])][1]}, " if several else ""
        head = (f"{e['version']}, {e.get('variant', 'standard')} readers, {pages}on {e['mac']['description']} "
                f"(`{e['mac']['id']}`), {e['date']}:")
        rows = ["| Pack | Pages | Character accuracy (%) | Digit accuracy (%) | Seconds per page | KB per page |",
                "|---|---:|---:|---:|---:|---:|"]
        timed = clean(run)
        for pid in sorted(run["packs"]):
            s = run["packs"][pid]["summary"]
            rows.append(f"| {pid} | {s['pages']} | {_cell(s['char_acc'], '%')} | {_cell(s['digit_acc'], '%')} | "
                        f"{_cell(s['sec_per_page'] if timed else None, 's')} | {_cell(s['kb_per_page'], 'KB')} |")
        blocks.append(head + "\n\n" + "\n".join(rows))
        if isinstance(run.get("conditions"), Mapping):
            blocks.append(conditions_table(run["conditions"]))
    return "\n\n".join(blocks)


def conditions_table(c: Mapping[str, Any]) -> str:
    """The *Test conditions* table under a run, drawn by ``bench_conditions.table`` from the published block, so
    every tool's page reads the same."""
    return "Test conditions:\n\n" + _bench_conditions().table(public_conditions(c), "pdfintake", ("pages", 100, "100 pages"))


def cmd_table(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    page = root / "docs" / "benchmarks.md"
    text = page.read_text(encoding="utf-8")
    if text.count(TABLE_START) != 1 or text.count(TABLE_END) != 1 or text.index(TABLE_START) > text.index(TABLE_END):
        raise BenchError(f"{page} needs one {TABLE_START} and one {TABLE_END}, in that order")
    body = packs_table(_load_history(root / "docs" / "benchmarks" / "history.json"), root)
    head, rest = text.split(TABLE_START, 1)
    _old, tail = rest.split(TABLE_END, 1)
    new = f"{head}{TABLE_START}\n{body}\n{TABLE_END}{tail}"
    if args.check:
        if new != text:
            raise BenchError(f"the per-pack table in {page} isn't drawn from history.json as it stands; "
                             "run tools/bench_release.py table")
        return 0
    if new != text:
        page.write_text(new, encoding="utf-8")
    return 0


# --------------------------------------------------------------------------- the command line

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench_release.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("render", help="draw the bench pages once and pin their hashes")
    p.add_argument("--out", required=True, help="a folder outside the repo (the truth is corpus text)")
    p.add_argument("--packs-dir", default=str(ROOT / "packs"))
    p.add_argument("--pack", action="append", help="only this pack (repeatable; default every pack)")
    p.set_defaults(func=cmd_render)
    p = sub.add_parser("run", help="install one release and read every page with it")
    p.add_argument("--version", required=True)
    p.add_argument("--inputs", required=True, help="the folder render wrote")
    p.add_argument("--scratch", required=True, help="where the install, caches and outputs go")
    p.add_argument("--pack", action="append", help="only this pack (repeatable; default every pack)")
    p.add_argument("--variant", choices=VARIANTS, default="standard")
    p.add_argument("--deps", choices=DEPS, default="release-day")
    p.add_argument("--thorough-from", help="a cache holding a verified thorough/ folder, cloned in")
    p.add_argument("--packs-from", metavar="CACHE", help="with --candidate: a cache holding the packs, which "
                                                         "aren't published yet, cloned in")
    p.add_argument("--date", help="the run's date (default the day it starts reading)")
    p.add_argument("--out", help="the run file (default docs/benchmarks/run-<version>-<variant>-<date>.json); a second run of "
                                 "a version on other pages needs a name of its own")
    p.add_argument("--candidate", action="append", metavar="WHEEL",
                   help="measure this unpublished release wheel (pdfintake-X.Y.Z-py3-none-any.whl) for its version")
    p.add_argument("--wrap", metavar="PREFIX",
                   help="run each pdfintake read under this command prefix (a lock, say); the prefix's own wait "
                        "isn't counted in the seconds")
    p.add_argument("--sensors", help="a command printing the Mac's temperatures, fans and power "
                                     "(bench_conditions.py's reader format); without it they're not recorded")
    p.add_argument("--sensors-label", help="where the sensor readings come from, in words, for the run file")
    p.add_argument("--gate", type=float, default=5400, metavar="S",
                   help="wait at most this long for a cool, idle Mac before reading (default 5400)")
    p.add_argument("--series", metavar="CSV", help="also write every sample to this file")
    p.add_argument("--no-conditions", action="store_true", help="record no conditions (a trial run, not a release figure)")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("backfill", help="several releases on the same pages, interleaved page by page; resumable")
    p.add_argument("--versions", nargs="+", required=True)
    p.add_argument("--inputs", required=True, help="the folder render wrote")
    p.add_argument("--scratch", required=True, help="installs, caches, results/ and progress.json go here")
    p.add_argument("--out-dir", required=True, help="where the run files go when every page is read")
    p.add_argument("--pack", action="append", help="only this pack (repeatable; default every pack)")
    p.add_argument("--variant", choices=VARIANTS, default="standard")
    p.add_argument("--deps", choices=DEPS, default="release-day")
    p.add_argument("--thorough-from", help="a cache holding a verified thorough/ folder, cloned in")
    p.add_argument("--date", help="the runs' date (default the day each version was set up)")
    p.add_argument("--candidate", action="append", metavar="WHEEL",
                   help="an unpublished release wheel (pdfintake-X.Y.Z-py3-none-any.whl), measured for its version")
    p.add_argument("--wrap", metavar="PREFIX",
                   help="run each pdfintake read under this command prefix (a lock, say); the prefix's own wait "
                        "isn't counted in the seconds")
    p.set_defaults(func=cmd_backfill)
    p = sub.add_parser("record", help="add a run to history.json")
    p.add_argument("--run", required=True)
    p.add_argument("--mac-id", required=True, help="short and lowercase; one id always names the same Mac")
    p.add_argument("--mac-description", help="default: the history's for this Mac, else the run's own")
    p.add_argument("--history", default=str(HISTORY))
    p.add_argument("--partial", action="store_true", help="record a run that didn't read every pack")
    p.set_defaults(func=cmd_record)
    p = sub.add_parser("no-run", help="add a release that has no run, with the reason")
    p.add_argument("--version", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--history", default=str(HISTORY))
    p.set_defaults(func=cmd_no_run)
    p = sub.add_parser("table", help="redraw the per-pack table in docs/benchmarks.md")
    p.add_argument("--root", default=str(ROOT))
    p.add_argument("--check", action="store_true", help="only say whether the table is current (exit 1 if not)")
    p.set_defaults(func=cmd_table)
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except BenchError as exc:
        print(f"bench_release: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
