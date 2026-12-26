"""``kit verify``: the checks a pack must pass before its PR, and the ones CI re-runs (pack-bench.yml).

Four checks (DESIGN §4.5 step 8), each reported as ``ok``, ``failed`` or ``skipped`` with why:

1. **manifest**: the schema, the core's registries and the source allowlist (``manifest.check``
   against the base pack), every platform's selection made under this kit's policy (``maximin-v2``;
   another fails with a message to run ``kit choose`` again), plus the kit files beside it:
   ``corpus.json`` (allowed licences, pinned revisions, scanned pages from enough books), ``bench.json`` and ``bench.private.json``
   (numbers only), ``bench.json``'s ``steps`` against the manifest's normalisers, repairs and fills (a
   file from before they were recorded is only a warning), a pinned canary, and each
   ``NOTICE-*`` the manifest's models name: it must name exactly those model files, each beside its
   pinned source, because the wheel carries it as it is (kit trial vi shipped ``osd`` and ``eng``).
   A notice no model uses is a warning (``kit report`` lists it under ``leave_out``).
2. **download** (``download=True``): every model and font the pack pins, and the base pack's fonts,
   fetched from the pinned upstream source when the work folder doesn't already hold the file with
   its pinned size and SHA-256, on the allowlisted hosts only (``datawheel.download_sources``).
3. **layer**: every must-survive unit, and the canary's words, are searchable in a PDF whose text
   layer was written with the pack's fonts by the shipped layer writer.
4. **wheel**: the canary re-renders to its pinned bytes, and the data wheel builds and holds data only.
   With ``download`` and no canary in the work folder (a fresh checkout, as in CI), the canary is
   rendered here and kept only when its bytes equal the pin.

Checks 3 and 4 need the pack's files. Without ``download`` they run on files already in the kit
work folder and are skipped (not failed) when those aren't there; with ``download`` they always run,
unless the download itself failed. Every skipped check is listed in ``warnings``.

**Re-bench** (``rebench=True``): the pack's corpus is rendered again and the manifest's reader set
for this platform is benched through ``pipeline.read_pages``, then compared with the numbers the
manifest claims for this platform. Tolerance (DESIGN §7.3): 0.01 absolute for a reader set without
Vision, 0.02 with it; a floor is absolute, and all of ``kit choose``'s apply. One exception: Vision comes with macOS and
changes with it, so when it is one of the *readers* and its version here isn't the one the claims
name, a figure may be better by any amount and worse by up to ``VISION_VERSION_ALLOWANCE``. The
report holds what applied under ``allowed`` (``better: null`` means any amount) and, for a set with
Vision, both versions under ``vision_versions``. A platform the pack claims nothing for is
measured and checked against the floors only, and the re-bench says so in ``warning`` (and the
result in ``warnings``), so a pass that compared no number is never silent.

An average can hide a page that lost half its words, so the re-bench also compares each page with the
same set's pages in ``bench.json`` and lists every one that fell by more than ``PAGE_DROP`` under
``pages_down``, the largest fall first. The list fails nothing, and ``warning`` counts the pages that
have a figure on one side only.

``PackVerify.ok`` is False on any failed check. The CLI exits 1 when any of the four checks failed
or the re-bench couldn't run, whatever the re-bench found; only when the re-bench findings are the
only problems does it exit 6 (a floor failed) or 7 (drift beyond tolerance), 6 winning over 7.

The re-bench renders with ``render.BENCH_SEED``, the seed ``kit render`` uses, and refuses a corpus
with fewer than two fonts for any of the pack's scripts (DESIGN §3.6), so CI enforces both.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..errors import PdfIntakeError

if TYPE_CHECKING:
    from ..langpacks.manifest import Manifest, ReaderSet

DEFAULT_TOLERANCE: Mapping[str, float] = {"default": 0.01, "vision": 0.02}
# How much worse a figure may be when Vision reads and is another version than the claims name.
# Measured on GitHub's macOS 15 runner against claims from macOS 27.2: the largest loss was 0.035 for
# Thai and 0.028 for Vietnamese, rounded up to the next hundredth. Never above 0.05.
VISION_VERSION_ALLOWANCE = 0.04
# A page whose main figure fell by more than this is named in the report.
PAGE_DROP = 0.05
CONDS = ("clean", "scan", "small")


@dataclass
class PackVerify:
    ok: bool
    problems: list[str]
    rebench: dict[str, Any] | None
    checks: dict[str, str] = field(default_factory=dict)
    floor_failed: bool = False
    drifted: bool = False
    # What passed without being checked: a skipped check, a platform the pack claims no numbers for.
    # Never a failure on its own; the JSON lists them so a pass that compared nothing isn't silent.
    warnings: list[str] = field(default_factory=list)

    @property
    def other_failed(self) -> bool:
        """A check failed, or the re-bench couldn't run: a plain failure, whatever else was found."""
        return any(v == "failed" for v in self.checks.values()) or bool(self.rebench and "error" in self.rebench)


