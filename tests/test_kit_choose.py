"""kit/choose.py and kit/bench.py: the maximin-v2 choice, the manifest it writes, the candidates and
the bench through ``pipeline.read_pages``, and every kit command end to end on a fake-engine pack.

Fake engines (``fixtures.build.FakeEngine``) are registered for each test; the reads are made up.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from fixtures import build
from pdfintake import platforms
from pdfintake.errors import PdfIntakeError, UsageError
from pdfintake.kit import bench as B
from pdfintake.kit import choose as CH
from pdfintake.kit import cli
from pdfintake.kit import render as R
from pdfintake.kit import report as RP
from pdfintake.kit import verify as V
from pdfintake.langpacks import manifest as M
from pdfintake.types import OsdResult
from pdfintake.ocr import fills, pipeline, textfix
from test_kit_cli import steps_in
from test_kit_render import (
    FONT2_URL,
    FONT_URL,
    PROOFREADER,
    TEXT,
    corpus_for,
    fake_pack,
    font_files,
    register_fake,
    scan_raw,
    scan_web,
)
from test_kit_rules import _bench_file, _hu_set, _hu_tess, write_canary_env

FIXTURE_PACKS = Path(__file__).resolve().parent / "fixtures" / "packs"
REAL_PACKS = Path(__file__).resolve().parents[1] / "packs"
CONDS = ("clean", "scan", "small")
KEY = platforms.current().key


def S(index: int, scores=(0.9, 0.9, 0.9), *, engines: int = 1, secs: float = 1.0, must: dict | None = None,
      ok: bool = True, rs: dict | None = None) -> dict[str, Any]:
    return {"index": index, "ok": ok, "engines": engines, "seconds_per_page": secs, "primary_metric": "words",
            "metrics": {"words": dict(zip(CONDS, scores)), "digits": dict(zip(CONDS, (1.0, 0.9, 0.8)))},
            "must": must or {}, "worst_page": min(scores), "reader_set": rs or {"set": index}}


def MS(name: str = "acute", floor: float = 0.8) -> M.MustSurvive:
    return M.MustSurvive(name, "é", "word", floor)


# --------------------------------------------------------------------------- maximin-v2

def test_maximin_takes_the_best_worst_condition():
    r = B.BenchResult(KEY, {}, [S(0, (0.99, 0.70, 0.95)), S(1, (0.90, 0.88, 0.89)), S(2, (0.80, 0.80, 0.80))])
    sel = CH.choose(r, [])
    assert (sel.chosen, sel.runner_up, sel.margin, sel.policy) == (1, 2, 0.08, "maximin-v2")


def test_ties_go_to_digits_then_fewer_engines_then_speed_then_order():
    three = S(3, (0.947,) * 3, engines=1, secs=1.0)
    three["metrics"]["digits"] = {"clean": 0.5, "scan": 0.5, "small": 0.5}      # reads differently from set 2
    r = B.BenchResult(KEY, {}, [S(0, (0.95,) * 3, engines=2, secs=0.5), S(1, (0.948,) * 3, engines=1, secs=2.0),
                                S(2, (0.947,) * 3, engines=1, secs=1.0), three])
    sel = CH.choose(r, [])
    # Equal digits (0.8 worst) among 0, 1 and 2: fewer engines, then speed. Set 3, as fast, reads
    # digits worse (0.5), so it comes after set 1 under maximin-v2 (maximin-v1 put it next).
    assert sel.chosen == 2 and sel.runner_up == 1 and sel.margin == -0.001
    # Sets 0 and 1 scored higher and lost on the tie-break: the selection says so, and on what.
    assert sel.ahead == [0, 1] and sel.chosen_score == 0.947
    assert [(x["index"], x["decided_by"]) for x in sel.tie_break["lost"]] == [(0, "engines"), (1, "speed")]
    assert sel.tie_break["chosen"]["digits"] == 0.8 and sel.tie_break["chosen"]["digits_cond"] == "small"
    assert CH.choose(B.BenchResult(KEY, {}, [S(0, (0.95,) * 3, engines=2), S(1, (0.94,) * 3)]), []).chosen == 0


def _pages(words: float) -> list[dict[str, Any]]:
    return [{"page": "prose-0-clean", "cond": "clean", "words": words, "trigrams": None, "digits": 1.0,
             "must": {}, "seconds": 1.0}]


def test_the_runner_up_reads_differently_from_the_chosen_set():
    """es set 0 and set 29 were two copies of RapidOCR alone, the same to four decimals: neither is
    the other's runner-up, and the margin between them said nothing (kit trial es, re-run R3)."""
    twin = S(29, (0.9454,) * 3, secs=2.10)
    twin["pages"] = _pages(0.9454)
    first = S(0, (0.9454,) * 3, secs=2.13)
    first["pages"] = [{**_pages(0.9454)[0], "seconds": 7.0}]            # seconds don't make a set read differently
    other = S(52, (0.9461,) * 3, engines=2, secs=2.5)
    third = S(8, (0.90,) * 3, secs=1.0)
    sel = CH.choose(B.BenchResult(KEY, {}, [first, other, third, twin]), [])
    assert sel.chosen == 29 and sel.runner_up == 52 and sel.margin == round(0.9454 - 0.9461, 4) < 0
    assert sel.ahead == [52] and sel.runner_up_score == 0.9461
    # Nothing else reads differently: no runner-up, margin 0.
    alone = CH.choose(B.BenchResult(KEY, {}, [first, twin]), [])
    assert alone.chosen == 29 and alone.runner_up is None and alone.margin == 0.0
    # A twin that read one page differently is a distinct reader.
    near = S(30, (0.9454,) * 3, secs=2.2)
    near["pages"] = _pages(0.9453)
    assert CH.choose(B.BenchResult(KEY, {}, [first, twin, near]), []).runner_up == 30


def test_the_runner_up_follows_the_policys_order_not_the_score():
    """kit trial it: a set scoring higher than the chosen one but with more engines lost the tie; the
    runner-up is the set the policy would have taken next, and ``ahead`` names the higher scorer."""
    chosen = S(29, (0.9361,) * 3, secs=9.9)
    higher = S(43, (0.9377,) * 3, engines=3, secs=12.0)
    two = S(52, (0.9343,) * 3, engines=2, secs=5.0)
    sel = CH.choose(B.BenchResult(KEY, {}, [chosen, higher, two]), [])
    assert (sel.chosen, sel.runner_up, sel.ahead) == (29, 52, [43])
    assert sel.margin == round(0.9361 - 0.9343, 4)


def test_a_floor_drops_a_set_and_no_survivor_is_exit_6():
    must = [MS()]
    r = B.BenchResult(KEY, {}, [S(0, (0.99,) * 3, must={"acute": {"clean": 0.9, "scan": 0.7, "small": None}}),
                                S(1, (0.90,) * 3, must={"acute": {"clean": 0.9, "scan": 0.85, "small": 0.8}}),
                                S(2, (1.0,) * 3, ok=False)])
    assert CH.choose(r, must).chosen == 1
    with pytest.raises(CH.FloorFailed) as exc:
        CH.choose(B.BenchResult(KEY, {}, [r.sets[0]]), must)
    assert exc.value.exit_code == 6


def _rs(lang: str, rule: str = "single") -> dict[str, Any]:
    return {"engines": [{"id": "tesseract", "engine": "tesseract", "role": "reader", "params": {"lang": lang, "psm": 3},
                         "models": []}], "pick": {"rule": rule, "version": 1, "params": {}}, "fallback": "none"}


def test_exit_6_names_the_closest_sets_and_where_each_misses():
    """kit trial pl, item 8: the error listed the eight lowest failures (English-model sets at 0.000
    on clean pages) while the sets that came closest failed only on small pages, by 0.02."""
    must = [M.MustSurvive("ogonek", "ąę", "word", 0.9)]
    eng = [S(i, (0.5,) * 3, must={"ogonek": {"clean": 0.0, "scan": 0.0, "small": 0.0}}, rs=_rs("eng")) for i in (1, 2)]
    pol = S(8, (0.97, 0.97, 0.86), must={"ogonek": {"clean": 0.999, "scan": 0.991, "small": 0.8817}}, rs=_rs("pol"))
    pol_twin = dict(pol, index=9)
    pair = S(44, (0.97, 0.96, 0.88), engines=2, rs=_rs("pol", "corroborated_trigrams"),
             must={"ogonek": {"clean": 0.9965, "scan": 0.9641, "small": 0.8836}})
    two_misses = S(15, (0.92, 0.93, 0.84), rs=_rs("pol"), must={"ogonek": {"clean": 0.95, "scan": 0.89, "small": 0.89}})
    r = B.BenchResult(KEY, {}, [*eng, pol, pol_twin, pair, two_misses, S(3, ok=False)])
    with pytest.raises(CH.FloorFailed) as exc:
        CH.choose(r, must)
    closest = exc.value.detail["closest"]
    assert [c["index"] for c in closest] == [15, 44, 8]          # largest shortfall 0.011, then 0.0164, 0.0183
    assert closest[0]["misses"] == [{"name": "ogonek", "cond": "scan", "value": 0.89, "floor": 0.9},
                                    {"name": "ogonek", "cond": "small", "value": 0.89, "floor": 0.9}]
    assert closest[2]["reads_alike"] == [9] and closest[2]["reader_set"] == "tesseract[pol]"
    assert closest[1]["pick"] == "corroborated_trigrams"
    msg = exc.value.message
    assert "set 44 (tesseract[pol], corroborated_trigrams): ogonek small 0.8836 < 0.9" in msg
    assert "sets 9 read the same" in msg and "set 1 " not in msg and "clean 0.000" not in msg
    assert exc.value.detail["problems"][0].startswith("set 15 (tesseract[pol], single): ogonek scan 0.8900 < 0.9")
    with pytest.raises(CH.FloorFailed) as none:
        CH.choose(B.BenchResult(KEY, {}, [S(0, ok=False)]), must)
    assert "no set ran" in none.value.message and none.value.detail["closest"] == []


def test_an_override_needs_a_reason_and_a_floor():
    must = [MS()]
    r = B.BenchResult(KEY, {}, [S(0, (0.99,) * 3), S(1, (0.90,) * 3),
                                S(2, (0.95,) * 3, must={"acute": {"clean": 0.1, "scan": 0.1, "small": 0.1}})])
    with pytest.raises(UsageError):
        CH.choose(r, must, override=1)
    sel = CH.choose(r, must, override=1, override_reason="Faster on long documents.")
    assert sel.chosen == 1 and sel.override_reason == "Faster on long documents." and sel.margin < 0
    with pytest.raises(CH.FloorFailed):
        CH.choose(r, must, override=2, override_reason="x")


def _hu_raw() -> dict[str, Any]:
    return json.loads((FIXTURE_PACKS / "hu" / "manifest.json").read_text(encoding="utf-8"))


def test_write_manifest_puts_a_mac_only_set_under_its_platform():
    raw = _hu_raw()
    tess_set = raw["readers"]["default"]
    vision_set = {"engines": [{"id": "vision", "engine": "vision", "role": "reader",
                               "params": {"languages": ["hu-HU"], "revision": 3, "level": "accurate",
                                          "language_correction": True}, "models": []},
                              tess_set["engines"][0]],
                  "pick": {"rule": "corroborated_trigrams", "version": 1,
                           "params": {"script": "Latin", "tie_order": ["vision", "tesseract"], "corroborators": []}},
                  "fallback": "none"}
    results = {"linux-x86_64": B.BenchResult("linux-x86_64", {"tesseract": "5.5.3"}, [S(0, rs=tess_set)]),
               "darwin-arm64": B.BenchResult("darwin-arm64", {"vision": "rev3"}, [S(0, rs=tess_set),
                                                                                   S(1, (0.97,) * 3, rs=vision_set)])}
    sels = {p: CH.choose(r, []) for p, r in results.items()}
    out = CH.write_manifest(raw, results, sels, corpus="public-v1@" + "ab" * 32)
    assert out["readers"]["default"] == tess_set and out["readers"]["darwin-arm64"] == vision_set
    claim = out["bench"]["platforms"]["darwin-arm64"]
    assert claim["metrics"]["words"] == [0.97, 0.97, 0.97] and claim["selection"] == {"policy": "maximin-v2", "margin": 0.07}
    assert out["bench"]["engine_versions"] == {"tesseract": "5.5.3", "vision": "rev3"}
    base = M.parse((FIXTURE_PACKS / "en" / "manifest.json").read_bytes())
    assert M.check(out, base=base) == []


# --------------------------------------------------------------------------- candidates and the bench

