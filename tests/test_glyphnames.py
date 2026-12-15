"""The math Pi-font name table (DESIGN §15.2, 0.5.5): what is in it, how a font finds its own part of
it, and the rule ``tools/build_glyphnames.py`` builds it by."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import unicodedata
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from pdfintake.pdf import fontprog

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "src" / "pdfintake" / "pdf" / "glyphnames.json"


def _builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pdfintake_build_glyphnames_unit", ROOT / "tools" / "build_glyphnames.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _doc() -> dict[str, Any]:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def test_the_table_holds_what_real_papers_proved_or_settled():
    b, doc = _builder(), _doc()
    for (group, name), text in {**b.DECIDED, **b.PROVEN}.items():
        assert doc["groups"][group]["names"][name] == text, (group, name)


def test_a_settled_name_is_one_the_sources_dispute_and_two_of_them_give():
    """DECIDED only chooses between the sources' own values; it never adds a name the sources agree on
    or one they don't give."""
    b = _builder()
    assert not set(b.DECIDED) & set(b.PROVEN)
    for (group, name), text in b.DECIDED.items():
        assert re.fullmatch(b.GROUPS[group][1], name) and fontprog.usable_text(text), (group, name)


def test_every_entry_is_a_name_of_its_group_and_a_character_a_page_shows():
    b, doc = _builder(), _doc()
    assert set(doc["groups"]) <= set(b.GROUPS)
    for group, part in doc["groups"].items():
        fonts, pattern = b.GROUPS[group]
        assert part["fonts"] == list(fonts) and part["names"]
        for name, text in part["names"].items():
            assert re.fullmatch(pattern, name), (group, name)
            assert fontprog.usable_text(text) and unicodedata.category(text[0]) not in ("Mn", "Me", "Co"), (group, name)


def test_no_font_is_in_two_groups():
    fonts = [f for part in _doc()["groups"].values() for f in part["fonts"]]
    assert len(fonts) == len(set(fonts))


def test_every_source_is_pinned_licensed_and_credited():
    third = (ROOT / "THIRD-PARTY.md").read_text(encoding="utf-8")
    for source in _doc()["sources"]:
        assert re.fullmatch(r"[0-9a-f]{40}", source["commit"]) and source["licence"] in ("MIT", "Apache-2.0")
        assert source["files"] and all(re.fullmatch(r"[0-9a-f]{64}", f["sha256"]) for f in source["files"])
        assert source["repo"] in third and source["commit"] in third, source["id"]


def test_the_confusables_data_is_pinned_to_a_versioned_path_licensed_and_credited():
    third = (ROOT / "THIRD-PARTY.md").read_text(encoding="utf-8")
    same = _doc()["same_sign"]
    assert same["licence"] == "Unicode-3.0" and same["notice"].startswith("UNICODE LICENSE V3")
    for f in same["files"]:
        assert re.fullmatch(rf"https://www\.unicode\.org/Public/{re.escape(same['version'])}/security/confusables\.txt",
                            f["path"]) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
        assert f["path"] in third and "latest" not in f["path"]


def test_the_confusables_reader_takes_single_characters_only(monkeypatch: pytest.MonkeyPatch):
    b = _builder()
    sample = ("# made-up lines in the file's format\n"
              "0041 ;\t0042 ;\tMA\t# ( A → B ) ...\n"
              "0043 ;\t0044 0045 ;\tMA\t# ( C → DE ) ...\n"
              "0046 0047 ;\t0048 ;\tMA\t# a sequence is skipped\n\n")
    monkeypatch.setattr(b, "read", lambda *_a: sample)
    assert b.confusables(Path("unused")) == {"A": "B", "C": "DE"}