def _numbers_only(v: Any, path: str, out: list[str]) -> None:
    if isinstance(v, bool) or v is None or isinstance(v, (int, float)):
        return
    if isinstance(v, Mapping):
        for k, x in v.items():
            _numbers_only(x, f"{path}.{k}", out)
        return
    if isinstance(v, list):
        for i, x in enumerate(v):
            _numbers_only(x, f"{path}[{i}]", out)
        return
    out.append(f"{path} holds text; this file holds numbers only")


_BENCH_TEXT_KEYS = {"platform", "engine_versions", "reader_set", "primary_metric", "page", "cond",
                    "kit", "corpus", "measured"}
_ERROR_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,60}")
# What a platform's "steps" may hold: normaliser names, "name vN", checksums, and a script (bench.steps_of).
_STEP_NAME_RE = r"[a-z][a-z0-9_]{0,60}"
_STEP_FORMS: Mapping[str, re.Pattern[str]] = {"normalize": re.compile(_STEP_NAME_RE),
                                              "repairs": re.compile(_STEP_NAME_RE + r" v[0-9]{1,4}"),
                                              "fills": re.compile(_STEP_NAME_RE + r" v[0-9]{1,4}")}
_GROUP_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,60}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _steps_form_ok(steps: Any) -> bool:
    from ..ocr.scripts import SCRIPTS

    return (isinstance(steps, Mapping) and set(steps) == {*_STEP_FORMS, "sha256", "letters", "second_script"}
            and isinstance(steps["letters"], Mapping)
            and all(isinstance(k, str) and _GROUP_NAME_RE.fullmatch(k) and isinstance(x, str) and _SHA256_RE.fullmatch(x)
                    for k, x in steps["letters"].items())
            and (steps["second_script"] is None or steps["second_script"] in SCRIPTS)
            and isinstance(steps["sha256"], str) and _SHA256_RE.fullmatch(steps["sha256"]) is not None
            and all(isinstance(steps[k], list) and all(isinstance(x, str) and form.fullmatch(x) for x in steps[k])
                    for k, form in _STEP_FORMS.items()))


def _bench_file_problems(data: Any) -> list[str]:
    """bench.json: kit-generated structure (reader sets, ids, metric names) and numbers; no free text."""
    out: list[str] = []

    def walk(v: Any, path: str) -> None:
        if isinstance(v, Mapping):
            for k, x in v.items():
                if k in _BENCH_TEXT_KEYS:
                    continue
                if k == "error":
                    # A failed set keeps only its error code: a message can name a local path.
                    if not (isinstance(x, Mapping) and set(x) == {"code"} and isinstance(x["code"], str)
                            and _ERROR_CODE_RE.fullmatch(x["code"])):
                        out.append(f"bench.json{path}.error holds more than an error code; bench.json holds numbers only")
                    continue
                if k == "steps":
                    if not _steps_form_ok(x):
                        out.append(f"bench.json{path}.steps holds more than the names, versions and checksums of "
                                   "the pack's normalisers, repairs, fills and letter groups")
                    continue
                walk(x, f"{path}.{k}")
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]")
        elif isinstance(v, str):
            out.append(f"bench.json{path} holds text; bench.json holds numbers only")

    walk(data, "")
    return out


