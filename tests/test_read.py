"""``ocrtext.py``: the text ``pdfintake read`` gives a PDF or an image, without writing the PDF.

The rule it is held to: ``read`` gives the text ``run`` would give, page by page, and where ``run``
would write nothing or refuse the file, the text the file already has. So most tests run both on one
input and compare, through ``assert_read_equals_run`` and ``assert_read_equals_text``, which
``e2e/test_read_e2e.py`` uses too, with the real readers. Here the engines are test_flow's fakes.
Every page, text and password is made up, and every test also proves that the input wasn't touched
and that nothing was left behind.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import pikepdf
import pytest

from fixtures import build
from fixtures import garbled as G
from fixtures import refusal_shells as shells
from pdfintake import errors, flow, ocrtext, record, thorough
from pdfintake.errors import EXIT_FAILED, EXIT_REFUSED, InputChanged, PdfIntakeError, Refused, UsageError, VerifyFailed
from pdfintake.ocr import pipeline
from pdfintake.ocrtext import ReadOptions
from pdfintake.pdf import layertext, strip, verify
from pdfintake.pdf.layertext import TextExport

from test_flow import (EN_LINES, HU_LINES, PASSWORD, REPO, Env, _locked_pdf, env, image_pdf, page_image,  # noqa: F401
                       private_file, scandinavian, smooth_photo, text_pdf, untouched)
from test_text import _doc_table

SCHEMA = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "pdfintake-text.v1.schema.json"
PRINTED = "Example text that is printed."
# An old text layer with several times the characters the fakes' made-up reads have.
OLD_LINES = tuple(f"Old layer line {n} of the example ledger for Jane Doe, kept at example.com" for n in range(1, 13))


@pytest.fixture(autouse=True)
def _nothing_left(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """No saved password list of this computer's, and after each test nothing in the cache but what a run left."""
    from pdfintake import passwords

    monkeypatch.setattr(passwords, "_config_root", lambda: tmp_path / "config")
    e: Env = request.getfixturevalue("env")
    yield
    assert e.work_left() == []


def left_behind(cache: Path) -> dict[str, tuple[int, str] | None]:
    """Everything under a cache folder: each file's size and hash, and None for a folder. The bare
    ``work`` folder every call makes its own folder in doesn't count."""
    if not cache.is_dir():
        return {}
    found = {p.relative_to(cache).as_posix(): p for p in cache.rglob("*")}
    return {name: (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()) if p.is_file() else None
            for name, p in sorted(found.items()) if name != "work"}


def read_all(*paths: Path, **options: Any) -> list[TextExport]:
    opts = ReadOptions(**options)
    with ocrtext.reading(opts, paths) as batch:
        return [ocrtext.read_document(p, opts, batch, input_no=n) for n, p in enumerate(paths, start=1)]


def read_one(path: Path, **options: Any) -> TextExport:
    return read_all(path, **options)[0]


def texts(got: TextExport) -> list[str]:
    return [p.text for p in got.lines]


# What only a call that reads the pages itself can say, so ``text --record`` never has it.
ONLY_READ = frozenset(record.READ_FLAGS) - frozenset(record.TEXT_FLAGS)
NO_PACK = {"no_pack_for_language", "pack_not_installed", "pack_broken"}


def run_text(path: Path, **options: Any) -> tuple[record.Record, TextExport, set[int], set[int]]:
    """``run --no-thorough`` on ``path``: its record, what ``text --record`` gives for the PDF it wrote, and
    the pages (from 1) it wrote a layer on and those with words it could write none of, both taken from
    the layer writer itself."""
    from pdfintake.pdf import textlayer

    wrote: set[int] = set()
    lost: set[int] = set()
    real = textlayer.write_layer

    def noted(pdf: Any, pages: Any, *a: Any, **k: Any) -> Any:
        rep = real(pdf, pages, *a, **k)
        wrote.update(i + 1 for i, t in rep.expected_text.items() if t.strip())
        lost.update({lp.index + 1 for lp in pages if lp.lines} - wrote)
        return rep

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(textlayer, "write_layer", noted)
        rec = flow.run([path], flow.RunOptions(thorough=False, overwrite=True, **options))[0]
    assert rec.exit == 0 and rec.output is not None, [s["step"] for s in rec.steps if s["status"] == "failed"]
    return rec, layertext.read(Path(rec.output["path"]), record_id=rec.id), wrote, lost


def _keeps_old_words(rec: record.Record, page: int, wrote: set[int], own: str) -> bool:
    """The second exception, worked out from ``run``'s own record: an old layer was taken out of this
    page, and the new read is empty, or shorter by ``run``'s test in a language or pack nobody could name.
    A language the page took from the document's other pages isn't named, unless ``--lang`` names it."""
    from pdfintake.pdf import classify

    said = {w.code for w in rec.warnings if w.page == page}
    if "existing_layer_replaced" not in said or not own:
        return False
    if page not in wrote:
        return True
    (entry,) = [e for e in rec.pages if e["page"] == page]
    first = entry["languages"][0] if entry["languages"] else None
    taken = first is not None and (first["by"] == "document"
                                   or (first["by"] == "pack_script" and entry["script"]["by"] == "vote"))
    named = first is not None and (not taken or first["tag"] in rec.options["lang"])
    return ("layer_shrank" in said and (not named or bool(said & NO_PACK))
            and classify.garble_ratio(own) < classify.GARBLE_LIMIT)


def assert_read_equals_run(path: Path, e: Any, *, old_words: Collection[int] = (), own: Path | None = None,
                           **options: Any) -> TextExport:
    """The rule: ``read`` leaves nothing in ``e.cache`` and gives, page by page, the text, language and
    pack that ``text --record`` gives for the PDF ``run`` writes, and the same ``layer`` and flags after
    three named translations. ``old_words`` are the pages that keep the file's own words, which has to be
    exactly what ``run``'s record says; ``own`` is the unlocked copy of a locked file, for those."""
    before = left_behind(e.cache)
    got = read_one(path, **options)
    assert left_behind(e.cache) == before
    rec, want, wrote, lost = run_text(path, **options)
    assert [p.page for p in got.lines] == [p.page for p in want.lines]
    replaced = any(w.code == "existing_layer_replaced" for w in rec.warnings)
    file_has = {p.page: p for p in layertext.read(own or path).lines} if replaced else {}
    kept = {n for n, p in file_has.items() if _keeps_old_words(rec, n, wrote, p.text)}
    assert kept == set(old_words)
    read_by = {n["page"]: any(r["status"] in pipeline.WORKING for r in n["readers"]) for n in rec.pages}
    for p, w in zip(got.lines, want.lines, strict=True):
        if p.page in kept:
            x = file_has[p.page]
            assert (p.page, p.text == x.text, p.layer) == (p.page, True, x.layer)
            assert (p.lang, p.lang_basis, p.pack) == (None, None, None)
            assert not {"layer_shrank", "no_text_found", "no_text_layer"} & set(p.flags)
            continue
        assert (p.page, p.text == w.text) == (p.page, True)
        assert (p.page, p.lang, p.lang_basis, p.pack) == (w.page, w.lang, w.lang_basis, w.pack)
        layer, flags = w.layer, set(w.flags)
        if read_by.get(p.page):                        # 1. a page read has read, whatever else is drawn on it
            layer = "pdfintake" if p.page in wrote else layer
            flags.discard("image_text_not_read")
        # 2. a page it looked at and found empty; one with words the layer couldn't carry isn't
        if "no_text_layer" in flags and p.page in read_by and p.page not in lost:
            flags.discard("no_text_layer")
            if read_by[p.page]:                        # ... or, with no reader left, the code that says so
                flags.add("no_text_found")
            else:
                assert "no_layer_readers_failed" in flags
        extra = ONLY_READ - {"no_text_found"}          # 3. what a run's PDF can't say
        assert (p.page, p.layer, set(p.flags) - extra) == (w.page, layer, flags)
    return got


def assert_read_equals_text(path: Path, e: Any, *, code: str | None = None, own: Path | None = None,
                            **options: Any) -> TextExport:
    """Where ``run`` writes nothing (``code`` None) or refuses the file (its code): ``read`` leaves nothing
    behind and gives the words ``text`` gives for the file, or for ``own``, a locked one's unlocked copy."""
    before = left_behind(e.cache)
    got = read_one(path, **options)
    assert left_behind(e.cache) == before
    rec = flow.run([path], flow.RunOptions(thorough=False, **options))[0]
    assert rec.output is None and (rec.refusal or {}).get("code") == code
    want = layertext.read(own or path)
    assert [(p.page, p.layer) for p in got.lines] == [(p.page, p.layer) for p in want.lines]
    assert [a.text == b.text for a, b in zip(got.lines, want.lines, strict=True)] == [True] * len(want.lines)
    assert [c for c in codes_of(got) if c != "no_text_layer"] == ([code] if code else [])
    return got


