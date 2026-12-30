"""A number printed with a dash that the checker writes with a hyphen, read through each pack that ships the step.

The step itself is tested in ``test_fills.py``. Here it is the packs' own manifests that count: their reader set on
each system, their pick rule and the version of ``numbers`` they name. The engines are made up."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfintake.langpacks import manifest as M
from pdfintake.langpacks.manifest import EngineUse, ReaderSet
from pdfintake.ocr import pipeline
from test_pipeline import KEY, FakeOcr, base_pack, make_pack, pages_for, plan_for, register, use

PACKS = Path(__file__).resolve().parents[1] / "packs"
DASHED = ("es", "it", "pl", "pt", "vi")
SYSTEMS = ("darwin-arm64", "linux-x86_64", "win-amd64")


def _manifest(pid: str) -> M.Manifest:
    base = M.parse((PACKS / "en" / "manifest.json").read_bytes())
    return M.parse((PACKS / pid / "manifest.json").read_bytes(), base=base)


def _adds(e: EngineUse, rs: ReaderSet) -> bool:
    """Whether the numbers are added from this use: the checker, or in pl's set the second reader."""
    return e.role == "checker" or (e.engine == "rapidocr" and rs.pick.rule == "corroborated_trigrams")


def _has_checker(pid: str, system: str) -> bool:
    rs = _manifest(pid).readers_for(system)
    return any(_adds(e, rs) for e in rs.engines)


def _layer(root: Path, monkeypatch: pytest.MonkeyPatch, pid: str, system: str, printed: str, checker: str) -> list[str]:
    """The lines of the text layer when the pack's readers write ``printed`` and its checkers ``checker``."""
    m = _manifest(pid)
    rs = m.readers_for(system)
    register(monkeypatch, FakeOcr("fk_tess", lambda lang, i: [printed]), FakeOcr("fk_chk", lambda lang, i: [checker]))
    uses = [use(e.id, "fk_chk", e.role, models=("en:chk",), rec="en:chk") if _adds(e, rs) else
            use(e.id, "fk_tess", models=("own",), lang=pid) for e in rs.engines]
    pack = make_pack(root / "packs", pid, {"default": ReaderSet(tuple(uses), rs.pick, rs.fallback)},
                     models={"own": "fk_tess"}, fills=tuple(m.fills))
    [o] = pipeline.read_pages(pages_for(root, 1), [plan_for(0, pid)], {pid: pack}, base_pack(root / "packs"), KEY,
                              signals=None, workers=1)
    return [ln.text for ln in o.pick.lines] + [f.text for f in o.fills]


@pytest.mark.parametrize("dash", ["\u2013", "\u2012", "\u2212"], ids=["en-dash", "figure-dash", "minus"])
@pytest.mark.parametrize("system", SYSTEMS)
@pytest.mark.parametrize("pid", DASHED)
def test_a_dashed_number_is_written_once(pid: str, system: str, dash: str, tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch):
    printed = f"08{dash}16"
    assert _layer(tmp_path, monkeypatch, pid, system, printed, "08-16") == [printed]


@pytest.mark.parametrize("system", SYSTEMS)
@pytest.mark.parametrize("pid", DASHED)
def test_another_number_is_still_added_where_a_checker_reads(pid: str, system: str, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch):
    printed = "08\u201316"
    added = ["08-17"] if _has_checker(pid, system) else []
    assert _layer(tmp_path, monkeypatch, pid, system, printed, "08-17") == [printed, *added]


def test_which_packs_have_a_checker_off_the_mac():
    # es, it and pt read alone on Linux and Windows, so the step has nothing to add there.
    assert {p for p in DASHED if _has_checker(p, "linux-x86_64")} == {"pl", "vi"}
    assert all(_has_checker(p, "darwin-arm64") for p in DASHED)
