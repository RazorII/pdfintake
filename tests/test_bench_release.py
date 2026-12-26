"""tools/bench_release.py: the scores, the install it chooses, the commands it runs, and history.json.

Everything here is made up: invented texts, fake page images (a few bytes each) and a fake runner,
so nothing is installed or downloaded and no page is read.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import random
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


br = _load("bench_release", ROOT / "tools" / "bench_release.py")
bh = _load("bench_history_for_tests", ROOT / "scripts" / "bench_history.py")


def _dp(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# --------------------------------------------------------------------------- scores

def test_levenshtein_matches_the_plain_table_method():
    rng = random.Random(7)
    for _ in range(2000):
        a = "".join(rng.choice("abcé ") for _ in range(rng.randint(0, 90)))
        b = "".join(rng.choice("abcd ") for _ in range(rng.randint(0, 90)))
        assert br.levenshtein(a, b) == _dp(a, b), (a, b)


def test_levenshtein_handles_long_texts_both_ways():
    a = "Jane Doe paid 555-0142 " * 300
    b = a.replace("0142", "0143", 5)
    assert br.levenshtein(a, b) == br.levenshtein(b, a) == 5
    assert br.levenshtein("", "abc") == br.levenshtein("abc", "") == 3


def test_normalize_folds_whitespace_and_pdfium_hyphens():
    assert br.normalize("  Jane\n\nDoe\tsigned\ufffe here\x02 ") == "Jane Doe signed- here-"
    assert br.normalize("Café") == "Café"


def test_digits_reads_any_scripts_digits_as_ascii():
    assert br.digits("Room ๑๒, floor 3, ٤٥") == "12345"
    assert br.digits("no digits") == ""


def test_score_page_caps_a_page_at_its_own_length():
    truth = "Order 555-0100"
    assert br.score_page(truth, truth) == {"chars": 14, "char_errors": 0, "digits": 7, "digit_errors": 0}
    runaway = br.score_page(truth, "x" * 500)
    assert runaway["char_errors"] == 14 and runaway["digit_errors"] == 7
    assert br.score_page(truth, "")["char_errors"] == 14


def _page(pack: str, cond: str, kind: str, chars: int, errors: int, digits: int = 0, digit_errors: int = 0,
          seconds: float = 1.0, size: int | None = 2048, ok: bool = True) -> dict[str, Any]:
    return {"pack": pack, "id": f"{kind}-0-{cond}", "cond": cond, "kind": kind, "ok": ok, "seconds": seconds,
            "bytes": size, "chars": chars, "char_errors": errors, "digits": digits, "digit_errors": digit_errors}


def test_a_pack_pools_its_pages_and_the_release_averages_the_packs():
    pages = [_page("xa", "clean", "prose", 100, 1, 10, 0, 2.0, 1024),
             _page("xa", "scan", "prose", 300, 9, 0, 0, 4.0, 3072),
             _page("xb", "clean", "form", 50, 25, 10, 5, 6.0, 2048)]
    out = br.summarize(pages)
    xa, xb = out["packs"]["xa"]["summary"], out["packs"]["xb"]["summary"]
    assert xa["char_acc"] == pytest.approx(1 - 10 / 400) and xa["digit_acc"] == pytest.approx(1.0)
    assert xa["sec_per_page"] == pytest.approx(3.0) and xa["kb_per_page"] == pytest.approx(2.0)
    assert xb["char_acc"] == pytest.approx(0.5) and xb["digit_acc"] == pytest.approx(0.5)
    s = out["summary"]
    assert s["char_acc"] == pytest.approx((xa["char_acc"] + 0.5) / 2)     # each pack counts once
    assert s["sec_per_page"] == pytest.approx(4.5) and s["packs"] == ["xa", "xb"]
    assert set(out["packs"]["xa"]["by_condition"]) == {"clean", "scan"}
    assert set(out["packs"]["xb"]["by_kind"]) == {"form"}


def test_the_kinds_are_the_kits():
    from pdfintake.kit import corpus as C

    assert br.KINDS == C.PAGE_KINDS and br.KINDS_APART == C.KINDS_APART


def test_bilingual_pages_count_in_no_average_and_have_a_block_of_their_own():
    pages = [_page("xa", "clean", "prose", 100, 1, 10, 0, 2.0, 1024), _page("xa", "small", "form", 100, 3, 10, 1, 4.0, 3072),
             _page("xb", "clean", "prose", 100, 5, 10, 0, 6.0, 2048)]
    bad = [_page("xa", c, "bilingual", 200, 150, 20, 20, 90.0, 9216, ok=c != "scan") for c in br.CONDITIONS]
    unread = [_page("xa", "clean", kind, 100, 100, 10, 10, 90.0, 9216, ok=False) for kind in ("mixed_sweep", "scan")]
    without, out = br.summarize(pages), br.summarize([*pages, *bad, *unread])
    both = out["packs"]["xa"].pop("bilingual")
    assert out == without                                             # no average, no page count, no by_condition
    assert "bilingual" not in out["packs"]["xb"]
    assert both == br.pooled(bad) and both["pages"] == 3 and both["failed"] == 1
    assert both["char_acc"] == pytest.approx(0.25) and both["digit_acc"] == 0.0


def test_a_run_file_keeps_its_figures_rounded():
    pages = [_page("xa", "clean", "prose", 1000, 7, 30, 1, 1.00011, 68532),
             _page("xa", "scan", "prose", 997, 3, 0, 0, 2.0, 68529)]
    out = br.rounded(br.summarize(pages))
    s = out["packs"]["xa"]["summary"]
    assert s["kb_per_page"] == 66.9243 and s["sec_per_page"] == 1.500055   # 66.92431640625 unrounded
    assert s["char_acc"] == round(1 - 10 / 1997, 8) and out["summary"]["char_acc"] == s["char_acc"]
    assert out["packs"]["xa"]["by_condition"]["clean"]["kb_per_page"] == 66.9258     # 66.92578125
    assert s["pages"] == 2 and out["summary"]["packs"] == ["xa"]              # counts and names untouched
    assert re.search(r"\.\d{9,}", json.dumps(out)) is None


def test_a_pack_without_digits_leaves_digit_accuracy_to_the_others():
    pages = [_page("xa", "clean", "prose", 100, 0, 0, 0), _page("xb", "clean", "prose", 100, 0, 20, 2)]
    assert br.summarize(pages)["summary"]["digit_acc"] == pytest.approx(0.9)


def test_a_failed_page_is_counted():
    pages = [_page("xa", "clean", "prose", 100, 100, ok=False, size=None), _page("xa", "scan", "prose", 100, 0)]
    s = br.summarize(pages)["summary"]
    assert s["failed"] == 1 and s["char_acc"] == pytest.approx(0.5) and s["kb_per_page"] == pytest.approx(2.0)


# --------------------------------------------------------------------------- the dataset pin

def test_the_dataset_pin_is_one_corpus_id_and_one_revision_for_all_pins():
    refs = {"xb": "public-v1@" + "2" * 64, "xa": "public-v1@" + "1" * 64}
    pin = br.dataset_pin(refs)
    assert pin["id"] == "public-v1" and len(pin["revision"]) == 16
    assert pin == br.dataset_pin(dict(reversed(list(refs.items()))))
    assert pin != br.dataset_pin({**refs, "xb": "public-v1@" + "3" * 64})


def test_packs_pinning_different_corpora_are_refused():
    with pytest.raises(br.BenchError, match="different corpora"):
        br.dataset_pin({"xa": "public-v1@" + "1" * 64, "xb": "public-v2@" + "2" * 64})


def test_the_repos_packs_all_pin_one_corpus():
    pin = br.dataset_pin(br.corpus_refs(ROOT / "packs"))
    assert pin["id"].startswith("public-")


# --------------------------------------------------------------------------- the install

WHEEL = "pdfintake-9.8.7-py3-none-any.whl"


def _release(assets: list[dict[str, Any]]) -> dict[str, Any]:
    return {"tag_name": "v9.8.7", "draft": False, "published_at": "2030-01-02T03:04:05Z", "assets": assets}


def test_a_release_with_its_wheel_is_installed_from_the_wheel():
    rel = _release([{"name": "pdfintake_data_xa-1.0.0-py3-none-any.whl", "digest": "sha256:" + "0" * 64,
                     "browser_download_url": "https://example.com/data.whl"},
                    {"name": WHEEL, "digest": "sha256:" + "a" * 64, "browser_download_url": "https://example.com/w.whl"}])
    src = br.install_source(rel, "9.8.7")
    assert src == {"kind": "wheel", "name": WHEEL, "url": "https://example.com/w.whl", "sha256": "a" * 64}


def test_a_wheel_without_a_digest_is_refused():
    rel = _release([{"name": WHEEL, "browser_download_url": "https://example.com/w.whl"}])
    with pytest.raises(br.BenchError, match="no SHA-256 digest"):
        br.install_source(rel, "9.8.7")


def test_a_release_without_a_wheel_is_installed_from_its_tag():
    assert br.install_source(_release([]), "9.8.7") == {"kind": "git", "url": br.GIT_URL + "@v9.8.7"}


def test_a_downloaded_wheel_must_match_the_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    body = b"made-up wheel bytes"
    monkeypatch.setattr(br, "_http_get", lambda url, **kw: body)
    good = {"name": WHEEL, "url": "https://example.com/w.whl", "sha256": hashlib.sha256(body).hexdigest()}
    assert br.fetch_wheel(good, tmp_path).read_bytes() == body
    with pytest.raises(br.BenchError, match="digest"):
        br.fetch_wheel({**good, "sha256": "b" * 64}, tmp_path / "again")
    assert not (tmp_path / "again" / WHEEL).exists()


def test_uv_is_told_the_python_and_the_release_day(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("UV", "/opt/fake/uv")
    cmd = br.uv_command("spec", exclude_newer="2030-01-02T03:04:05Z")
    assert cmd == ["/opt/fake/uv", "tool", "install", "--python", "3.14", "--exclude-newer",
                   "2030-01-02T03:04:05Z", "spec"]
    assert "--exclude-newer" not in br.uv_command("spec", exclude_newer=None)


def test_thorough_installs_the_extra_from_the_same_source(tmp_path: Path):
    wheel = tmp_path / WHEEL
    git = {"kind": "git", "url": br.GIT_URL + "@v9.8.7"}
    assert br.install_spec(git, None, "standard") == git["url"]
    assert br.install_spec(git, None, "thorough") == f"pdfintake[thorough] @ {git['url']}"
    assert br.install_spec({"kind": "wheel"}, wheel, "standard") == str(wheel)
    assert br.install_spec({"kind": "wheel"}, wheel, "thorough") == f"pdfintake[thorough] @ {wheel.as_uri()}"


# --------------------------------------------------------------------------- the version's own flags

OLD_HELP = "usage: pdfintake run [-h] [-o OUT] [--force-lang L] [--fetch {auto,never}] [--json] [--workers N]"
NEW_HELP = OLD_HELP + " [--thorough] [--no-thorough] [--add-only]"


def test_flags_come_from_the_versions_help():
    assert {"--force-lang", "--fetch", "--json", "--workers"} <= br.run_flags(OLD_HELP)
    assert "--thorough" not in br.run_flags(OLD_HELP) and "--no-thorough" in br.run_flags(NEW_HELP)


def test_a_version_without_the_flags_the_method_needs_is_unfair():
    assert br.unfair_reason(br.run_flags(OLD_HELP), "standard") is None
    assert "--thorough" in br.unfair_reason(br.run_flags(OLD_HELP), "thorough")
    assert "--force-lang" in br.unfair_reason({"--fetch", "--json"}, "standard")


def test_the_page_command_uses_only_flags_the_version_has(tmp_path: Path):
    png, out = tmp_path / "p.png", tmp_path / "p.pdf"
    old = br.page_command("py", png, out, "xa", "standard", br.run_flags(OLD_HELP), fetch="never")
    assert old == ["py", "-I", "-m", "pdfintake", "run", str(png), "-o", str(out), "--force-lang", "xa",
                   "--fetch", "never", "--json"]
    new = br.page_command("py", png, out, "xa", "standard", br.run_flags(NEW_HELP), fetch="auto")
    assert "--no-thorough" in new and "--thorough" not in new and new[new.index("--fetch") + 1] == "auto"
    thorough = br.page_command("py", png, out, "xa", "thorough", br.run_flags(NEW_HELP), fetch="never")
    assert "--thorough" in thorough and "--no-thorough" not in thorough


def _forced(cmd: list[str]) -> str:
    return cmd[cmd.index("--force-lang") + 1]


def test_a_page_is_read_in_its_own_languages(tmp_path: Path, no_network):
    """Through a whole run: the set-up read and the measured ones."""
    inputs = _inputs(tmp_path / "inputs", "gmq", languages={"prose-0-clean": ["no"], "prose-0-scan": ["sv"],
                                                            "form-0-clean": ["hu", "de"]})
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    result = br.measure(_args(tmp_path, inputs), runner=runner, text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    read = [(Path(c[5]).stem, c[c.index("--fetch") + 1], _forced(c)) for c, _e in runner.calls if "-o" in c]
    assert read == [("prose-0-clean", "auto", "no"), ("prose-0-clean", "never", "no"), ("prose-0-scan", "never", "sv"),
                    ("form-0-clean", "never", "hu,de")]
    assert "--force-lang LANG " in result["method"]["command"]


def test_a_page_whose_inputs_name_no_language_is_read_with_its_packs_id(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs", "de")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    br.measure(_args(tmp_path, inputs), runner=runner, text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    assert [_forced(c) for c, _e in runner.calls if "-o" in c] == ["de"] * 4
    assert br.page_lang({"pack": "de", "languages": []}) == "de"


def test_a_packs_id_picks_the_pack_but_not_the_pages_language():
    """Why a page is read in its own language: ``gmq`` finds the pack, and then says nothing about the page."""
    from test_langplan import FakeIndex, INDEX, entry, sig

    from pdfintake.ocr.langplan import plan

    gmq = entry("gmq", codes=("no", "nn", "da", "sv"),
                detect_block={"osd_scripts": ["Latin"], "langid": {"codes": ["no", "nn", "da", "sv"]}})
    index = FakeIndex(1, (*INDEX.entries, gmq))
    have = frozenset(e.id for e in index.entries)
    page = {}
    for code in ("sv", "gmq"):
        p = plan([sig(0, ["555-0100"], windows=[])], index, lang=(), force_lang=[code], installed=have, fetch="never")
        page[code] = p.pages[0]
    assert page["sv"].pack == page["gmq"].pack == "gmq"
    assert [c.tag for c in page["sv"].languages] == ["sv"] and [c.tag for c in page["gmq"].languages] != ["sv"]


def test_the_tool_runs_with_its_own_home_and_cache_and_no_telemetry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PDFINTAKE_CACHE", "/somewhere/else")
    monkeypatch.setenv("PDFINTAKE_PASSWORDS", "/made/up")
    monkeypatch.setenv("VIRTUAL_ENV", "/some/venv")
    monkeypatch.setenv("PYTHONPATH", "/some/path")
    env = br.tool_env(tmp_path / "home", tmp_path / "cache")
    assert env["HOME"] == str(tmp_path / "home") and env["PDFINTAKE_CACHE"] == str(tmp_path / "cache")
    assert env["ORT_DISABLE_TELEMETRY"] == "1"
    assert "PDFINTAKE_PASSWORDS" not in env and "VIRTUAL_ENV" not in env and "PYTHONPATH" not in env


# --------------------------------------------------------------------------- a whole run, faked

TRUTHS = {"prose-0-clean": "Jane Doe lives at 12 Example Road.", "prose-0-scan": "Call 555-0123 after nine.",
          "form-0-clean": "Name: John Roe  Phone: 555-0199"}


def _inputs(folder: Path, pack: str = "xa", truths: dict[str, str] = TRUTHS,
            languages: dict[str, list[str]] | None = None) -> Path:
    (folder / pack).mkdir(parents=True)
    index, pages = {"seed": 0, "pages": []}, []
    for pid, truth in truths.items():
        kind, _n, cond = pid.split("-")
        png = folder / pack / f"{pid}.png"
        png.write_bytes(f"fake page {pid}".encode())
        index["pages"].append({"id": pid, "cond": cond, "kind": kind, "png": png.name, "dpi": 300, "truth": truth})
        pages.append({"pack": pack, "id": pid, "cond": cond, "kind": kind, "png": f"{pack}/{png.name}",
                      "sha256": br.file_sha256(png), "truth_sha256": hashlib.sha256(truth.encode()).hexdigest(),
                      **({"languages": languages[pid]} if languages else {})})
    (folder / pack / "pages.json").write_text(json.dumps(index), encoding="utf-8")
    refs = {pack: "public-v1@" + "c" * 64}
    data = {"schema": 1, "dataset": br.dataset_pin(refs), "corpora": refs, "packs": [pack], "kit": "1.1",
            "seed": 0, "digest": br.inputs_digest(pages), "pages": pages}
    (folder / br.INPUTS_FILE).write_text(json.dumps(data), encoding="utf-8")
    return folder


class FakeRunner(br.Runner):
    def __init__(self, scratch: Path, version: str, variant: str, help_text: str = NEW_HELP, fail: str = "") -> None:
        super().__init__(scratch, version, variant)
        self.version, self.help_text, self.fail, self.calls = version, help_text, fail, []
        self.work_was_empty: list[bool | None] = []
        self.order: list[tuple[str, str]] | None = None
        self.stop_after: int | None = None

    def call(self, cmd, env, timeout=br.RUN_TIMEOUT_S):
        cmd = list(cmd)
        self.calls.append((cmd, dict(env)))
        if cmd[1:3] == ["tool", "install"]:
            Path(self.py).parent.mkdir(parents=True, exist_ok=True)
            Path(self.py).write_text("")
        if cmd[1:3] == ["tool", "install"] or cmd[1:3] == ["pip", "list"]:
            return 0, "[]", "", 0.1
        if cmd[-1] == "--version":
            return 0, f"pdfintake {self.version}\n", "", 0.1
        if cmd[-1] == "--help":
            return 0, self.help_text, "", 0.1
        out = Path(cmd[cmd.index("-o") + 1])
        cache = Path(env["PDFINTAKE_CACHE"])
        self.work_was_empty.append(not any((cache / "work").iterdir()) if (cache / "work").is_dir() else None)
        if self.order is not None and "never" in cmd:
            self.order.append((self.version, Path(cmd[5]).stem))
        if self.stop_after is not None and "never" in cmd:
            if self.stop_after == 0:
                raise KeyboardInterrupt
            self.stop_after -= 1
        if self.fail and self.fail in cmd[5]:
            return 3, "", "made-up failure", 0.5
        out.write_bytes(b"%PDF " + b"x" * 1019)
        rec = {"records": [{"status": "done", "tool": {"engines": {"fake": "1.0"}}}]}
        return 0, json.dumps(rec), "", 1.5


def _args(tmp_path: Path, inputs: Path, **kw: Any) -> argparse.Namespace:
    base = {"version": "9.8.7", "inputs": str(inputs), "scratch": str(tmp_path / "scratch"), "pack": None,
            "variant": "standard", "deps": "release-day", "thorough_from": None, "date": "2030-01-03", "out": None}
    return argparse.Namespace(**{**base, **kw})


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(br, "release_info", lambda v: _release([]))
    monkeypatch.setattr(br, "mac_description", lambda: "Made-up Mac, 1 GB")


def _read_back(runner: FakeRunner, truths: dict[str, str]):
    def text_of(pdf: Path) -> str:
        t = truths[pdf.stem]
        return t.replace("555-0123", "555-0128") if pdf.stem == "prose-0-scan" else t
    return text_of


def _wheel_of(tmp_path: Path) -> str:
    wheel = tmp_path / "pdfintake-9.8.7-py3-none-any.whl"
    wheel.write_bytes(b"a made-up wheel")
    return str(wheel)


def test_a_candidates_unpublished_packs_come_from_a_cache(tmp_path: Path, no_network):
    inputs, cache = _inputs(tmp_path / "inputs"), tmp_path / "made"
    for part in ("packs/xa-1.0.0", "tessdata", "canary"):
        (cache / part).mkdir(parents=True)
        (cache / part / "f").write_text(part)
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    at_setup: list[tuple[str, bool, bool, bool]] = []
    real = runner.call

    def call(cmd, env, *a, **k):
        if "run" in cmd and "-o" in cmd and env["PDFINTAKE_CACHE"] == str(runner.base):
            at_setup.append((cmd[cmd.index("--fetch") + 1], (runner.base / "packs/xa-1.0.0/f").is_file(),
                             (runner.base / "tessdata/f").is_file(), (runner.base / "canary/f").exists()))
        return real(cmd, env, *a, **k)

    runner.call = call
    args = _args(tmp_path, inputs, candidate=[_wheel_of(tmp_path)], packs_from=str(cache))
    br.measure(args, runner=runner, text_of=_read_back(runner, TRUTHS), log=lambda s: None)
    assert at_setup == [("never", True, True, False)]        # cloned before the first read, and no canary result with them


def test_packs_from_needs_a_candidate_and_a_cache_with_packs(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    with pytest.raises(br.BenchError, match="is for a --candidate"):
        br.measure(_args(tmp_path, inputs, packs_from=str(tmp_path)),
                   runner=FakeRunner(tmp_path / "scratch", "9.8.7", "standard"), log=lambda s: None)
    with pytest.raises(br.BenchError, match="holds no packs/ folder"):
        br.measure(_args(tmp_path, inputs, candidate=[_wheel_of(tmp_path)], packs_from=str(tmp_path / "none")),
                   runner=FakeRunner(tmp_path / "scratch", "9.8.7", "standard"), log=lambda s: None)


def test_a_run_installs_sets_up_then_reads_every_page_alone(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    result = br.measure(_args(tmp_path, inputs), runner=runner, text_of=_read_back(runner, TRUTHS), log=lambda s: None)
    install = runner.calls[0][0]
    assert install[-1] == br.GIT_URL + "@v9.8.7" and "--exclude-newer" in install
    assert runner.calls[0][1]["UV_TOOL_DIR"] == str(runner.tools)
    pages = [(c, e) for c, e in runner.calls if "run" in c and "-o" in c]
    setup, measured = pages[:1], pages[1:]
    assert setup[0][0][setup[0][0].index("--fetch") + 1] == "auto" and setup[0][1]["PDFINTAKE_CACHE"] == str(runner.base)
    assert len(measured) == 3
    for cmd, env in measured:
        assert cmd[cmd.index("--fetch") + 1] == "never" and "--no-thorough" in cmd
        assert env["PDFINTAKE_CACHE"] == str(runner.cache) and env["HOME"] == str(runner.home)
    assert runner.work_was_empty[1:] == [True, True, True] and not runner.cache.exists()
    assert not any(runner.out.rglob("*.pdf"))   # scored, measured, then deleted
    s = result["summary"]
    assert result["dataset"]["id"] == "public-v1" and result["engines"] == {"fake": "1.0"}
    assert s["pages"] == 3 and s["failed"] == 0 and s["sec_per_page"] == pytest.approx(1.5)
    assert s["kb_per_page"] == pytest.approx(1024 / 1024)
    assert s["digit_acc"] == pytest.approx(1 - 1 / sum(len(br.digits(t)) for t in TRUTHS.values()))


def test_the_run_file_holds_no_text_and_no_paths(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    result = br.measure(_args(tmp_path, inputs), runner=runner, text_of=_read_back(runner, TRUTHS), log=lambda s: None)
    blob = json.dumps(result)
    assert str(tmp_path) not in blob and str(Path.home()) not in blob
    assert not any(t in blob for t in TRUTHS.values()) and "Jane Doe" not in blob


def test_a_failed_page_reads_as_empty(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard", fail="form-0-clean")
    result = br.measure(_args(tmp_path, inputs), runner=runner, text_of=_read_back(runner, TRUTHS), log=lambda s: None)
    row = next(p for p in result["pages"] if p["id"] == "form-0-clean")
    assert not row["ok"] and row["exit"] == 3 and row["char_errors"] == row["chars"]
    assert result["summary"]["failed"] == 1


def test_a_version_missing_a_needed_flag_is_a_no_run(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "thorough", help_text=OLD_HELP)
    result = br.measure(_args(tmp_path, inputs, variant="thorough"), runner=runner, log=lambda s: None)
    assert "--thorough" in result["no_run"] and "summary" not in result
    assert not any("-o" in c for c, _e in runner.calls)


def test_a_page_that_changed_since_render_is_refused(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    (inputs / "xa" / "form-0-clean.png").write_bytes(b"other bytes")
    with pytest.raises(br.BenchError, match="isn't the page inputs.json pins"):
        br.measure(_args(tmp_path, inputs), runner=FakeRunner(tmp_path / "s", "9.8.7", "standard"), log=lambda s: None)


def _drawn(folder: Path, work: Path, corpus: str) -> str:
    """What a faked ``kit render`` leaves: a page of each kind that matters here, and its JSON answer."""
    folder.mkdir(parents=True)
    pages = [("prose-0-clean", "clean", "prose", ["sv"]), ("form-0-clean", "clean", "form", None),
             ("bilingual-0-clean", "clean", "bilingual", ["hu", "de"]),
             ("mixed_sweep-0-clean", "clean", "mixed_sweep", ["sv"]), ("scan-0-real", "real", "scan", ["da"])]
    index = {"seed": 0, "pages": [{"id": pid, "cond": cond, "kind": kind, "png": f"{pid}.png", "dpi": 300.0,
                                   "truth": f"made-up text of {pid}", **({"languages": tags} if tags else {})}
                                  for pid, cond, kind, tags in pages]}
    for p in index["pages"]:
        (folder / p["png"]).write_bytes(p["id"].encode())
    (folder / "pages.json").write_text(json.dumps(index), encoding="utf-8")
    return json.dumps({"ok": True, "corpus": corpus, "folder": str(folder)})


def test_render_keeps_each_pages_languages_and_leaves_scans_and_sweep_pages_out(tmp_path: Path, monkeypatch, capsys):
    refs = {"xa": "public-v1@" + "c" * 64}
    monkeypatch.setattr(br, "corpus_refs", lambda packs_dir, ids=None: refs)

    def kit_render(cmd, **kw):
        work = Path(cmd[cmd.index("--work") + 1])
        return argparse.Namespace(returncode=0, stdout=_drawn(work / "xa", work, refs["xa"]), stderr="")

    monkeypatch.setattr(br.subprocess, "run", kit_render)
    out = tmp_path / "inputs"
    assert br.cmd_render(argparse.Namespace(out=str(out), packs_dir=str(tmp_path), pack=None)) == 0
    pinned = json.loads((out / br.INPUTS_FILE).read_text(encoding="utf-8"))["pages"]
    assert [(p["id"], p.get("languages")) for p in pinned] == [
        ("prose-0-clean", ["sv"]), ("form-0-clean", None), ("bilingual-0-clean", ["hu", "de"])]
    assert sorted(p.name for p in (out / "xa").iterdir()) == ["bilingual-0-clean.png", "form-0-clean.png", "pages.json",
                                                              "prose-0-clean.png"]
    for path in out.rglob("*"):
        assert path.is_dir() or not re.search(rb"mixed_sweep|scan-0", path.read_bytes()), path.name
    assert "pages per pack: xa 2 and 1 bilingual; in all 2 and 1 bilingual" in capsys.readouterr().out
    _data, pages = br.load_inputs(out, None)
    assert [br.page_lang(p) for p in pages] == ["sv", "xa", "hu,de"]


def test_inputs_that_hold_scans_or_sweep_pages_are_read_without_them(tmp_path: Path):
    truths = {"prose-0-clean": "Jane Doe", "mixed_sweep-0-clean": "Jane Doe", "scan-0-real": "Jane Doe"}
    _data, pages = br.load_inputs(_inputs(tmp_path / "inputs", truths=truths), None)
    assert [p["id"] for p in pages] == ["prose-0-clean"]


def test_the_installed_version_must_be_the_one_asked_for(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    runner = FakeRunner(tmp_path / "scratch", "9.8.6", "standard")
    runner.root = tmp_path / "scratch" / "v9.8.7" / "standard"
    with pytest.raises(br.BenchError, match="not 9.8.7"):
        br.measure(_args(tmp_path, inputs), runner=runner, log=lambda s: None)


# --------------------------------------------------------------------------- backfill

def test_rotation_moves_the_first_version_on_by_one_each_page():
    vs = ["1.0.0", "1.1.0", "2.0.0"]
    assert [br.rotation(vs, n) for n in range(4)] == [
        ["1.0.0", "1.1.0", "2.0.0"], ["1.1.0", "2.0.0", "1.0.0"], ["2.0.0", "1.0.0", "1.1.0"], ["1.0.0", "1.1.0", "2.0.0"]]


def _bf_args(tmp_path: Path, inputs: Path, versions: list[str], **kw: Any) -> argparse.Namespace:
    base = {"versions": versions, "inputs": str(inputs), "scratch": str(tmp_path / "scratch"),
            "out_dir": str(tmp_path / "runs"), "pack": None, "variant": "standard", "deps": "release-day",
            "thorough_from": None, "date": "2030-01-03"}
    return argparse.Namespace(**{**base, **kw})


def _fleet(tmp_path: Path, versions: list[str], order: list, **help_by_version: str) -> dict[str, FakeRunner]:
    fleet = {}
    for v in versions:
        r = FakeRunner(tmp_path / "scratch", v, "standard", help_text=help_by_version.get(v.replace(".", "_"), NEW_HELP))
        r.order = order
        fleet[v] = r
    return fleet


def test_backfill_installs_everything_first_then_interleaves_page_by_page(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    vs = ["9.8.5", "9.8.6", "9.8.7"]
    order: list = []
    fleet = _fleet(tmp_path, vs, order)
    files = br.backfill(_bf_args(tmp_path, inputs, vs), runners=fleet, text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    pages = [p["id"] for p in json.loads((inputs / "inputs.json").read_text())["pages"]]
    assert len(order) == len(vs) * len(pages)
    for n, page in enumerate(pages):
        block = order[n * len(vs):(n + 1) * len(vs)]
        assert {pg for _v, pg in block} == {page}                     # every version reads it back to back
        assert [v for v, _pg in block] == br.rotation(vs, n)          # starting one version later each page
    for v, r in fleet.items():
        assert all(r.work_was_empty[len(pages) - 2:])                 # each measured page saw an empty work/
        run = files[v]
        assert run["version"] == v and run["summary"]["pages"] == len(pages) and run["summary"]["char_acc"] == 1.0
        assert "interleaved" in run["method"]["order"]
        assert (tmp_path / "runs" / f"run-{v}-standard-2030-01-03.json").is_file()
    progress = json.loads((tmp_path / "scratch" / "progress.json").read_text())
    assert progress["state"] == "done" and progress["done"] == progress["total"] == len(vs) * len(pages)
    assert {v: (x["done"], x["total"], x["state"]) for v, x in progress["versions"].items()} == \
        {v: (len(pages), len(pages), "done") for v in vs}


def test_backfill_resumes_without_rereading_or_reinstalling(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    vs = ["9.8.6", "9.8.7"]
    order: list = []
    fleet = _fleet(tmp_path, vs, order)
    fleet["9.8.7"].stop_after = 1                                     # stops partway, as a restart would
    with pytest.raises(KeyboardInterrupt):
        br.backfill(_bf_args(tmp_path, inputs, vs), runners=fleet, text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    first = list(order)
    progress = json.loads((tmp_path / "scratch" / "progress.json").read_text())
    assert progress["state"] == "measuring" and 0 < progress["done"] < progress["total"]
    assert progress["finish_estimate"]
    order.clear()
    again = _fleet(tmp_path, vs, order)
    files = br.backfill(_bf_args(tmp_path, inputs, vs), runners=again, text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    assert not any(c[1:3] == ["tool", "install"] for r in again.values() for c, _e in r.calls)
    scored, cut = first[:-1], first[-1]                               # the page the stop cut is read again
    assert not set(scored) & set(order) and cut in order and len(scored) + len(order) == len(vs) * 3
    for v in vs:
        lines = (tmp_path / "scratch" / "results" / f"{v}.jsonl").read_text().splitlines()
        assert len(lines) == 3 and files[v]["summary"]["pages"] == 3


def test_backfill_skips_a_line_cut_short_by_a_stop(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    results = tmp_path / "scratch" / "results"
    results.mkdir(parents=True)
    (results / "9.8.7.jsonl").write_text('{"pack": "xa", "id": "prose-0-sc', encoding="utf-8")
    files = br.backfill(_bf_args(tmp_path, inputs, ["9.8.7"]), runners=_fleet(tmp_path, ["9.8.7"], []),
                        text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    assert files["9.8.7"]["summary"]["pages"] == 3


def test_backfill_leaves_a_version_that_cant_be_measured_out_of_the_rotation(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    vs = ["9.8.6", "9.8.7"]
    order: list = []
    fleet = _fleet(tmp_path, vs, order, **{"9_8_6": "usage: pdfintake run [-h] [-o OUT] [--json]"})
    files = br.backfill(_bf_args(tmp_path, inputs, vs), runners=fleet, text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    assert "--force-lang" in files["9.8.6"]["no_run"] and "summary" not in files["9.8.6"]
    assert files["9.8.7"]["summary"]["pages"] == 3 and {v for v, _ in order} == {"9.8.7"}
    progress = json.loads((tmp_path / "scratch" / "progress.json").read_text())
    assert progress["versions"]["9.8.6"]["state"] == "no run"


def test_backfill_refuses_repeated_or_malformed_versions(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    for vs in (["9.8.7", "9.8.7"], ["9.8"]):
        with pytest.raises(br.BenchError, match="distinct"):
            br.backfill(_bf_args(tmp_path, inputs, vs), log=lambda s: None)


def test_backfill_refuses_a_scratch_folder_that_read_other_pages(tmp_path: Path, no_network):
    """The scored pages go by pack and name, so a second dataset would take the first one's scores."""
    first = _inputs(tmp_path / "inputs")
    other = _inputs(tmp_path / "other", truths={k: v + " Again." for k, v in TRUTHS.items()})
    data = json.loads((other / br.INPUTS_FILE).read_text(encoding="utf-8"))
    (other / br.INPUTS_FILE).write_text(json.dumps({**data, "digest": "d" * 64}), encoding="utf-8")
    vs = ["9.8.7"]
    br.backfill(_bf_args(tmp_path, first, vs), runners=_fleet(tmp_path, vs, []), text_of=lambda p: TRUTHS[p.stem],
                log=lambda s: None)
    order: list = []
    with pytest.raises(br.BenchError, match="--scratch"):
        br.backfill(_bf_args(tmp_path, other, vs), runners=_fleet(tmp_path, vs, order), text_of=lambda p: "",
                    log=lambda s: None)
    assert order == []