def test_candidates_combine_every_engine_and_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    packs, _work, _web = fake_pack(tmp_path, monkeypatch, second=True)
    m, raw, _ = B.load_manifest(packs, "en")
    jsons = B.candidate_jsons(m, KEY, None)
    assert jsons[0] == B.reader_set_json(m.readers_for(KEY))
    rules = {s["pick"]["rule"] for s in jsons}
    assert rules == {"single", "primary_with_floor", "corroborated_trigrams"}
    assert len({json.dumps(s, sort_keys=True) for s in jsons}) == len(jsons)
    sets = B.candidates(m, KEY)
    assert len(sets) == len(jsons)
    assert any(len(s.engines) == 2 and s.pick.rule == "corroborated_trigrams" for s in sets)


def test_bench_reads_through_the_pipeline_and_scores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=TEXT.split(". ")[:30])
    m, raw, _ = B.load_manifest(packs, "en")
    pack = B.installed_pack(m, B.files_dir(work, "en"), work / "en" / "pack")
    c = corpus_for(pages={"prose": 1, "form": 1, "microprint": 0, "mixed_script": 0})
    (tmp_path / "f").mkdir()
    pages = R.render_pages(c, font_files(tmp_path / "f"), tmp_path / "pages", texts={c.texts[0].sha256: TEXT})
    calls: list[int] = []
    from pdfintake.ocr import pipeline

    real = pipeline.read_pages

    def spy(*a: Any, **k: Any) -> Any:
        calls.append(len(a[0]))
        assert k["signals"] is None
        return real(*a, **k)

    monkeypatch.setattr(pipeline, "read_pages", spy)
    result = B.bench(pages, pack, pack, KEY, B.candidates(m, KEY))
    assert calls == [len(pages)] * len(result.sets)
    s = result.sets[0]
    assert s["ok"] and set(s["metrics"]["words"]) == set(CONDS) and 0.0 <= s["worst_page"] <= 1.0
    assert len(s["pages"]) == len(pages) and result.engine_versions["fake"] == "1.0"
    assert json.loads(json.dumps(B.result_json(result)))["platform"] == KEY


def test_mixed_script_sweep_writes_only_numbers(tmp_path: Path):
    (tmp_path / "f").mkdir()
    c = corpus_for(pages={"prose": 1, "form": 0, "microprint": 0, "mixed_script": 1})
    pages = R.render_pages(c, font_files(tmp_path / "f", thai=True), tmp_path / "pages",
                           texts={c.texts[0].sha256: TEXT})

    class Osd:
        def detect(self, image: Any, dpi: float) -> OsdResult:
            return OsdResult("Thai", 9.0, 0, 5.0)

    reads = []
    for p in pages:
        low = p.kind == "mixed_script"
        reads.append(build.engine_read("eng", ["some line", "another line"], conf=0.3 if low else 0.97))
    out = B.mixed_script_sweep(pages, None, platform_key=KEY, osd=Osd(), eng_reads=reads,  # type: ignore[arg-type]
                               corpus_ref="test-v1@" + "ab" * 32)
    assert out["pages"] == {"mixed": 3, "latin": 3, "not_counted": 0, "mixed_by_script": {"Thai": 3}}
    assert out["best"] is not None and out["best"]["recall"] == 1.0 and out["best"]["false_positive_rate"] == 0.0
    # The string calibration.json carries; the loader's pattern accepts it.
    from pdfintake.ocr.langplan import _MEASURED_RE

    assert out.pop("measured") == f"kit {B.KIT_VERSION} test-v1@" + "ab" * 32
    assert _MEASURED_RE.fullmatch(f"kit {B.KIT_VERSION} test-v1@" + "ab" * 32)

    def numbers(v: Any) -> bool:
        if isinstance(v, dict):
            return all(isinstance(k, str) and numbers(x) for k, x in v.items())
        if isinstance(v, list):
            return all(numbers(x) for x in v)
        return v is None or isinstance(v, (int, float))

    assert numbers(out)
    # A non-Latin page that isn't a mixed-script page (a Thai pack's prose) is neither a positive nor
    # a negative: the trigger exists for non-Latin lines on Latin pages (decided 2026-11-05).
    import dataclasses

    thai = next(p for p in pages if p.kind == "mixed_script")
    as_prose = [dataclasses.replace(p, kind="prose") if p.kind == "mixed_script" else p for p in pages]
    out2 = B.mixed_script_sweep(as_prose, None, platform_key=KEY, osd=Osd(), eng_reads=reads)  # type: ignore[arg-type]
    assert out2["pages"] == {"mixed": 0, "latin": 3, "not_counted": 3, "mixed_by_script": {}} and "measured" not in out2
    assert all(g["recall"] is None for g in out2["grid"]) and thai.kind == "mixed_script"


# --------------------------------------------------------------------------- every command, end to end

