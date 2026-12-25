"""kit/verify.py, ``kit verify`` as pack-bench.yml calls it, and tools/build_index.py on the fixture data."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from pdfintake.kit import bench as B
from pdfintake.kit import cli
from pdfintake.kit import corpus as C
from pdfintake.kit import render as R
from pdfintake.kit import score as SC
from pdfintake.kit import verify as V
from pdfintake.langpacks import manifest as M
from pdfintake.pdf.textlayer import FontSpec
from test_kit_render import latin_chars

from fixtures import build

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PACKS = ROOT / "tests" / "fixtures" / "packs"
FIXTURE_INDEX = ROOT / "tests" / "fixtures" / "index.test.json"
WORKFLOW = ROOT / ".github" / "workflows" / "pack-bench.yml"


def load_build_index() -> Any:
    spec = importlib.util.spec_from_file_location("pdfintake_build_index_tool", ROOT / "tools" / "build_index.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _packs(tmp: Path) -> Path:
    dest = tmp / "packs"
    shutil.copytree(FIXTURE_PACKS, dest)
    return dest


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


# --------------------------------------------------------------------------- build_index.py

def test_build_index_check_passes_on_the_fixture_data(capsys: pytest.CaptureFixture[str]):
    bi = load_build_index()
    assert bi.main(["--packs", str(FIXTURE_PACKS), "--index", str(FIXTURE_INDEX), "--wheels", "no-such-folder",
                    "--check"]) == 0
    current = json.loads(FIXTURE_INDEX.read_text(encoding="utf-8"))
    again = bi.build(FIXTURE_PACKS, current, ROOT / "no-such-folder")
    assert bi.render(again) == FIXTURE_INDEX.read_text(encoding="utf-8")
    assert [e["id"] for e in again["packs"]] == ["en", "th", "hu"]          # the base first, then the index's order


# A manifest changed under a published version, and a same-version wheel with another manifest:
# "published" now comes from tools/published-packs.json, not from the index, so these are
# tests/test_build_index.py's (test_a_released_manifest_edit_is_refused and
# test_a_released_wheel_never_changes).


def test_build_index_refuses_what_it_cannot_pin(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    bi = load_build_index()
    packs = _packs(tmp_path)
    index = tmp_path / "index.json"
    shutil.copyfile(FIXTURE_INDEX, index)
    raw = json.loads((packs / "th" / "manifest.json").read_text(encoding="utf-8"))
    raw["version"] = "1.1.0"
    (packs / "th" / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    raw = json.loads((packs / "hu" / "manifest.json").read_text(encoding="utf-8"))
    del raw["canary"]
    (packs / "hu" / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    assert bi.main(["--packs", str(packs), "--index", str(index), "--wheels", str(tmp_path / "dist")]) == 1
    out = capsys.readouterr().out
    assert "th: version 1.1.0 has no wheel" in out and "hu: a published pack needs a canary" in out
    assert index.read_bytes() == FIXTURE_INDEX.read_bytes()


# --------------------------------------------------------------------------- kit verify

def test_pack_bench_calls_kit_verify_with_flags_the_kit_takes(monkeypatch: pytest.MonkeyPatch,
                                                              capsys: pytest.CaptureFixture[str]):
    text = WORKFLOW.read_text(encoding="utf-8")
    m = re.search(r'pdfintake (kit verify "\$PACK"[^>]*?)\s*>', text)
    assert m, "pack-bench.yml no longer calls kit verify"
    argv = m.group(1).replace('"$PACK"', "th").split()
    seen: dict[str, Any] = {}

    def fake(pack_dir: Path, **kw: Any) -> V.PackVerify:
        seen.update(kw, pack=Path(pack_dir).name)
        return V.PackVerify(True, [], {"platform": "x", "drift": [], "floors": []})

    monkeypatch.setattr(V, "verify_pack", fake)
    code, out = _run(capsys, *argv, "--packs", str(FIXTURE_PACKS))
    assert code == 0 and seen["download"] is True and seen["rebench"] is True and seen["pack"] == "th"
    assert set(out) >= {"ok", "problems", "rebench"}            # what the workflow's summary step reads


@pytest.mark.parametrize("pack", ["en", "th", "hu"])
def test_kit_verify_passes_on_the_fixture_packs(pack: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    code, out = _run(capsys, "kit", "verify", pack, "--packs", str(FIXTURE_PACKS), "--work", str(tmp_path), "--json")
    assert code == 0 and out["ok"] and out["problems"] == [] and out["rebench"] is None, out
    assert out["checks"]["manifest"] == "ok" and out["checks"]["download"].startswith("skipped")


def test_kit_verify_reports_manifest_problems(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    raw = json.loads((packs / "hu" / "manifest.json").read_text(encoding="utf-8"))
    raw["models"][0]["source"] = "https://example.com/hun.traineddata"
    (packs / "hu" / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    (packs / "hu" / "bench.json").write_text(json.dumps({"platforms": {"linux-x86_64": {"note": "a sentence"}}}),
                                             encoding="utf-8")
    code, out = _run(capsys, "kit", "verify", "hu", "--packs", str(packs), "--work", str(tmp_path / "w"))
    assert code == 1 and not out["ok"]
    joined = " ".join(out["problems"])
    assert "$.models[0].source" in joined and "bench.json" in joined


@pytest.mark.parametrize(("finding", "code"), [({"drift": ["words clean: claimed 0.9, measured 0.8"], "floors": []}, 7),
                                               ({"drift": [], "floors": ["acute scan: 0.5 is below the floor 0.9"]}, 6)])
def test_rebench_findings_set_the_kit_exit_codes(finding: dict, code: int, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(V, "_rebench", lambda *a, **k: {"platform": "linux-x86_64", **finding})
    got, out = _run(capsys, "kit", "verify", "hu", "--packs", str(FIXTURE_PACKS), "--work", str(tmp_path), "--rebench")
    assert got == code and not out["ok"] and out["rebench"]["platform"] == "linux-x86_64"


def test_compare_uses_the_tolerance_and_absolute_floors():
    must = [M.MustSurvive("acute", "é", "word", 0.9)]
    claim = {"metrics": {"words": [0.95, 0.90, 0.80], "must-acute": [1.0, 0.95, 0.92]}}
    measured = {"metrics": {"words": {"clean": 0.955, "scan": 0.889, "small": 0.80}},
                "must": {"acute": {"clean": 1.0, "scan": 0.95, "small": 0.92}}}
    assert V.compare(claim, measured, must, tolerance=0.02) == {"drift": [], "floors": []}
    got = V.compare(claim, measured, must, tolerance=0.01)
    assert got["floors"] == [] and len(got["drift"]) == 1 and "words scan" in got["drift"][0]
    low = {"metrics": measured["metrics"], "must": {"acute": {"clean": 0.85, "scan": None, "small": 0.95}}}
    got = V.compare(None, low, must, tolerance=0.01)
    assert got["drift"] == [] and got["floors"] == ["acute clean: 0.8500 is below the floor 0.9"]


def test_layer_round_trip_finds_what_the_fonts_can_write(tmp_path: Path):
    import hashlib

    font = build.write_box_font(tmp_path / "ExampleSans-Regular.ttf", latin_chars(), family="Example Sans")
    spec = FontSpec("example-sans", font, hashlib.sha256(font.read_bytes()).hexdigest(), ("Latin",), 0)
    assert V.layer_round_trip(["example", "4521", "aéb", "Őrlő"], [spec], tmp_path / "a.pdf") == []
    assert V.layer_round_trip(["example", "abc中d"], [spec], tmp_path / "b.pdf") == ["abc中d"]


@pytest.mark.parametrize(("checks", "rebench", "code"), [
    ({"manifest": "ok", "download": "failed"}, {"drift": ["words clean: claimed 0.9, measured 0.8"], "floors": []}, 1),
    ({"manifest": "ok", "wheel": "failed"}, {"drift": [], "floors": ["acute scan: 0.5 is below the floor 0.9"]}, 1),
    ({"manifest": "ok", "download": "ok"}, {"error": {"code": "kit_download", "message": "x"}}, 1),
    ({"manifest": "ok", "download": "ok"}, {"drift": ["d"], "floors": ["f"]}, 6),
    ({"manifest": "ok", "download": "ok"}, {"drift": ["d"], "floors": []}, 7),
])
def test_a_failed_check_wins_over_rebench_findings(checks: dict, rebench: dict, code: int,
                                                   monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    # A drift must never hide a broken download in CI's step summary (decided 2026-11-05).
    def fake(pack_dir: Path, **kw: Any) -> V.PackVerify:
        return V.PackVerify(False, ["something"], {"platform": "x", **rebench}, dict(checks),
                            floor_failed=bool(rebench.get("floors")), drifted=bool(rebench.get("drift")))

    monkeypatch.setattr(V, "verify_pack", fake)
    got, out = _run(capsys, "kit", "verify", "th", "--packs", str(FIXTURE_PACKS), "--rebench")
    assert got == code and out["ok"] is False


# --------------------------------------------------------------------------- what a re-bench allows

REAL_PACKS = ROOT / "packs"
CONDS = ("clean", "scan", "small")
MAC, LINUX = "darwin-arm64", "linux-x86_64"
CLAIMED_VISION, OTHER_VISION = "rev3 (macOS 27.2)", "rev3 (macOS 15.8.3)"


ABSENT = -1.0


def _entry(rs: Any, primary: str, figures: dict[str, list[Any]], pages: dict[str, float | None]) -> dict[str, Any]:
    """One set's result as ``kit bench`` writes it, from claim-shaped figures and made-up pages. A page's
    figure may be None; a page that is ``ABSENT`` has no row."""
    pages = {k: v for k, v in pages.items() if v != ABSENT}
    rows = {k: dict(zip(CONDS, v)) for k, v in figures.items()}
    return {"index": 0, "ok": True, "engines": len(rs.engines), "vision": any(u.engine == "vision" for u in rs.engines),
            "primary_metric": primary, "reader_set": B.reader_set_json(rs), "seconds_per_page": 1.0,
            "worst_page": min((v for v in pages.values() if v is not None), default=None), "must_coverage": {},
            "metrics": {k: v for k, v in rows.items() if not k.startswith("must-")},
            "must": {k.removeprefix("must-"): v for k, v in rows.items() if k.startswith("must-")},
            "pages": [{"page": k, "cond": k.rsplit("-", 1)[-1], primary: v} for k, v in pages.items()]}


def _rebench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pack: str, *,
             change: float | None = 0.0, on: str = "words", floor_miss: float | None = None, key: str = MAC,
             claimed: str | None = CLAIMED_VISION, here: str | None = OTHER_VISION,
             pages: dict[str, tuple[float | None, float | None]] | None = None, corpus: str | None = None,
             kit: str = B.KIT_VERSION, bench_file: bool = True) -> tuple[int, dict[str, Any]]:
    """``kit verify <pack> --rebench`` with the real manifest and corpus of ``packs/<pack>``, a made-up
    claim, and readers that measure the claim with ``change`` added to one small-print figure (None:
    that figure wasn't measured). ``pages`` maps a page to its figure in bench.json and its figure now.
    In bench.json another reader set, perfect on every page, stands in front of the claimed one."""
    packs = tmp_path / "packs"
    for name in {"en", pack}:
        shutil.copytree(REAL_PACKS / name, packs / name)
    pdir = packs / pack
    raw = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
    claim = {"words": [0.95, 0.94, 0.9], "trigrams": [0.97, 0.96, 0.9]}
    claim.update({f"must-{ms['name']}": [0.99, 0.98, 0.97] for ms in raw["must_survive"]})
    raw["bench"]["platforms"] = {key: {"metrics": claim, "worst_page": 0.5, "seconds_per_page": 1.0,
                                       "selection": {"policy": "maximin-v2", "margin": 0.01}}}
    raw["bench"]["engine_versions"].pop("vision", None)
    if claimed is not None:
        raw["bench"]["engine_versions"]["vision"] = claimed
    (pdir / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    base = M.parse((packs / "en" / "manifest.json").read_bytes())
    rs = M.parse((pdir / "manifest.json").read_bytes(), base=base).readers_for(key)
    primary = SC.primary_metric(raw["scripts"][0])
    pages = pages or {"prose-0-small": (0.9, 0.9)}
    other = _entry(base.readers_for(key), primary, claim, dict.fromkeys(pages, 1.0))
    assert other["reader_set"] != B.reader_set_json(rs)
    (pdir / "bench.json").unlink()
    if bench_file:
        ref = corpus or C.corpus_ref(C.load(pdir / C.CORPUS_FILE))
        (pdir / "bench.json").write_text(json.dumps({"kit": kit, "corpus": ref, "platforms": {key: {
            "platform": key, "engine_versions": {},
            "sets": [other, _entry(rs, primary, claim, {k: v[0] for k, v in pages.items()})]}}}), encoding="utf-8")
    now = {k: list(v) for k, v in claim.items()}
    now[on][2] = None if change is None else round(now[on][2] + change, 4)
    if floor_miss is not None:
        ms = raw["must_survive"][0]
        now[f"must-{ms['name']}"][2] = round(ms["floor"] - floor_miss, 4)

    def fake_bench(_pages: Any, _draft: Any, _base: Any, platform_key: str, sets: list[Any]) -> B.BenchResult:
        versions = {"tesseract": "5.5.3"}
        if here is not None:
            versions["vision"] = here
        entry = _entry(sets[0], primary, now, {k: v[1] for k, v in pages.items()})
        return B.BenchResult(platform_key, versions, [entry])

    ensure = B.ensure_files
    monkeypatch.setattr(B, "ensure_files", lambda raw, files, *, download: [] if download else
                        ensure(raw, files, download=False))
    monkeypatch.setattr(B, "installed_pack", lambda *a: None)
    monkeypatch.setattr(B, "base_pack", lambda *a, **k: None)
    monkeypatch.setattr(C, "fetch_font", lambda f, dest: dest)
    monkeypatch.setattr(R, "render_pages", lambda *a, **k: [])
    monkeypatch.setattr(B, "bench", fake_bench)
    return _run(capsys, "kit", "verify", pack, "--packs", str(packs), "--work", str(tmp_path / "work"), "--rebench",
                "--platform", key)


def test_the_allowance_for_another_vision_version_stays_small():
    assert V.DEFAULT_TOLERANCE["vision"] < V.VISION_VERSION_ALLOWANCE <= 0.05


def test_compare_takes_a_loss_and_a_gain_apart():
    claim = {"metrics": {"words": [0.9, 0.9, 0.9]}}
    measured = {"metrics": {"words": {"clean": 0.94, "scan": 0.861, "small": 0.859}}}
    got = V.compare(claim, measured, [], tolerance=0.02, worse=0.04, better=float("inf"))
    assert got == {"drift": ["words small: claimed 0.9, measured 0.8590 (tolerance 0.04)"], "floors": []}
    assert len(V.compare(claim, measured, [], tolerance=0.02)["drift"]) == 3


@pytest.mark.parametrize("pack", ["th", "vi"])
@pytest.mark.parametrize(("change", "code"), [(0.04, 0), (0.09, 0), (0.001 - V.VISION_VERSION_ALLOWANCE, 0),
                                              (-0.001 - V.VISION_VERSION_ALLOWANCE, 7)])
def test_another_vision_version_may_read_better_or_a_little_worse(pack: str, change: float, code: int, tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch,
                                                                  capsys: pytest.CaptureFixture[str]):
    got, out = _rebench(tmp_path, monkeypatch, capsys, pack, change=change, on="trigrams")
    assert got == code, out["problems"]
    assert [d.split(":")[0] for d in out["rebench"]["drift"]] == (["trigrams small"] if code else [])


def test_the_report_names_both_vision_versions_and_what_was_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", change=-0.03)
    rebench = out["rebench"]
    assert code == 0 and rebench["vision_versions"] == {"claimed": CLAIMED_VISION, "here": OTHER_VISION}
    assert rebench["allowed"] == {"worse": 0.04, "better": None}
    assert rebench["warning"] == (f"Vision here is {OTHER_VISION}, the claims are from {CLAIMED_VISION}: a figure may "
                                  "be up to 0.04 lower, or higher by any amount")
    assert f"rebench: {rebench['warning']}" in out["warnings"]


@pytest.mark.parametrize("change", [-0.021, 0.021])
def test_the_same_vision_version_keeps_the_normal_tolerance(change: float, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", change=change, here=CLAIMED_VISION)
    assert code == 7 and len(out["rebench"]["drift"]) == 1
    assert out["rebench"]["allowed"] == {"worse": 0.02, "better": 0.02} and "warning" not in out["rebench"]


@pytest.mark.parametrize("change", [-0.021, 0.021])
def test_vision_as_a_checker_keeps_the_normal_tolerance(change: float, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                        capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "es", change=change)
    assert code == 7 and len(out["rebench"]["drift"]) == 1
    assert out["rebench"]["allowed"] == {"worse": 0.02, "better": 0.02}
    assert out["rebench"]["vision_versions"] == {"claimed": CLAIMED_VISION, "here": OTHER_VISION}


@pytest.mark.parametrize("change", [-0.011, 0.011])
def test_a_set_without_vision_keeps_its_tolerance_whatever_the_versions_say(change: float, tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch,
                                                                            capsys: pytest.CaptureFixture[str]):
    """``engine_versions`` names every engine the bench tried, so the German pack's names Vision too."""
    assert "vision" in json.loads((REAL_PACKS / "de" / "manifest.json").read_text(encoding="utf-8"))["bench"][
        "engine_versions"]
    code, out = _rebench(tmp_path, monkeypatch, capsys, "de", change=change)
    assert code == 7 and len(out["rebench"]["drift"]) == 1
    assert out["rebench"]["allowed"] == {"worse": 0.01, "better": 0.01} and "vision_versions" not in out["rebench"]


def test_the_allowance_never_softens_a_floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                             capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", floor_miss=0.001)
    assert code == 6 and len(out["rebench"]["floors"]) == 1 and out["rebench"]["allowed"]["worse"] == 0.04


def test_the_allowance_never_covers_a_figure_that_was_not_measured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                   capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", change=None)
    assert code == 7 and out["rebench"]["allowed"] == {"worse": 0.04, "better": None}
    assert out["rebench"]["drift"] == ["words small: claimed 0.9, not measured"]


@pytest.mark.parametrize(("claimed", "here", "where"), [
    (None, OTHER_VISION, "in the pack's claims"), (CLAIMED_VISION, None, "here"),
    (CLAIMED_VISION, "unavailable", "here"),
    ("unavailable", None, "here and in the pack's claims")])
def test_an_unknown_vision_version_gets_the_normal_tolerance_and_a_word(claimed: str | None, here: str | None,
                                                                        where: str, tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch,
                                                                        capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", change=-0.021, claimed=claimed, here=here)
    assert code == 7 and out["rebench"]["allowed"] == {"worse": 0.02, "better": 0.02}
    assert out["rebench"]["warning"] == (f"Vision's version isn't known {where}, so the normal tolerance of 0.02 "
                                         "applies")


def test_a_linux_claim_is_compared_like_any_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", key=LINUX, change=-0.011)
    assert code == 7 and out["rebench"]["allowed"] == {"worse": 0.01, "better": 0.01}
    assert out["rebench"]["drift"] == ["words small: claimed 0.9, measured 0.8890 (tolerance 0.01)"]


# --- the pages an average hides

def test_a_page_that_fell_is_named_and_fails_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]):
    pages = {"prose-0-small": (0.95, 0.88), "microprint-0-small": (0.481, 0.212), "form-0-small": (0.9, 0.85),
             "prose-1-small": (0.7, 0.9)}
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", change=-0.021, pages=pages)
    assert code == 0 and out["ok"], out["problems"]
    assert out["rebench"]["pages_down"] == [
        {"page": "microprint-0-small", "metric": "words", "bench": 0.481, "measured": 0.212},
        {"page": "prose-0-small", "metric": "words", "bench": 0.95, "measured": 0.88}]


