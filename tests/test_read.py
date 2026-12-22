"""``ocrtext.py``: the text ``pdfintake read`` gives a PDF or an image, without writing the PDF.

The rule it is held to: ``read`` gives the text ``run`` would give, page by page, and where ``run``
would write nothing or refuse the file, the text the file already has. So the first tests run both
on one input and compare. The engines are test_flow's fakes, every page, text and password is made
up, and every test also proves that the input wasn't touched and that nothing was left behind.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pytest

from fixtures import build
from fixtures import garbled as G
from fixtures import refusal_shells as shells
from pdfintake import errors, flow, ocrtext, record, thorough
from pdfintake.errors import EXIT_FAILED, EXIT_REFUSED, InputChanged, PdfIntakeError, Refused, UsageError, VerifyFailed
from pdfintake.ocrtext import ReadOptions
from pdfintake.pdf import layertext, strip, verify
from pdfintake.pdf.layertext import TextExport

from test_flow import (EN_LINES, HU_LINES, PASSWORD, Env, _locked_pdf, env, image_pdf, page_image,  # noqa: F401
                       private_file, text_pdf, untouched)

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


def left_behind(e: Env) -> list[str]:
    """Every file under the test's cache folder."""
    return sorted(str(p.relative_to(e.cache)) for p in e.cache.rglob("*") if p.is_file())


def read_all(*paths: Path, **options: Any) -> list[TextExport]:
    opts = ReadOptions(**options)
    with ocrtext.reading(opts, paths) as batch:
        return [ocrtext.read_document(p, opts, batch, input_no=n) for n, p in enumerate(paths, start=1)]


def read_one(path: Path, **options: Any) -> TextExport:
    return read_all(path, **options)[0]


def texts(got: TextExport) -> list[str]:
    return [p.text for p in got.lines]


def run_text(path: Path, **options: Any) -> TextExport:
    """What ``text --record`` gives for the PDF ``run`` writes for ``path``."""
    rec = flow.run([path], flow.RunOptions(thorough=False, **options))[0]
    assert rec.exit == 0 and rec.output is not None, [s for s in rec.steps if s["status"] == "failed"]
    return layertext.read(Path(rec.output["path"]), record_id=rec.id)


def same_as_run(path: Path, e: Env, **options: Any) -> TextExport:
    """``read`` leaves nothing behind and gives ``run``'s text, language and pack, page by page."""
    before = left_behind(e)
    got = read_one(path, **options)
    assert left_behind(e) == before
    want = run_text(path, **options)
    assert [(p.page, p.lang, p.lang_basis, p.pack) for p in got.lines] == [
        (p.page, p.lang, p.lang_basis, p.pack) for p in want.lines]
    assert [a.text == b.text for a, b in zip(got.lines, want.lines, strict=True)] == [True] * len(want.lines)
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
    got = same_as_run(src, env)
    assert all("4521" in p.text and p.layer == "pdfintake" and "no_text_layer" not in p.flags for p in got.lines)
    assert (got.lines[0].lang, got.lines[0].pack) == (["en"], "en")


def test_a_born_digital_pdf_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = text_pdf(tmp_path / "Letter.pdf")
    untouched(src)
    got = same_as_run(src, env)
    assert texts(got) == [PRINTED] and got.lines[0].layer == "other"
    assert env.reader.reads == []                      # nothing to read, so no engine looked


def test_an_image_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = tmp_path / "Photo.png"
    page_image().save(src)
    untouched(src)
    got = same_as_run(src, env)
    assert "4521" in got.lines[0].text and got.lines[0].layer == "pdfintake"


def test_a_locked_pdf_with_a_saved_password_reads_as_run_writes_it(env: Env, tmp_path: Path, untouched):
    src = _locked_pdf(tmp_path / "Statement.pdf")
    pw = private_file(tmp_path / "saved-passwords", [PASSWORD])
    untouched(src, pw)
    got = same_as_run(src, env, passwords_file=pw)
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
    got = same_as_run(src, env)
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
    assert left_behind(env) == []


# --------------------------------------------------------------------------- the words table, row by row

def test_a_page_whose_old_layer_was_replaced_has_the_new_words(env: Env, tmp_path: Path, untouched):
    src = build.write_pdf(tmp_path / "Old.pdf", [old_layer_page(("The exarnple",))])
    untouched(src)
    got = same_as_run(src, env)
    assert "4521" in got.lines[0].text and "exarnple" not in got.lines[0].text
    assert got.lines[0].layer == "pdfintake" and "layer_shrank" not in got.lines[0].flags


def test_a_pdf_run_adds_nothing_to_gives_its_own_words(env: Env, tmp_path: Path, untouched):
    # The old layer is taken out in the build and nothing is written in its place, so run writes nothing:
    # the build's page is empty, the file's isn't.
    env.lines = {"*": []}
    src = build.write_pdf(tmp_path / "Faded.pdf", [old_layer_page(), printed_page()])
    untouched(src)
    got = read_one(src)
    assert texts(got) == texts(layertext.read(src)) and OLD_LINES[0] in got.lines[0].text
    assert got.lines[0].layer == "other" and got.lines[0].pack is None
    assert got.warnings == [] and got.route == "ocr"