def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_every_kit_command_on_a_fake_engine_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]):
    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example 4521", "another example line"], second=True)
    write_canary_env(tmp_path)                          # kit wheel compares the canary libraries
    common = ["--packs", str(packs), "--work", str(work), "--json"]
    code, out = _run(capsys, "kit", "corpus", "en", *common, "--wikipedia", "Q1", "--font", FONT_URL,
                     "--font", FONT2_URL, "--pages", "prose=1,form=1,microprint=0,mixed_script=0")
    assert code == 0, out
    code, out = _run(capsys, "kit", "render", "en", *common)
    assert code == 0 and out["pages"] == 6, out
    code, out = _run(capsys, "kit", "candidates", "en", *common)
    assert code == 0 and out["count"] >= 4, out
    # The fake engine's own proposal is the draft's set 0 once the loader fills its defaults: merged.
    assert out["candidates"]["cut"] == 0 and out["candidates"]["total"] == out["count"] + out["candidates"]["merged"]
    assert out["candidates"]["merged"] == 1 and list(out["candidates"]["merged_sets"]) == ["0"]
    code, out = _run(capsys, "kit", "bench", "en", *common, "--offline")
    assert code == 0 and all(s["ok"] for s in out["sets"]), out
    bench = json.loads((packs / "en" / "bench.json").read_text(encoding="utf-8"))
    assert list(bench["platforms"]) == [KEY] and bench["corpus"].startswith("public-v1@")
    code, out = _run(capsys, "kit", "choose", "en", *common)
    assert code == 0 and KEY in out["selections"], out
    manifest = json.loads((packs / "en" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["bench"]["platforms"][KEY]["selection"]["policy"] == "maximin-v2"
    assert manifest["bench"]["corpus"] == bench["corpus"]
    code, out = _run(capsys, "kit", "wheel", "en", *common, "--offline", "--must-find", "example", "--must-find", "4521")
    assert code == 0, out
    assert out["canary"]["must_find"] == ["example", "4521"] and all(r["ok"] for r in out["canary_reads"])
    assert Path(out["wheel"]).name == "pdfintake_data_en-1.0.0-py3-none-any.whl"
    wheel = out
    code, out = _run(capsys, "kit", "verify", "en", *common)
    assert code == 0 and out["ok"], out
    assert out["checks"]["manifest"] == "ok" and out["checks"]["layer"] == "ok" and out["checks"]["wheel"] == "ok"
    # The real re-bench, as CI runs it: it re-renders with the kit's seed and matches the claim.
    code, out = _run(capsys, "kit", "verify", "en", *common, "--rebench")
    assert code == 0 and out["ok"], out
    assert out["rebench"]["drift"] == [] and out["rebench"]["floors"] == [] and out["rebench"]["claimed"]
    # Re-running choose after wheel keeps the canary (the reader sets didn't change).
    code, out = _run(capsys, "kit", "choose", "en", *common)
    assert code == 0 and out["canary"] == "kept", out
    code, out = _run(capsys, "kit", "verify", "en", *common)
    assert code == 0 and out["ok"], out
    code, out = _run(capsys, "kit", "report", "en", *common)
    assert code == 0 and "maximin-v2" in out["body"] and "packs/en/**" in out["body"]
    # the index tool takes the built wheel
    from test_kit_verify import load_build_index

    bi = load_build_index()
    index = tmp_path / "index.json"
    dist = work / "en" / "dist"
    assert bi.main(["--packs", str(packs), "--index", str(index), "--wheels", str(dist)]) == 0
    assert bi.main(["--packs", str(packs), "--index", str(index), "--wheels", str(dist), "--check"]) == 0
    entry = json.loads(index.read_text(encoding="utf-8"))["packs"][0]
    assert entry["dist"]["sha256"] == wheel["sha256"] and entry["dist"]["kind"] == "installed"


def test_choose_without_a_bench_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    packs = tmp_path / "packs"
    shutil.copytree(FIXTURE_PACKS, packs)
    code, out = _run(capsys, "kit", "choose", "th", "--packs", str(packs))
    assert code == 2 and out["error"]["code"] == "kit_no_bench"


def test_rebench_drift_is_exit_7(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example 4521", "another example line"])
    write_canary_env(tmp_path)                          # kit wheel compares the canary libraries
    common = ["--packs", str(packs), "--work", str(work), "--json"]
    for argv in (["corpus", "en", *common, "--wikipedia", "Q1", "--font", FONT_URL, "--font", FONT2_URL,
                  "--pages", "prose=1,form=1,microprint=0,mixed_script=0"],
                 ["render", "en", *common], ["bench", "en", *common, "--offline", "--current-only"],
                 ["choose", "en", *common],
                 ["wheel", "en", *common, "--offline", "--must-find", "example", "--must-find", "4521"]):
        code, out = _run(capsys, "kit", *argv)
        assert code == 0, out
    mfile = packs / "en" / "manifest.json"
    raw = json.loads(mfile.read_text(encoding="utf-8"))
    claim = raw["bench"]["platforms"][KEY]["metrics"]
    name = sorted(claim)[0]
    claim[name] = [round(v - 0.5 if v >= 0.5 else v + 0.5, 4) for v in claim[name]]
    mfile.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
    code, out = _run(capsys, "kit", "verify", "en", *common, "--rebench")
    assert code == 7 and not out["ok"], out
    assert len(out["rebench"]["drift"]) == 3 and all(d.startswith(f"{name} ") for d in out["rebench"]["drift"])
    assert out["rebench"]["floors"] == []


def test_rechoose_drops_the_canary_only_when_the_readers_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                capsys: pytest.CaptureFixture[str]):
    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example 4521", "another example line"])
    write_canary_env(tmp_path)                          # kit wheel compares the canary libraries
    shutil.copyfile(packs / "en" / "manifest.json", packs / "en" / "manifest.draft.json")    # as kit init leaves it
    common = ["--packs", str(packs), "--work", str(work), "--json"]
    for argv in (["corpus", "en", *common, "--wikipedia", "Q1", "--font", FONT_URL, "--font", FONT2_URL,
                  "--pages", "prose=1,form=0,microprint=0,mixed_script=0"],
                 ["render", "en", *common], ["bench", "en", *common, "--offline"], ["choose", "en", *common],
                 ["wheel", "en", *common, "--offline", "--must-find", "example", "--must-find", "4521"]):
        code, out = _run(capsys, "kit", *argv)
        assert code == 0, out
    mfile = packs / "en" / "manifest.json"
    raw = json.loads(mfile.read_text(encoding="utf-8"))
    canary = raw["canary"]
    private = {"pages": 3, "metrics": {"words": [0.9, 0.8, 1.0]}}
    raw["bench"]["private"] = private                                    # as kit private writes it
    mfile.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    code, out = _run(capsys, "kit", "choose", "en", *common)
    assert code == 0 and out["canary"] == "kept" and out["next"] == [], out
    again = json.loads(mfile.read_text(encoding="utf-8"))
    assert again["canary"] == canary and again["bench"]["private"] == private
    code, out = _run(capsys, "kit", "verify", "en", *common)
    assert code == 0 and out["ok"], out
    # The readers in manifest.json differ from what choose picks now: the canary was read with
    # the old ones, so it goes and wheel must run again; the private block stays.
    again["readers"]["default"]["engines"][0]["params"] = {"lang": "en", "psm": 6}
    mfile.write_text(json.dumps(again, indent=2), encoding="utf-8")
    code, out = _run(capsys, "kit", "choose", "en", *common)
    assert code == 0 and out["canary"] == "dropped" and "kit wheel" in out["next"][0], out
    final = json.loads(mfile.read_text(encoding="utf-8"))
    assert "canary" not in final and final["bench"]["private"] == private


def test_the_candidate_ceiling_applies_per_rule_and_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                capsys: pytest.CaptureFixture[str]):
    packs, work, _web = fake_pack(tmp_path, monkeypatch, second=True)
    register_fake(monkeypatch, "fakec")
    register_fake(monkeypatch, "faked")
    m, _raw, _ = B.load_manifest(packs, "en")
    everything, info = B.candidate_sets(m, KEY, None)
    assert info["cut"] == 0 and info["total"] == len(everything) + info["merged"]
    per_rule: dict[str, int] = {}
    for s in everything:
        per_rule[s["pick"]["rule"]] = per_rule.get(s["pick"]["rule"], 0) + 1
    assert set(per_rule) == {"single", "primary_with_floor", "corroborated_trigrams"}
    cap = 3
    assert all(n > cap for n in per_rule.values())                       # every rule is over the ceiling
    monkeypatch.setattr(B, "MAX_SETS_PER_RULE", cap)
    kept, info = B.candidate_sets(m, KEY, None)
    assert kept[0] == everything[0]                                      # the draft's own set stays first
    rules = [s["pick"]["rule"] for s in kept]
    assert set(rules) == set(per_rule)                                   # no rule is crowded out
    assert all(rules[1:].count(r) <= cap for r in per_rule)
    assert info["total"] == len(everything) + info["merged"] and info["kept"] == len(kept)
    assert info["cut"] == len(everything) - len(kept) > 0
    assert info["cut_by_rule"] == {r: n - cap for r, n in per_rule.items()}      # the draft's set counts in its rule
    code, out = _run(capsys, "kit", "candidates", "en", "--packs", str(packs), "--work", str(work))
    assert code == 0 and out["candidates"]["cut"] == info["cut"] and out["count"] == len(kept)
    listed = json.loads((work / "en" / f"candidates-{KEY}.json").read_text(encoding="utf-8"))
    assert listed["candidates"]["cut_by_rule"] == info["cut_by_rule"]


# What the kit proposed for each pack before one could hold several models: how many sets, and a hash of them in
# their order. The numbers of the sets in every committed bench.json follow this order, so a pack whose list moves
# has to be benched again before its line here changes. Vision's languages are made up: they differ by macOS.
PROPOSED = {
    "de": {"darwin-arm64": (53, "9f468eae8388f14d"), "linux-x86_64": (13, "5baa98a792362e2a")},
    "en": {"darwin-arm64": (34, "e6c7d502d6271827"), "linux-x86_64": (7, "7054244ed9197aa1")},
    "es": {"darwin-arm64": (34, "1a33e3af1597015d"), "linux-x86_64": (7, "eb44305c59f2107c")},
    "fr": {"darwin-arm64": (34, "7a85f55085de118e"), "linux-x86_64": (7, "eb44305c59f2107c")},
    "hu": {"darwin-arm64": (11, "165f28c246bc3b83"), "linux-x86_64": (11, "165f28c246bc3b83")},
    "it": {"darwin-arm64": (34, "2138a852c2165221"), "linux-x86_64": (7, "eb44305c59f2107c")},
    "nor": {"darwin-arm64": (53, "f84448eb52f8dad5"), "linux-x86_64": (13, "6905f7ecb9f4ca01")},
    "pl": {"darwin-arm64": (53, "d49ecd4877da94e3"), "linux-x86_64": (13, "fe42bbf52680ffbc")},
    "pt": {"darwin-arm64": (34, "117f958ecc816f96"), "linux-x86_64": (7, "eb44305c59f2107c")},
    "sv": {"darwin-arm64": (13, "361c7f150a6f2ad2"), "linux-x86_64": (13, "361c7f150a6f2ad2")},
    "th": {"darwin-arm64": (71, "79694ed6efee1493"), "linux-x86_64": (23, "a8c205b1600ddf06")},
    "vi": {"darwin-arm64": (53, "af88667e0dd74a76"), "linux-x86_64": (13, "2112e4477ebf2217")},
}
VISION_TAGS = ("en-US", "fr-FR", "it-IT", "de-DE", "es-ES", "pt-BR", "pl-PL", "th-TH", "vi-VT")


def _vision_reads(monkeypatch: pytest.MonkeyPatch, tags: tuple[str, ...]) -> None:
    from pdfintake.ocr.engines import vision

    monkeypatch.setattr(vision, "_on_darwin", lambda: True)
    monkeypatch.setattr(vision, "supported_languages", lambda revision, level: tags)


@pytest.mark.parametrize("pack", sorted(PROPOSED))
def test_a_shipped_pack_is_still_proposed_the_same_sets_in_the_same_order(pack: str, monkeypatch: pytest.MonkeyPatch):
    _vision_reads(monkeypatch, VISION_TAGS)
    _m, raw, _ = B.load_manifest(REAL_PACKS, pack, draft=False)
    base = B.base_manifest(REAL_PACKS, pack)
    # A draft with a set of its own that the kit never proposes, so nothing is merged into it: the list then
    # doesn't change with the readers a later bench picks.
    at = "" if pack == "en" else "en:"
    own = {"engines": [{"id": "own", "engine": "tesseract", "role": "reader", "params": {"lang": "eng", "psm": 6},
                        "models": [f"{at}eng"]},
                       {"id": "rapidocr", "engine": "rapidocr", "role": "checker",      # a pack's repair can name it
                        "params": {"rec": f"{at}rapid-rec-latin"},
                        "models": [f"{at}rapid-det", f"{at}rapid-cls", f"{at}rapid-rec-latin"]}],
           "pick": {"rule": "single", "version": 1, "params": {"reader": "own"}}, "fallback": "none"}
    plain = {**raw, "readers": {"default": own}}
    found = {}
    for key in ("darwin-arm64", "linux-x86_64", "linux-aarch64", "win-amd64"):
        sets, info = B.candidate_sets(M.parse(json.dumps(plain).encode("utf-8"), base=base), key, base, raw=plain)
        assert info["cut"] == info["merged"] == 0 and sets[0]["engines"][0]["id"] == "own"
        found[key] = (len(sets) - 1, hashlib.sha256(json.dumps(sets[1:], sort_keys=True).encode("utf-8")).hexdigest()[:16])
        # With the pack's own readers: those first, then the same list without the set that equals them.
        shipped, info = B.candidate_sets(M.parse(json.dumps(raw).encode("utf-8"), base=base), key, base, raw=raw)
        same = info["merged_sets"].get("0", [])
        assert shipped[1:] == [s for i, s in enumerate(sets) if i and i not in same and s != shipped[0]]
    assert found.pop("linux-aarch64") == found.pop("win-amd64") == found["linux-x86_64"]
    assert found == PROPOSED[pack]


def test_no_set_of_a_pack_with_three_models_is_cut(monkeypatch: pytest.MonkeyPatch):
    """Three Tesseract models are tried alone and joined in three orders, which makes the longest list so far. With
    a lower ceiling the last sets of a rule would go unread, and the best order could be among them."""
    _vision_reads(monkeypatch, ("en-US",))
    _m, raw, _ = B.load_manifest(REAL_PACKS, "de", draft=False)
    base = B.base_manifest(REAL_PACKS, "de")
    names = ["nor", "dan", "swe"]
    [deu] = [m for m in raw["models"] if m["key"] == "deu"]
    raw["models"] = [{**deu, "key": n, "file": f"{n}.traineddata", "source": deu["source"].replace("deu", n)} for n in names]
    raw["languages"] = [{"tag": t, "iso639_3": n, "role": "primary"} for t, n in zip(("no", "da", "sv"), names)]
    tess = {"id": "tesseract", "engine": "tesseract", "role": "reader", "params": {"lang": "+".join(names), "psm": 3},
            "models": names}
    raw["readers"] = {"default": {"engines": [tess], "fallback": "none",
                                  "pick": {"rule": "single", "version": 1, "params": {"reader": "tesseract"}}}}
    m = M.parse(json.dumps(raw).encode("utf-8"), base=base)
    for key, proposed in (("darwin-arm64", 148), ("linux-x86_64", 43)):
        sets, info = B.candidate_sets(m, key, base, raw=raw)
        assert info["cut_by_rule"] == {} and len(sets) == proposed, key
        langs = {u["params"]["lang"] for s in sets for u in s["engines"] if u["engine"] == "tesseract"}
        assert langs == {"eng", *names, "nor+dan+swe", "dan+nor+swe", "swe+nor+dan"}


def test_a_failed_set_keeps_only_its_error_code_in_bench_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pdfintake.errors import PackError
    from pdfintake.ocr import pipeline

    packs, work, _web = fake_pack(tmp_path, monkeypatch)
    m, _raw, _ = B.load_manifest(packs, "en")
    pack = B.installed_pack(m, B.files_dir(work, "en"), work / "en" / "pack")
    c = corpus_for(pages={"prose": 1, "form": 0, "microprint": 0, "mixed_script": 0})
    (tmp_path / "f").mkdir()
    pages = R.render_pages(c, font_files(tmp_path / "f"), tmp_path / "pages", texts={c.texts[0].sha256: TEXT})

    def broken(*a: Any, **k: Any) -> Any:
        raise PackError("model_hash", "/var/example-cache/pdfintake/models/x.onnx has SHA-256 00")

    monkeypatch.setattr(pipeline, "read_pages", broken)
    result = B.bench(pages, pack, pack, KEY, B.candidates(m, KEY)[:1])
    assert result.sets[0]["ok"] is False and result.sets[0]["error"] == {"code": "model_hash"}
    assert "example-cache" in result.messages[0]
    written = json.dumps(B.result_json(result))
    assert "example-cache" not in written
    assert V._bench_file_problems({"platforms": {KEY: B.result_json(result)}}) == []
    leaky = {"platforms": {KEY: {"sets": [{"error": {"code": "model_hash", "message": "/var/example-cache/x"}}]}}}
    assert V._bench_file_problems(leaky) == [
        "bench.json.platforms.%s.sets[0].error holds more than an error code; bench.json holds numbers only" % KEY]


@pytest.mark.parametrize("command", ["choose", "bench", "report", "internal"])
def test_a_malformed_kit_file_is_one_json_error(command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                capsys: pytest.CaptureFixture[str]):
    packs = tmp_path / "packs"
    shutil.copytree(FIXTURE_PACKS, packs)
    work = tmp_path / "work"
    argv = ["kit", command, "th", "--packs", str(packs), "--work", str(work)]
    if command == "choose":
        (packs / "th" / "bench.json").write_text("{not json", encoding="utf-8")
        want = "kit_bench_invalid"
    elif command == "bench":
        packs2, work, _web = fake_pack(tmp_path / "b", monkeypatch)
        (work / "en").mkdir(parents=True, exist_ok=True)
        (work / "en" / f"candidates-{KEY}.json").write_text("{not json", encoding="utf-8")
        (packs2 / "en" / "corpus.json").write_text("{}", encoding="utf-8")
        pages = work / "en" / "pages"
        pages.mkdir(parents=True)
        (pages / R.PAGES_FILE).write_text(json.dumps({"seed": 0, "pages": []}), encoding="utf-8")
        argv = ["kit", "bench", "en", "--packs", str(packs2), "--work", str(work), "--offline"]
        want = "kit_candidates_invalid"
    elif command == "report":
        (packs / "th" / "corpus.json").write_text("[1, 2", encoding="utf-8")
        want = "invalid_corpus"
    else:
        def boom(args: Any) -> Any:
            raise KeyError("platforms")

        monkeypatch.setitem(cli.COMMANDS, "report", boom)
        argv = ["kit", "report", "th", "--packs", str(packs)]
        want = "kit_internal"
    code = cli.main(argv)
    out = json.loads(capsys.readouterr().out)                            # one JSON object, no traceback
    assert code == 1 and out["ok"] is False and out["error"]["code"] == want, out


def test_a_page_is_read_in_its_own_language(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    packs, _work, _web = fake_pack(tmp_path, monkeypatch)
    m, _raw, _ = B.load_manifest(packs, "en")
    pages = [R.BenchPage(f"p{i}", "clean", "prose", tmp_path / "a.png", "x", 300.0, langs)
             for i, langs in enumerate([("sv",), (), ("da",)])]
    plans = B._plans(pages, m)
    assert [[(c.tag, c.by) for c in p.languages] for p in plans] == [
        [("sv", "forced")], [("en", "forced")], [("da", "forced")]]
    assert [(p.index, p.pack) for p in plans] == [(0, "en"), (1, "en"), (2, "en")]


# --------------------------------------------------------------------------- one language's words

FOUR = ("nb", "nn", "da", "sv")


def _four(index: int, small: dict[str, float], **kw: Any) -> dict[str, Any]:
    """A set that reads each of four languages at its figure in ``small`` in every condition."""
    s = S(index, (round(sum(small.values()) / len(small), 4),) * 3, **kw)
    s["metrics"].update({f"words-{t}": dict.fromkeys(CONDS, v) for t, v in small.items()})
    s["by_language"] = {t: {"microprint": dict.fromkeys(CONDS, 0.5), "must": {}} for t in small}
    return s


def test_one_language_read_badly_drops_a_set_with_the_better_average():
    uneven = _four(0, {"nb": 0.99, "nn": 0.99, "da": 0.99, "sv": 0.90})
    even = _four(1, dict.fromkeys(FOUR, 0.955))
    assert CH.set_score(uneven) > CH.set_score(even) + CH.TIE
    assert CH.choose(B.BenchResult(KEY, {}, [uneven, even]), [], languages=FOUR).chosen == 1
    with pytest.raises(CH.FloorFailed) as exc:
        CH.choose(B.BenchResult(KEY, {}, [uneven]), [], languages=FOUR)
    assert exc.value.exit_code == 6 and "Swedish words 0.9 in small, the bar is 0.95" in exc.value.message
    assert "Danish" not in exc.value.message
    # One condition is enough, and 0.95 itself passes.
    for value, passes in ((0.9499, False), (0.95, True)):
        s = _four(0, dict.fromkeys(FOUR, 0.99))
        s["metrics"]["words-sv"]["small"] = value
        assert (CH._floor_problems(s, [], FOUR) == []) is passes
    assert CH._floor_problems(_four(0, {**dict.fromkeys(FOUR, 0.99), "sv": 0.912}), [], FOUR)[2] == (
        "Swedish words 0.912 in small, the bar is 0.95")


def test_the_new_figures_drop_sets_and_never_rank_them():
    first, second = _four(0, dict.fromkeys(FOUR, 0.96)), _four(1, dict.fromkeys(FOUR, 0.99))
    first["metrics"]["words"], second["metrics"]["words"] = dict.fromkeys(CONDS, 0.98), dict.fromkeys(CONDS, 0.97)
    first["metrics"]["words-second"], second["metrics"]["words-second"] = (dict.fromkeys(CONDS, v) for v in (0.91, 1.0))
    sel = CH.choose(B.BenchResult(KEY, {}, [second, first]), [], languages=FOUR)
    assert (sel.chosen, sel.runner_up, sel.margin) == (0, 1, 0.01)


def test_a_language_without_a_page_stops_the_choice():
    """The manifest says which languages there must be: pages that lack one say nothing about it."""
    three = _four(0, dict.fromkeys(FOUR[:3], 0.99))
    with pytest.raises(CH.FloorFailed, match="Swedish words have no figure.*kit corpus --lang sv") as exc:
        CH.choose(B.BenchResult(KEY, {}, [three]), [], languages=FOUR)
    assert exc.value.exit_code == 6 and "Danish" not in exc.value.message
    # Not even an override goes past it, and kit bench's own check says the same.
    with pytest.raises(CH.FloorFailed):
        CH.choose(B.BenchResult(KEY, {}, [three]), [], languages=FOUR, override=0, override_reason="x")
    assert CH._floor_problems(three, [], FOUR) == [CH.missing_line("sv")] and CH._floor_problems(three, []) == []
    part = _four(0, dict.fromkeys(FOUR, 0.99))
    part["metrics"]["words-da"]["scan"] = None
    assert CH.missing_languages(part, FOUR) == ["da"]


def test_only_primary_languages_get_figures_of_their_own():
    m = M.parse((FIXTURE_PACKS / "en" / "manifest.json").read_bytes())
    import dataclasses

    def tags(*roles: tuple[str, str]) -> tuple[str, ...]:
        return B.primary_languages(dataclasses.replace(m, languages=tuple({"tag": t, "role": r} for t, r in roles)))

    assert tags(("de", "primary"), ("en", "secondary")) == ()
    assert tags(("de", "primary"), ("fr", "primary"), ("en", "secondary")) == ("de", "fr")


LATIN_PAGES = ("--wikipedia", "Q1", "--font", FONT_URL, "--font", FONT2_URL)


def _two_language_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                       capsys: pytest.CaptureFixture[str]) -> tuple[Path, tuple[str, ...]]:
    """A pack for English and German with texts in both and one prose page, which is in English."""
    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example words here"])
    mfile = packs / "en" / "manifest.json"
    raw = json.loads(mfile.read_text(encoding="utf-8"))
    raw["languages"].append({"tag": "de", "iso639_3": "deu", "role": "primary"})
    mfile.write_text(json.dumps(raw), encoding="utf-8")
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    for argv in (("corpus", *common, *LATIN_PAGES, "--pages", "prose=1,form=0,microprint=0,mixed_script=0"),
                 ("corpus", *common, "--lang", "de", "--wikipedia", "Q2"), ("render", *common)):
        code, out = _run(capsys, "kit", *argv)
        assert code == 0, out
    return packs / "en", common


def test_every_command_asks_for_every_primary_language(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]):
    """German is in the manifest and on no page: the bench says so, and neither the choice nor a re-bench passes."""
    pdir, common = _two_language_pack(tmp_path, monkeypatch, capsys)
    code, out = _run(capsys, "kit", "bench", *common, "--offline", "--current-only")
    assert code == 0 and CH.missing_line("de") in out["sets"][0]["below_floor"], out
    assert out["sets"][0]["floors_ok"] is False
    # Whatever else was read, it was read well: the missing language alone stops the choice.
    bench = json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))
    for name in ("words", "words-en"):
        bench["platforms"][KEY]["sets"][0]["metrics"][name] = dict.fromkeys(CONDS, 0.99)
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    before = (pdir / "manifest.json").read_bytes()
    code, out = _run(capsys, "kit", "choose", *common)
    assert code == 6 and out["error"]["problems"] == [CH.missing_line("de")], out
    assert (pdir / "manifest.json").read_bytes() == before
    monkeypatch.setattr(V, "_check_manifest", lambda *a: [])              # it has no canary yet
    code, out = _run(capsys, "kit", "verify", *common, "--rebench")
    assert code == 6 and CH.missing_line("de") in out["rebench"]["floors"], out