def old_layer_page(lines: tuple[str, ...] = OLD_LINES) -> build.PageSpec:
    texts = tuple(build.TextSpec(t, y=740.0 - 20 * i, size=9.0, mode=3) for i, t in enumerate(lines))
    return build.PageSpec(images=(build.ImageSpec(page_image()),), texts=texts)


def scan_page() -> build.PageSpec:
    return build.PageSpec(images=(build.ImageSpec(page_image()),))


def printed_page() -> build.PageSpec:
    return build.PageSpec(texts=(build.TextSpec(PRINTED),))


def codes_of(got: TextExport) -> list[str]:
    return [w["code"] for w in got.header()["warnings"]]


# --------------------------------------------------------------------------- the same text as run's

def test_a_scan_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = image_pdf(tmp_path / "Scan.pdf", 2)
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert all("4521" in p.text and p.layer == "pdfintake" and "no_text_layer" not in p.flags for p in got.lines)
    assert (got.lines[0].lang, got.lines[0].pack) == (["en"], "en")


def test_a_born_digital_pdf_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = text_pdf(tmp_path / "Letter.pdf")
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert texts(got) == [PRINTED] and got.lines[0].layer == "other"
    assert env.reader.reads == []                      # nothing to read, so no engine looked


def test_an_image_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = tmp_path / "Photo.png"
    page_image().save(src)
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert "4521" in got.lines[0].text and got.lines[0].layer == "pdfintake"


def test_a_locked_pdf_with_a_saved_password_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = _locked_pdf(tmp_path / "Statement.pdf")
    pw = private_file(tmp_path / "saved-passwords", [PASSWORD])
    untouched(src, pw)
    got = assert_read_equals_run(src, env, passwords_file=pw)
    assert "4521" in got.lines[0].text
    assert got.source_sha256 == flow.integrity.sha256_file(src)      # the user's file, not the opened copy


def test_a_repaired_font_map_reads_as_run_writes_it(env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    untouched):
    from pdfintake.pdf import fontprog

    chars = "".join(chr(c) for c in range(0x20, 0x7F))
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "ExampleSerif-Regular.ttf").write_bytes(G.shape_font(chars).data)
    refs = fontprog.ReferenceIndex([tmp_path / "fonts"])
    monkeypatch.setattr(flow, "_font_index", lambda: refs)
    src = G.garbled_pdf(tmp_path / "Report.pdf", [G.Page(G.lines_of(["Quarterly figures for Jane Doe"]))],
                        [G.FontSpec(G.shape_font(chars, order=chars[::-1], cmap=False, names=False))])
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert "Quarterly" in got.lines[0].text
    assert got.options is not None and got.options["font_maps_repaired"] is True


def test_a_page_read_only_as_evidence_for_a_font_map_counts_as_looked_at(env: Env, tmp_path: Path, untouched,
                                                                         monkeypatch: pytest.MonkeyPatch):
    from pdfintake.pdf import fontprog

    monkeypatch.setattr(flow, "_font_index", lambda: fontprog.ReferenceIndex([tmp_path / "no-fonts"]))
    chars = "".join(chr(c) for c in range(0x20, 0x7F))
    src = G.garbled_pdf(tmp_path / "Report.pdf", [G.Page(G.lines_of(EN_LINES))],
                        [G.FontSpec(G.shape_font(chars, order=chars[::-1], cmap=False, names=False))])
    untouched(src)
    got = read_one(src)
    assert env.reader.reads != [] and got.route == "ocr"
    assert got.packs == [{"id": "en", "version": "1.0.0"}] and "fakeocr" in (got.engines or {})
    assert left_behind(env.cache) == {}


# --------------------------------------------------------------------------- the words table, row by row

def test_a_page_whose_old_layer_was_replaced_has_the_new_words(env: Env, tmp_path: Path, untouched):
    src = build.write_pdf(tmp_path / "Old.pdf", [old_layer_page(("The exarnple",))])
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert "4521" in got.lines[0].text and "exarnple" not in got.lines[0].text
    assert got.lines[0].layer == "pdfintake" and "layer_shrank" not in got.lines[0].flags


def test_a_pdf_run_adds_nothing_to_gives_its_own_words(env: Env, tmp_path: Path, untouched):
    # The old layer is taken out in the build and nothing is written in its place, so run writes nothing:
    # the build's page is empty, the file's isn't.
    env.lines = {"*": []}
    src = build.write_pdf(tmp_path / "Faded.pdf", [old_layer_page(), printed_page()])
    untouched(src)
    got = assert_read_equals_text(src, env)
    assert OLD_LINES[0] in got.lines[0].text
    assert got.lines[0].layer == "other" and got.lines[0].pack is None
    assert got.warnings == [] and got.route == "ocr"


def test_a_signed_pdf_nothing_was_found_on_gives_its_own_words(env: Env, tmp_path: Path, untouched):
    # The build draws the signature's text into page 1, but nothing was read on page 2, so run writes no copy.
    env.lines = {"*": []}
    src = tmp_path / "Signed.pdf"
    src.write_bytes(shells._sign(build.pdf_bytes([printed_page(), scan_page()]), box=(300, 50, 500, 100)))
    untouched(src)
    got = assert_read_equals_text(src, env)
    assert texts(got) == [PRINTED, ""]
    assert "no_text_found" in got.lines[1].flags


def test_an_old_layer_stays_where_the_new_read_found_nothing(env: Env, tmp_path: Path, untouched,
                                                             monkeypatch: pytest.MonkeyPatch):
    # Page 2 gets a layer, so the words come from the build; page 1's new read is empty.
    monkeypatch.setattr(Env, "text", lambda self, lang, page: [] if page == 0 else list(EN_LINES))
    src = build.write_pdf(tmp_path / "Half.pdf", [old_layer_page(), scan_page()])
    untouched(src)
    got = assert_read_equals_run(src, env, old_words={1})
    assert got.lines[0].text == layertext.read(src).lines[0].text and OLD_LINES[0] in got.lines[0].text
    assert (got.lines[0].layer, got.lines[0].lang, got.lines[0].pack) == ("other", None, None)
    assert not {"no_text_layer", "no_text_found", "layer_shrank"} & set(got.lines[0].flags)
    assert "4521" in got.lines[1].text and got.lines[1].layer == "pdfintake"