# --------------------------------------------------------------------------- history.json

OLD_PAGES, NEW_PAGES = "0123456789abcdef", "fedcba9876543210"


def _run_file(root: Path, name: str, packs: list[str], version: str = "9.8.7", revision: str = OLD_PAGES) -> Path:
    pages = [_page(p, "clean", "prose", 100, i + 1, 10, i, 2.0 + i, 4096) for i, p in enumerate(packs)]
    run = {"version": version, "variant": "standard", "date": "2030-01-03",
           "dataset": {"id": "public-v1", "revision": revision}, "mac": {"description": "Made-up Mac"},
           **br.summarize(pages), "pages": pages}
    path = root / "docs" / "benchmarks" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run), encoding="utf-8")
    return path


def test_an_entry_is_valid_history_in_percent(tmp_path: Path):
    path = _run_file(tmp_path, "run-9.8.7.json", ["xa", "xb"])
    entry = br.history_entry(json.loads(path.read_text()), "docs/benchmarks/run-9.8.7.json", "test-mac", "Made-up Mac")
    assert entry["metrics"]["char_acc"]["unit"] == "%" and 98 < entry["metrics"]["char_acc"]["value"] < 99
    assert entry["metrics"]["sec_per_page"] == {"label": "Seconds per page", "value": 2.5, "unit": "s", "better": "lower"}
    assert "variant" not in entry
    bh.validate_data({"schema": 1, "tool": "pdfintake", "entries": [entry]}, str(tmp_path))