def test_the_bench_gives_each_language_and_the_second_script_their_figures(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch):
    import dataclasses

    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example words here", "Ένα παράδειγμα"])
    m, _raw, _ = B.load_manifest(packs, "en")
    m = dataclasses.replace(m, scripts=("Latin", "Greek"),
                            languages=tuple({"tag": t, "iso639_3": t + "x", "role": "primary"} for t in ("de", "fr")))
    assert B.primary_languages(m) == ("de", "fr") and B.second_script(m) == "Greek"
    pack = B.installed_pack(m, B.files_dir(work, "en"), work / "en" / "pack")
    (tmp_path / "f").mkdir()
    c = corpus_for(pages={"prose": 1, "form": 0, "microprint": 0, "mixed_script": 0})
    png = R.render_pages(c, font_files(tmp_path / "f"), tmp_path / "pages", texts={c.texts[0].sha256: TEXT})[0].png
    pages = [R.BenchPage(f"{kind}-{i}-{cond}", cond, kind, png, truth, 300.0, (lang,))  # type: ignore[arg-type]
             for cond in CONDS for i, (kind, lang, truth) in enumerate((
                 ("prose", "de", "example words here"), ("form", "fr", "example words elsewhere here"),
                 ("mixed_script", "de", "example words here\nΈνα παράδειγμα κειμένου")))]
    s = B.bench(pages, pack, pack, KEY, [m.readers_for(KEY)]).sets[0]
    assert s["metrics"]["words-de"] == dict.fromkeys(CONDS, 1.0)
    assert s["metrics"]["words-fr"] == dict.fromkeys(CONDS, 0.75)
    assert s["metrics"]["words-second"] == dict.fromkeys(CONDS, 0.6667) and set(s["by_language"]) == {"de", "fr"}


# --------------------------------------------------------------------------- what the figures were made with