@pytest.mark.parametrize("base, name, text", [
    ("ABCDEF+MathematicalPi-One", "H11005", "="),
    ("MathematicalPi-Four", "H9251", "α"),
    ("Universal-GreekwithMathPi", "H11001", "+"),
    ("MathematicalPi-Four", "H11542", "″"),      # both sources say double prime: kept, not NFKC's two primes
    ("XYZABC+MathPackThirteen", "afii9825", "α"),
    ("AdvP4C4E74", "C20", "≤"),
    ("AdvP4C4E59", "C20", None),                     # an accent there, and its sources disagree on which
    ("AdvP4C4E46", "C20", None),                     # a font the table doesn't name: C numbers don't carry over
    ("ExampleSerif-Regular", "H11005", None),
    ("MathematicalPi-One", "H11002", "\u2212"),      # disputed (figure dash, hyphen, minus), settled by its outline
    ("AdvP4C4E74", "C0", "\u2212"),                  # disputed (hyphen, en dash, minus), settled by its outline
    ("MathematicalPi-One", "H11011", "~"),           # tilde against tilde operator: one sign, written as a source gives it
    ("XYZABC+MathPackThirteen", "afii9828", None),   # gamma against much-less-than: different signs stay out
    ("MathematicalPi-One", "C20", None),
    ("MathematicalPi-One", None, None),
])
def test_a_font_finds_only_its_own_part(base: str, name: str | None, text: str | None):
    assert fontprog.table_text(base, name) == text


@pytest.mark.parametrize("votes, kept, reason", [
    ({"a": {"="}, "b": {"="}}, "=", None),
    ({"a": {"="}, "b": {"="}, "c": {"="}}, "=", None),
    ({"a": {"="}}, None, "one source only"),
    ({"a": {"−"}, "b": {"-"}, "c": {"−"}}, None, "sources disagree"),
    ({"a": {"\U0001d6c2"}, "b": {"α"}}, "α", None),     # bold mathematical alpha is alpha
    ({"a": {"″"}, "b": {"″"}}, "″", None),
    ({"a": {"π", "ρ"}, "b": {"π"}}, None, "a source contradicts itself"),
    ({"a": {"́"}, "b": {"́"}}, None, "not a character a page shows"),
    ({"a": {"~"}, "b": {"~"}, "c": {"<accent:cedilla>"}}, None, "sources disagree"),
])
def test_a_name_goes_in_only_when_two_sources_agree_and_none_disagrees(votes: dict[str, set[str]], kept: str | None,
                                                                      reason: str | None):
    table, left, overruled, same_sign = _builder().combine({("G", "N1"): votes})
    assert table.get("G", {}).get("N1") == kept
    assert left == ({} if reason is None else {reason: ["G N1"]})
    assert overruled == {} and same_sign == {}


@pytest.mark.parametrize("votes, settled, kept, overruled, reason", [
    # a paper settles a dispute for a value two sources give; the others are reported as overruled
    ({"a": {"−"}, "b": {"-"}, "c": {"−"}}, "−", "−", {"b": "-"}, None),
    ({"a": {"−"}, "b": {"-"}, "c": {"−"}, "d": {"‒"}}, "−", "−", {"b": "-", "d": "‒"}, None),
    ({"a": {"\U0001d6c2"}, "b": {"β"}, "c": {"α"}}, "α", "α", {"b": "β"}, None),   # compared in NFKC
    # only one source gives the settled value: the dispute stands
    ({"a": {"−"}, "b": {"-"}, "c": {"-"}}, "−", None, None, "sources disagree"),
    # no source gives it: never added
    ({"a": {"~"}, "b": {"∼"}}, "≈", None, None, "sources disagree"),
    # a source that contradicts itself doesn't count towards the two
    ({"a": {"−", "-"}, "b": {"−"}, "c": {"-"}}, "−", None, None, "a source contradicts itself"),
])
def test_a_disputed_name_goes_in_only_when_a_paper_settled_it_and_two_sources_give_it(
        votes: dict[str, set[str]], settled: str, kept: str | None, overruled: dict | None, reason: str | None):
    table, left, done, same_sign = _builder().combine({("G", "N1"): votes}, {("G", "N1"): settled})
    assert table.get("G", {}).get("N1") == kept
    assert done == ({} if overruled is None else {"G N1": {"text": settled, "overruled": overruled}})
    assert left == ({} if reason is None else {reason: ["G N1"]})
    assert same_sign == {}