def test_a_thai_page_is_compared_by_its_trigrams(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]):
    _code, out = _rebench(tmp_path, monkeypatch, capsys, "th", pages={"microprint-0-small": (0.506, 0.283)})
    assert out["rebench"]["pages_down"] == [
        {"page": "microprint-0-small", "metric": "trigrams", "bench": 0.506, "measured": 0.283}]


@pytest.mark.parametrize("case", [{"bench_file": False}, {"corpus": "public-v1@" + "ab" * 32}, {"kit": "1.0"}])
def test_pages_with_nothing_to_compare_say_so_in_one_line(case: dict[str, Any], tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", here=CLAIMED_VISION,
                         pages={"microprint-0-small": (0.481, 0.212)}, **case)
    assert code == 0 and out["rebench"]["pages_down"] == []
    assert out["rebench"]["warning"] == ("the pages weren't compared one by one: bench.json has no result of this "
                                         f"reader set for {MAC} from this kit and this corpus")


@pytest.mark.parametrize(("gone", "alone"), [
    ((ABSENT, 0.212), "1 measured here but not in bench.json"),
    ((None, 0.212), "1 measured here but not in bench.json"),
    ((0.481, ABSENT), "1 in bench.json but not measured here"),
    ((0.481, None), "1 in bench.json but not measured here"),
    ((None, None), None)])