def steps_findings(pack_dir: Path, manifest: "Manifest") -> tuple[list[str], list[str]]:
    """(problems, warnings) for the ``steps`` in ``bench.json``: a platform whose figures were made with
    other normalisers, repairs or fills than the manifest names is a problem; one that doesn't record
    them (every bench from before they were) is a warning, and so is a platform the manifest claims figures
    for and ``bench.json`` has none of, because it lacks the platform or because there is no such file."""
    from . import bench as B
    from . import report as RP

    plats = RP._bench_data(pack_dir).get("platforms")
    problems: list[str] = []
    silent: list[str] = []
    for plat, res in sorted(plats.items()) if isinstance(plats, Mapping) else ():
        steps = res.get("steps") if isinstance(res, Mapping) else None
        if steps is None:
            silent.append(plat)
            continue
        differs = B.steps_difference(steps, manifest)
        if differs:
            problems.append(f"bench.json: the {plat} figures were made with other normalisers, repairs or fills than "
                            f"the manifest names ({differs}); run `pdfintake kit bench {manifest.id}` on {plat} and "
                            f"`pdfintake kit choose {manifest.id}` again")
        counted = B.counts_difference(steps, manifest)
        if counted:
            problems.append(f"bench.json: the {plat} figures count other letters than the manifest names ({counted}); "
                            f"run `pdfintake kit bench {manifest.id}` on {plat} and `pdfintake kit choose {manifest.id}` "
                            "again")
    warnings = [f"bench.json doesn't say which normalisers, repairs and fills its figures for {', '.join(silent)} were "
                "made with, so they weren't compared with the manifest's; the next `pdfintake kit bench` records "
                "them"] if silent else []
    alone = sorted(set(manifest.bench.get("platforms") or {}) - set(plats if isinstance(plats, Mapping) else ()))
    if alone:
        there = "bench.json has" if (Path(pack_dir) / B.BENCH_FILE).is_file() else "bench.json is missing, so there are"
        warnings.append(f"{there} no figures for {', '.join(alone)}, but the manifest claims some, so nothing says "
                        "which corpus, normalisers, repairs and fills those were made with; `pdfintake kit choose` "
                        "refuses such a claim")
    return problems, warnings


# A model file name as a notice lists it (one per line, beside its pinned source URL).
_NOTICE_MODEL_RE = re.compile(r"[A-Za-z0-9_.+-]+\.(?:traineddata|onnx)\b")