def test_record_refuses_a_run_that_missed_a_pack_unless_partial(tmp_path: Path):
    path = _run_file(tmp_path, "run-9.8.7.json", ["en"])
    history = tmp_path / "docs" / "benchmarks" / "history.json"
    args = argparse.Namespace(run=str(path), mac_id="test-mac", mac_description=None, history=str(history), partial=False)
    with pytest.raises(br.BenchError, match="not every pack"):
        br.cmd_record(args)
    args.partial = True
    assert br.cmd_record(args) == 0
    data = json.loads(history.read_text())
    assert [e["version"] for e in data["entries"]] == ["9.8.7"] and data["entries"][0]["run"] == "docs/benchmarks/run-9.8.7.json"
    assert br.cmd_record(args) == 0 and len(json.loads(history.read_text())["entries"]) == 1   # a rerun replaces it


def _rec(path: Path, **kw: Any) -> argparse.Namespace:
    base = {"run": str(path), "mac_id": "test-mac", "mac_description": None, "partial": False,
            "history": str(path.parent / "history.json")}
    return argparse.Namespace(**{**base, **kw})


def _entries(path: Path) -> list[tuple[str, str]]:
    data = json.loads((path.parent / "history.json").read_text(encoding="utf-8"))
    return [(e["version"], e["dataset"]["revision"]) for e in data["entries"]]