def test_a_page_with_a_figure_on_one_side_only_is_counted(gone: tuple[float | None, float | None], alone: str | None,
                                                          tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]):
    code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", here=CLAIMED_VISION,
                         pages={"microprint-0-small": gone, "prose-0-small": (0.95, 0.88)})
    assert code == 0 and [p["page"] for p in out["rebench"]["pages_down"]] == ["prose-0-small"]
    assert out["rebench"].get("warning") == (
        alone and f"not every page could be compared, so pages_down may miss one: {alone}")


def test_a_bench_without_its_pages_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]):
    _code, out = _rebench(tmp_path, monkeypatch, capsys, "vi", here=CLAIMED_VISION, pages={
        "microprint-0-small": (ABSENT, 0.212), "prose-0-small": (ABSENT, 0.88), "form-0-small": (0.9, ABSENT)})
    assert out["rebench"]["pages_down"] == []
    assert out["rebench"]["warning"].endswith("may miss one: 2 measured here but not in bench.json, 1 in bench.json "
                                              "but not measured here")


@pytest.mark.parametrize("pack", sorted(p.parent.name for p in REAL_PACKS.glob("*/manifest.json")))
def test_every_claimed_set_is_found_in_the_packs_own_bench(pack: str):
    """Readers that lose a tenth on every page: each page is named with the claimed set's own figure."""
    raw = json.loads((REAL_PACKS / pack / "manifest.json").read_text(encoding="utf-8"))
    ref = C.corpus_ref(C.load(REAL_PACKS / pack / C.CORPUS_FILE))
    bench = json.loads((REAL_PACKS / pack / "bench.json").read_text(encoding="utf-8"))
    base = None if raw.get("base") else M.parse((REAL_PACKS / "en" / "manifest.json").read_bytes())
    manifest = M.parse((REAL_PACKS / pack / "manifest.json").read_bytes(), base=base)
    for key in raw["bench"]["platforms"]:
        readers = B.reader_set_json(manifest.readers_for(key))
        (claimed,) = [s for s in bench["platforms"][key]["sets"] if s["reader_set"] == readers]
        metric = claimed["primary_metric"]
        now = [{**p, metric: p[metric] - 0.1} for p in claimed["pages"]]
        down, note = V._pages_down(REAL_PACKS / pack, raw, key, ref, {"primary_metric": metric, "pages": now})
        assert note is None and now
        assert {d["page"]: d["bench"] for d in down} == {p["page"]: round(p[metric], 4) for p in claimed["pages"]}