def test_an_old_layer_beats_a_shorter_read_without_the_languages_pack(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": list(HU_LINES)}                  # the hu pack isn't installed, and may not be fetched
    src = build.write_pdf(tmp_path / "Foreign.pdf", [old_layer_page()])
    untouched(src)
    got = assert_read_equals_run(src, env, old_words={1}, fetch="never")
    assert got.lines[0].text == layertext.read(src).lines[0].text
    assert "pack_not_installed" in got.lines[0].flags and "layer_shrank" not in got.lines[0].flags
    assert (got.lines[0].lang, got.lines[0].pack) == (None, None)


def test_a_garbled_old_layer_never_beats_a_read_that_wrote_something(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": list(HU_LINES)}
    garbled = tuple("\x01\x02\x03\x04\x05\x06" * 10 for _ in OLD_LINES)
    src = build.write_pdf(tmp_path / "Garbled.pdf", [old_layer_page(garbled)])
    untouched(src)
    got = assert_read_equals_run(src, env, fetch="never")
    assert got.lines[0].layer == "pdfintake" and "virágok" in got.lines[0].text
    assert "layer_shrank" in got.lines[0].flags


@pytest.mark.parametrize("more", [False, True], ids=["alone", "beside a page that was read"])
@pytest.mark.parametrize("good,flagged", [(19, True), (20, False)])
def test_kept_old_words_are_garbled_from_the_limit_on(env: Env, tmp_path: Path, untouched, good: int, flagged: bool,
                                                      more: bool, monkeypatch: pytest.MonkeyPatch):
    # One unreadable character among 20 is the limit, among 21 it is under it. The new read of page 1 is empty.
    from pdfintake.pdf import classify

    monkeypatch.setattr(Env, "text", lambda self, lang, page: [] if page == 0 else list(EN_LINES))
    old = old_layer_page(tuple("\x01" + "abcdefghijklmnopqrst"[:good] for _ in range(4)))
    src = build.write_pdf(tmp_path / "Garbled.pdf", [old, scan_page()] if more else [old])
    untouched(src)
    own = layertext.read(src).lines[0].text
    assert (classify.garble_ratio(own) >= classify.GARBLE_LIMIT) is flagged and own.count("a") == 4
    got = assert_read_equals_run(src, env, old_words={1}) if more else assert_read_equals_text(src, env)
    assert got.lines[0].text == own and ("garbled_text" in got.lines[0].flags) is flagged


def test_exactly_80_percent_of_the_old_characters_isnt_shorter(env: Env, tmp_path: Path, untouched):
    # The new text comes without its language's pack, so only its length decides.
    def count(texts: Any) -> int:
        return sum(1 for t in texts for c in t if not c.isspace())

    env.lines = {"*": list(HU_LINES[:-1]) + [HU_LINES[-1].rstrip(".")]}
    while count(env.lines["*"]) % 4:                   # so that a whole number of old characters is the limit
        env.lines["*"][-1] = env.lines["*"][-1][:-1]
    limit = count(env.lines["*"]) * 5 // 4
    for old, kept in ((limit, False), (limit + 1, True)):
        rows = ["o" * min(40, old - at) for at in range(0, old, 40)]
        assert count(rows) == old
        src = build.write_pdf(tmp_path / f"Old{old}.pdf", [old_layer_page(tuple(rows))])
        untouched(src)
        got = assert_read_equals_run(src, env, old_words={1} if kept else (), fetch="never")
        assert got.lines[0].text.startswith("ooo") is kept
        assert "layer_shrank" not in got.lines[0].flags
        if not kept:
            assert count(texts(got)) * 5 == old * 4


def test_an_old_layer_beats_a_shorter_read_in_a_language_nobody_could_name(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": ["zq 12"]}
    src = build.write_pdf(tmp_path / "Unnamed.pdf", [old_layer_page()])
    untouched(src)
    got = assert_read_equals_run(src, env, old_words={1})
    assert not NO_PACK & set(got.lines[0].flags)       # no pack was missing: the language is all that is
    assert got.lines[0].text == layertext.read(src).lines[0].text and "zq" not in got.lines[0].text


def test_an_old_layer_beats_a_shorter_read_in_a_language_the_page_only_inherited(
        env: Env, tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch):
    # Page 1 is plainly English; on the faded page 2 a reader finds two scraps that say nothing.
    monkeypatch.setattr(Env, "text", lambda self, lang, page: list(EN_LINES) if page == 0 else ["zq 12"])
    src = build.write_pdf(tmp_path / "Two.pdf", [scan_page(), old_layer_page()])
    untouched(src)
    for options in ({}, {"lang": ("hu",), "fetch": "never"}):   # the document's English is firm: --lang hu leaves it
        got = assert_read_equals_run(src, env, old_words={2}, **options)
        assert got.lines[1].text == layertext.read(src).lines[1].text and "zq" not in got.lines[1].text
        assert got.lines[0].lang == ["en"] and not NO_PACK & set(got.lines[1].flags)
    rec = run_text(src)[0]
    assert [e["languages"][0]["by"] for e in rec.pages] == ["langid", "document"]
    for options in ({"lang": ("en",)}, {"lang": (" EN ",)}, {"force_lang": ("en",)}):      # the caller named it
        got = assert_read_equals_run(src, env, **options) if options != {"lang": (" EN ",)} else read_one(src, **options)
        assert (got.lines[1].text, got.lines[1].lang) == ("zq 12", ["en"]), options
        assert "layer_shrank" in got.lines[1].flags


@pytest.mark.parametrize("lang", ["no", "nb", "gmq", "sv"])
def test_a_shorter_read_wins_however_the_caller_named_the_pages_pack(scandinavian: Env, tmp_path: Path, untouched,
                                                                     monkeypatch: pytest.MonkeyPatch, lang: str):
    env = scandinavian
    env.installed_ids.add("gmq")
    letter = ["Pakken kommer fredag med budet til kontoret.", "Butikken har stengt hele mandagen denne uka.",
              "Pakken ligger i skapet til venstre for deg."]
    monkeypatch.setattr(Env, "text", lambda self, lang, page: letter if page == 0 else ["zq 12"])
    src = build.write_pdf(tmp_path / "Two.pdf", [scan_page(), old_layer_page()])
    untouched(src)
    second = read_one(src, lang=(lang,)).lines[1]
    assert (second.text, second.lang, second.pack) == ("zq 12", ["no"], "gmq") and "layer_shrank" in second.flags
    assert read_one(src).lines[1].text == layertext.read(src).lines[1].text       # nobody named it: the old words


def test_a_shorter_read_in_a_language_told_on_the_page_wins_beside_another_page(
        env: Env, tmp_path: Path, untouched):
    src = build.write_pdf(tmp_path / "Two.pdf", [scan_page(), old_layer_page()])
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert run_text(src)[0].pages[1]["languages"][0]["by"] != "document"
    assert "4521" in got.lines[1].text and "layer_shrank" in got.lines[1].flags


def test_a_shorter_read_in_the_likeliest_language_wins_as_the_docs_say(env: Env, tmp_path: Path, untouched):
    unsure = ["Das Haus und le livre sont in der Stadt avec les amis", "total net brut taxe montant konto betrag summe"]
    for last, kept in (("the garden and the table of the house", False), ("Der Garten und der Tisch", True)):
        env.lines = {"*": [*unsure, last]}             # English is the likeliest, or German, which has no pack here
        src = build.write_pdf(tmp_path / f"Mixed{kept}.pdf", [old_layer_page((*OLD_LINES, last))])
        untouched(src)
        got = assert_read_equals_run(src, env, old_words={1} if kept else ())
        flags = set(got.lines[0].flags)
        assert "language_uncertain" in flags and ("layer_shrank" in flags) is not kept
        assert ("no_pack_for_language" in flags) is kept and (OLD_LINES[0] in got.lines[0].text) is kept
    doc = (REPO / "docs" / "text-output.md").read_text(encoding="utf-8")
    (rule,) = [ln for ln in doc.splitlines() if ln.startswith("2. **The new read of an old text layer is worse.**")]
    assert "so does the likeliest one on a page flagged `language_uncertain`" in rule


def test_codes_given_as_one_name_the_language_as_separate_ones_do(env: Env, tmp_path: Path, untouched,
                                                                  monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Env, "text", lambda self, lang, page: list(HU_LINES) if page == 0 else ["zq 12"])
    src = build.write_pdf(tmp_path / "Two.pdf", [scan_page(), old_layer_page()])
    untouched(src)
    apart, joined = (read_one(src, lang=lang) for lang in (("hu", "en"), ("hu, EN",)))
    assert apart.options == joined.options and texts(apart) == texts(joined)
    assert joined.lines[1].text == "zq 12" and "layer_shrank" in joined.lines[1].flags


def test_a_script_only_the_documents_vote_gave_isnt_a_named_language():
    from types import SimpleNamespace as NS

    def page(n: int, by: str, script: str, pack: str = "th") -> dict[str, Any]:
        return {"page": n, "pack": pack, "languages": [{"tag": pack, "by": by}], "script": {"by": script}}

    index = NS(for_language=lambda code: [NS(id="th")] if code == "tha" else [])
    pages = [page(1, "pack_script", "osd"), page(2, "pack_script", "vote"), page(3, "langid", "vote", "en"),
             page(4, "document", "osd", "en"), page(5, "forced", "vote"), page(6, "hint", "vote"),
             {"page": 7, "pack": "en", "languages": [], "script": {"by": "none"}}]
    for lang, want in (((), {1, 3}), (("tha",), {3}), (("th",), {3}), (("en",), {1}), (("none",), {1, 3})):
        d: Any = NS(rec=NS(pages=pages), opts=NS(lang=lang), batch=NS(index=lambda: index))
        assert ocrtext._inherited(d) == want, lang


def test_a_shorter_read_in_a_named_language_wins_and_says_so(env: Env, tmp_path: Path, untouched):
    src = build.write_pdf(tmp_path / "Long.pdf", [old_layer_page()])
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert got.lines[0].layer == "pdfintake" and "4521" in got.lines[0].text
    assert "layer_shrank" in got.lines[0].flags


def _xfa(data: bytes) -> bytes:
    with pikepdf.open(io.BytesIO(data)) as pdf:
        packet = pdf.make_stream(b'<xdp:xdp xmlns:xdp="http://ns.adobe.com/xdp/"><template/></xdp:xdp>')
        pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(Fields=pikepdf.Array([]), XFA=packet))
        out = io.BytesIO()
        pdf.save(out)
    return out.getvalue()


@pytest.mark.parametrize("code,data", [
    ("xfa", lambda: _xfa(build.pdf_bytes([printed_page()]))),
    ("xmp_unreadable", shells.xmp_unreadable),
    ("detectors_disagree", shells.orphan_byterange),
])
def test_a_pdf_run_refuses_gives_its_own_words_and_says_why(env: Env, tmp_path: Path, untouched, code: str,
                                                            data: Callable[[], bytes]):
    src = tmp_path / "Form.pdf"
    src.write_bytes(data())
    untouched(src)
    got = assert_read_equals_text(src, env, code=code)
    assert any(texts(got)) and codes_of(got) == [code] and got.route == "layer"
    assert got.header()["warnings"][0]["message"] == record.READ_REASONS[code]


def test_a_locked_xfa_form_is_read_from_the_opened_copy(env: Env, tmp_path: Path, untouched):
    src = tmp_path / "LockedForm.pdf"
    src.write_bytes(shells.encrypt(_xfa(build.pdf_bytes([printed_page()])), user=PASSWORD))
    pw = private_file(tmp_path / "saved-passwords", [PASSWORD])
    untouched(src, pw)
    got = read_one(src, passwords_file=pw)
    assert texts(got) == [PRINTED] and codes_of(got) == ["xfa"]


def test_a_scan_run_refuses_is_said_to_have_no_text_layer(env: Env, tmp_path: Path, untouched):
    # Nobody looked at the page, so it is never no_text_found.
    src = tmp_path / "ScannedForm.pdf"
    src.write_bytes(_xfa(build.pdf_bytes([scan_page()])))
    untouched(src)
    got = read_one(src)
    assert [(p.text, p.flags) for p in got.lines] == [("", ["no_text_layer"])]
    assert codes_of(got) == ["no_text_layer", "xfa"] and got.route == "layer"


def deep_forms_pdf(path: Path) -> Path:
    """An old invisible layer on a page whose forms nest deeper than the strip follows."""
    with pikepdf.open(build.write_pdf(path, [old_layer_page()]), allow_overwriting_input=True) as pdf:
        def form(content: bytes, resources: pikepdf.Dictionary) -> Any:
            return pdf.make_indirect(pikepdf.Stream(pdf, content, Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Form,
                                                    BBox=pikepdf.Array([0, 0, 600, 800]), Resources=resources))

        inner = form(b"q Q", pikepdf.Dictionary())
        for _ in range(strip.MAX_FORM_DEPTH + 2):
            inner = form(b"q /N Do Q", pikepdf.Dictionary(XObject=pikepdf.Dictionary(N=inner)))
        page = pdf.pages[0]
        page.obj.Resources.XObject["/Deep"] = inner
        page.contents_add(pdf.make_stream(b"q /Deep Do Q"), prepend=False)
        pdf.save(path)
    return path


def test_an_old_layer_that_cant_be_taken_out_is_what_read_gives(env: Env, tmp_path: Path, untouched):
    src = deep_forms_pdf(tmp_path / "Nested.pdf")
    untouched(src)
    rec = flow.run([src], flow.RunOptions(thorough=False))[0]
    assert rec.exit == EXIT_FAILED and "internal_error" in json.dumps(rec.steps)    # run keeps failing as it did
    got = read_one(src)
    assert texts(got) == texts(layertext.read(src)) and OLD_LINES[0] in got.lines[0].text
    assert codes_of(got) == ["old_layer_not_removed"]


# --- a check of the new text that fails

CHECKS: dict[str, Any] = {
    "text_retention": lambda built, expected, **_: [verify.Check("text_retention", False, "made up", 1)],
    "off_page_glyphs": lambda built, **_: verify.Check("off_page_glyphs", False, "made up"),
}


@pytest.fixture(params=sorted(CHECKS))
def failing_check(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(verify, request.param, CHECKS[request.param])
    return request.param


def test_a_plain_scan_whose_check_fails_is_an_error(env: Env, tmp_path: Path, untouched, failing_check: str):
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    with pytest.raises(VerifyFailed) as err:
        read_one(src)
    assert (err.value.code, err.value.exit_code) == ("verify_failed", EXIT_FAILED)
    assert not any(line in str(err.value) for line in EN_LINES)


def test_an_image_whose_check_fails_is_an_error(env: Env, tmp_path: Path, untouched, failing_check: str):
    src = tmp_path / "Photo.png"
    page_image().save(src)
    untouched(src)
    with pytest.raises(VerifyFailed) as err:
        read_one(src)
    assert (err.value.code, err.value.exit_code) == ("verify_failed", EXIT_FAILED)


def test_a_pdf_with_words_whose_check_fails_gives_its_own_words(env: Env, tmp_path: Path, untouched,
                                                                failing_check: str):
    src = build.write_pdf(tmp_path / "Old.pdf", [old_layer_page()])
    untouched(src)
    got = read_one(src)
    assert texts(got) == texts(layertext.read(src)) and OLD_LINES[0] in got.lines[0].text
    assert codes_of(got) == ["verify_failed"]
    assert (got.lines[0].lang, got.lines[0].pack, got.lines[0].layer) == (None, None, "other")
    assert got.options is not None and got.options["font_maps_repaired"] is False


def test_a_mixed_pdf_whose_check_fails_never_calls_the_scan_empty(env: Env, tmp_path: Path, untouched,
                                                                  failing_check: str):
    # A reader found words on page 2, so it can't be no_text_found: it keeps the file's own flag.
    src = build.write_pdf(tmp_path / "Mixed.pdf", [printed_page(), scan_page()])
    untouched(src)
    got = read_one(src)
    assert texts(got) == [PRINTED, ""] and codes_of(got) == ["verify_failed"]
    assert got.lines[1].flags == ["no_text_layer"] and got.lines[1].layer == "none"
    assert (got.lines[1].lang, got.lines[1].pack) == (None, None)


def test_a_failed_font_map_check_is_a_failed_check(env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                   untouched):
    from pdfintake.pdf import fontprog

    chars = "".join(chr(c) for c in range(0x20, 0x7F))
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "ExampleSerif-Regular.ttf").write_bytes(G.shape_font(chars).data)
    refs = fontprog.ReferenceIndex([tmp_path / "fonts"])
    monkeypatch.setattr(flow, "_font_index", lambda: refs)
    monkeypatch.setattr(verify, "fonts_mapped", lambda *a, **k: verify.Check("fonts_mapped", False, "made up"))
    src = G.garbled_pdf(tmp_path / "Report.pdf", [G.Page(G.lines_of(["Quarterly figures for Jane Doe"]))],
                        [G.FontSpec(G.shape_font(chars, order=chars[::-1], cmap=False, names=False))])
    untouched(src)
    got = read_one(src)
    assert codes_of(got) == ["verify_failed"] and "Quarterly" not in got.lines[0].text


def test_words_written_outside_the_page_fail_the_check(env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       untouched):
    # The real check, on a word that really lies below the page: it has to look at the page read worked on.
    from pdfintake.pdf import textlayer

    real = textlayer.write_layer

    def outside(pdf: Any, pages: Any, *a: Any, **k: Any) -> Any:
        rep = real(pdf, pages, *a, **k)
        helvetica = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                       BaseFont=pikepdf.Name.Helvetica)
        for i in rep.expected_text:
            pdf.pages[i].add_resource(helvetica, pikepdf.Name.Font, pikepdf.Name("/Below"))
            pdf.pages[i].contents_add(pdf.make_stream(b"BT /Below 12 Tf 72 -100 Td (Outside) Tj ET"), prepend=False)
        return rep

    monkeypatch.setattr(textlayer, "write_layer", outside)
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    with pytest.raises(VerifyFailed) as err:
        read_one(src)
    assert [c.name for c in err.value.checks] == ["off_page_glyphs"]


def test_the_off_page_check_looks_at_the_pages_run_checks(env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          untouched):
    # Page 1 has words of its own outside the page, which are none of read's; page 2 is only turned; page 3 is read.
    seen: list[set[int] | None] = []
    real = verify.off_page_glyphs

    def noted(built: Path, *, pages: Collection[int] | None = None) -> Any:
        seen.append(None if pages is None else set(pages))
        return real(built, pages=pages)

    monkeypatch.setattr(verify, "off_page_glyphs", noted)
    monkeypatch.setattr(Env, "text", lambda self, lang, page: [] if page == 1 else list(EN_LINES))
    outside = build.PageSpec(texts=(build.TextSpec(PRINTED), build.TextSpec("Outside the page.", y=-100.0)))
    turned = build.PageSpec(rotate=90, images=(build.ImageSpec(page_image()),))
    src = build.write_pdf(tmp_path / "Three.pdf", [outside, turned, scan_page()])
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert codes_of(got) == [] and "4521" in got.lines[2].text
    assert seen == [{1, 2}, {1, 2}]                    # read's, then run's


# --------------------------------------------------------------------------- codes, header and producer

def test_a_page_read_and_found_empty_says_so(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": []}
    src, photo = image_pdf(tmp_path / "Blank.pdf"), tmp_path / "Photo.png"
    page_image().save(photo)
    untouched(src, photo)
    for got in read_all(src, photo):
        assert [(p.text, p.layer) for p in got.lines] == [("", "none")]
        assert "no_text_found" in got.lines[0].flags and "no_text_layer" not in got.lines[0].flags
        assert codes_of(got) == [] and got.route == "ocr"


def _main_reader_finds_nothing(env: Env, page: int | None = None) -> None:
    """The main reader is empty (on ``page`` only, from 0, when given), and the pack takes the other reader's lines over."""
    from pdfintake.langpacks.manifest import StepUse

    read = env.reader.text
    env.reader.text = lambda lang, i: [] if page is None or i == page else read(lang, i)
    env.base = dataclasses.replace(env.base, manifest=dataclasses.replace(env.base.manifest, fills=(
        StepUse("numbers", 1, {}), StepUse("ids", 1, {}), StepUse("lines", 1, {}), StepUse("words", 1, {}))))


def test_words_from_another_reader_than_the_main_one_are_said_everywhere(env: Env, tmp_path: Path, untouched):
    _main_reader_finds_nothing(env)
    src = image_pdf(tmp_path / "Photo.pdf")
    untouched(src)
    rec, text, _wrote, _lost = run_text(src)                    # run, then text --record on what it wrote
    assert rec.exit == 0 and rec.pages[0]["warnings"] == ["main_reader_empty"]
    assert [(w.message, w.page) for w in rec.warnings if w.code == "main_reader_empty"] == [
        (record.WARNING_MESSAGES["main_reader_empty"], 1)]
    assert "main_reader_empty" in text.lines[0].flags and "4521" in text.lines[0].text
    Path(rec.output["path"]).unlink()
    got = assert_read_equals_run(src, env)
    assert "main_reader_empty" in got.lines[0].flags and "agreement_low" not in got.lines[0].flags


def test_kept_old_words_dont_come_from_another_reader(env: Env, tmp_path: Path, untouched):
    # The new read is all the checker's, but it's short and its language can't be named, so the old words stay.
    _main_reader_finds_nothing(env, page=0)
    env.lines = {"*": list(HU_LINES)}
    src = build.write_pdf(tmp_path / "Foreign.pdf", [old_layer_page(), scan_page()])
    untouched(src)
    rec, _text, _wrote, _lost = run_text(src, fetch="never")
    assert "main_reader_empty" in rec.pages[0]["warnings"]
    Path(rec.output["path"]).unlink()
    got = assert_read_equals_run(src, env, old_words={1}, fetch="never")
    assert OLD_LINES[0] in got.lines[0].text and "main_reader_empty" not in got.lines[0].flags


@pytest.mark.parametrize("ref", ["4521 ", ""], ids=["a number taken over", "nothing taken over"])
@pytest.mark.parametrize("check_fails", [False, True], ids=["shorter", "check failed"])
def test_kept_old_words_keep_the_rules_own_warning(env: Env, tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch,
                                                   ref: str, check_fails: bool):
    # main_reader_empty takes agreement_low's place, and isn't said beside old words: agreement_low is again.
    from pdfintake.langpacks.manifest import StepUse

    env.reader.text = lambda lang, i: []
    env.lines = {"*": [f"Ref {ref}marks seven sample items listed below", "carefully written example words fill these lines",
                       "another short passage keeps several plain nouns", "final entries mention orange boxes under tables"]}
    env.base = dataclasses.replace(env.base, manifest=dataclasses.replace(env.base.manifest,
                                                                          fills=(StepUse("numbers", 1, {}),)))
    src = build.write_pdf(tmp_path / "Old.pdf", [old_layer_page()])
    untouched(src)
    rec = flow.run([src], flow.RunOptions(fetch="never"))[0]
    assert ("main_reader_empty" in rec.pages[0]["warnings"]) == bool(ref)
    assert ("agreement_low" in rec.pages[0]["warnings"]) != bool(ref)
    if rec.output is not None:                                  # with nothing to write, run writes no file
        Path(rec.output["path"]).unlink()
    if check_fails:
        monkeypatch.setattr(verify, "off_page_glyphs", CHECKS["off_page_glyphs"])
    got = read_one(src, fetch="never")
    assert OLD_LINES[0] in got.lines[0].text
    assert "agreement_low" in got.lines[0].flags and "main_reader_empty" not in got.lines[0].flags


def test_reads_own_no_text_layer_message_fits_every_way_to_it(env: Env, tmp_path: Path, untouched,
                                                              monkeypatch: pytest.MonkeyPatch):
    # read is already the way to the words, so its sentence names the three reasons and never `run`.
    said = record.READ_NO_TEXT_LAYER
    assert "pdfintake run" not in said and "pdfintake text" not in said
    scan, held = image_pdf(tmp_path / "Scan.pdf"), tmp_path / "Held.pdf"
    held.write_bytes(_xfa(build.pdf_bytes([scan_page()])))
    untouched(scan, held)
    env.lines = {"*": ["Zxq 48"]}                      # too little to tell a language by, so `--lang none` counts
    for option in ({"lang": ("none",)}, {"force_lang": ("none",)}):
        (got,) = read_all(scan, **option)
        assert got.header()["warnings"] == [{"code": "no_text_layer", "message": said, "page": None}], option
        assert f"--{next(iter(option)).replace('_', '-')} none" in said
    known = {w["code"]: w["message"] for w in read_one(held).header()["warnings"]}
    assert set(known) == {"no_text_layer", "xfa"} and known["no_text_layer"] == said
    assert "another warning says this is the text the file already has" in said
    for code, reason in record.READ_REASONS.items():
        assert "this is the text the file already has" in reason, code
    monkeypatch.setattr(Env, "text", lambda self, lang, page: ["\u2603" * 5])
    codes = {w["code"]: w["message"] for w in read_one(scan).header()["warnings"]}
    assert codes["no_text_layer"] == said and "layer_dropped_chars" in codes
    assert "words were found that couldn't be written" in said


def test_a_page_no_reader_was_asked_about_isnt_called_empty(env: Env, tmp_path: Path, untouched):
    # With --force-lang none the page is recorded, but nobody read it: its words are only unread.
    src, photo = image_pdf(tmp_path / "Scan.pdf"), tmp_path / "Photo.png"
    page_image().save(photo)
    untouched(src, photo)
    for got in read_all(src, photo, force_lang=("none",)):
        assert [(p.text, p.layer, p.flags) for p in got.lines] == [("", "none", ["no_text_layer"])]


def test_a_page_whose_words_the_layer_cant_carry_isnt_called_empty(env: Env, tmp_path: Path, untouched,
                                                                   monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Env, "text", lambda self, lang, page: ["\u2603" * 5] if page == 0 else list(EN_LINES))
    one, two, photo = image_pdf(tmp_path / "One.pdf"), image_pdf(tmp_path / "Two.pdf", 2), tmp_path / "Photo.png"
    page_image().save(photo)
    untouched(one, two, photo)
    for got in (read_one(one), assert_read_equals_run(two, env), assert_read_equals_run(photo, env)):
        assert (got.lines[0].text, got.lines[0].layer, got.route) == ("", "none", "ocr")
        assert "no_text_layer" in got.lines[0].flags and "no_text_found" not in got.lines[0].flags
        assert "layer_dropped_chars" in codes_of(got)


def test_a_page_every_reader_failed_on_says_that_instead(env: Env, tmp_path: Path, untouched,
                                                         monkeypatch: pytest.MonkeyPatch):
    from pdfintake.types import EngineRead

    def failed(self: Any, page: Any, *, timeout_s: float) -> EngineRead:
        return EngineRead(self.use_id, self.engine.name, "", self.role, "failed", [], 0.001, "made up", {})

    monkeypatch.setattr("test_flow.FakeSession.read", failed)
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    got = read_one(src)
    assert got.lines[0].text == "" and "no_layer_readers_failed" in got.lines[0].flags
    assert not {"no_text_layer", "no_text_found"} & set(got.lines[0].flags)


def test_the_header_and_producer_say_what_was_used(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": list(HU_LINES)}
    scan, letter = image_pdf(tmp_path / "Scan.pdf"), text_pdf(tmp_path / "Letter.pdf")
    untouched(scan, letter)
    first, second = read_all(letter, scan, lang=("HU, en",))
    head, made = first.header(), first.header()["producer"]
    assert (head["input"], head["record"], head["font_maps"]) == (1, None, "checked")
    assert made["route"] == "layer" and made["packs"] == [] and set(made["engines"]) == {"pdfium", "pypdfium2"}
    head, made = second.header(), second.header()["producer"]
    assert head["input"] == 2 and head["source_sha256"] == flow.integrity.sha256_file(scan)
    assert made["route"] == "ocr"
    assert set(made["engines"]) == {"pdfium", "pypdfium2", "fakeocr", "fakechk"}
    assert made["packs"] == [{"id": "en", "version": "1.0.0"}, {"id": "hu", "version": "1.0.0"}]
    assert made["options"] == {"font_maps_repaired": False, "lang": ["hu", "en"], "force_lang": [],
                               "keep_existing_layer": False, "thorough": False}


def test_every_line_fits_the_schema(env: Env, tmp_path: Path, untouched):
    jsonschema = pytest.importorskip("jsonschema")
    check = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    form = tmp_path / "Form.pdf"
    form.write_bytes(shells.xmp_unreadable())
    mixed = build.write_pdf(tmp_path / "Mixed.pdf", [printed_page(), scan_page(), old_layer_page()])
    untouched(form, mixed)
    for got in read_all(form, mixed):
        for line in (got.header(), *(p.to_json() for p in got.lines)):
            assert [e.message for e in check.iter_errors(line)] == []


def test_the_saved_thorough_setting_is_never_asked(env: Env, tmp_path: Path, untouched,
                                                   monkeypatch: pytest.MonkeyPatch):
    assert ReadOptions().run_options().thorough is False       # never None, which means "the saved setting"
    assert ReadOptions(thorough=True).run_options().thorough is True
    # Saved for real, in the test's own config folder. On a machine without the model a read that asked
    # would show only in the header's thorough_unavailable, on one with it only in the reads.
    thorough._write_setting("on")
    assert thorough.resolve(None) != (False, None)
    monkeypatch.setattr(pipeline, "thorough_use", lambda key: pytest.fail("read asked for a thorough read"))
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    got = read_one(src)
    assert codes_of(got) == [] and "4521" in got.lines[0].text
    assert got.options is not None and got.options["thorough"] is False


# --------------------------------------------------------------------------- packs, errors, nothing left

def test_a_pack_that_cant_be_had_is_tried_once_per_call(env: Env, tmp_path: Path, untouched,
                                                        monkeypatch: pytest.MonkeyPatch):
    env.lines = {"*": list(HU_LINES)}
    env.broken = {"hu"}
    asked: list[str] = []
    real = flow._ensure
    monkeypatch.setattr(flow, "_ensure", lambda entry, **k: (asked.append(entry.id), real(entry, **k))[1])
    scans = [image_pdf(tmp_path / f"Scan{n}.pdf") for n in range(3)]
    untouched(*scans)
    got = read_all(*scans)
    assert asked.count("hu") == 1
    flags = [p.lines[0].flags for p in got]
    assert flags[0] == flags[1] == flags[2] and {"pack_broken"} <= set(flags[0])
    asked.clear()
    flow.run(scans, flow.RunOptions(thorough=False))
    assert asked.count("hu") > 1                       # a run still tries again for each document


def test_a_locked_pdf_no_password_opens_is_refused_by_its_own_name(env: Env, tmp_path: Path, untouched):
    src = _locked_pdf(tmp_path / "Statement.pdf")
    untouched(src)
    with pytest.raises(Refused) as err:
        read_one(src)
    assert (err.value.code, err.value.exit_code) == ("encrypted", EXIT_REFUSED)
    assert str(err.value) == "Statement.pdf needs a password to open, and no saved password opened it."


def test_a_damaged_pdf_and_a_missing_or_unknown_input_are_errors(env: Env, tmp_path: Path):
    broken, unknown = tmp_path / "Broken.pdf", tmp_path / "Notes.txt"
    broken.write_bytes(b"%PDF-1.7\nnothing here\n")
    unknown.write_text("made up notes\n", encoding="utf-8")
    for path, kind, code in ((broken, Refused, "damaged"), (tmp_path / "Gone.pdf", UsageError, "input_missing"),
                             (unknown, UsageError, "unsupported_input")):
        with pytest.raises(kind) as err:
            read_one(path)
        assert err.value.code == code


def test_an_input_changed_while_it_is_read_gives_no_text(env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = image_pdf(tmp_path / "Scan.pdf")
    real = layertext.read

    def saved_meanwhile(*a: Any, **k: Any) -> TextExport:
        got = real(*a, **k)
        image_pdf(src, 2)
        return got

    monkeypatch.setattr(layertext, "read", saved_meanwhile)
    with pytest.raises(InputChanged) as err:
        read_one(src)
    assert err.value.code == "input_changed"


def test_an_unforeseen_failure_is_an_error_without_the_text(env: Env, tmp_path: Path, untouched,
                                                            monkeypatch: pytest.MonkeyPatch):
    def crash(*a: Any, **k: Any) -> None:
        raise RuntimeError(EN_LINES[0])

    monkeypatch.setattr(flow, "_record_pages", crash)
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    with pytest.raises(PdfIntakeError) as err:
        read_one(src)
    assert err.value.code == "internal_error" and EN_LINES[0] not in str(err.value)


def test_read_keeps_no_page_first_read_or_date(env: Env, tmp_path: Path, untouched):
    # An image is what fills all four places a run keeps: pictures, first reads, orientation, the date.
    src = tmp_path / "Photo.png"
    page_image().save(src)
    untouched(src)
    read_one(src)
    assert env.detection_caches() == [] and env.records() == [] and left_behind(env.cache) == {}
    flow.run([src], flow.RunOptions(thorough=False))
    assert env.detection_caches() != []                # the same check sees what a run keeps


def test_reading_checks_its_options_and_starts_no_program(env: Env, tmp_path: Path):
    with pytest.raises(UsageError):
        with ocrtext.reading(ReadOptions(workers=0), []):
            pass
    with ocrtext.reading(ReadOptions(), []):
        with pytest.raises(PermissionError):
            subprocess.run([sys.executable, "-c", ""], check=False)
    assert errors.EXIT_FAILED == 1


# --------------------------------------------------------------------------- the rule, file by file

def five_pages() -> list[build.PageSpec]:
    """Printed, scanned, scanned with an old layer, blank, and a scan with a printed stamp on it."""
    stamp = build.PageSpec(images=(build.ImageSpec(page_image()),), texts=(build.TextSpec("Visible stamp COPY", y=40),))
    return [printed_page(), scan_page(), old_layer_page(("Old invisible words 999",)), build.PageSpec(), stamp]


def with_xmp(data: bytes, xmp: str) -> bytes:
    return shells._with(data, lambda pdf: setattr(pdf.Root, "Metadata", shells._metadata(pdf, xmp)),
                        **shells._keep_streams())


def locked(path: Path, data: bytes, folder: Path) -> tuple[Path, Path, Path]:
    """``data`` locked with PASSWORD at ``path``, the list that opens it, and an unlocked copy to compare with."""
    path.write_bytes(shells.encrypt(data, user=PASSWORD))
    own = folder / "own"
    own.mkdir()
    (own / path.name).write_bytes(data)
    return path, private_file(folder / "saved-passwords", [PASSWORD]), own / path.name


def test_a_mixed_pdf_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = build.write_pdf(tmp_path / "Mixed.pdf", five_pages())
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert [p.layer for p in got.lines] == ["other", "pdfintake", "pdfintake", "none", "other"]
    assert got.lines[3].flags == [] and "999" not in got.lines[2].text      # nobody looked at the blank page


def test_kept_old_layers_read_as_run_writes_them(env: Env, tmp_path: Path, untouched):
    src = build.write_pdf(tmp_path / "Mixed.pdf", five_pages())
    untouched(src)
    got = assert_read_equals_run(src, env, keep_existing_layer=True)
    assert "999" in got.lines[2].text and got.lines[2].layer == "other"


def test_a_partly_repaired_font_map_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched,
                                                          monkeypatch: pytest.MonkeyPatch):
    # The installed font knows half of the letters, so some glyphs stay without a map, and a scan follows.
    from pdfintake.pdf import fontprog

    chars = "".join(chr(c) for c in range(0x20, 0x7F))
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "ExampleSerif-Regular.ttf").write_bytes(G.shape_font("abcdefghijklm ").data)
    refs = fontprog.ReferenceIndex([tmp_path / "fonts"])
    monkeypatch.setattr(flow, "_font_index", lambda: refs)
    env.lines = {"*": []}
    src = G.garbled_pdf(tmp_path / "Report.pdf", [G.Page(G.lines_of(["Quarterly figures for Jane Doe"]))],
                        [G.FontSpec(G.shape_font(chars, order=chars[::-1], cmap=False, names=False))])
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert "font_map_partial" in got.lines[0].flags


def signed_scan() -> bytes:
    return shells._sign(build.pdf_bytes([scan_page()]), box=(300, 50, 500, 100))


def signed_with_a_printed_page() -> bytes:
    return shells._sign(build.pdf_bytes([printed_page(), scan_page()]), box=(300, 50, 500, 100))


@pytest.mark.parametrize("name,data", [
    ("signed", signed_scan),
    ("signed-printed", signed_with_a_printed_page),
    ("pdfa", lambda: with_xmp(build.pdf_bytes([scan_page(), printed_page()]), shells.XMP_PDFA_2B)),
    ("owner-locked", lambda: shells.encrypt(build.pdf_bytes([scan_page(), printed_page()]), user="")),
])
def test_a_pdf_run_only_copies_reads_as_the_copy(env: Env, tmp_path: Path, untouched, name: str,
                                                  data: Callable[[], bytes]):
    src = tmp_path / f"{name}.pdf"
    src.write_bytes(data())
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert any("4521" in p.text and p.layer == "pdfintake" for p in got.lines)
    if name.startswith("signed"):                      # the signature's own text, drawn as run draws it
        assert "Example Test Signer" in got.lines[0].text


def test_a_signature_on_a_locked_pdf_with_nothing_to_read_is_drawn_too(env: Env, tmp_path: Path, untouched):
    # run adds no layer, but writes the unlocked copy, and the signature's text is part of its page.
    src = tmp_path / "Signed.pdf"
    src.write_bytes(shells.encrypt(shells._sign(build.pdf_bytes([printed_page()]), box=(300, 50, 500, 100)), user=""))
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert PRINTED in got.lines[0].text and "Example Test Signer" in got.lines[0].text


def test_a_page_that_was_read_never_says_its_pictures_werent(env: Env, tmp_path: Path, untouched):
    # Nothing was found on the scan, so the signature run draws into the unlocked copy is its only text.
    env.lines = {"*": []}
    src = tmp_path / "Signed.pdf"
    src.write_bytes(shells.encrypt(signed_scan(), user=""))
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert "Example Test Signer" in got.lines[0].text and got.lines[0].layer == "other" and got.route == "ocr"
    assert "image_text_not_read" not in got.lines[0].flags


def test_a_photo_without_text_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": []}
    src = tmp_path / "Photo.jpg"
    smooth_photo(800, 600).save(src, quality=90)
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert got.lines[0].text == "" and "no_text_found" in got.lines[0].flags


def test_a_page_with_a_rotation_flag_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    turned = build.PageSpec(rotate=90, images=(build.ImageSpec(page_image()),))
    src = build.write_pdf(tmp_path / "Turned.pdf", [turned, scan_page()])
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert all("4521" in p.text for p in got.lines)


def test_a_locked_pdf_keeps_the_old_words_of_the_opened_copy(env: Env, tmp_path: Path, untouched,
                                                              monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Env, "text", lambda self, lang, page: [] if page == 0 else list(EN_LINES))
    src, pw, own = locked(tmp_path / "Statement.pdf", build.pdf_bytes([old_layer_page(), scan_page()]), tmp_path)
    untouched(src, pw)
    got = assert_read_equals_run(src, env, old_words={1}, own=own, passwords_file=pw)
    assert OLD_LINES[0] in got.lines[0].text


def test_a_locked_pdf_keeps_its_old_words_where_nothing_at_all_was_read(env: Env, tmp_path: Path, untouched):
    # run writes the unlocked copy with that page empty; the file has words there, so read gives them.
    env.lines = {"*": []}
    src, pw, own = locked(tmp_path / "Statement.pdf", build.pdf_bytes([old_layer_page()]), tmp_path)
    untouched(src, pw)
    got = assert_read_equals_run(src, env, old_words={1}, own=own, passwords_file=pw)
    assert OLD_LINES[0] in got.lines[0].text


@pytest.mark.parametrize("code,data", [
    ("xfa", lambda: _xfa(build.pdf_bytes([printed_page()]))),
    ("xmp_unreadable", lambda: with_xmp(build.pdf_bytes([printed_page()]), shells.XMP_BROKEN)),
])
def test_a_locked_pdf_run_refuses_gives_the_opened_copys_words(env: Env, tmp_path: Path, untouched, code: str,
                                                               data: Callable[[], bytes]):
    src, pw, own = locked(tmp_path / "Form.pdf", data(), tmp_path)
    untouched(src, pw)
    got = assert_read_equals_text(src, env, code=code, own=own, passwords_file=pw)
    assert texts(got) == [PRINTED]


def test_a_page_every_reader_failed_on_beside_one_they_read(env: Env, tmp_path: Path, untouched,
                                                            monkeypatch: pytest.MonkeyPatch):
    # The first pass works and its reads can't be reused, so the failure is the second pass's. Page 1 has an
    # old layer, page 2 none, page 3 is read.
    real = pipeline._read

    def broken(sessions: Any, use: Any, page: Any, watch: Any = None) -> Any:
        if watch is not None or page.index == 2:
            return real(sessions, use, page, watch)
        return pipeline._not_read(use, "failed", "made to fail", None)

    monkeypatch.setattr(pipeline, "_read", broken)
    monkeypatch.setattr(pipeline, "_reusable", lambda *a, **k: {})
    src = build.write_pdf(tmp_path / "Failing.pdf", [old_layer_page(), scan_page(), scan_page()])
    untouched(src)
    got = assert_read_equals_run(src, env, old_words={1})
    assert OLD_LINES[0] in got.lines[0].text
    assert got.lines[1].text == "" and "4521" in got.lines[2].text
    assert all("no_layer_readers_failed" in p.flags for p in got.lines[:2])
    assert "no_text_found" not in got.lines[1].flags and "no_text_layer" not in got.lines[1].flags


def test_a_character_the_layers_font_cant_carry_isnt_given(env: Env, tmp_path: Path, untouched):
    # The reader's own lines have it, the PDF run writes doesn't, so neither does read.
    env.lines = {"*": [*EN_LINES, "A made-up snowman \u2603 on the last line"]}
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    got = assert_read_equals_run(src, env)
    assert "snowman" in got.lines[0].text and "\u2603" not in got.lines[0].text
    assert codes_of(got) == ["layer_dropped_chars"]


def test_kept_old_words_miss_nothing_when_a_new_character_couldnt_be_written(env: Env, tmp_path: Path, untouched):
    # The header still says what happened in this call; the document says the text is the file's own then.
    env.lines = {"*": ["\u2603" * 5]}
    src = build.write_pdf(tmp_path / "Old.pdf", [old_layer_page()])
    untouched(src)
    got = read_one(src)
    assert texts(got) == texts(layertext.read(src)) and all(line in got.lines[0].text for line in OLD_LINES)
    assert codes_of(got) == ["layer_dropped_chars"]
    said = {row[0].strip("`"): row[1] for row in _doc_table("`warnings`")}
    assert "the text the file already has" in said["layer_dropped_chars"]


# --------------------------------------------------------------------------- nothing left behind, whatever happens

def _inputs(folder: Path) -> dict[str, Path]:
    """A PDF, and an image: only an image fills every place in the cache a run keeps things in."""
    photo = folder / "Photo.png"
    page_image().save(photo)
    return {"pdf": image_pdf(folder / "Scan.pdf", 2), "image": photo}


@pytest.mark.parametrize("kind", ["pdf", "image"])
def test_read_changes_nothing_a_run_left_in_the_cache(env: Env, tmp_path: Path, untouched, kind: str):
    src = _inputs(tmp_path)[kind]
    untouched(src)
    assert left_behind(env.cache) == {}
    read_one(src)
    assert left_behind(env.cache) == {}
    flow.run([src], flow.RunOptions(thorough=False))
    kept = left_behind(env.cache)
    assert {name.split("/")[0] for name in kept} >= {"records", "work"}     # the snapshot sees what a run keeps
    assert any(name.endswith(flow.ASSEMBLED_FILE) for name in kept) is (kind == "image")
    read_one(src)
    assert left_behind(env.cache) == kept


# A child process that reads one input and stops for good while it checks the new text: its work folder is
# locked and holds built.pdf. The parent sends the signal.
_HUNG_READ = r"""
import sys, time
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import pytest
import test_flow
from pdfintake import ocrtext
from pdfintake.pdf import verify
root, cache, src, mark = (Path(a) for a in sys.argv[3:7])
root.mkdir(parents=True, exist_ok=True)
mp = pytest.MonkeyPatch()
test_flow.make_env(root, mp)
mp.setenv("PDFINTAKE_CACHE", str(cache))
def hang(built, **k):
    mark.write_text(str(built), encoding="utf-8")
    time.sleep(600)
verify.off_page_glyphs = hang
options = ocrtext.ReadOptions()
with ocrtext.reading(options, [src]) as batch:
    ocrtext.read_document(src, options, batch, input_no=1)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM, SIGKILL and the work-folder lock are POSIX only")
@pytest.mark.parametrize("kind", ["pdf", "image"])
@pytest.mark.parametrize("name", ["SIGTERM", "SIGKILL"])
def test_a_stopped_read_leaves_nothing_or_the_next_call_clears_it(env: Env, tmp_path: Path, untouched, name: str,
                                                                  kind: str):
    import signal

    src, sig = _inputs(tmp_path)[kind], getattr(signal, name)
    untouched(src)
    mark, log = tmp_path / "hanging", tmp_path / "child.log"
    with open(log, "wb") as out:
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", _HUNG_READ, str(REPO / "src"), str(REPO / "tests"),
                                  str(tmp_path / "child"), str(env.cache), str(src), str(mark)],
                                 stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 180
        while not (mark.exists() and mark.read_text(encoding="utf-8")) and child.poll() is None \
                and time.monotonic() < deadline:
            time.sleep(0.05)
        assert mark.exists(), log.read_text("utf-8", "replace")[-4000:]
        (work,) = env.work_left()
        assert Path(mark.read_text(encoding="utf-8")) == work / "built.pdf"
        assert (work / "built.pdf").is_file() and (work / flow.LOCK_NAME).is_file()
        # While it lives, its folder is its own: another call reads the same file and leaves it alone.
        assert "4521" in read_one(src).lines[0].text and env.work_left() == [work]
        child.send_signal(sig)
        child.wait(30)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(30)
    if name == "SIGTERM":                              # it unwound, so the folder went on the way out
        assert child.returncode == 128 + sig
    else:                                              # nothing ran at all, so the next call does it
        assert child.returncode == -sig and env.work_left() == [work]
        assert "4521" in read_one(src).lines[0].text
    assert left_behind(env.cache) == {}


@pytest.mark.skipif(sys.platform == "win32", reason="the work-folder lock is POSIX only")
def test_a_folder_killed_before_it_was_locked_stays_until_it_is_ten_minutes_old(env: Env, tmp_path: Path, untouched):
    # A call may be between making its folder and locking it, so a young one without a lock isn't touched.
    younger, older = (env.cache / "work" / n for n in ("younger-1", "older-1"))
    now = time.time()
    for folder, age in ((younger, flow.ORPHAN_GRACE_S - 60), (older, flow.ORPHAN_GRACE_S + 60)):
        folder.mkdir(parents=True)
        (folder / "input.pdf").write_bytes(b"%PDF-1.7 made up")
        os.utime(folder, (now - age, now - age))
    assert flow.ORPHAN_GRACE_S == 600
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    read_one(src)
    assert env.work_left() == [younger]
    (younger / "input.pdf").unlink()                   # the rest of this file wants an empty folder
    younger.rmdir()


def test_a_killed_calls_folder_goes_after_14_days_where_no_lock_tells(env: Env, tmp_path: Path, untouched,
                                                                      monkeypatch: pytest.MonkeyPatch):
    # Windows has no lock on a work folder, so the sweep does nothing there.
    monkeypatch.setattr(flow, "_sweep_orphans", lambda keep=(): None)
    younger, older = (env.cache / "work" / n for n in ("younger-1", "older-1"))
    for folder, days in ((younger, 13), (older, 15)):
        folder.mkdir(parents=True)
        (folder / "decrypted.pdf").write_bytes(b"%PDF-1.7 made up")
        when = time.time() - days * 86400
        for p in (folder / "decrypted.pdf", folder):
            os.utime(p, (when, when))
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    read_one(src)
    assert env.work_left() == [younger]
    (younger / "decrypted.pdf").unlink()
    younger.rmdir()


@pytest.mark.skipif(sys.platform == "win32", reason="the work-folder lock is POSIX only")
def test_a_removal_cut_short_is_finished_by_the_next_call(env: Env, tmp_path: Path, untouched,
                                                          monkeypatch: pytest.MonkeyPatch):
    # SIGTERM ends the call by SystemExit, here at the last file but one. The lock file has to be the one left.
    work = env.cache / "work" / "ending-1"
    (work / "ocr").mkdir(parents=True)
    names = [flow.LOCK_NAME, "decrypted.pdf", "built.pdf", *(f"ocr/ocr-{n:05d}.png" for n in range(20)),
             *(f"image-{n:04d}" for n in range(20))]
    for name in names:
        (work / name).write_bytes(b"")
    real, removed = os.unlink, []

    def stopped(path: Any, *a: Any, **k: Any) -> None:
        if len(removed) == len(names) - 1:
            raise SystemExit(143)
        real(path, *a, **k)
        removed.append(path)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", stopped)
        with pytest.raises(SystemExit):
            flow._remove_work(work)
    assert [p.name for p in work.rglob("*") if p.is_file()] == [flow.LOCK_NAME]
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    read_one(src)
    assert env.work_left() == []


@pytest.mark.skipif(sys.platform == "win32", reason="the work-folder lock is POSIX only")
def test_the_sweep_before_a_read_never_removes_an_input_of_that_read(env: Env, tmp_path: Path, untouched):
    from pdfintake import fsutil

    folder = tmp_path / "Desktop"
    folder.mkdir()
    mine, other = folder / "Scan.pdf", folder / "Other.pdf"
    leftover = image_pdf(fsutil._partial_path(mine))   # a killed run's complete partial file, now read itself
    fsutil._partial_path(other).write_bytes(b"%PDF-1.7 made up")
    untouched(leftover)
    dead = env.cache / "work" / "dead-1"
    dead.mkdir(parents=True)
    (dead / flow.LOCK_NAME).write_bytes(b"".join(os.fsencode(str(p)) + b"\0" for p in (mine, other)))
    assert "4521" in read_one(leftover).lines[0].text
    assert list(folder.iterdir()) == [leftover] and env.work_left() == []      # the other one was swept
    with pytest.raises(TypeError):                     # so nobody can leave the inputs out
        ocrtext.reading(ReadOptions())                 # type: ignore[call-arg]


def test_the_text_is_read_back_inside_the_calls_own_work_folder(env: Env, tmp_path: Path, untouched,
                                                                monkeypatch: pytest.MonkeyPatch):
    # Both reads of a PDF, the build's and the file's own: a folder of the font check's own has no lock.
    monkeypatch.setattr(Env, "text", lambda self, lang, page: [] if page == 0 else list(EN_LINES))
    asked: list[tuple[str, bool]] = []
    real = layertext.read

    def noted(path: Path, **k: Any) -> TextExport:
        asked.append((path.name, env.work_left() == [k.get("work")] == [path.parent]))
        return real(path, **k)

    monkeypatch.setattr(layertext, "read", noted)
    src = build.write_pdf(tmp_path / "Half.pdf", [old_layer_page(), scan_page()])
    untouched(src)
    read_one(src)
    assert len(asked) == 2 and asked[0] == ("built.pdf", True) and asked[1][1] is True


# --------------------------------------------------------------------------- the network and other programs

class _Unreachable:
    """``store``'s opener with no network behind it; counts the downloads it was asked for."""

    def __init__(self) -> None:
        self.tries: list[str] = []

    def open(self, req: Any, timeout: float | None = None) -> Any:
        import urllib.error

        self.tries.append(req.full_url.rsplit("/", 1)[-1])
        raise urllib.error.URLError(TimeoutError("timed out"))


@pytest.fixture
def real_fetch(env: Env, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Packs are fetched by the store's own code, for the test index's hu entry, which isn't installed. Only the
    base pack stays test_flow's. Returns the waits between two tries, which take no time here."""
    from pdfintake.langpacks import store

    naps: list[float] = []
    fake = flow._ensure
    monkeypatch.setattr(flow, "_ensure", lambda entry, *, allow_network: fake(entry, allow_network=allow_network)
                        if entry.base else store.ensure(entry, allow_network=allow_network))
    monkeypatch.setattr(store, "_load_base", lambda entry, *, deep: env.base)
    monkeypatch.setattr(store, "_sleep", naps.append)
    env.lines = {"*": list(HU_LINES)}
    return naps


def test_fetch_never_makes_no_network_attempt(env: Env, tmp_path: Path, untouched, real_fetch: list[float],
                                              network_attempts: list[tuple[str, str]]):
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    got = read_one(src, fetch="never")
    assert "pack_not_installed" in got.lines[0].flags and got.packs == [{"id": "en", "version": "1.0.0"}]
    assert network_attempts == [] and real_fetch == []
    # The pack is really missing: a call that may fetch it tries, and the test's guard stops it.
    assert "4521" not in read_one(src).lines[0].text
    assert network_attempts != []


def test_an_unreachable_pack_is_tried_once_per_call(env: Env, tmp_path: Path, untouched, real_fetch: list[float],
                                                    monkeypatch: pytest.MonkeyPatch):
    from pdfintake.langpacks import store

    net = _Unreachable()
    monkeypatch.setattr(store, "_opener", lambda: net)
    photos = [tmp_path / f"Photo{n}.png" for n in range(3)]
    for photo in photos:
        page_image().save(photo)
    untouched(*photos)
    got = read_all(*photos)
    assert len(net.tries) == store.ATTEMPTS and len(real_fetch) == store.ATTEMPTS - 1
    assert len({tuple(p.lines[0].flags) for p in got}) == 1 and NO_PACK & set(got[0].lines[0].flags)
    net.tries.clear()
    read_one(photos[0])                                # another call tries again
    assert len(net.tries) == store.ATTEMPTS
    net.tries.clear()
    flow.run(photos, flow.RunOptions(thorough=False, separate=True))
    assert len(net.tries) == 3 * store.ATTEMPTS        # and a run for every document, as before


def test_a_reader_that_starts_a_program_is_stopped(env: Env, tmp_path: Path, untouched,
                                                   monkeypatch: pytest.MonkeyPatch):
    started = tmp_path / "started"

    def starts(self: Any, page: Any, *, timeout_s: float) -> Any:
        subprocess.run([sys.executable, "-c", f"open({str(started)!r}, 'w').close()"], check=False)
        raise AssertionError("the program was started")

    monkeypatch.setattr("test_flow.FakeSession.read", starts)
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    with pytest.raises(PdfIntakeError) as err:
        read_one(src)
    assert err.value.code == "process_refused" and not started.exists()


def test_a_runs_record_has_the_options_it_always_had(env: Env, tmp_path: Path, untouched):
    # What read needs to know is kept elsewhere, so that a run's record doesn't change.
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    rec = flow.run([src], flow.RunOptions(thorough=False))[0]
    assert sorted(record.to_json(rec)["options"]) == [
        "add_only", "fetch", "force_lang", "keep_existing_layer", "lang", "out", "outdir", "overwrite", "plan_only",
        "provenance", "redo_ocr", "separate", "smaller", "thorough", "workers"]