TEN = [f"x{c}" for c in "abcdefghij"]


def test_a_release_is_recorded_on_its_pages_and_once_more_on_the_old_ones(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(br, "_all_packs", lambda: TEN)
    before = _run_file(tmp_path, "run-9.8.6.json", TEN, "9.8.6")
    br.cmd_record(_rec(before))
    monkeypatch.setattr(br, "_all_packs", lambda: [*TEN, "xk"])           # the next release brings a pack
    new = _run_file(tmp_path, "run-9.8.7.json", [*TEN, "xk"], revision=NEW_PAGES)
    assert len(json.loads(new.read_text(encoding="utf-8"))["summary"]["packs"]) == 11
    br.cmd_record(_rec(new))
    old = _run_file(tmp_path, "run-9.8.7-old-pages.json", TEN)
    br.cmd_record(_rec(old))
    want = [("9.8.6", OLD_PAGES), ("9.8.7", NEW_PAGES), ("9.8.7", OLD_PAGES)]
    assert sorted(_entries(old)) == sorted(want)
    data = json.loads((old.parent / "history.json").read_text(encoding="utf-8"))
    bh.validate_data(data, str(tmp_path))
    assert len(bh.build_model(data)["series"]) == 2                       # the old line goes on beside the new one
    br.cmd_record(_rec(old))
    assert sorted(_entries(old)) == sorted(want)                          # a rerun replaces its own entry only


def test_record_says_when_a_release_has_only_its_run_on_the_old_pages(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setattr(br, "_all_packs", lambda: TEN)
    br.cmd_record(_rec(_run_file(tmp_path, "run-9.8.6.json", TEN, "9.8.6")))
    assert "older pages" not in capsys.readouterr().out                   # every pack read: nothing to say
    monkeypatch.setattr(br, "_all_packs", lambda: [*TEN, "xk"])
    old = _run_file(tmp_path, "run-9.8.7-old-pages.json", TEN)
    lacks, missing = "this run is on older pages, without xk\n", "no run of v9.8.7 with xk is recorded yet (standard"
    assert br.cmd_record(_rec(old)) == 0
    said = capsys.readouterr().out
    assert lacks in said and missing in said
    # the thorough run on the release's own pages doesn't stand in for the standard one
    new = _run_file(tmp_path, "run-9.8.7-thorough.json", [*TEN, "xk"], revision=NEW_PAGES)
    new.write_text(json.dumps({**json.loads(new.read_text(encoding="utf-8")), "variant": "thorough"}), encoding="utf-8")
    br.cmd_record(_rec(new))
    assert "older pages" not in capsys.readouterr().out
    br.cmd_record(_rec(old))
    assert missing in capsys.readouterr().out
    br.cmd_record(_rec(_run_file(tmp_path, "run-9.8.7.json", [*TEN, "xk"], revision=NEW_PAGES)))
    capsys.readouterr()
    br.cmd_record(_rec(old))
    said = capsys.readouterr().out
    assert lacks in said and "is recorded yet" not in said


def test_an_incomplete_run_is_refused_on_the_new_pages_and_on_the_old_ones(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(br, "_all_packs", lambda: TEN)
    br.cmd_record(_rec(_run_file(tmp_path, "run-9.8.6.json", TEN, "9.8.6")))
    monkeypatch.setattr(br, "_all_packs", lambda: [*TEN, "xk"])
    ten_of_eleven = _run_file(tmp_path, "run-new.json", TEN, revision=NEW_PAGES)
    nine_of_ten = _run_file(tmp_path, "run-old.json", TEN[:9])
    for path in (ten_of_eleven, nine_of_ten):
        with pytest.raises(br.BenchError, match="not every pack"):
            br.cmd_record(_rec(path))
    assert _entries(nine_of_ten) == [("9.8.6", OLD_PAGES)]


def test_an_incomplete_rerun_isnt_vouched_for_by_its_own_entry(tmp_path: Path, monkeypatch):
    """The history names the run file, so a rerun written over it would find its own packs there."""
    monkeypatch.setattr(br, "_all_packs", lambda: TEN)
    path = _run_file(tmp_path, "run-9.8.7.json", TEN)
    br.cmd_record(_rec(path))
    _run_file(tmp_path, "run-9.8.7.json", TEN[:4])
    with pytest.raises(br.BenchError, match="not every pack"):
        br.cmd_record(_rec(path))


def test_record_describes_a_known_mac_as_the_history_does(tmp_path: Path):
    first = _run_file(tmp_path, "run-9.8.6.json", ["xa"], "9.8.6")
    br.cmd_record(_rec(first, partial=True, mac_description="Made-up Mac, 1 GB"))
    second = _run_file(tmp_path, "run-9.8.7.json", ["xa"])                # its own file says "Made-up Mac"
    br.cmd_record(_rec(second, partial=True))
    data = json.loads((second.parent / "history.json").read_text(encoding="utf-8"))
    assert [e["mac"]["description"] for e in data["entries"]] == ["Made-up Mac, 1 GB"] * 2


def test_no_run_records_the_reason(tmp_path: Path):
    history = tmp_path / "docs" / "benchmarks" / "history.json"
    br.cmd_no_run(argparse.Namespace(version="v9.8.6", date="2030-01-03", reason="made-up reason", history=str(history)))
    assert json.loads(history.read_text())["entries"] == [{"version": "9.8.6", "date": "2030-01-03",
                                                            "no_run": "made-up reason"}]


def test_the_table_shows_the_newest_release_per_pack(tmp_path: Path):
    _run_file(tmp_path, "run-old.json", ["xa", "xb"], "9.8.6")
    _run_file(tmp_path, "run-new.json", ["xa", "xb"], "9.8.7")
    entries = [br.history_entry(json.loads((tmp_path / "docs/benchmarks" / n).read_text()), f"docs/benchmarks/{n}",
                                "test-mac", "Made-up Mac") for n in ("run-old.json", "run-new.json")]
    table = br.packs_table({"entries": entries}, tmp_path)
    assert table.startswith("9.8.7, standard readers, on Made-up Mac (`test-mac`), 2030-01-03:")
    assert "| xa | 1 | 99.00 | 100.00 | 2.00 | 4 |" in table and "| xb | 1 | 98.00 | 90.00 | 3.00 | 4 |" in table
    assert br.packs_table({"entries": []}, tmp_path) == "No release has been measured yet."


def _history(root: Path, *runs: tuple[str, str]) -> dict[str, Any]:
    entries = []
    for version, revision in runs:
        name = f"run-{version}-{revision[:4]}.json"
        path = _run_file(root, name, ["xa"], version, revision)
        entries.append(br.history_entry(json.loads(path.read_text(encoding="utf-8")), f"docs/benchmarks/{name}",
                                        "test-mac", "Made-up Mac"))
    return {"schema": 1, "tool": "pdfintake", "entries": entries}


def _heads(table: str) -> list[str]:
    return [line for line in table.splitlines() if line.endswith(":")]


def test_the_table_names_the_pages_when_a_release_was_measured_on_two_datasets(tmp_path: Path):
    said = "{}, standard readers, {}on Made-up Mac (`test-mac`), 2030-01-03:"
    runs = [("9.8.5", OLD_PAGES), ("9.8.6", OLD_PAGES), ("9.9.0", OLD_PAGES), ("9.9.0", NEW_PAGES)]
    assert _heads(br.packs_table(_history(tmp_path, *runs), tmp_path)) == [
        said.format("9.9.0", "on the pages of 9.9.0, "), said.format("9.9.0", "on the pages used until 9.8.6, ")]
    # a later release on both still names the pages by the versions that brought and left them
    later = [*runs, ("9.9.1", NEW_PAGES), ("9.9.1", OLD_PAGES)]
    assert _heads(br.packs_table(_history(tmp_path, *later), tmp_path)) == [
        said.format("9.9.1", "on the pages of 9.9.0, "), said.format("9.9.1", "on the pages used until 9.8.6, ")]
    # measured on one dataset, the head is what it always was, whatever the history holds
    one = [*runs, ("9.9.1", NEW_PAGES)]
    assert _heads(br.packs_table(_history(tmp_path, *one), tmp_path)) == [said.format("9.9.1", "")]


def test_the_committed_history_is_valid_and_the_page_is_current():
    bh.validate_data(json.loads((ROOT / "docs/benchmarks/history.json").read_text(encoding="utf-8")), str(ROOT))
    assert bh.main(["render", "--check", "--root", str(ROOT)]) == 0
    assert br.main(["table", "--check"]) == 0


def _text_keys(data: Any, at: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """Where a run file could hold a page's text: any "truth" key, or a "text" key anywhere but the method's
    description of how pages are scored (method.text, which every run file has)."""
    found: list[tuple[str, ...]] = []
    if isinstance(data, dict):
        for k, v in data.items():
            if k == "truth" or (k == "text" and at + (k,) != ("method", "text")):
                found.append(at + (k,))
            found += _text_keys(v, at + (k,))
    elif isinstance(data, list):
        for v in data:
            found += _text_keys(v, at + ("[]",))
    return found


def test_text_keys_allow_the_method_and_find_page_text():
    run = {"method": {"text": "pdfium text of the output"}, "pages": [{"id": "p", "chars": 3}]}
    assert _text_keys(run) == []
    run["pages"][0]["text"] = "made-up page text"
    run["truth"] = "made-up truth"
    assert _text_keys(run) == [("pages", "[]", "text"), ("truth",)]


def test_no_committed_run_file_holds_text_or_a_home_path():
    for path in sorted((ROOT / "docs" / "benchmarks").glob("*.json")):
        text = path.read_text(encoding="utf-8")
        assert "/Users/" not in text and "/home/" not in text and str(Path.home()) not in text, path.name
        assert _text_keys(json.loads(text)) == [], path.name


# --------------------------------------------------------------------------- an unpublished release


def _candidate(folder: Path, version: str = "9.8.7") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    wheel = folder / f"pdfintake-{version}-py3-none-any.whl"
    wheel.write_bytes(b"made-up wheel " + version.encode())
    return wheel


def test_a_candidate_is_installed_from_its_file_without_asking_github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def no_release(v):
        raise AssertionError("a candidate must not look for a published release")
    monkeypatch.setattr(br, "release_info", no_release)
    monkeypatch.setattr(br, "mac_description", lambda: "Made-up Mac, 1 GB")
    inputs = _inputs(tmp_path / "inputs")
    wheel = _candidate(tmp_path / "built")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    result = br.measure(_args(tmp_path, inputs, candidate=[str(wheel)]), runner=runner,
                        text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    install = runner.calls[0][0]
    assert install[-1] == str(runner.root / "download" / wheel.name) and "--exclude-newer" in install
    src = result["install"]
    assert src["source"] == "candidate" and src["sha256"] == br.file_sha256(wheel)
    assert src["url"] == "https://github.com/RazorII/pdfintake/releases/download/v9.8.7/" + wheel.name
    assert str(tmp_path) not in json.dumps(result)          # the file's own path stays out of the run file


def test_a_candidate_must_be_named_for_its_version(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    odd = tmp_path / "built" / "pdfintake-latest.whl"
    odd.parent.mkdir(parents=True)
    odd.write_bytes(b"x")
    with pytest.raises(br.BenchError, match="--candidate"):
        br.measure(_args(tmp_path, inputs, candidate=[str(odd)]), runner=FakeRunner(tmp_path / "s", "9.8.7", "standard"))
    other = _candidate(tmp_path / "built", "9.9.0")
    with pytest.raises(br.BenchError, match="not 9.8.7"):
        br.measure(_args(tmp_path, inputs, candidate=[str(other)]), runner=FakeRunner(tmp_path / "s", "9.8.7", "standard"))


def test_backfill_takes_a_candidate_in_turn_with_the_published_releases(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    vs = ["9.8.6", "9.8.7"]
    order: list = []
    fleet = _fleet(tmp_path, vs, order)
    wheel = _candidate(tmp_path / "built", "9.8.7")
    files = br.backfill(_bf_args(tmp_path, inputs, vs, candidate=[str(wheel)]), runners=fleet,
                        text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    assert files["9.8.7"]["install"]["source"] == "candidate" and files["9.8.6"]["install"]["source"] == "git"
    assert {v for v, _pg in order} == set(vs)
    with pytest.raises(br.BenchError, match="9.9.0"):
        br.backfill(_bf_args(tmp_path, inputs, vs, candidate=[str(_candidate(tmp_path / "b2", "9.9.0"))]),
                    runners=_fleet(tmp_path, vs, []), log=lambda s: None)


# --------------------------------------------------------------------------- a command prefix (--wrap)


def _real_runner(tmp_path: Path, wrap: list[str]) -> br.Runner:
    r = br.Runner(tmp_path / "scratch", "9.8.7", "thorough")
    r.root.mkdir(parents=True)
    r.py = sys.executable
    r.wrap = wrap
    return r


def test_a_wrapped_read_is_timed_without_the_prefixs_own_wait(tmp_path: Path):
    slow_prefix = [sys.executable, "-I", "-c",
                   "import subprocess, sys, time; time.sleep(0.6); sys.exit(subprocess.call(sys.argv[1:]))"]
    r = _real_runner(tmp_path, slow_prefix)
    rc, out, _err, secs = r.read([sys.executable, "-I", "-c", "print('read'); raise SystemExit(4)"], dict(os.environ))
    assert rc == 4 and out.strip() == "read"
    assert secs < 0.5                                        # the prefix's 0.6 s isn't counted


def test_a_prefix_that_never_runs_the_read_is_refused(tmp_path: Path):
    r = _real_runner(tmp_path, [sys.executable, "-I", "-c", "raise SystemExit(5)"])
    with pytest.raises(br.BenchError, match="--wrap"):
        r.read([sys.executable, "-I", "-c", "print('read')"], dict(os.environ))


def test_the_run_file_says_a_prefix_was_used_but_not_what_it_was(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")

    class Wrapped(FakeRunner):
        def read(self, cmd, env):
            assert self.wrap == ["/some/where/hold.py", "--role", "bench", "--"]
            return self.call(cmd, env)

    runner = Wrapped(tmp_path / "scratch", "9.8.7", "standard")
    result = br.measure(_args(tmp_path, inputs, wrap="/some/where/hold.py --role bench --"), runner=runner,
                        text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    assert "wrapped" in result["method"] and "/some/where" not in json.dumps(result)


# --------------------------------------------------------------------------- test conditions


class FakeRecorder:
    """Stands in for bench_conditions.Recorder: notes the order of the calls and returns a made-up block."""

    def __init__(self, clean: bool = True) -> None:
        self.calls: list[str] = []
        self.clean = clean

    def wait_until_cool(self, max_wait: float = 5400) -> bool:
        self.calls.append(f"wait {max_wait:g}")
        return self.clean

    def __enter__(self):
        self.calls.append("enter")
        return self

    def __exit__(self, *exc: Any) -> None:
        self.calls.append("exit")

    def result(self, work: dict | None = None, extra: dict | None = None) -> dict:
        self.calls.append(f"result {work}")
        return _conditions(self.clean)


def _conditions(clean: bool = True) -> dict[str, Any]:
    return {"schema": 1, "machine": {"name": "Made-up Mac", "chip": "Made-up chip", "cpu_cores": {"Fast": 4, "Slow": 2},
                                     "gpu_cores": 8, "memory_gb": 16, "os": "macOS 99.0 (00A0)"},
            "setup": {"power": "AC", "energy_mode": "automatic", "low_power_mode": False, "lid": "open", "nice": 0, "priority": 31},
            "start": {"gate": {"met": clean, "waited_s": 200}},
            "run": {"die_max_c": {"avg": 61.5, "max": 70.2, "p95": 69.0}, "fan_rpm": "not recorded",
                    "system_w": {"avg": 30.1, "max": 41.0, "p95": 40.0},
                    "energy": {"total_wh": 3.0, "over_idle_wh": 2.0, "per": {"pages": {"total_wh": 0.25, "over_idle_wh": 0.2}}},
                    "memory": {"tool_peak_rss_gb": 1.8}},
            "ambient": {"start": {"room": "Made-up room", "temp_c": 25.5}, "end": {"temp_c": 26.0}},   # a block from before 0.1.9
            "sensors": {"source": "made-up sensors"}, "clean": clean,
            "not_clean": [] if clean else ["didn't start cool and idle"]}


def test_a_run_waits_for_a_cool_mac_after_the_install_and_records_around_the_pages(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    rec = FakeRecorder()
    result = br.measure(_args(tmp_path, inputs, gate=60), runner=runner, text_of=_read_back(runner, TRUTHS),
                        log=lambda s: None, recorder=rec)
    assert rec.calls == ["wait 60", "enter", "exit", "result {'pages': 3}"]
    assert result["conditions"]["clean"] is True and result["summary"]["pages"] == 3


def test_the_energy_per_page_covers_every_page_read_bilingual_ones_too(tmp_path: Path, no_network):
    """The energy is measured over the whole run, so it can't be shared among only some of its pages."""
    truths = {**TRUTHS, "bilingual-0-clean": "Jane Doe wohnt hier. Jane Doe itt lakik."}
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    rec = FakeRecorder()
    result = br.measure(_args(tmp_path, _inputs(tmp_path / "inputs", truths=truths)), runner=runner,
                        text_of=_read_back(runner, truths), log=lambda s: None, recorder=rec)
    assert rec.calls[-1] == "result {'pages': 4}" and result["summary"]["pages"] == 3
    page = (ROOT / "docs" / "benchmarks.md").read_text(encoding="utf-8")
    assert "the energy per 100 pages covers every page read, bilingual ones included" in page


def test_a_run_without_a_recorder_has_no_conditions(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    runner = FakeRunner(tmp_path / "scratch", "9.8.7", "standard")
    result = br.measure(_args(tmp_path, inputs), runner=runner, text_of=_read_back(runner, TRUTHS), log=lambda s: None)
    assert "conditions" not in result


def test_no_conditions_means_no_recorder_and_the_vendored_recorder_loads(tmp_path: Path):
    args = argparse.Namespace(no_conditions=True)
    assert br.recorder_for(args) is None
    args = argparse.Namespace(no_conditions=False, sensors=None, sensors_label=None, series=None)
    rec = br.recorder_for(args)
    assert type(rec).__name__ == "Recorder" and rec.sensors_label == "not recorded"


def test_a_run_that_wasnt_clean_publishes_no_seconds(tmp_path: Path):
    path = _run_file(tmp_path, "run-9.8.7.json", ["xa", "xb"])
    run = json.loads(path.read_text())
    for cond, timed in ((None, True), (_conditions(True), True), (_conditions(False), False)):
        if cond is not None:
            run["conditions"] = cond
        entry = br.history_entry(run, "docs/benchmarks/run-9.8.7.json", "test-mac", "Made-up Mac")
        assert ("sec_per_page" in entry["metrics"]) is timed and "char_acc" in entry["metrics"]


def test_the_table_states_the_conditions_under_a_run(tmp_path: Path):
    path = _run_file(tmp_path, "run-9.8.7.json", ["xa"])
    run = json.loads(path.read_text())
    run["conditions"] = _conditions(False)
    path.write_text(json.dumps(run), encoding="utf-8")
    entry = br.history_entry(run, "docs/benchmarks/run-9.8.7.json", "test-mac", "Made-up Mac")
    table = br.packs_table({"entries": [entry]}, tmp_path)
    assert "| xa | 1 | 99.00 | 100.00 | – | 4 |" in table             # not clean: no seconds
    assert "Test conditions:" in table and "scheduling priority 31" in table
    assert "| The Mac | Made-up Mac, Made-up chip, 6 CPU cores (4 Fast, 2 Slow), 8 GPU cores, 16 GB, macOS 99.0 (00A0) |" in table
    assert "| Started cool and idle | no, after waiting 200 s |" in table
    assert "room" not in table.lower() and "25.5" not in table                 # the room is never published
    assert "| Chip temperature | 61.5 °C on average, 70.2 at most |" in table and "| Fans | not recorded |" in table
    assert "Wh per 100 pages" not in table and "| pdfintake's peak memory | not published: the run wasn't clean |" in table
    assert "| Not clean, so its timings, energy and memory aren't published | didn't start cool and idle |" in table
    run["conditions"] = _conditions(True)
    path.write_text(json.dumps(run), encoding="utf-8")
    entry = br.history_entry(run, "docs/benchmarks/run-9.8.7.json", "test-mac", "Made-up Mac")
    table = br.packs_table({"entries": [entry]}, tmp_path)
    assert "| System power | 30.1 W on average, 41 at most; 25 Wh per 100 pages |" in table
    assert "| pdfintake's peak memory | 1.8 GiB resident (RSS, which also counts the files it mapped) |" in table
    assert "room" not in table.lower() and "Not clean" not in table


def test_a_published_block_shows_the_date_and_counts_and_never_the_room():
    c = _conditions(True)
    c["start"]["time"] = "2031-02-03T04:05:06+09:30"
    c["run"]["others"] = {"max_cpu_pct": 40.0, "busy_share": 0.05, "busy": ["Made-up App", "Other Made-up App"]}
    c["idle_before"] = {"others": {"busy_share": 0.0, "busy": ["Made-up App"]}}
    c["run"]["background"] = {"Photos analysis": {"avg_pct": 2.0, "top": "mediaanalysisd", "top_avg_pct": 2.0}}
    c["ambient"] = {"start": {"room": "Made-up room", "temp_c": 25.5, "humidity_pct": 61.0, "time": "2031-02-03T04:05:00+09:30"},
                    "end": {"room": "Made-up room", "temp_c": 26.0}}
    c["ambient_failure"] = "made-up-dir/reader failed"
    c["sensors"]["last_failure"] = "made-up-dir/sensors failed"
    pub = br.public_conditions(c)
    text = json.dumps(pub)
    assert pub["start"]["date"] == "2031-02-03" and "time" not in pub["start"] and "04:05" not in text
    assert pub["run"]["others"] == {"max_cpu_pct": 40.0, "busy_share": 0.05, "busy_count": 2}
    assert pub["idle_before"]["others"]["busy_count"] == 1 and "Made-up App" not in text
    assert pub["run"]["background"]["Photos analysis"]["top"] == "mediaanalysisd"
    assert "ambient" not in pub and "ambient_failure" not in pub and "Made-up room" not in text and "25.5" not in text
    assert "made-up-dir" not in text and pub["published"] == "reduced"
    assert br.public_conditions(pub) == pub
    assert "start" in c and c["start"]["time"]                      # the private block is left as it was


def test_record_reduces_the_run_file_it_publishes(tmp_path: Path):
    path = _run_file(tmp_path, "run-9.8.7.json", ["xa"])
    run = json.loads(path.read_text())
    run["conditions"] = _conditions(True)
    run["conditions"]["start"]["time"] = "2030-01-03T04:05:06+09:30"
    path.write_text(json.dumps(run), encoding="utf-8")
    history = path.parent / "history.json"
    args = argparse.Namespace(run=str(path), history=str(history), partial=True, mac_description="Made-up Mac",
                              mac_id="test-mac")
    br.cmd_record(args)
    stored = json.loads(path.read_text())["conditions"]
    assert stored["published"] == "reduced" and stored["start"]["date"] == "2030-01-03" and "time" not in stored["start"]


def test_record_refuses_a_run_dated_another_day_than_it_started(tmp_path: Path):
    path = _run_file(tmp_path, "run-9.8.7.json", ["xa"])
    run = json.loads(path.read_text())
    run["conditions"] = _conditions(True)
    run["conditions"]["start"]["time"] = "2030-01-04T00:10:00+09:30"     # queued on the 3rd, ran after midnight
    path.write_text(json.dumps(run), encoding="utf-8")
    history = path.parent / "history.json"
    args = argparse.Namespace(run=str(path), history=str(history), partial=True, mac_description="Made-up Mac",
                              mac_id="test-mac")
    with pytest.raises(br.BenchError, match="dated 2030-01-03 but its conditions say it started on 2030-01-04"):
        br.cmd_record(args)
    assert not history.exists()


def test_a_refused_record_leaves_the_run_file_as_it_was(tmp_path: Path):
    path = _run_file(tmp_path, "run-9.8.7.json", ["xa"])
    run = json.loads(path.read_text(encoding="utf-8"))
    for started, message in (("2030-01-04", "dated 2030-01-03"), ("2030-01-03", "not every pack")):
        run["conditions"] = _conditions(True)
        run["conditions"]["start"]["time"] = started + "T04:05:06+09:30"
        path.write_text(json.dumps(run), encoding="utf-8")
        before = path.read_bytes()
        with pytest.raises(br.BenchError, match=message):
            br.cmd_record(_rec(path))
        assert path.read_bytes() == before


class NightRecorder(FakeRecorder):
    """The Mac was cool only after midnight."""

    def result(self, work: dict | None = None, extra: dict | None = None) -> dict:
        block = _conditions(True)
        block["start"]["time"] = "2030-01-04T00:09:00+09:30"
        return block


def _faked_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """``run`` as the command line calls it, with a fake runner and recorder, set up on 2030-01-03."""
    class Day(br._dt.date):
        @classmethod
        def today(cls):
            return cls(2030, 1, 3)

    monkeypatch.setattr(br, "_dt", argparse.Namespace(date=Day, datetime=br._dt.datetime, timezone=br._dt.timezone))
    monkeypatch.setattr(br, "ROOT", tmp_path)
    monkeypatch.setattr(br, "Runner", FakeRunner)
    monkeypatch.setattr(br, "page_text", lambda p: TRUTHS[p.stem])
    monkeypatch.setattr(br, "recorder_for", lambda args: NightRecorder())
    monkeypatch.setattr(br, "public_conditions", lambda c: dict(c))
    real = br.measure
    seen: dict[str, Any] = {"measured": 0}

    def measure(args, **kw):
        seen["measured"] += 1
        return real(args, text_of=lambda p: TRUTHS[p.stem], log=lambda s: None, **kw)

    monkeypatch.setattr(br, "measure", measure)
    return seen


def test_a_run_is_dated_the_day_it_started_reading(tmp_path: Path, monkeypatch, no_network):
    _faked_run(tmp_path, monkeypatch)
    inputs = _inputs(tmp_path / "inputs")
    cli = ["run", "--version", "9.8.7", "--inputs", str(inputs), "--scratch", str(tmp_path / "scratch")]
    assert br.main(cli) == 0
    runs = tmp_path / "docs" / "benchmarks"
    assert [p.name for p in runs.iterdir()] == ["run-9.8.7-standard-2030-01-04.json"]
    assert json.loads((runs / "run-9.8.7-standard-2030-01-04.json").read_text(encoding="utf-8"))["date"] == "2030-01-04"
    assert br.main([*cli, "--date", "2030-01-02"]) == 0                   # a date that was asked for stays
    assert (runs / "run-9.8.7-standard-2030-01-02.json").is_file()


def test_a_run_file_of_other_pages_is_never_overwritten(tmp_path: Path, monkeypatch, no_network, capsys):
    seen = _faked_run(tmp_path, monkeypatch)
    inputs = _inputs(tmp_path / "inputs")
    cli = ["run", "--version", "9.8.7", "--inputs", str(inputs), "--scratch", str(tmp_path / "scratch")]
    there = _run_file(tmp_path, "run-9.8.7-standard-2030-01-03.json", ["xa"])
    kept = there.read_bytes()
    # known before anything is installed
    assert br.main(cli) == 1 and seen["measured"] == 0 and "--out" in capsys.readouterr().err
    assert br.main([*cli, "--out", str(there)]) == 1 and seen["measured"] == 0
    assert there.read_bytes() == kept
    # known only once the run has its date: the file stays, and so does what was measured
    after = there.rename(there.with_name("run-9.8.7-standard-2030-01-04.json"))
    assert br.main(cli) == 1 and seen["measured"] == 1 and "--out" in capsys.readouterr().err
    assert after.read_bytes() == kept
    saved = list((tmp_path / "scratch").glob("*-run-9.8.7-standard-2030-01-04.json"))
    assert len(saved) == 1 and json.loads(saved[0].read_text(encoding="utf-8"))["summary"]["pages"] == 3
    # a name of its own is fine, and so is writing over a run on the same pages
    own = after.with_name("run-9.8.7-standard-old-pages.json")
    for _ in range(2):
        assert br.main([*cli, "--out", str(own)]) == 0
    assert after.read_bytes() == kept


def test_backfill_never_overwrites_a_run_file_of_other_pages(tmp_path: Path, no_network):
    inputs = _inputs(tmp_path / "inputs")
    there = tmp_path / "runs" / "run-9.8.7-standard-2030-01-03.json"
    there.parent.mkdir()
    there.write_bytes(_run_file(tmp_path, "x.json", ["xa"]).read_bytes())
    kept = there.read_bytes()
    with pytest.raises(br.BenchError, match="--out-dir"):
        br.backfill(_bf_args(tmp_path, inputs, ["9.8.7"]), runners=_fleet(tmp_path, ["9.8.7"], []),
                    text_of=lambda p: TRUTHS[p.stem], log=lambda s: None)
    assert there.read_bytes() == kept