def notice_findings(pack_dir: Path, raw: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """(problems, warnings) for the ``NOTICE-*`` files in ``pack_dir``: a notice the manifest's models
    name must name exactly those model files, each with its pinned source; one no model names is a
    warning (it must not be committed). A notice that is missing is the wheel check's to report."""
    pinned: dict[str, dict[str, str]] = {}
    for m in raw.get("models") or ():
        if isinstance(m, Mapping) and isinstance(m.get("notice"), str):
            pinned.setdefault(m["notice"], {})[str(m.get("file"))] = str(m.get("source"))
    problems: list[str] = []
    warnings: list[str] = []
    for f in sorted(Path(pack_dir).glob("NOTICE-*")):
        want = pinned.get(f.name)
        if not want:
            warnings.append(f"{f.name}: no model in the manifest uses it; don't commit it")
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(f"{f.name}: not readable ({exc})")
            continue
        named = set(_NOTICE_MODEL_RE.findall(text))
        if named != set(want):
            problems.append(f"{f.name} names {sorted(named)}, but the manifest pins {sorted(want)} with it "
                            "(`pdfintake kit choose` rewrites it)")
        problems += [f"{f.name}: {file} isn't listed with its pinned source {src}"
                     for file, src in want.items() if src not in text]
    return problems, warnings


def _check_manifest(pack_dir: Path, raw: Mapping[str, Any], base: "Manifest | None") -> list[str]:
    from ..langpacks import manifest as M
    from . import corpus as C

    from .choose import POLICY, policy_message

    problems = [f"manifest: {p}" for p in M.check(raw, base=base)]
    if raw.get("canary") is None:
        problems.append("manifest: no canary yet (run `pdfintake kit wheel`)")
    plats = (raw.get("bench") or {}).get("platforms") if isinstance(raw.get("bench"), Mapping) else None
    for plat, claim in sorted((plats or {}).items()) if isinstance(plats, Mapping) else ():
        policy = ((claim or {}).get("selection") or {}).get("policy") if isinstance(claim, Mapping) else None
        if policy != POLICY:
            problems.append(f"manifest: {plat}: {policy_message(policy, str(raw.get('id') or pack_dir.name))}")
    cfile = pack_dir / C.CORPUS_FILE
    if cfile.is_file():
        try:
            corpus = C.load(cfile)
        except PdfIntakeError as exc:
            problems.append(f"corpus: {exc.message}")
        else:
            named = [str(x.get("tag")) for x in raw.get("languages") or () if isinstance(x, Mapping)]
            primary = [str(x.get("tag")) for x in raw.get("languages") or () if isinstance(x, Mapping)
                       and x.get("role") == "primary"]
            problems += [f"corpus: {why}" for why in (
                C.pack_problem(corpus, primary), C.claims_problem(corpus, raw.get("bench")),
                C.scan_problem(corpus, named), C.scan_books_problem(len({s.sha256 for s in corpus.scans}))) if why]
    for name, check in (("bench.json", _bench_file_problems), ("bench.private.json", None)):
        f = pack_dir / name
        if not f.is_file():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{name}: not readable JSON ({exc})")
            continue
        if check is not None:
            problems += check(data)
        else:
            found: list[str] = []
            _numbers_only(data, "bench.private.json", found)
            problems += found
    return problems


def _fonts(manifest: "Manifest", base: "Manifest | None", files: Path, base_files: Path | None) -> list[Any]:
    """The pack's layer fonts as FontSpecs (base fonts after), when every file is present; else []."""
    from ..pdf.textlayer import FontSpec

    specs = []
    for i, f in enumerate(manifest.fonts):
        p = files / f.file
        if not p.is_file():
            return []
        specs.append(FontSpec(f.key, p, f.sha256, tuple(f.covers), i))
    if base is not None and base_files is not None:
        for j, f in enumerate(base.fonts):
            p = base_files / f.file
            if p.is_file():
                specs.append(FontSpec(f"en-{f.key}", p, f.sha256, tuple(f.covers), len(manifest.fonts) + j))
    return specs


def _sample_words(manifest: "Manifest") -> list[str]:
    """Words the layer must keep: the canary's, and one per must-survive character, each placed
    between two letters of its script so it reads as a word."""
    from .score import chars_script

    letters = {"Latin": "ab", "Thai": "กข", "Greek": "αβ", "Cyrillic": "аб", "Hebrew": "אב", "Arabic": "بت",
               "Devanagari": "कख", "Hangul": "가나"}
    out = list(manifest.canary.must_find) if manifest.canary is not None else []
    for ms in manifest.must_survive:
        sc = chars_script(ms.chars) or manifest.scripts[0]
        a, b = letters.get(sc, "ab")[0], letters.get(sc, "ab")[-1]
        out += [f"{a}{ch}{b}" for ch in ms.chars]
    return out


def layer_round_trip(words: list[str], fonts: list[Any], dest: Path) -> list[str]:
    """Write ``words`` as a text layer on a blank page with ``fonts``; the words pdfium can't find."""
    import pikepdf
    import pypdfium2

    from ..pdf import textlayer
    from ..pdf.render import PDFIUM_LOCK
    from ..types import LayerLine, LayerPage

    fs = textlayer.FontSet.from_specs(fonts)
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    lines = []
    y = 60.0
    for w in words:
        lines.append(LayerLine(w, ((60.0, y), (60.0 + 30.0 * len(w), y), (60.0 + 30.0 * len(w), y + 40.0),
                                   (60.0, y + 40.0))))
        y += 50.0
        if y > 3200:
            break
    textlayer.write_layer(pdf, [LayerPage(0, 2480, 3508, tuple(lines))], fs, marker={})
    pdf.save(dest)
    pdf.close()
    with PDFIUM_LOCK:
        doc = pypdfium2.PdfDocument(str(dest))
        try:
            page = doc[0]
            tp = page.get_textpage()
            text = tp.get_text_range()
            tp.close()
            page.close()
        finally:
            doc.close()
    import unicodedata

    hay = unicodedata.normalize("NFC", "".join(text.split()))
    return [w for w in words[: len(lines)] if unicodedata.normalize("NFC", "".join(w.split())) not in hay]


def _compare_scans(claim: Mapping[str, Any] | None, got: Mapping[str, Any] | None, *, loss: float,
                   gain: float) -> list[str]:
    """The scanned pages' figures against the claimed ones: pages and books must be the same, the shares within
    the tolerance, and a claim on one side only is a finding too. A letter group with too few read characters
    in the claim is a figure nobody claims."""
    from .choose import scan_unmeasured

    if not claim and not got:
        return []
    if not got:
        return ["scans: claimed, not measured"]
    if not claim:
        return ["scans: measured, and the claim has no figures for the scanned pages; run `pdfintake kit choose` again"]
    drift = [f"scans {k}: claimed {claim.get(k)}, measured {got.get(k)}" for k in ("pages", "books")
             if claim.get(k) != got.get(k)]

    def shares(block: Mapping[str, Any]) -> dict[str, float | None]:
        few = scan_unmeasured(block)
        return {"words": block.get("words"), "digits": block.get("digits"),
                **{f"must-{n}": None if n in few else c["kept"] / c["of"] for n, c in (block.get("must") or {}).items()}}

    want, have = shares(claim), shares(got)
    for name in [*want, *(n for n in have if n not in want)]:
        a, b = want.get(name), have.get(name)
        if name not in want or (a is None and b is not None and not name.startswith("must-")):
            drift.append(f"scans {name}: measured, not claimed")
        elif a is not None and b is None:
            drift.append(f"scans {name}: claimed {a:.4f}, not measured")
        elif a is not None and b is not None:
            allowed = loss if b < a else gain
            if abs(b - a) > allowed + 1e-9:
                drift.append(f"scans {name}: claimed {a:.4f}, measured {b:.4f} (tolerance {allowed})")
    return drift


def compare(claim: Mapping[str, Any] | None, measured: Mapping[str, Any], must: Any, *, tolerance: float,
            worse: float | None = None, better: float | None = None, languages: Sequence[str] = (),
            bilingual_floor: float | None = None) -> dict[str, Any]:
    """The re-bench against the claim: ``drift`` (beyond tolerance) and ``floors`` (absolute) findings.

    ``worse`` and ``better`` are the allowed loss and gain where they differ from ``tolerance``. They
    never touch a floor. The floors are ``choose``'s; ``languages`` are the manifest's primary ones when it
    has several, each of which must have a word figure, and ``bilingual_floor`` is the corpus's.
    The scanned pages have no floor; their figures are compared like the others (``_compare_scans``)."""
    from . import choose as CH

    loss = tolerance if worse is None else worse
    gain = tolerance if better is None else better
    drift: list[str] = []
    floors = [CH.miss_line(x) if x.get("language") or x["name"] == "words-second"
              else f"{x['name']} {x['cond']}: {x['value']:.4f} is below the floor {x['floor']}"
              for x in CH._floor_misses(measured, must, bilingual_floor)]
    floors += [CH.missing_line(t) for t in CH.missing_languages(measured, languages)]
    if claim:
        rows = dict(measured.get("metrics") or {})
        rows.update({f"must-{k}": v for k, v in (measured.get("must") or {}).items()})
        for name, triple in (claim.get("metrics") or {}).items():
            got = rows.get(name) or {}
            for cond, want in zip(CONDS, triple):
                v = got.get(cond)
                if v is None:
                    drift.append(f"{name} {cond}: claimed {want}, not measured")
                    continue
                diff = float(v) - float(want)
                allowed = loss if diff < 0 else gain
                if abs(diff) > allowed + 1e-9:
                    drift.append(f"{name} {cond}: claimed {want}, measured {v:.4f} (tolerance {allowed})")
        drift += _compare_scans(claim.get("scans"), measured.get("scans"), loss=loss, gain=gain)
    return {"drift": drift, "floors": floors}


def _vision_limits(readers: "ReaderSet", claimed: str | None, here: str | None,
                   tolerance: float) -> tuple[float, float, str | None]:
    """The allowed loss, the allowed gain, and a sentence for the report when Vision's version matters.

    Only Vision as a reader counts. A checker's words are in the figures too, but it mostly just adds what
    the readers missed: in the claimed sets of en, es and it that moved no figure by more than 0.01.
    ``engine_versions`` doesn't tell, because it also names engines the bench tried and the pack doesn't
    use."""
    if not any(u.engine == "vision" and u.role == "reader" for u in readers.engines):
        return tolerance, tolerance, None
    unknown = [where for where, v in (("here", here), ("in the pack's claims", claimed)) if v is None]
    if unknown:
        return tolerance, tolerance, (f"Vision's version isn't known {' and '.join(unknown)}, so the normal "
                                      f"tolerance of {tolerance} applies")
    if claimed == here:
        return tolerance, tolerance, None
    return VISION_VERSION_ALLOWANCE, math.inf, (
        f"Vision here is {here}, the claims are from {claimed}: a figure may be up to "
        f"{VISION_VERSION_ALLOWANCE} lower, or higher by any amount")


def _pages_down(pack_dir: Path, raw: Mapping[str, Any], key: str, corpus_ref: str,
                measured: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """The pages that fell by more than ``PAGE_DROP`` since bench.json, the largest fall first; and
    what couldn't be compared."""
    from . import bench as B
    from . import report as RP

    data = RP._bench_data(pack_dir)
    plats = data.get("platforms")
    res = plats.get(key) if isinstance(plats, Mapping) else None
    readers = RP._parsed_readers(pack_dir, raw)
    canon = readers.get(key) or readers.get("default")
    found = None
    if data.get("kit") == B.KIT_VERSION and data.get("corpus") == corpus_ref and isinstance(res, Mapping):
        found = next((s for s in res.get("sets") or () if isinstance(s, Mapping) and s.get("ok")
                      and canon and RP._canon(s.get("reader_set")) == canon), None)
    if found is None:
        return [], (f"the pages weren't compared one by one: bench.json has no result of this reader set for {key} "
                    "from this kit and this corpus")
    metric = measured.get("primary_metric")
    before, after = ({p.get("page"): p[metric] for p in pages or () if isinstance(p, Mapping)
                      and isinstance(p.get(metric), (int, float))}
                     for pages in (found.get("pages"), measured.get("pages")))
    down = []
    for page in before.keys() & after.keys():
        was, now = before[page], after[page]
        if was - now > PAGE_DROP + 1e-9:
            down.append((now - was, {"page": page, "metric": metric, "bench": round(was, 4),
                                     "measured": round(now, 4)}))
    alone = [f"{n} {where}" for n, where in ((len(after.keys() - before.keys()), "measured here but not in bench.json"),
                                             (len(before.keys() - after.keys()), "in bench.json but not measured here"))
             if n]
    note = f"not every page could be compared, so pages_down may miss one: {', '.join(alone)}" if alone else None
    return [row for _diff, row in sorted(down, key=lambda d: (d[0], d[1]["page"]))], note


def verify_pack(pack_dir: Path, *, download: bool, rebench: bool, tolerance: Mapping[str, float] = DEFAULT_TOLERANCE,
                work: Path | None = None, platform_key: str | None = None) -> PackVerify:
    """Run the four checks (and the re-bench) on ``pack_dir``'s ``manifest.json``."""
    from .. import platforms
    from ..langpacks import manifest as M
    from . import bench as B

    pack_dir = Path(pack_dir)
    packs_root, pack_id = pack_dir.parent, pack_dir.name
    res = PackVerify(True, [], None)
    try:
        data, raw = B.read_raw(pack_dir / B.MANIFEST_FILE)
        base = B.base_manifest(packs_root, pack_id)
    except PdfIntakeError as exc:
        return PackVerify(False, [exc.message], None, {"manifest": "failed"})
    found = _check_manifest(pack_dir, raw, base)
    if not raw.get("base"):
        notice_problems, notice_warnings = notice_findings(pack_dir, raw)
        found += [f"notice: {p}" for p in notice_problems]
        res.warnings += [f"notice: {w}" for w in notice_warnings]
    if not found:
        steps_problems, steps_warnings = steps_findings(pack_dir, M.parse(data, base=base))
        found += steps_problems
        res.warnings += steps_warnings
    res.checks["manifest"] = "failed" if found else "ok"
    res.problems += found
    if found:
        res.ok = False
        for name in ("download", "layer", "wheel"):
            res.checks[name] = "skipped: the manifest has problems"
        return res
    manifest = M.parse(data, base=base)
    wroot = B.work_root(work)
    files = B.files_dir(wroot, pack_id)
    base_files = B.files_dir(wroot, B.BASE_ID)

    base_font_error = None
    if download:
        try:
            B.ensure_files(raw, files, download=True)
            res.checks["download"] = "ok"
        except PdfIntakeError as exc:
            res.checks["download"] = "failed"
            res.problems.append(f"download: {exc.message}")
        if base is not None:
            try:
                _, braw = B.read_raw(packs_root / B.BASE_ID / B.MANIFEST_FILE)
                # The base manifest whole, without its models: datawheel refuses a manifest without
                # its id, version and title, and a bare {"fonts": ...} made this a silent no-op, so
                # a fresh work folder never had the base fonts (kit trial es, item 20).
                B.ensure_files({**braw, "models": []}, base_files, download=True)
            except PdfIntakeError as exc:
                base_font_error = exc.message              # the installed base pack's fonts may still serve
    else:
        res.checks["download"] = "skipped: pass --download to fetch from upstream"

    fonts = _fonts(manifest, base, files, base_files if base is not None else None)
    if not fonts and base is not None:
        try:
            from ..langpacks import store

            fonts = store.base().font_specs() if not manifest.fonts else []
        except PdfIntakeError:
            fonts = []
    words = _sample_words(manifest)
    if not fonts:
        if not download:
            res.checks["layer"] = "skipped: the layer fonts aren't in the work folder (pass --download)"
        elif res.checks["download"] == "failed":
            res.checks["layer"] = "skipped: the download failed"
        else:
            res.checks["layer"] = "failed"
            res.problems.append("layer: no layer fonts to write with"
                                + (f" (the base pack's fonts couldn't be downloaded: {base_font_error})"
                                   if base_font_error else ""))
    elif not words:
        res.checks["layer"] = "skipped: no canary or must-survive words to look for"
    else:
        with tempfile.TemporaryDirectory(prefix="pdfintake-kit-verify-") as tmp:
            try:
                lost = layer_round_trip(words, fonts, Path(tmp) / "layer.pdf")
            except PdfIntakeError as exc:
                lost = [f"(the layer couldn't be written: {exc.message})"]
        res.checks["layer"] = "failed" if lost else "ok"
        res.problems += [f"layer: {w!r} isn't searchable in a layer written with the pack's fonts" for w in lost]

    _check_wheel(res, pack_dir, manifest, raw, files, fonts, download=download)
    res.warnings += [f"{name} {state}" for name, state in res.checks.items() if state.startswith("skipped")]

    if rebench:
        key = platform_key or platforms.current().key
        try:
            res.rebench = _rebench(pack_dir, manifest, raw, wroot, key, tolerance)
        except PdfIntakeError as exc:
            res.rebench = {"platform": key, "error": {"code": exc.code, "message": exc.message}}
            res.problems.append(f"rebench: {exc.message}")
        else:
            res.problems += [f"rebench: {d}" for d in res.rebench["drift"]]
            res.problems += [f"rebench: {f}" for f in res.rebench["floors"]]
            res.drifted = bool(res.rebench["drift"])
            res.floor_failed = bool(res.rebench["floors"])
            if res.rebench.get("warning"):
                res.warnings.append(f"rebench: {res.rebench['warning']}")
    res.ok = not res.problems
    return res


def _check_wheel(res: PackVerify, pack_dir: Path, manifest: "Manifest", raw: Mapping[str, Any], files: Path,
                 fonts: list[Any], *, download: bool) -> None:
    """Check 4: the canary re-renders to its pinned bytes and the data wheel builds, data only.

    ``kit wheel`` leaves the canary in the work folder. A fresh checkout has none (CI never runs
    ``kit wheel``), so with ``download`` the canary is rendered here from the manifest's text, fonts
    and dpi, and kept only when its bytes equal the pin; that is the same re-render check, so the
    wheel check runs in CI too (kit trial es, item 20)."""
    from .. import datawheel
    from ..integrity import sha256_file
    from . import bench as B
    from . import render as R

    missing = B.ensure_files(raw, files, download=False)
    canary = manifest.canary
    canary_file = files / canary.file if canary is not None else None
    if missing or canary_file is None:
        if not download:
            res.checks["wheel"] = "skipped: the pack's files aren't in the work folder (pass --download)"
        elif res.checks.get("download") == "failed":
            res.checks["wheel"] = "skipped: the download failed"
        else:
            res.checks["wheel"] = "failed"
            res.problems.append("wheel: the pack's files aren't in the work folder: " + ", ".join(missing or ["canary"]))
        return
    problems: list[str] = []
    if fonts and (download or canary_file.is_file()):
        with tempfile.TemporaryDirectory(prefix="pdfintake-kit-canary-") as tmp:
            again = R.render_canary(canary_text(manifest), [Path(f.path) for f in fonts], Path(tmp) / canary.file,
                                    dpi=canary.dpi)
            got = sha256_file(again)
            if got != canary.sha256:
                problems.append(f"wheel: the canary doesn't re-render to its pinned bytes here ({again.stat().st_size} "
                                f"bytes, SHA-256 {got[:12]}…; the manifest pins {canary.bytes} bytes, "
                                f"{canary.sha256[:12]}…)")
            elif not canary_file.is_file():
                canary_file.parent.mkdir(parents=True, exist_ok=True)
                tmp_dest = canary_file.with_name(canary_file.name + ".tmp")
                shutil.copyfile(again, tmp_dest)
                os.replace(tmp_dest, canary_file)
    if not canary_file.is_file():
        if problems:
            res.checks["wheel"] = "failed"
            res.problems += problems
        elif not download:
            res.checks["wheel"] = "skipped: the canary isn't in the work folder (pass --download, or run kit wheel)"
        else:
            res.checks["wheel"] = "failed"
            res.problems.append("wheel: the canary couldn't be rendered: no layer fonts")
        return
    with tempfile.TemporaryDirectory(prefix="pdfintake-kit-wheel-") as tmp:
        try:
            whl = datawheel.build(pack_dir, files, Path(tmp), dist_name=datawheel._dist_name(raw))
            problems += [f"wheel: {p}" for p in datawheel.wheel_problems(whl, raw)]
        except datawheel.DataWheelError as exc:
            problems.append(f"wheel: {exc}")
    res.checks["wheel"] = "failed" if problems else "ok"
    res.problems += problems


def canary_text(manifest: "Manifest") -> str:
    """The canary line: its ``must_find`` strings, space-separated."""
    return " ".join(manifest.canary.must_find) if manifest.canary is not None else ""


def _rebench(pack_dir: Path, manifest: "Manifest", raw: Mapping[str, Any], wroot: Path, key: str,
             tolerance: Mapping[str, float]) -> dict[str, Any]:
    from . import bench as B
    from . import corpus as C

    pack_id = manifest.id
    corpus = C.load(pack_dir / C.CORPUS_FILE)
    files = B.files_dir(wroot, pack_id)
    B.ensure_files(raw, files, download=True)
    draft = B.installed_pack(manifest, files, wroot / pack_id / "pack")
    base = B.base_pack(pack_dir.parent, wroot, draft, download=True)
    fonts = [C.fetch_font(f, wroot / pack_id / "corpus-fonts") for f in corpus.fonts]
    pages = B.render_pages(corpus, fonts, B.pages_dir(wroot, pack_id), cache=wroot / pack_id / "texts",
                           scripts=manifest.scripts)
    rs = manifest.readers_for(key)
    result = B.bench(pages, draft, base, key, [rs])
    measured = result.sets[0]
    if not measured.get("ok"):
        err = measured.get("error") or {}
        raise PdfIntakeError("kit_rebench_failed", f"the reader set didn't run here ({err.get('code')}): "
                                                   f"{result.messages.get(0, 'no message')}")
    tol = float(tolerance.get("vision" if measured.get("vision") else "default", 0.01))
    claim = B._plain((manifest.bench.get("platforms") or {}).get(key))
    versions = {"claimed": ((raw.get("bench") or {}).get("engine_versions") or {}).get("vision"),
                "here": result.engine_versions.get("vision")}
    versions = {k: None if v in (None, "", "unavailable") else str(v) for k, v in versions.items()}
    worse, better, note = _vision_limits(rs, versions["claimed"], versions["here"], tol)
    found = compare(claim, measured, manifest.must_survive, tolerance=tol, worse=worse, better=better,
                    languages=B.primary_languages(manifest),
                    bilingual_floor=C.claimed_floor(corpus, raw.get("bench")))
    out = {"platform": key, "tolerance": tol,
           "allowed": {"worse": worse, "better": None if math.isinf(better) else better}, "claimed": claim or None,
           "measured": {"metrics": measured.get("metrics"), "must": measured.get("must"),
                        "must_coverage": measured.get("must_coverage"),
                        **({"must_added": measured["must_added"]} if measured.get("must_added") else {}),
                        **({"by_language": measured["by_language"]} if measured.get("by_language") else {}),
                        **({"bilingual": measured["bilingual"]} if measured.get("bilingual") else {}),
                        **({"scans": measured["scans"]} if measured.get("scans") else {}),
                        "worst_page": measured.get("worst_page"), "seconds_per_page": measured.get("seconds_per_page")},
           "engine_versions": result.engine_versions, **found}
    if measured.get("vision"):
        out["vision_versions"] = versions
    if not claim:
        # Not a failure (a pack may not have been benched here yet), but never a silent pass: the
        # re-bench compared no number on this platform (kit trial es, item 18).
        out["warning"] = (f"the pack claims no numbers for {key}, so only the floors were checked; "
                          f"a `pdfintake kit bench {pack_id}` on {key} and a new `kit choose` give it numbers to compare")
        return out
    out["pages_down"], unpaged = _pages_down(pack_dir, raw, key, C.corpus_ref(corpus), measured)
    notes = [n for n in (note, unpaged) if n]
    if notes:
        out["warning"] = "; ".join(notes)
    return out