def _hu_pack(tmp_path: Path, **change: Any) -> Path:
    """The hu fixture alone with the base pack, its manifest changed; the pack's folder."""
    packs = tmp_path / "packs"
    if not packs.exists():
        shutil.copytree(FIXTURE_PACKS, packs)
    raw = {**_hu_raw(), **change}
    (packs / "hu" / "manifest.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return packs / "hu"


def _values(p: Any) -> tuple[Any, Any]:
    """Two different values a step's parameter takes. A new kind of parameter needs its two here."""
    if p.choices:
        return p.choices[0], p.choices[-1]
    if p.kind == "use_ref":
        return "tesseract", "rapidocr"
    if p.kind == "char_table":
        return {"ä": ["a"]}, {"ä": ["a", "á"]}
    if p.kind == "str":
        return "ä", "äö"
    if p.kind == "str_list":
        return ["de"], ["de", "fr"]
    if p.kind == "int":
        v = p.default if p.default is not None else int(p.min or 1)
        return v, v + 1 if p.max is None or v < p.max else v - 1
    if p.kind == "float":
        v = p.default if p.default is not None else 0.5
        return v, v / 2
    raise AssertionError(f"no two values for a {p.kind} parameter")


def test_what_a_bench_counted_is_held_against_the_manifest(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Other letters or another unit under the old group's name need a new bench; another floor doesn't."""
    pdir = _hu_pack(tmp_path)
    _bench_file(pdir, [_hu_set(pdir, 0, _hu_tess())])
    argv = ("kit", "choose", "hu", "--packs", str(pdir.parent))
    old = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))["must_survive"]
    group = old[0]
    for change, code in (({}, 0), ({"floor": group["floor"] / 2}, 0), ({"chars": group["chars"][::-1]}, 0),
                         ({"chars": "éáö"}, 2), ({"unit": "char" if group["unit"] != "char" else "word"}, 2)):
        _hu_pack(tmp_path, must_survive=[{**group, **change}, *old[1:]])
        got, out = _run(capsys, *argv)
        assert got == code, (change, out)
        if code:
            assert out["error"]["code"] == "kit_bench_stale"
            assert f"counted other letters than the manifest names now (the must-survive group {group['name']})" in (
                out["error"]["message"])


def test_a_second_script_put_in_place_of_another_needs_a_new_bench():
    m = B.load_manifest(REAL_PACKS, "th")[0]
    steps = B.steps_of(m)
    assert steps["second_script"] == "Latin" and B.counts_difference(steps, m) is None
    greek = {**steps, "second_script": "Greek"}
    assert B.counts_difference(greek, m) == "the second script, Greek then and Latin now"
    assert B.steps_difference(greek, m) is None                     # its normalisers, repairs and fills are the same
    assert B.counts_difference({**steps, "second_script": None}, m) is None        # kit choose has its own words for this
    del greek["second_script"]
    assert B.counts_difference(greek, m) == "the record of them can't be read"


STEPS = [*(("repairs", n, v) for n, v in textfix.REPAIRS), *(("fills", n, v) for n, v in fills.FILLS)]


@pytest.mark.parametrize(("group", "name", "version"), STEPS)
def test_a_changed_setting_makes_choose_refuse(group: str, name: str, version: int, tmp_path: Path,
                                               capsys: pytest.CaptureFixture[str]):
    """Every repair and fill this core has, one setting after the other: a figure made with the old
    setting must not become a claim about the new one."""
    member = (textfix.REPAIRS if group == "repairs" else fills.FILLS)[(name, version)]
    params = {p.name: _values(p)[0] for p in member.PARAMS}
    step = {"name": name, "version": version, "params": params}
    none: dict[str, Any] = {"repairs": [], "fills": []}
    pdir = _hu_pack(tmp_path, **{**none, group: [step]})
    _bench_file(pdir, [_hu_set(pdir, 0, _hu_tess())])
    argv = ("kit", "choose", "hu", "--packs", str(pdir.parent))
    assert _run(capsys, *argv)[0] == 0
    assert len(member.PARAMS) > 0
    for p in member.PARAMS:
        _hu_pack(tmp_path, **{**none, group: [{**step, "params": {**params, p.name: _values(p)[1]}}]})
        for extra in ((), ("--override", f"{KEY}=0", "--override-reason", "Made up.")):
            code, out = _run(capsys, *argv, *extra)
            assert code == 2 and out["error"]["code"] == "kit_bench_stale", (p.name, out)
            assert f"(the settings of {name})" in out["error"]["message"] and KEY in out["error"]["message"]
    # Another version, and none at all.
    pdir = _hu_pack(tmp_path, **{**none, group: [step]})
    bench = json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))
    bench["platforms"][KEY]["steps"][group] = [f"{name} v{version + 90}"]
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    code, out = _run(capsys, *argv)
    assert code == 2 and (f"{name} v{version + 90} only in the bench; {name} v{version} only in the manifest"
                          in out["error"]["message"]), out
    _hu_pack(tmp_path, **none)
    assert _run(capsys, *argv)[0] == 2


@pytest.mark.parametrize("name", sorted(textfix.NORMALIZERS))
def test_a_changed_normaliser_makes_choose_refuse(name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    others = [n for n in sorted(textfix.NORMALIZERS) if n != name]
    pdir = _hu_pack(tmp_path, normalize=[name, *others])
    _bench_file(pdir, [_hu_set(pdir, 0, _hu_tess())])
    argv = ("kit", "choose", "hu", "--packs", str(pdir.parent))
    assert _run(capsys, *argv)[0] == 0
    _hu_pack(tmp_path, normalize=others)
    code, out = _run(capsys, *argv)
    assert code == 2 and out["error"]["code"] == "kit_bench_stale" and f"({name} only in the bench)" in out["error"]["message"]
    _hu_pack(tmp_path, normalize=[*others, name])                     # they run one after the other
    code, out = _run(capsys, *argv)
    assert code == 2 and "(the order of the normalisers)" in out["error"]["message"], out


def test_the_steps_with_settings_are_all_named_when_only_a_setting_changed():
    base = M.parse((FIXTURE_PACKS / "en" / "manifest.json").read_bytes())

    def parsed(min_score: float) -> M.Manifest:
        raw = {**_hu_raw(), "fills": [{"name": "numbers", "version": 2, "params": {"min_score": min_score}},
                                      {"name": "ids", "version": 1}]}
        return M.parse(json.dumps(raw).encode("utf-8"), base=base)

    assert B.steps_difference(B.steps_of(parsed(0.5)), parsed(0.5)) is None
    assert B.steps_difference(B.steps_of(parsed(0.5)), parsed(0.6)) == "the settings of numbers or ids"
    assert B.steps_difference({"fills": "numbers"}, parsed(0.5)) == "the record of them can't be read"


def test_a_bench_that_names_no_steps_can_not_be_chosen_from(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdir = _hu_pack(tmp_path)
    _bench_file(pdir, [_hu_set(pdir, 0, _hu_tess())])
    bench = json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))
    # One platform's figures are of today, another's from before steps were recorded: that one is named.
    old = next(p.key for p in platforms.PLATFORMS if p.key != KEY)
    bench["platforms"][old] = {k: v for k, v in bench["platforms"][KEY].items() if k != "steps"} | {"platform": old}
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    before = (pdir / "manifest.json").read_bytes()
    for extra in ((), ("--override", f"{old}=0", "--override-reason", "Made up.")):
        code, out = _run(capsys, "kit", "choose", "hu", "--packs", str(pdir.parent), *extra)
        assert code == 2 and out["error"]["code"] == "kit_bench_stale", out
        assert f"the {old} bench doesn't say which" in out["error"]["message"]
        assert f"`pdfintake kit bench hu` on {old}" in out["error"]["message"]
    assert (pdir / "manifest.json").read_bytes() == before


def test_a_corpus_changed_after_the_bench_makes_choose_refuse(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    from pdfintake.kit import corpus as C

    pdir = _hu_pack(tmp_path)
    c = corpus_for()
    C.save(c, pdir / C.CORPUS_FILE)
    _bench_file(pdir, [_hu_set(pdir, 0, _hu_tess())])
    bench = json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))
    bench["corpus"] = C.corpus_ref(c)
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    argv = ("kit", "choose", "hu", "--packs", str(pdir.parent))
    assert _run(capsys, *argv)[0] == 0
    C.save(corpus_for(pages={"prose": 2, "form": 1, "microprint": 1, "mixed_script": 1}), pdir / C.CORPUS_FILE)
    for extra in ((), ("--override", f"{KEY}=0", "--override-reason", "Made up.")):
        code, out = _run(capsys, *argv, *extra)
        assert code == 2 and out["error"]["code"] == "kit_bench_stale" and "another corpus" in out["error"]["message"], out


def test_the_steps_are_those_the_bench_started_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]):
    """Somebody edits the manifest while a long bench runs: the figures belong to what was read with."""
    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    common = ["--packs", str(packs), "--work", str(work), "--json"]
    for argv in (["corpus", "en", *common, "--wikipedia", "Q1", "--font", FONT_URL, "--font", FONT2_URL,
                  "--pages", "prose=1,form=0,microprint=0,mixed_script=0"], ["render", "en", *common]):
        assert _run(capsys, "kit", *argv)[0] == 0
    mfile = packs / "en" / "manifest.json"
    started_with = steps_in(packs / "en")
    real = pipeline.read_pages

    def edits(*a: Any, **k: Any) -> Any:
        raw = json.loads(mfile.read_text(encoding="utf-8"))
        raw["fills"] = [{"name": "numbers", "version": 2}]
        mfile.write_text(json.dumps(raw), encoding="utf-8")
        return real(*a, **k)

    monkeypatch.setattr(pipeline, "read_pages", edits)
    code, out = _run(capsys, "kit", "bench", "en", *common, "--offline", "--current-only")
    assert code == 0, out
    bench = json.loads((packs / "en" / "bench.json").read_text(encoding="utf-8"))
    assert steps_in(packs / "en") != started_with
    assert bench["platforms"][KEY]["steps"] == started_with and started_with["fills"] == []
    code, out = _run(capsys, "kit", "choose", "en", *common)
    assert code == 2 and "(numbers v2 only in the manifest)" in out["error"]["message"], out


def test_the_steps_hash_is_of_the_manifest_not_of_its_file(tmp_path: Path):
    """Line ends, the order of the keys and a default written out say nothing about the pages."""
    pdir = _hu_pack(tmp_path, fills=[{"name": "numbers", "version": 2, "params": {"min_score": 0.6}}])
    want = steps_in(pdir)
    assert want["normalize"] == ["nfc"] and want["repairs"] == [] and want["fills"] == ["numbers v2"]

    def backwards(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: backwards(v[k]) for k in reversed(v)}
        return [backwards(x) for x in v] if isinstance(v, list) else v

    default = fills.FILLS[("numbers", 2)].PARAMS.params[0]
    raw = backwards(json.loads((pdir / "manifest.json").read_text(encoding="utf-8")))
    raw["fills"][0]["params"] = {"min_score": 0.6, default.name: default.default}
    text = json.dumps(raw, indent=4, ensure_ascii=True).replace("\n", "\r\n")
    (pdir / "manifest.json").write_bytes(text.encode("utf-8"))
    assert steps_in(pdir) == want
    # The text it is taken over, written out: sorted keys, no spaces, every default filled in.
    whole = ('{"fills":[{"name":"numbers","params":{"min_digits":3,"min_score":0.6},"version":2}],'
             '"normalize":["nfc"],"repairs":[]}')
    assert want["sha256"] == hashlib.sha256(whole.encode("utf-8")).hexdigest()
    # Letters outside ASCII stand in it as they are, in UTF-8: escaped, every such pack's bench would be stale.
    pdir = _hu_pack(tmp_path, fills=[], repairs=[{"name": "diacritic_word", "version": 2, "params": {
        "source": "rapidocr", "table": {"ä": ["a", "á"], "ß": ["ss"]}, "languages": ["de"], "never": "őű",
        "context": ["für"]}}])
    whole = ('{"fills":[],"normalize":["nfc"],"repairs":[{"name":"diacritic_word","params":{"context":["für"],'
             '"languages":["de"],"never":"őű","source":"rapidocr","table":{"ß":["ss"],"ä":["a","á"]}},"version":2}]}')
    assert steps_in(pdir)["sha256"] == hashlib.sha256(whole.encode("utf-8")).hexdigest()


def _benched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
             capsys: pytest.CaptureFixture[str]) -> tuple[Path, tuple[str, ...]]:
    """The fake pack rendered and benched here on one prose page; its folder and the commands' arguments."""
    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    for argv in (("corpus", *common, *LATIN_PAGES, "--pages", "prose=1,form=0,microprint=0,mixed_script=0"),
                 ("render", *common), ("bench", *common, "--offline", "--current-only")):
        code, out = _run(capsys, "kit", *argv)
        assert code == 0, out
    return packs / "en", common


def _more_prose(pdir: Path) -> None:
    from pdfintake.kit import corpus as C

    raw = json.loads((pdir / C.CORPUS_FILE).read_text(encoding="utf-8"))
    raw["pages"]["prose"] += 1
    (pdir / C.CORPUS_FILE).write_text(json.dumps(raw), encoding="utf-8")


def test_a_claim_bench_json_no_longer_covers_makes_choose_refuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str]):
    """Another corpus empties bench.json of the other platforms. Their old claims would stand under the new
    corpus's digest as soon as one platform is benched again."""
    pdir, common = _benched(tmp_path, monkeypatch, capsys)
    other = next(p.key for p in platforms.PLATFORMS if p.supported and p.key != KEY)
    assert _run(capsys, "kit", "bench", *common, "--offline", "--current-only", "--platform", other)[0] == 0
    code, out = _run(capsys, "kit", "choose", *common)
    assert code == 0 and set(out["selections"]) == {KEY, other}, out
    _more_prose(pdir)
    for argv in (("render", *common), ("bench", *common, "--offline", "--current-only")):
        assert _run(capsys, "kit", *argv)[0] == 0
    assert list(json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))["platforms"]) == [KEY]
    before = (pdir / "manifest.json").read_bytes()
    for extra in ((), ("--override", f"{KEY}=0", "--override-reason", "Made up.")):
        code, out = _run(capsys, "kit", "choose", *common, *extra)
        assert code == 2 and out["error"]["code"] == "kit_bench_stale", out
        assert f"the manifest claims figures for {other}, and bench.json has none" in out["error"]["message"]
        assert f"`pdfintake kit bench en` on {other}" in out["error"]["message"]
    assert (pdir / "manifest.json").read_bytes() == before
    _code, out = _run(capsys, "kit", "verify", *common)
    assert not any("bench.json" in p for p in out["problems"])
    # The two ways out it names: bench there too, or claim nothing for it.
    raw = json.loads(before)
    del raw["bench"]["platforms"][other]
    (pdir / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    assert _run(capsys, "kit", "choose", *common)[0] == 0
    (pdir / "manifest.json").write_bytes(before)
    assert _run(capsys, "kit", "bench", *common, "--offline", "--current-only", "--platform", other)[0] == 0
    assert _run(capsys, "kit", "choose", *common)[0] == 0


def test_pages_of_another_corpus_are_not_benched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]):
    pdir, common = _benched(tmp_path, monkeypatch, capsys)
    bench = ("kit", "bench", *common, "--offline", "--current-only")
    before = (pdir / B.BENCH_FILE).read_bytes()
    _more_prose(pdir)
    code, out = _run(capsys, *bench)
    assert code == 2 and out["error"]["code"] == "kit_pages_stale" and "`pdfintake kit render en`" in out["error"]["message"]
    assert (pdir / B.BENCH_FILE).read_bytes() == before
    # A re-bench draws the corpus's pages into the same folder, and says so as `kit render` does.
    monkeypatch.setattr(V, "_check_manifest", lambda *a: [])              # it has no canary yet
    assert _run(capsys, "kit", "verify", *common, "--rebench")[1]["rebench"]["measured"]
    code, out = _run(capsys, *bench)
    assert code == 0 and out["pages"] == 6 and out["warnings"] == [], out
    # A folder from before the pages named their corpus is read, with a word about it.
    (B.pages_dir(Path(common[4]), "en") / B.PAGES_CORPUS_FILE).unlink()
    code, out = _run(capsys, *bench)
    assert code == 0 and "don't say which corpus" in out["warnings"][0], out


def test_the_corpus_is_the_one_the_bench_started_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]):
    pdir, common = _benched(tmp_path, monkeypatch, capsys)
    started_with = json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))["corpus"]
    real = pipeline.read_pages

    def edits(*a: Any, **k: Any) -> Any:
        _more_prose(pdir)
        return real(*a, **k)

    monkeypatch.setattr(pipeline, "read_pages", edits)
    code, out = _run(capsys, "kit", "bench", *common, "--offline", "--current-only")
    assert code == 0, out
    assert json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))["corpus"] == started_with
    code, out = _run(capsys, "kit", "choose", *common)
    assert code == 2 and "another corpus" in out["error"]["message"], out


def test_a_language_made_primary_after_the_bench_makes_choose_refuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                     capsys: pytest.CaptureFixture[str]):
    """The pages may be there; the bench just didn't count them per language. A language without a text needs one."""
    pdir, common = _two_language_pack(tmp_path, monkeypatch, capsys)
    assert _run(capsys, "kit", "bench", *common, "--offline", "--current-only")[0] == 0
    bench = json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))
    for s in bench["platforms"][KEY]["sets"]:                          # as benched while English was the only one
        del s["by_language"], s["metrics"]["words-en"]
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    code, out = _run(capsys, "kit", "choose", *common)
    assert code == 2 and out["error"]["code"] == "kit_bench_stale", out
    assert "before the manifest named English, German among several primary languages" in out["error"]["message"]
    assert "own; run `pdfintake kit bench en` on" in out["error"]["message"]
    raw = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
    raw["languages"].append({"tag": "fr", "iso639_3": "fra", "role": "primary"})
    (pdir / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    code, out = _run(capsys, "kit", "choose", *common)
    assert code == 2 and "own; pin texts in French (`pdfintake kit corpus en --lang fr`)" in out["error"]["message"], out


def test_figures_the_manifest_no_longer_asks_for_make_choose_refuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    capsys: pytest.CaptureFixture[str]):
    """A language made secondary, or a second script taken out, after the bench: its figures would go into the
    claims, and no re-bench measures them."""
    pdir, common = _two_language_pack(tmp_path, monkeypatch, capsys)
    three = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
    three["languages"].append({"tag": "fr", "iso639_3": "fra", "role": "primary"})
    three["scripts"] = ["Latin", "Greek"]
    (pdir / "manifest.json").write_text(json.dumps(three), encoding="utf-8")
    assert _run(capsys, "kit", "bench", *common, "--offline", "--current-only")[0] == 0
    bench = json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8"))
    for s in bench["platforms"][KEY]["sets"]:
        s["metrics"] = {name: dict.fromkeys(CONDS, 0.99) for name in ("words", "words-en", "words-de", "words-fr")}
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")

    def choose(*extra: str, languages: Any = None, scripts: Any = None) -> tuple[int, dict[str, Any]]:
        raw = {**three, "languages": languages or three["languages"], "scripts": scripts or three["scripts"]}
        (pdir / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
        return _run(capsys, "kit", "choose", *common, *extra)

    en, de, fr = three["languages"]
    override = ("--override", f"{KEY}=0", "--override-reason", "Made up.")
    for languages, named in (([en, de], "French"), ([en, {**de, "role": "secondary"}, fr], "German"),
                             ([en, {**de, "role": "secondary"}], "German, English, French")):
        for extra in ((), override):
            code, out = choose(*extra, languages=languages)
            assert code == 2 and out["error"]["code"] == "kit_bench_stale", out
            assert f"has figures of their own for {named}, which the manifest no longer names" in out["error"]["message"]
            assert f"`pdfintake kit bench en` on {KEY} again" in out["error"]["message"]
    for extra in ((), override):
        code, out = choose(*extra, scripts=["Latin"])
        assert code == 2 and out["error"]["code"] == "kit_bench_stale", out
        assert "counted the words in a second script, and the manifest no longer names one" in out["error"]["message"]
    code, out = choose()
    assert code == 0, out
    claimed = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))["bench"]["platforms"][KEY]["metrics"]
    assert set(claimed) == {"words", "words-en", "words-de", "words-fr"}