def test_a_signed_pdf_nothing_was_found_on_gives_its_own_words(env: Env, tmp_path: Path, untouched):
    # The build draws the signature's text into page 1, but nothing was read on page 2, so run writes no copy.
    env.lines = {"*": []}
    src = tmp_path / "Signed.pdf"
    src.write_bytes(shells._sign(build.pdf_bytes([printed_page(), scan_page()]), box=(300, 50, 500, 100)))
    untouched(src)
    assert flow.run([src], flow.RunOptions(thorough=False))[0].output is None
    got = read_one(src)
    assert texts(got) == texts(layertext.read(src)) == [PRINTED, ""]
    assert "no_text_found" in got.lines[1].flags


def test_an_old_layer_stays_where_the_new_read_found_nothing(env: Env, tmp_path: Path, untouched,
                                                             monkeypatch: pytest.MonkeyPatch):
    # Page 2 gets a layer, so the words come from the build; page 1's new read is empty.
    monkeypatch.setattr(Env, "text", lambda self, lang, page: [] if page == 0 else list(EN_LINES))
    src = build.write_pdf(tmp_path / "Half.pdf", [old_layer_page(), scan_page()])
    untouched(src)
    got = read_one(src)
    assert got.lines[0].text == layertext.read(src).lines[0].text and OLD_LINES[0] in got.lines[0].text
    assert (got.lines[0].layer, got.lines[0].lang, got.lines[0].pack) == ("other", None, None)
    assert not {"no_text_layer", "no_text_found", "layer_shrank"} & set(got.lines[0].flags)
    assert "4521" in got.lines[1].text and got.lines[1].layer == "pdfintake"


def test_an_old_layer_beats_a_shorter_read_without_the_languages_pack(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": list(HU_LINES)}                  # the hu pack isn't installed, and may not be fetched
    src = build.write_pdf(tmp_path / "Foreign.pdf", [old_layer_page()])
    untouched(src)
    got = read_one(src, fetch="never")
    assert got.lines[0].text == layertext.read(src).lines[0].text
    assert "pack_not_installed" in got.lines[0].flags and "layer_shrank" not in got.lines[0].flags
    assert (got.lines[0].lang, got.lines[0].pack) == (None, None)


def test_a_garbled_old_layer_never_beats_a_read_that_wrote_something(env: Env, tmp_path: Path, untouched):
    env.lines = {"*": list(HU_LINES)}
    garbled = tuple("\x01\x02\x03\x04\x05\x06" * 10 for _ in OLD_LINES)
    src = build.write_pdf(tmp_path / "Garbled.pdf", [old_layer_page(garbled)])
    untouched(src)
    got = read_one(src, fetch="never")
    assert got.lines[0].layer == "pdfintake" and "virágok" in got.lines[0].text
    assert "layer_shrank" in got.lines[0].flags


def test_a_shorter_read_in_a_named_language_wins_and_says_so(env: Env, tmp_path: Path, untouched):
    src = build.write_pdf(tmp_path / "Long.pdf", [old_layer_page()])
    untouched(src)
    got = same_as_run(src, env)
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
    assert flow.run([src])[0].refusal["code"] == code
    got = read_one(src)
    assert texts(got) == texts(layertext.read(src)) and any(texts(got))
    assert codes_of(got) == [code] and got.route == "layer"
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


# --- the no-text stop

def test_the_no_text_stop_gives_empty_pages_and_reads_nothing(env: Env, tmp_path: Path, untouched,
                                                              monkeypatch: pytest.MonkeyPatch):
    src = tmp_path / "Photo.png"
    page_image().save(src)
    untouched(src)
    monkeypatch.setattr(flow, "_no_text", lambda d: True)
    monkeypatch.setattr(flow, "_open_voter", lambda base: pytest.fail("orientation ran after the stop"))
    got = read_one(src, no_text_stop=True)
    assert [(p.text, p.layer, p.flags) for p in got.lines] == [("", "none", ["no_text_found"])]
    assert (got.route, got.packs, codes_of(got)) == ("ocr", [], [])
    assert got.engines is not None and list(got.engines) == ["rapidocr"]
    assert env.reader.reads == []


def test_the_stop_is_asked_only_for_images_and_only_when_on(env: Env, tmp_path: Path, untouched,
                                                            monkeypatch: pytest.MonkeyPatch):
    photo, scan = tmp_path / "Photo.png", image_pdf(tmp_path / "Scan.pdf")
    page_image().save(photo)
    untouched(photo, scan)
    monkeypatch.setattr(flow, "_no_text", lambda d: True)
    assert "4521" in read_one(photo, no_text_stop=False).lines[0].text
    assert "4521" in read_one(scan, no_text_stop=True).lines[0].text
    assert ocrtext.NO_TEXT_STOP_DEFAULT is False and ReadOptions().no_text_stop is False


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
                               "keep_existing_layer": False, "no_text_stop": False, "thorough": False}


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
    monkeypatch.setattr(thorough, "setting", lambda: "on")
    src = image_pdf(tmp_path / "Scan.pdf")
    untouched(src)
    assert codes_of(read_one(src)) == []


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
    assert env.detection_caches() == [] and env.records() == [] and left_behind(env) == []
    flow.run([src], flow.RunOptions(thorough=False))
    assert env.detection_caches() != []                # the same check sees what a run keeps


def test_reading_checks_its_options_and_starts_no_program(env: Env, tmp_path: Path):
    import subprocess
    import sys

    with pytest.raises(UsageError):
        with ocrtext.reading(ReadOptions(workers=0)):
            pass
    with ocrtext.reading(ReadOptions()):
        with pytest.raises(PermissionError):
            subprocess.run([sys.executable, "-c", ""], check=False)
    assert errors.EXIT_FAILED == 1