# made-up confusables: P, Q and U are one sign written P; R and T are another; S is the two characters PP
SIGNS = {"Q": "P", "U": "P", "S": "PP", "T": "R"}


@pytest.mark.parametrize("votes, settled, kept, reason", [
    # sources disagree only on how to write one sign, and two sources give the target: written as the target
    ({"a": {"Q"}, "b": {"P"}, "c": {"P"}}, None, "P", None),
    ({"a": {"Q"}, "b": {"U"}, "c": {"P"}, "d": {"P"}}, None, "P", None),
    # every value is one sign, but only one source gives the target: stays out (look-alikes aren't proof)
    ({"a": {"Q"}, "b": {"P"}}, None, None, "sources disagree"),
    ({"a": {"Q"}, "b": {"Q"}, "c": {"P"}}, None, None, "sources disagree"),
    ({"a": {"Q"}, "b": {"U"}, "c": {"P"}}, None, None, "sources disagree"),
    # the target is one no source gives: stays out
    ({"a": {"Q"}, "b": {"U"}, "c": {"U"}}, None, None, "sources disagree"),
    # different signs: stays out
    ({"a": {"Q"}, "b": {"R"}}, None, None, "sources disagree"),
    ({"a": {"P"}, "b": {"Q"}, "c": {"R"}}, None, None, "sources disagree"),
    ({"a": {"T"}, "b": {"Q"}}, None, None, "sources disagree"),
    # a target of two characters: stays out
    ({"a": {"S"}, "b": {"PP"}, "c": {"PP"}}, None, None, "sources disagree"),
    # a source that contradicts itself is refused before this step
    ({"a": {"Q", "R"}, "b": {"P"}}, None, None, "a source contradicts itself"),
    # a paper's value wins over the same-sign target, and a failed settlement isn't rescued by it
    ({"a": {"Q"}, "b": {"P"}, "c": {"Q"}}, "Q", "Q", None),
    ({"a": {"Q"}, "b": {"P"}, "c": {"P"}}, "Q", None, "sources disagree"),
])
def test_the_same_sign_step_writes_only_one_sign_a_source_gives_and_never_over_a_paper(
        votes: dict[str, set[str]], settled: str | None, kept: str | None, reason: str | None):
    table, left, done, same_sign = _builder().combine(
        {("G", "N1"): votes}, {("G", "N1"): settled} if settled else None, SIGNS)
    assert table.get("G", {}).get("N1") == kept
    assert left == ({} if reason is None else {reason: ["G N1"]})
    written = kept is not None and settled is None
    assert same_sign == ({"G N1": {"text": kept, "values": {s: next(iter(v)) for s, v in votes.items()}}}
                         if written else {})
    assert bool(done) == (kept is not None and settled is not None)


def test_the_same_sign_step_leaves_different_signs_out_of_the_table():
    """MathPack's afii9828: one source gives two different signs for it (a gamma and a much-less-than)."""
    doc = _doc()
    assert "afii9828" not in doc["groups"]["MathPack"]["names"]


def test_the_table_is_what_the_builder_makes_from_its_pinned_sources():
    """Needs the sources on disk (``tools/build_glyphnames.py --sources DIR --fetch`` downloads them);
    the release runs the same comparison with ``--check``."""
    folder = os.environ.get("PDFINTAKE_GLYPH_SOURCES")
    if not folder:
        pytest.skip("PDFINTAKE_GLYPH_SOURCES isn't set (a folder of the pinned sources)")
    doc, _left, _overruled, _same_sign = _builder().build(Path(folder))
    assert json.dumps(doc, ensure_ascii=False, indent=1) + "\n" == TABLE.read_text(encoding="utf-8")