# --------------------------------------------------------------------------- the packs as they are

def _real_pack(tmp_path: Path, pack: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    for name in {"en", pack}:
        shutil.copytree(REAL_PACKS / name, tmp_path / "packs" / name)
    pdir = tmp_path / "packs" / pack
    return (pdir, json.loads((pdir / "manifest.json").read_text(encoding="utf-8")),
            json.loads((pdir / B.BENCH_FILE).read_text(encoding="utf-8")))


@pytest.mark.parametrize("pack", sorted(p.parent.name for p in REAL_PACKS.glob("*/manifest.json")))
def test_choose_picks_what_each_pack_ships(pack: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """The figures of a pack benched before ``steps`` existed lead to the same readers and claims once
    they say what they were made with."""
    pdir, shipped, bench = _real_pack(tmp_path, pack)
    for res in bench["platforms"].values():
        res.setdefault("steps", steps_in(pdir))
        if pack == "th":                    # and that the second script's words were looked for on each page
            for page in (p for s in res["sets"] for p in s.get("pages") or ()):
                page.setdefault("second_counts", None)
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    code, out = _run(capsys, "kit", "choose", pack, "--packs", str(pdir.parent))
    assert code == 0, out
    now = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
    assert now["readers"] == shipped["readers"] and now["bench"] == shipped["bench"]


def test_an_old_thai_bench_names_what_it_never_measured_and_is_refused(tmp_path: Path,
                                                                      capsys: pytest.CaptureFixture[str]):
    """Figures from before the English lines were scored: no miss, because nothing was measured, but named.
    ``kit choose`` refuses them all the same, because such a file has no ``steps`` either, and with ``steps``
    (Latin named after the bench) because its pages have no counts of the second script."""
    pdir, _shipped, bench = _real_pack(tmp_path, "th")
    for res in bench["platforms"].values():
        res.pop("steps", None)
        for s in res["sets"]:
            (s.get("metrics") or {}).pop("words-second", None)
            for page in s.get("pages") or ():
                page.pop("second_counts", None)
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    argv = ("kit", "choose", "th", "--packs", str(pdir.parent))
    code, out = _run(capsys, *argv)
    assert code == 2 and out["error"]["code"] == "kit_bench_stale", out
    for res in bench["platforms"].values():
        res["steps"] = steps_in(pdir)
        assert not any(x["name"] == "words-second" for s in res["sets"] for x in CH._floor_misses(s, []))
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    plat = sorted(bench["platforms"])[0]
    for extra in ((), ("--override", f"{plat}=0", "--override-reason", "Made up.")):
        code, out = _run(capsys, *argv, *extra)
        assert code == 2 and out["error"]["code"] == "kit_bench_stale", out
        assert "before the words in the pack's second script, Latin, were counted" in out["error"]["message"]
        assert f"`pdfintake kit bench th` on {plat} again" in out["error"]["message"]
    # Looked for and not there: the pages hold no word of it, and a new bench wouldn't change that.
    for page in (p for res in bench["platforms"].values() for s in res["sets"] for p in s.get("pages") or ()):
        page["second_counts"] = None
    (pdir / B.BENCH_FILE).write_text(json.dumps(bench), encoding="utf-8")
    code, out = _run(capsys, *argv)
    assert code == 0, out
    line = CH.unmeasured_lines({}, [], (), "Latin")[0]
    assert f"- **Warning:** {line}." in RP.pr_body(pdir)
    assert [w for w in out["warnings"] if "second script, Latin, weren't measured on any page" in w] == [
        f"{p}: {line}" for p in sorted(bench["platforms"])]


# --------------------------------------------------------------------------- bilingual pages

BOTH = ("hu", "de")
OWN_LINE = "alma körte szilva barack cseresznye"
GERMAN_LINE = "das ist für die Bäder sehr heiß und Äpfel"          # three words with one of the letters, in a German line


def _bilingual_pages(tmp_path: Path, *, words: int = 24, conds: tuple[str, ...] = CONDS) -> list[R.BenchPage]:
    """One bilingual page per condition with ``words`` German words that hold one of the letters."""
    from PIL import Image

    png = tmp_path / "page.png"
    Image.new("L", (1200, 3000), 255).save(png)
    german = [GERMAN_LINE] * (words // 3) + ["das ist heiß"] * (words % 3)
    truth = "\n".join(ln for g in german for ln in (OWN_LINE, g))
    return [R.BenchPage(f"bilingual-0-{c}", c, "bilingual", png, truth, 300.0, BOTH, "äÄß") for c in conds]  # type: ignore[arg-type]


class _Reader:
    """An engine under a real one's name that gives every page the same lines."""

    session_per_thread = False
    platforms = frozenset(p.key for p in platforms.PLATFORMS)

    def __init__(self, name: str, text: str | None) -> None:
        from pdfintake.ocr import engines

        self.name, self.PARAMS, self.MODEL_KINDS = name, engines.get(name).PARAMS, engines.get(name).MODEL_KINDS
        self.text = text

    def version(self) -> str:
        return "1.0"

    def availability(self, *a: Any) -> Any:
        return build.Availability(True, "available", "")

    def open(self, use_id: str, role: str, params: Any, models: Any) -> Any:
        self.use_id, self.role = use_id, role
        return self

    def read(self, page: Any, *, timeout_s: float) -> Any:
        assert self.text is not None, "a page was read"
        return build.engine_read(self.use_id, self.text.split("\n"), engine=self.name, role=self.role, with_words=True)

    def close(self) -> None:
        pass


def _hu_bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pages: list[R.BenchPage], *, repairs: bool = True,
              own: str | None = None, second: str | None = None) -> dict[str, Any]:
    """The bench of the shipped hu manifest's reader set on ``pages``. Tesseract reads ``own`` and RapidOCR
    ``second``; no model file is needed."""
    from pdfintake.langpacks import store
    from pdfintake.langpacks.store import InstalledPack
    from pdfintake.ocr import engines

    base = M.parse((REAL_PACKS / "en" / "manifest.json").read_bytes())
    m = M.parse((REAL_PACKS / "hu" / "manifest.json").read_bytes(), base=base)
    if not repairs:
        m = dataclasses.replace(m, repairs=())
    fakes = {"tesseract": _Reader("tesseract", own), "rapidocr": _Reader("rapidocr", second)}
    for name, eng in fakes.items():
        monkeypatch.setitem(engines._REGISTRY, name, eng)
    monkeypatch.setattr(store, "model_paths", lambda *a: {})
    rs = m.readers["default"]
    assert {u.engine for u in rs.engines} == set(fakes)
    got = B.bench(pages, InstalledPack(m, tmp_path), InstalledPack(base, tmp_path), KEY, [rs], workers=1)
    assert got.sets[0]["ok"] and got.sets[0]["failed_reads"] == 0, got.messages
    return got.sets[0]


def test_without_the_repair_the_bilingual_floor_fails_in_every_condition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The Hungarian reader writes ``ä`` as ``á`` and ``ß`` as ``B``; the second reader has them right. The
    fills bring the right words back either way, so only the picked lines show whether the repair ran."""
    pages = _bilingual_pages(tmp_path)
    truth = pages[0].truth
    misread = truth.replace("ä", "á").replace("Ä", "Á").replace("ß", "B")
    kept = _hu_bench(tmp_path, monkeypatch, pages, own=misread, second=truth)
    assert kept["bilingual"] == {c: {"right": 24, "words": 24, "share": 1.0} for c in CONDS}
    assert CH._floor_misses(kept, [], 0.3) == []
    lost = _hu_bench(tmp_path, monkeypatch, pages, repairs=False, own=misread, second=truth)
    assert lost["bilingual"] == {c: {"right": 0, "words": 24, "share": 0.0} for c in CONDS}
    assert CH._floor_misses(lost, [], 0.3) == [{"name": "bilingual-letters", "cond": c, "value": 0.0, "floor": 0.3}
                                              for c in CONDS]


@pytest.mark.parametrize("words", [19, 20])
def test_too_few_bilingual_words_stop_the_bench_before_the_first_reading(tmp_path: Path, words: int,
                                                                         monkeypatch: pytest.MonkeyPatch):
    pages = [*_bilingual_pages(tmp_path, conds=("clean", "scan")),
             *_bilingual_pages(tmp_path, words=words, conds=("small",))]
    if words == 20:
        got = _hu_bench(tmp_path, monkeypatch, pages, own=OWN_LINE, second=OWN_LINE)
        assert got["bilingual"]["small"]["words"] == 20
        return
    with pytest.raises(PdfIntakeError, match="19 in small, and each condition needs 20. Pin another text in de or ask "
                                             "for more pages") as info:
        _hu_bench(tmp_path, monkeypatch, pages)                          # both engines fail the test when they read
    assert info.value.code == "kit_bilingual_few" and info.value.exit_code == 1


def test_bilingual_pages_of_another_pack_are_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pages = [dataclasses.replace(p, languages=("de", "hu")) for p in _bilingual_pages(tmp_path)]
    with pytest.raises(PdfIntakeError, match="the first must be the pack's one primary language \\(hu\\)"):
        _hu_bench(tmp_path, monkeypatch, pages)


def test_letters_the_pack_must_read_anyway_stop_the_bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pages = [dataclasses.replace(p, letters="äŐß") for p in _bilingual_pages(tmp_path)]
    with pytest.raises(PdfIntakeError, match="the letters Ő are among the hu pack's must-survive letters"):
        _hu_bench(tmp_path, monkeypatch, pages)                          # both engines fail the test when they read


def test_bilingual_pages_change_no_other_figure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    both = _bilingual_pages(tmp_path)
    text = f"{OWN_LINE}\nősz őrlő tűz gyűrű 4521\n" * 6
    old = [dataclasses.replace(p, id=p.id.replace("bilingual", "prose"), kind="prose", truth=text, languages=(),
                               letters="") for p in both]
    # Seconds are the clock's, so the two benches get the same made-up ones; a bilingual page takes longer.
    slow = {p.id for p in both}
    from pdfintake.kit import score as SC

    real = SC.score_page
    monkeypatch.setattr(SC, "score_page", lambda p, *a: dataclasses.replace(real(p, *a),
                                                                            seconds=9.0 if p.id in slow else 1.0))
    read = text.replace("ű", "u")
    without = _hu_bench(tmp_path, monkeypatch, old, own=read, second=read)
    with_them = _hu_bench(tmp_path, monkeypatch, [*old, *both], own=read, second=read)
    assert set(with_them) - set(without) == {"bilingual"}
    assert set(with_them["metrics"]) - set(without["metrics"]) == {"words-bilingual"}
    assert with_them["metrics"]["words-bilingual"]["clean"] < without["metrics"]["words"]["clean"]
    del with_them["bilingual"], with_them["metrics"]["words-bilingual"]
    for key in without:
        assert with_them[key] == without[key], key


def _scan_pages(tmp_path: Path, truths: list[str], *, books: int = 3) -> list[R.BenchPage]:
    from PIL import Image

    png = tmp_path / "scan.png"
    Image.new("L", (1250, 1667), 255).save(png)
    return [R.BenchPage(f"scan-{i}-real", "real", "scan", png, t, 300.0, ("hu",), book=f"{i % books:064x}")
            for i, t in enumerate(truths)]


def test_scanned_pages_change_no_other_figure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """They are read, take longer, and read as rubbish; the set's other figures don't notice."""
    from pdfintake.kit import score as SC

    text = f"{OWN_LINE}\nősz őrlő tűz gyűrű 4521\n" * 6
    old = [dataclasses.replace(p, id=p.id.replace("bilingual", "prose"), kind="prose", truth=text, languages=(),
                               letters="") for p in _bilingual_pages(tmp_path)]
    scans = _scan_pages(tmp_path, ["Egészen más könyv, 1914 őszén, tűz nélkül."] * 4)
    slow = {p.id for p in scans}
    real = SC.score_page
    monkeypatch.setattr(SC, "score_page", lambda p, *a: dataclasses.replace(real(p, *a),
                                                                            seconds=9.0 if p.id in slow else 1.0))
    without = _hu_bench(tmp_path, monkeypatch, old, own=text, second=text)
    with_them = _hu_bench(tmp_path, monkeypatch, [*old, *scans], own=text, second=text)
    block = with_them.pop("scans")
    assert with_them == without
    assert (block["pages"], block["books"]) == (4, 3) and block["words"] < 0.5 and block["digits"] == 0.0


def test_scanned_pages_must_come_from_three_books_and_hold_every_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    text = "ősz őrlő tűz gyűrű 4521"
    for pages, said in ((_scan_pages(tmp_path, [text] * 6, books=2), "from 2 books, and a bench needs 3"),
                        (_scan_pages(tmp_path, ["egy sor 4521"] * 3), "holds a letter of the must-survive group .*double-acute"),
                        ([dataclasses.replace(p, languages=("sv",)) for p in _scan_pages(tmp_path, [text] * 3)],
                         "scanned pages in sv")):
        with pytest.raises(PdfIntakeError, match=said) as info:
            _hu_bench(tmp_path, monkeypatch, pages, own=None, second=None)              # and no page is read
        assert info.value.code == "kit_scans"


def test_a_scanned_page_may_be_in_any_language_the_pack_names_and_is_read_in_its_own(tmp_path: Path):
    """In a secondary one too. The readers get the page's language, not the pack's first."""
    hu = M.parse((REAL_PACKS / "hu" / "manifest.json").read_bytes(), base=M.parse((REAL_PACKS / "en" / "manifest.json").read_bytes()))
    m = dataclasses.replace(hu, languages=({"tag": "hu", "iso639_3": "hun", "role": "primary"},
                                           {"tag": "sv", "iso639_3": "swe", "role": "primary"},
                                           {"tag": "da", "iso639_3": "dan", "role": "secondary"}))
    pages = [dataclasses.replace(p, languages=(tag,)) for p, tag in
             zip(_scan_pages(tmp_path, ["ősz őrlő tűz gyűrű 4521"] * 3), ("da", "sv", "hu"))]
    B.check_scans(pages, m)
    assert [[c.tag for c in plan.languages] for plan in B._plans(pages, m)] == [["da"], ["sv"], ["hu"]]
    with pytest.raises(PdfIntakeError, match="scanned pages in da, and the hu pack names hu, sv") as info:
        B.check_scans(pages, dataclasses.replace(m, languages=m.languages[:2]))
    assert info.value.code == "kit_scans"


def test_scans_in_a_language_the_pack_doesnt_name_stop_render_and_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                         capsys: pytest.CaptureFixture[str]):
    """A corpus.json can be written by hand, or the manifest can lose a language after a page was pinned."""
    from pdfintake.kit import corpus as C

    packs, work, web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    scans = scan_web(monkeypatch, other=web)
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    assert _run(capsys, "kit", "corpus", *common, *LATIN_PAGES)[0] == 0
    cfile = packs / "en" / "corpus.json"
    said = "it has scanned pages in sv, and the pack names en"
    for lang, wrong in (("en", False), ("sv", True)):
        c = C.load(cfile)
        C.save(dataclasses.replace(c, scans=tuple(scans.scan(t, lang) for t in scans.pages)), cfile)
        problems = _run(capsys, "kit", "verify", *common)[1]["problems"]
        assert any(said in p for p in problems) is wrong, problems
        scans.files.clear()
        code, out = _run(capsys, "kit", "render", *common)
        if wrong:
            assert code == 2 and said in out["error"]["message"] and not scans.files, out
        else:
            assert code == 0 and out["by_kind"]["scan"] == 3, out


def test_every_kit_command_with_scanned_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str], network_attempts: list[tuple[str, str]]):
    """From ``kit corpus --scan`` to the re-bench in CI, on a made-up engine and three made-up books."""
    for f in (M.check, M.parse):
        monkeypatch.setitem(f.__kwdefaults__, "core_version", "0.6.0")
    packs, work, web = fake_pack(tmp_path, monkeypatch, texts=["example 4521", "another exam-", "ple café"], second=True)
    scans = scan_web(monkeypatch, texts=["example 4521 another example café"], other=web, lines=3)
    write_canary_env(tmp_path)
    common = ["--packs", str(packs), "--work", str(work), "--json"]
    said = []

    def run(*argv: str) -> tuple[int, dict[str, Any]]:
        code = cli.main([*argv[:2], "en", *common, *argv[2:]])
        said.append(capsys.readouterr())
        return code, json.loads(said[-1].out)

    assert run("kit", "corpus", "--wikipedia", "Q1", "--font", FONT_URL, "--font", FONT2_URL, "--pages",
               "prose=1,form=1,microprint=0,mixed_script=0")[0] == 0
    assert run("kit", "render")[0] == 0
    titles = list(scans.pages)
    pin = ("--wiki", "no", "--lang", "en", "--file-licence", "public-domain")
    for t in titles[:2]:
        assert run("kit", "corpus", "--scan", t, *pin)[0] == 0
    # The pages on disk are from before the scans; and two books are too few.
    code, out = run("kit", "bench", "--offline")
    assert code == 2 and "from another corpus" in out["error"]["message"], out
    (B.pages_dir(work, "en") / B.PAGES_CORPUS_FILE).unlink()                # as an older kit left them
    code, out = run("kit", "bench", "--offline")
    assert code == 2 and "don't hold the scanned pages" in out["error"]["message"], out
    assert run("kit", "candidates")[0] == 0 and run("kit", "render")[1]["pages"] == 8
    code, out = run("kit", "bench", "--offline")
    assert code != 0 and "from 2 books" in out["error"]["message"], out
    code, out = run("kit", "verify")
    assert code != 0 and any("from 2 books" in line for line in out["problems"]), out
    assert run("kit", "corpus", "--scan", titles[2], *pin)[0] == 0 and run("kit", "render")[1]["pages"] == 9
    code, out = run("kit", "bench", "--offline")
    assert code == 0, out
    bench = json.loads((packs / "en" / "bench.json").read_text(encoding="utf-8"))
    perfect = {"pages": 3, "books": 3, "words": 1.0, "digits": 1.0,
               "must": {"accents": {"kept": 3, "of": 3}}}        # exam-/ple is one word again
    assert bench["platforms"][KEY]["sets"][0]["scans"] == perfect
    # A core that can't read the claim must not be let near it.
    manifest = packs / "en" / "manifest.json"
    code, out = run("kit", "choose")
    assert code != 0 and "requires_core" in json.dumps(out), out
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["requires_core"] = ">=0.6.0"
    manifest.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    code, out = run("kit", "choose")
    assert code == 0 and out["selections"][KEY]["scans"] == perfect, out
    assert json.loads(manifest.read_text(encoding="utf-8"))["bench"]["platforms"][KEY]["scans"] == perfect
    assert run("kit", "wheel", "--offline", "--must-find", "example", "--must-find", "4521")[0] == 0
    # A re-bench elsewhere starts without the work folder and fetches the three books once.
    shutil.rmtree(work / "en" / "texts")
    scans.files.clear()
    code, out = run("kit", "verify", "--rebench")
    assert code == 0 and out["ok"] and out["rebench"]["measured"]["scans"] == perfect and len(scans.files) == 3, out
    code, out = run("kit", "report")
    assert code == 0 and f"| `{KEY}` | 3 | 3 | 1.000 | 1.000 | not measured (3 read) |" in out["body"]
    assert f"  - {titles[0]}: no.wikisource.org `en` revision 9000, level 3, CC-BY-SA-4.0; scan public-domain: " in out["body"]
    # Nobody's name, in no file and in no message.
    for f in tmp_path.rglob("*"):
        assert not f.is_file() or f.suffix == ".txt" or PROOFREADER.encode() not in f.read_bytes(), f.name
    assert not any(PROOFREADER in x.out + x.err for x in said) and not network_attempts


def _shares(*values: float) -> dict[str, Any]:
    return {c: {"right": round(v * 100), "words": 100, "share": v} for c, v in zip(CONDS, values)}


def test_a_set_under_the_bilingual_floor_is_dropped_and_the_figures_rank_nothing():
    under, over, plain = S(0, (0.99,) * 3), S(1, (0.95,) * 3), S(2, (0.93,) * 3)
    under["bilingual"], over["bilingual"], plain["bilingual"] = (_shares(0.6, 0.29, 0.6), _shares(0.3, 0.3, 0.3),
                                                                 _shares(1, 1, 1))
    for s, v in ((under, 0.99), (over, 0.5), (plain, 1.0)):
        s["metrics"]["words-bilingual"] = dict.fromkeys(CONDS, v)
    r = B.BenchResult(KEY, {}, [under, over, plain])
    sel = CH.choose(r, [], bilingual_floor=0.3)
    assert (sel.chosen, sel.runner_up, sel.margin) == (1, 2, 0.02)
    # Whoever forgets the floor would get the set it drops.
    with pytest.raises(UsageError, match="no floor from corpus.json came with it"):
        CH.choose(r, [])
    assert CH.platform_claim(r, sel)["metrics"]["words-bilingual"] == [0.5, 0.5, 0.5]
    with pytest.raises(CH.FloorFailed, match=r"bilingual-letters scan 0\.290 < 0\.3"):
        CH.choose(r, [], bilingual_floor=0.3, override=0, override_reason="made up")
    with pytest.raises(CH.FloorFailed, match=r"bilingual-letters scan 0\.2900 < 0\.3") as info:
        CH.choose(B.BenchResult(KEY, {}, [under]), [], bilingual_floor=0.3)
    assert info.value.exit_code == 6
    # A set with no figure for it doesn't pass.
    with pytest.raises(CH.FloorFailed, match="bilingual-letters clean"):
        CH.choose(B.BenchResult(KEY, {}, [S(0)]), [], bilingual_floor=0.3)


def test_sets_that_differ_in_the_bilingual_words_alone_dont_read_alike():
    """The fills hide the difference in every other figure."""
    a, b, twin = S(0), S(1), S(2)
    a["bilingual"], b["bilingual"], twin["bilingual"] = _shares(0.1, 0.1, 0.1), _shares(0, 0, 0), _shares(0, 0, 0)
    closest = CH.closest_sets(B.BenchResult(KEY, {}, [a, b, twin]), [], bilingual_floor=0.3)
    assert [(c["index"], c["reads_alike"]) for c in closest] == [(0, []), (1, [2])]


GERMAN_WIKITEXT = "In the example heiß and Bäder stand next to a word. " * 30


def test_the_kit_commands_hold_a_pack_to_its_bilingual_floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                             capsys: pytest.CaptureFixture[str]):
    packs, work, web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    web.in_lang["de"] = GERMAN_WIKITEXT
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    corpus = ("corpus", *common, *LATIN_PAGES, "--pages", "prose=1,form=0,microprint=0,mixed_script=0")
    assert _run(capsys, "kit", *corpus)[0] == 0
    code, out = _run(capsys, "kit", "corpus", *common, "--lang", "de", "--wikipedia", "Q1", "--bilingual", "de=8",
                     "--bilingual-letters", "äÄß", "--bilingual-floor", "0.3")
    assert code == 0, out
    code, out = _run(capsys, "kit", "render", *common)
    assert code == 0 and out["by_kind"] == {"prose": 3, "bilingual": 24}, out
    code, out = _run(capsys, "kit", "bench", *common, "--offline", "--current-only")
    assert code == 0 and out["sets"][0]["floors_ok"] is False, out
    assert out["sets"][0]["below_floor"] == [f"bilingual-letters {c} 0.000 < 0.3" for c in CONDS]
    code, out = _run(capsys, "kit", "choose", *common)
    assert code == 6 and "bilingual-letters clean 0.0000 < 0.3" in out["error"]["message"], out
    # A set that passes is shown with the counts behind its share.
    bfile = packs / "en" / B.BENCH_FILE
    data = json.loads(bfile.read_text(encoding="utf-8"))
    data["platforms"][KEY]["sets"][0]["bilingual"] = _shares(0.5, 0.4, 0.3)
    bfile.write_text(json.dumps(data), encoding="utf-8")
    code, out = _run(capsys, "kit", "choose", *common)
    assert code == 0 and out["selections"][KEY]["bilingual"] == _shares(0.5, 0.4, 0.3), out


@pytest.mark.parametrize("stale", ["none", "other letters"])
def test_a_bench_without_the_bilingual_pages_the_corpus_asks_for_stops_before_reading(
        stale: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """An older kit's folder doesn't say which corpus its pages are from, so the pages themselves are asked."""
    from pdfintake.ocr import pipeline

    packs, work, web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    web.in_lang["de"] = GERMAN_WIKITEXT
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    ask = ("corpus", *common, "--lang", "de", "--wikipedia", "Q1", "--bilingual", "de=8", "--bilingual-floor", "0.3")
    assert _run(capsys, "kit", "corpus", *common, *LATIN_PAGES)[0] == 0
    if stale == "other letters":
        assert _run(capsys, "kit", *ask, "--bilingual-letters", "ß")[0] == 0
    assert _run(capsys, "kit", "render", *common)[0] == 0
    (B.pages_dir(work, "en") / B.PAGES_CORPUS_FILE).unlink()
    assert _run(capsys, "kit", *ask, "--bilingual-letters", "äÄß")[0] == 0
    monkeypatch.setattr(pipeline, "read_pages", lambda *a, **k: pytest.fail("a page was read"))
    code, out = _run(capsys, "kit", "bench", *common, "--offline", "--current-only")
    assert code == 2 and out["error"]["code"] == "kit_pages_stale", out
    assert "run `pdfintake kit render en` again" in out["error"]["message"]
    assert not (packs / "en" / B.BENCH_FILE).exists()


def test_after_a_render_that_stopped_halfway_there_are_no_pages_to_bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                         capsys: pytest.CaptureFixture[str]):
    """The pages before it are another page of the same book, which the books' hashes don't show."""
    from pdfintake.errors import PackError
    from pdfintake.kit import corpus as C

    packs, work, web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    scans = scan_web(monkeypatch, other=web)
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    pin = ("--wiki", "no", "--lang", "en", "--file-licence", "public-domain")
    assert _run(capsys, "kit", "corpus", *common, *LATIN_PAGES)[0] == 0
    for t in list(scans.pages):
        assert _run(capsys, "kit", "corpus", *common, "--scan", t, *pin)[0] == 0
    assert _run(capsys, "kit", "render", *common)[0] == 0
    bench = ("kit", "bench", *common, "--offline", "--current-only")
    assert _run(capsys, *bench)[0] == 0
    bfile, cfile = packs / "en" / B.BENCH_FILE, packs / "en" / C.CORPUS_FILE
    before = bfile.read_bytes()
    scans.pages["Side:Bok 0.pdf/3"] = scan_raw("Andre ord på denne siden. Tallet er 1777.")
    assert _run(capsys, "kit", "corpus", *common, "--scan", "Side:Bok 0.pdf/3", *pin)[0] == 0
    raw = json.loads(cfile.read_text(encoding="utf-8"))
    raw["scans"][0] = raw["scans"].pop()
    cfile.write_text(json.dumps(raw), encoding="utf-8")

    def away(url: str, *, cap: int) -> bytes:
        raise PackError("kit_download", "made up", url=url)

    with monkeypatch.context() as mp:
        mp.setattr(C, "_http_get", away)
        code, out = _run(capsys, "kit", "render", *common)
        assert code == 3 and out["error"]["code"] == "kit_download", out
        code, out = _run(capsys, *bench)
    assert code != 0 and out["error"]["code"] == "kit_no_pages", out
    assert "run `pdfintake kit render` first" in out["error"]["message"] and bfile.read_bytes() == before
    assert _run(capsys, "kit", "render", *common)[0] == 0
    code, out = _run(capsys, *bench)
    assert code == 0 and out["warnings"] == [] and bfile.read_bytes() != before, out


def test_kit_render_refuses_a_corpus_whose_second_language_is_the_packs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                        capsys: pytest.CaptureFixture[str]):
    from pdfintake.kit import corpus as C

    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    assert _run(capsys, "kit", "corpus", *common, *LATIN_PAGES, "--lang", "en")[0] == 0
    assert _run(capsys, "kit", "corpus", *common, "--lang", "de", "--wikipedia", "Q1", "--bilingual", "de=8")[0] == 0
    cfile = packs / "en" / C.CORPUS_FILE
    raw = json.loads(cfile.read_text(encoding="utf-8"))
    raw["bilingual"]["lang"] = "en"
    cfile.write_text(json.dumps(raw), encoding="utf-8")
    code, out = _run(capsys, "kit", "render", *common)
    assert code == 2 and "en is the pack's own language" in out["error"]["message"], out


# --------------------------------------------------------------------------- pages for the mixed-script sweep

THAI_LINE = R.MIXED_SAMPLES["Thai"][0]


class _ThaiOsd:
    def detect(self, image: Any, dpi: float) -> OsdResult:
        return OsdResult("Thai", 9.0, 0, 5.0)


def _sweep_pages(tmp_path: Path, truths: dict[str, str]) -> list[R.BenchPage]:
    """One page per kind of ``truths``."""
    from PIL import Image

    png = tmp_path / "page.png"
    Image.new("L", (1200, 1600), 255).save(png)
    return [R.BenchPage(f"{kind}-0-clean", "clean", kind, png, truth, 300.0) for kind, truth in truths.items()]  # type: ignore[arg-type]


def test_the_sweep_counts_its_own_pages_per_script_and_leaves_bilingual_ones_out(tmp_path: Path):
    """The orientation model says Thai every time: the Greek page is missed, and the recall alone hides which."""
    pages = _sweep_pages(tmp_path, {
        "prose": OWN_LINE, "mixed_script": f"{OWN_LINE}\nΈνα παράδειγμα",
        # A stray letter of another script in the prose doesn't make it the page's script.
        "mixed_sweep": f"{OWN_LINE} π\n{THAI_LINE}", "bilingual": f"{OWN_LINE}\n{GERMAN_LINE}"})
    # A scanned page is on neither side, with a foreign line and without one.
    pages += [p for truth in (OWN_LINE, f"{OWN_LINE}\n{THAI_LINE}") for p in _sweep_pages(tmp_path, {"scan": truth})]
    reads = [build.engine_read("eng", ["some line", "another line"], conf=0.3) for _ in pages]
    out = B.mixed_script_sweep(pages, None, platform_key=KEY, osd=_ThaiOsd(), eng_reads=reads)  # type: ignore[arg-type]
    assert out["pages"] == {"mixed": 2, "latin": 1, "not_counted": 3, "mixed_by_script": {"Greek": 1, "Thai": 1}}
    assert {json.dumps(g["hits_by_script"]) for g in out["grid"]} == {'{"Greek": 0, "Thai": 1}'}
    assert {(g["recall"], g["false_positive_rate"]) for g in out["grid"]} == {(0.5, 1.0)}
    # Script names are keys, and no line of a page is in it.
    assert V._bench_file_problems({"mixed_script_sweep": {KEY: out}}) == []
    assert not any("\u0e00" <= ch <= "\u0e7f" for ch in json.dumps(out, ensure_ascii=False))


def _with_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
                ) -> tuple[Path, Path, tuple[str, ...], list[list[str]]]:
    """A Latin fake pack rendered with two Thai pages for the sweep: (packs, work, the common arguments, the page
    ids of every call that reads)."""
    from test_kit_render import THAI_FONT_URL

    packs, work, _web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    common = ("en", "--packs", str(packs), "--work", str(work), "--json")
    assert _run(capsys, "kit", "corpus", *common, *LATIN_PAGES, "--pages", "prose=1,form=0,microprint=0,mixed_script=0")[0] == 0
    code, out = _run(capsys, "kit", "corpus", *common, "--sweep-mixed", "Thai=2", "--font", THAI_FONT_URL)
    assert code == 0, out
    code, out = _run(capsys, "kit", "render", *common)
    assert code == 0 and out["by_kind"] == {"prose": 3, "mixed_sweep": 6}, out
    calls: list[list[str]] = []
    real = pipeline.read_pages
    monkeypatch.setattr(pipeline, "read_pages", lambda images, *a, **k: (calls.append([i.path.stem for i in images]),
                                                                         real(images, *a, **k))[1])
    monkeypatch.setattr(pipeline, "_open_osd", lambda base: _ThaiOsd())
    return packs, work, common, calls


def test_only_kit_bench_with_sweep_reads_the_sweeps_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]):
    packs, work, common, calls = _with_sweep(tmp_path, monkeypatch, capsys)
    prose = [f"prose-0-{c}" for c in CONDS]
    thai = [f"mixed_sweep-{i}-{c}" for i in range(2) for c in CONDS]
    code, out = _run(capsys, "kit", "bench", *common, "--offline", "--current-only")
    assert code == 0 and calls == [prose] and out["pages"] == 3, out
    assert out["warnings"] == ["6 pages with lines in another script weren't used: only `kit bench --sweep` reads them"]
    calls.clear()
    code, out = _run(capsys, "kit", "bench", *common, "--offline", "--current-only", "--sweep")
    assert code == 0 and calls == [prose, prose + thai] and out["warnings"] == [], out
    raw = (packs / "en" / B.BENCH_FILE).read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data["mixed_script_sweep"][KEY]["pages"] == {"mixed": 6, "latin": 3, "not_counted": 0,
                                                        "mixed_by_script": {"Thai": 6}}
    assert [p["page"] for p in data["platforms"][KEY]["sets"][0]["pages"]] == prose
    assert not any("\u0e00" <= ch <= "\u0e7f" for ch in raw) and V._bench_file_problems(data) == []


def test_verifys_bench_leaves_the_sweeps_pages_out_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]):
    """``kit verify --rebench`` hands ``bench`` every page it renders."""
    packs, work, _common, calls = _with_sweep(tmp_path, monkeypatch, capsys)
    m, _raw, _path = B.load_manifest(packs, "en")
    pack = B.installed_pack(m, B.files_dir(work, "en"), work / "en" / "pack")
    got = B.bench(R.load_pages(B.pages_dir(work, "en")), pack, pack, KEY, [m.readers_for(KEY)])
    assert calls == [[f"prose-0-{c}" for c in CONDS]] and len(got.sets[0]["pages"]) == 3


def test_a_sweep_without_the_pages_the_corpus_asks_for_stops_before_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                            capsys: pytest.CaptureFixture[str]):
    packs, work, common, calls = _with_sweep(tmp_path, monkeypatch, capsys)
    (B.pages_dir(work, "en") / B.PAGES_CORPUS_FILE).unlink()                 # as an older kit left its folder
    index = B.pages_dir(work, "en") / R.PAGES_FILE
    data = json.loads(index.read_text(encoding="utf-8"))
    data["pages"] = [p for p in data["pages"] if p["kind"] != "mixed_sweep"]
    index.write_text(json.dumps(data), encoding="utf-8")
    code, out = _run(capsys, "kit", "bench", *common, "--offline", "--current-only", "--sweep")
    assert code == 2 and out["error"]["code"] == "kit_pages_stale" and not calls, out
    assert not (packs / "en" / B.BENCH_FILE).exists()
    assert _run(capsys, "kit", "bench", *common, "--offline", "--current-only")[0] == 0     # its figures need none of them


def test_kit_render_refuses_the_sweeps_pages_for_a_pack_in_another_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                          capsys: pytest.CaptureFixture[str]):
    packs, work, common, _calls = _with_sweep(tmp_path, monkeypatch, capsys)
    mfile = packs / "en" / "manifest.json"
    raw = json.loads(mfile.read_text(encoding="utf-8"))
    raw["scripts"] = ["Latin", "Thai"]
    mfile.write_text(json.dumps(raw), encoding="utf-8")
    code, out = _run(capsys, "kit", "render", *common)
    assert code == 2 and "Thai is one of the pack's own scripts" in out["error"]["message"], out


@pytest.mark.parametrize("pack", sorted(p.parent.name for p in REAL_PACKS.glob("*/bench.json")))
def test_a_shipped_packs_own_bench_still_gives_the_readers_it_ships(pack: str):
    """For each platform a pack claims, choosing again from its committed bench.json gives the readers in its
    manifest, or the manifest says in words why it reads with another set."""
    from pdfintake.kit import corpus as C

    pdir = REAL_PACKS / pack
    m, raw, _ = B.load_manifest(REAL_PACKS, pack, draft=False)
    data = json.loads((pdir / "bench.json").read_text(encoding="utf-8"))
    floor = C.claimed_floor(C.load(pdir / C.CORPUS_FILE), raw.get("bench"))
    readers = RP._parsed_readers(pdir, raw)
    assert raw["bench"]["platforms"]
    for key, claim in raw["bench"]["platforms"].items():
        res, ships = data["platforms"][key], readers.get(key) or readers["default"]
        if (claim.get("selection") or {}).get("override_reason"):
            assert any(s.get("ok") and RP._canon(s["reader_set"]) == ships for s in res["sets"]), key
            continue
        sel = CH.choose(B.result_from_json(res), m.must_survive, languages=B.primary_languages(m), bilingual_floor=floor)
        assert RP._canon(next(s for s in res["sets"] if s["index"] == sel.chosen)["reader_set"]) == ships, key
