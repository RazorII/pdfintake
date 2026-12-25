"""``pdfintake text`` (pdf/layertext.py, cli._cmd_text; DESIGN §16).

Every PDF is built here from made-up text. The command reads the text layer a PDF already has and
never reads a page with OCR, never changes or writes a PDF, and writes no record; a record it is
given (``--record``) is built and saved here too.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pikepdf
import pytest

from fixtures import build
from fixtures import garbled as G
from pdfintake import __version__, cli, flow, record
from pdfintake.errors import EXIT_FAILED, EXIT_OK, EXIT_REFUSED, EXIT_STALE, EXIT_USAGE, InputChanged, UsageError
from pdfintake.pdf import classify, layertext, verify

from test_flow import Env, env, page_image  # noqa: F401

FIRST = "Hello Jane Doe exam-"
SECOND = "ple second line"
OURS = "Invoice 555-0123 for Jane Doe"
OTHER = "Receipt from example.com"
SECRET_WORDS = ("Jane Doe", "Invoice", "Receipt", "example.com", "555-0123")


@pytest.fixture(autouse=True)
def _private_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache = tmp_path / "cache"
    monkeypatch.setenv("PDFINTAKE_CACHE", str(cache))
    return cache


def _image() -> Any:
    return build.text_like(400, 300)


def _ours(path: Path, index: int) -> None:
    """Give page ``index`` pdfintake's own layer marker (what pdf/textlayer.write_layer adds)."""
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages[index].obj.PieceInfo = pikepdf.Dictionary(
            {classify.MARKER_KEY: pikepdf.Dictionary(LastModified=pikepdf.String("D:20261117000000Z"))})
        pdf.save(path, deterministic_id=True)


def mixed_pdf(path: Path) -> Path:
    """Page 1 born-digital text, 2 a scan with no layer, 3 a scan with pdfintake's layer, 4 empty,
    5 a scan with another tool's invisible layer."""
    img = _image()
    build.write_pdf(path, [
        build.PageSpec(texts=(build.TextSpec(FIRST, y=720), build.TextSpec(SECOND, y=700))),
        build.PageSpec(images=(build.ImageSpec(img),)),
        build.PageSpec(images=(build.ImageSpec(img),), texts=(build.TextSpec(OURS, mode=3),)),
        build.PageSpec(),
        build.PageSpec(images=(build.ImageSpec(img),), texts=(build.TextSpec(OTHER, mode=3),)),
    ])
    _ours(path, 2)
    return path


def scan_pdf(path: Path, pages: int = 2) -> Path:
    img = _image()
    return build.write_pdf(path, [build.PageSpec(images=(build.ImageSpec(img),)) for _ in range(pages)])


def call(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def jsonl(out: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows = [json.loads(line) for line in out.splitlines()]
    return rows[0], rows[1:]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------------------------------- the export

def test_jsonl_is_a_header_then_one_line_per_page(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    code, out, err = call(capsys, "text", str(pdf))
    assert code == EXIT_OK and err == ""
    header, pages = jsonl(out)
    assert header["format"] == "pdfintake-text" and header["format_version"] == 1
    assert header["source_sha256"] == sha(pdf)
    assert header["tool_version"] == __version__ and header["pages"] == 5 and header["range"] == [1, 5]
    assert header["producer"]["tool"] == "pdfintake" and header["producer"]["route"] == "layer"
    assert header["producer"]["tool_version"] == __version__ and "pdfium" in header["producer"]["engines"]
    assert header["record"] is None and header["font_maps"] == "checked" and header["warnings"] == []
    assert header["layers"] == {"pdfintake": 1, "other": 2, "none": 2}
    assert [p["page"] for p in pages] == [1, 2, 3, 4, 5]
    assert [p["layer"] for p in pages] == ["other", "none", "pdfintake", "none", "other"]
    assert pages[0]["text"] == f"{FIRST}\n{SECOND}"            # pdfium's line-end hyphen mark undone
    assert pages[2]["text"] == OURS and pages[4]["text"] == OTHER
    assert pages[1]["text"] == "" and pages[1]["flags"] == ["no_text_layer"]
    assert pages[3]["text"] == "" and pages[3]["flags"] == []  # an empty page has nothing to read
    for p in pages:
        assert p["chars"] == len(p["text"])
        assert set(p) == {"page", "text", "chars", "layer", "flags", "lang", "lang_basis", "pack"}
        assert p["lang"] is None and p["pack"] is None


def test_the_text_is_the_layer_verify_reads(tmp_path: Path):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    count, raw = verify.layer_text(pdf)
    exp = layertext.read(pdf)
    assert count == 5
    assert [p.text for p in exp.lines] == [layertext.clean(raw[i]) for i in range(5)]


def test_txt_ends_every_page_with_a_form_feed(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    code, out, _ = call(capsys, "text", str(pdf), "--format", "txt")
    assert code == EXIT_OK
    pieces = out.split("\f")
    assert len(pieces) == 6 and pieces[-1] == ""
    assert pieces[0] == f"{FIRST}\n{SECOND}\n" and pieces[1] == "" and pieces[2] == OURS + "\n" and pieces[3] == ""


def test_pages_limits_the_export(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    code, out, _ = call(capsys, "text", str(pdf), "--pages", "2-3")
    header, pages = jsonl(out)
    assert code == EXIT_OK and header["pages"] == 5 and header["range"] == [2, 3]
    assert [p["page"] for p in pages] == [2, 3]
    code, out, _ = call(capsys, "text", str(pdf), "--pages", "5")
    assert code == EXIT_OK and [p["page"] for p in jsonl(out)[1]] == [5]


@pytest.mark.parametrize("spec", ["0", "3-2", "two", "1-", "-1", "1,2", "6", "4-6"])
def test_a_bad_page_range_is_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str], spec: str):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    code, out, _ = call(capsys, "text", str(pdf), "--pages", spec, "--json")
    data = json.loads(out)
    assert code == EXIT_USAGE and data["exit"] == EXIT_USAGE and data["error"]["code"] in ("bad_pages", "bad_arguments")


def test_a_pdf_without_a_layer_gives_none_pages_and_points_at_read_and_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = scan_pdf(tmp_path / "Scan.pdf", pages=3)
    code, out, err = call(capsys, "text", str(pdf))
    assert code == EXIT_OK
    header, pages = jsonl(out)
    assert [p["layer"] for p in pages] == ["none"] * 3 and all(p["text"] == "" for p in pages)
    assert all(p["flags"] == ["no_text_layer"] for p in pages)
    assert [w["code"] for w in header["warnings"]] == ["no_text_layer"]
    said = header["warnings"][0]["message"]
    assert said.index("pdfintake read on it to get their words") < said.index("pdfintake run to make a searchable PDF")
    assert "then pdfintake text" not in said and f"warning no_text_layer: {said}" in err


def test_a_blank_pdf_has_nothing_for_run_to_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = build.write_pdf(tmp_path / "Blank.pdf", 2)
    code, out, err = call(capsys, "text", str(pdf))
    header, pages = jsonl(out)
    assert code == EXIT_OK and err == "" and header["warnings"] == []
    assert [(p["layer"], p["flags"]) for p in pages] == [("none", []), ("none", [])]


def test_text_never_reads_a_page_with_ocr(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                          monkeypatch: pytest.MonkeyPatch):
    from pdfintake.ocr import pipeline

    def no_ocr(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("text read a page with OCR")

    monkeypatch.setattr(pipeline, "read_pages", no_ocr)
    monkeypatch.setattr(flow, "run", no_ocr)
    for pdf in (mixed_pdf(tmp_path / "Mixed.pdf"), scan_pdf(tmp_path / "Scan.pdf")):
        code, out, _ = call(capsys, "text", str(pdf))
        assert code == EXIT_OK
    assert list((tmp_path / "cache").rglob("r-*.json")) == []           # and no record was written


def test_the_input_is_never_changed(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    before = (sha(pdf), pdf.stat().st_mtime_ns)
    call(capsys, "text", str(pdf))
    call(capsys, "text", str(pdf), "-o", str(tmp_path / "out.jsonl"), "--json")
    assert (sha(pdf), pdf.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Mixed.pdf", "cache", "out.jsonl"]


def test_no_work_or_staging_files_are_left(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = _garbled(tmp_path)
    assert call(capsys, "text", str(pdf), "-o", str(tmp_path / "out.jsonl"))[0] == EXIT_OK
    cache = tmp_path / "cache"
    left = [p for kind in ("work", "staging") if (cache / kind).exists() for p in (cache / kind).rglob("*") if p.is_file()]
    assert left == []


# --------------------------------------------------------------------------- clean

@pytest.mark.parametrize("raw,want", [
    ("one\r\ntwo\rthree", "one\ntwo\nthree"),
    ("exam\x02ple", "exam-\nple"),
    ("exam\ufffeple", "exam-\nple"),
    ("exam\x02\r\nple", "exam-\nple"),
    ("cafe\u0301", "caf\u00e9"),                     # NFC
    ("bad \ud800 half", "bad \ufffd half"),          # a lone surrogate can't be written as UTF-8
    (" \r\n\t ", ""),
    ("", ""),
])
def test_clean(raw: str, want: str):
    assert layertext.clean(raw) == want


def test_a_lone_surrogate_reaches_stdout_as_utf8(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                 monkeypatch: pytest.MonkeyPatch):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    real = verify.layer_text
    monkeypatch.setattr(verify, "layer_text", lambda p, pages=None: (real(p, pages)[0], {i: "x\udc80y" for i in pages}))
    code, out, _ = call(capsys, "text", str(pdf))
    assert code == EXIT_OK and jsonl(out)[1][0]["text"] == "x\ufffdy"


# --------------------------------------------------------------------------- flags

def _garbled(tmp_path: Path) -> Path:
    chars = "abcdefghij"
    prog = G.shape_font(chars, order=chars[::-1], cmap=False, names=False)
    return G.garbled_pdf(tmp_path / "Garbled.pdf", [G.Page(G.lines_of(["badge", "chief", "jade"]))], [G.FontSpec(prog)])


def test_a_page_whose_font_has_no_map_is_flagged_garbled(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = _garbled(tmp_path)
    code, out, _ = call(capsys, "text", str(pdf))
    header, pages = jsonl(out)
    assert code == EXIT_OK and header["font_maps"] == "checked"
    assert pages[0]["layer"] == "other" and "garbled_text" in pages[0]["flags"]


def test_a_font_check_that_cant_run_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                           monkeypatch: pytest.MonkeyPatch):
    from pdfintake.pdf import fontmap

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("a font program pdfintake can't parse")

    monkeypatch.setattr(fontmap, "analyse", broken)
    code, out, _ = call(capsys, "text", str(mixed_pdf(tmp_path / "Mixed.pdf")))
    assert code == EXIT_OK and jsonl(out)[0]["font_maps"] == "failed"


def test_a_cache_that_cant_hold_the_font_check_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                      monkeypatch: pytest.MonkeyPatch):
    from pdfintake import fsutil

    def no_room(*_a: Any, **_k: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(fsutil, "work_dir", no_room)
    code, out, _ = call(capsys, "text", str(mixed_pdf(tmp_path / "Mixed.pdf")))
    assert code == EXIT_OK and jsonl(out)[0]["font_maps"] == "failed"


def test_a_born_digital_page_mostly_pictures_is_flagged(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = build.write_pdf(tmp_path / "Slide.pdf", [build.PageSpec(images=(build.ImageSpec(_image()),),
                                                                  texts=(build.TextSpec("Title"),))])
    code, out, _ = call(capsys, "text", str(pdf))
    assert code == EXIT_OK and jsonl(out)[1][0]["flags"] == ["image_text_not_read"]


def test_text_flags_are_closed_warning_codes():
    assert set(record.TEXT_FLAGS) <= record.WARNING_CODES
    assert len(set(record.TEXT_FLAGS)) == len(record.TEXT_FLAGS)
    assert "no_text_layer" in record.WARNING_GROUPS["text"]
    assert record.READ_FLAGS[:len(record.TEXT_FLAGS)] == record.TEXT_FLAGS
    assert set(record.READ_FLAGS) <= record.WARNING_CODES
    # A run's record never warns with a refusal's or a failed check's code.
    assert set(record.READ_REASONS) & record.WARNING_CODES == {"old_layer_not_removed"}


# --------------------------------------------------------------------------- --record

def saved_record(pdf: Path, *, sha256: str | None = None, fontmap: dict[str, Any] | None = None) -> str:
    """A done record whose output is ``pdf``: page 3 OCR'd with the de pack, warnings on pages 1 and 3."""
    rec = record.new([pdf.with_name("Scan.pdf")], opts=flow.RunOptions(), seal=None, platform_key="darwin-arm64")
    rec.status, rec.exit = "done", 0                   # type: ignore[assignment]
    rec.input["kind"] = "pdf"
    rec.output = record.output_entry(pdf, sha256 or sha(pdf), pdf.stat().st_size)
    rec.language = {"plan": "confident", "packs": [{"id": "de", "version": "1.0.0", "fetched": False}],
                    "canaries": [], "detection": {}}
    rec.pages = [{"page": 3, "class": "image_only", "pack": "de", "warnings": ["layer_dropped_chars", "layer_shrank"],
                  "languages": [{"tag": "de", "prob": 0.97, "by": "langid", "windows": 3},
                                {"tag": "en", "prob": 0.4, "by": "langid", "windows": 1}]},
                 {"page": 5, "class": "image_only", "pack": "en", "warnings": [],
                  "languages": [{"tag": "fr", "prob": 1.0, "by": "forced", "windows": 0}]}]
    rec.warnings = [record.warning("agreement_low", 3), record.warning("existing_layer_replaced", 5),
                    record.warning("font_map_partial", 1)]
    rec.steps = [{"step": "fontmap", "status": "changed",
                  "detail": fontmap if fontmap is not None else {"pages": [], "partial": [1], "unrepaired": []}}]
    rec.notes.append(record.note("input_unchanged"))
    record.save(rec)
    return rec.id


def test_a_matching_record_adds_languages_packs_and_its_page_warnings(tmp_path: Path,
                                                                     capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    rid = saved_record(pdf)
    code, out, _ = call(capsys, "text", str(pdf), "--record", rid)
    assert code == EXIT_OK
    header, pages = jsonl(out)
    assert header["record"]["id"] == rid and header["font_maps"] == "record"
    assert header["record"]["language"] == {"plan": "confident", "packs": [{"id": "de", "version": "1.0.0"}]}
    assert header["record"]["tool"]["version"] == __version__
    assert (pages[2]["lang"], pages[2]["lang_basis"], pages[2]["pack"]) == (["de", "en"], "detected", "de")
    assert pages[2]["flags"] == ["layer_dropped_chars", "agreement_low"]     # layer_shrank isn't about the text
    assert (pages[4]["lang"], pages[4]["lang_basis"], pages[4]["pack"]) == (["fr"], "forced", "en")
    assert pages[4]["flags"] == []                                           # existing_layer_replaced isn't either
    assert pages[0]["flags"] == ["font_map_partial"]                          # from the fontmap step and its warning
    assert pages[0]["lang"] is None and pages[1]["flags"] == ["no_text_layer"]


def test_a_page_whose_main_reader_found_nothing_is_flagged_from_its_record(tmp_path: Path,
                                                                          capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    rec = record.load(saved_record(pdf))
    rec.warnings = [record.warning("main_reader_empty", 3)]
    record.save(rec)
    code, out, _ = call(capsys, "text", str(pdf), "--record", rec.id)
    assert code == EXIT_OK and jsonl(out)[1][2]["flags"] == ["layer_dropped_chars", "main_reader_empty"]


def test_a_record_for_another_file_is_stale(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    rid = saved_record(pdf, sha256="0" * 64)
    code, out, _ = call(capsys, "text", str(pdf), "--record", rid, "--json")
    data = json.loads(out)
    assert code == EXIT_STALE and data["error"]["code"] == "record_mismatch"


@pytest.mark.parametrize("rid,want", [("r-20261117-00000000", "unknown_record"), ("../x", "bad_record_id")])
def test_an_unknown_or_bad_record_id_is_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str], rid: str, want: str):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    code, out, _ = call(capsys, "text", str(pdf), "--record", rid, "--json")
    assert code == EXIT_USAGE and json.loads(out)["error"]["code"] == want


def test_a_record_whose_font_check_failed_leaves_it_to_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = _garbled(tmp_path)
    rid = saved_record(pdf)
    rec = record.load(rid)
    rec.steps = [{"step": "fontmap", "status": "failed", "detail": {"error": "RuntimeError"}}]
    rec.warnings = []
    record.save(rec)
    code, out, _ = call(capsys, "text", str(pdf), "--record", rid)
    header, pages = jsonl(out)
    assert code == EXIT_OK and header["font_maps"] == "checked" and "garbled_text" in pages[0]["flags"]


# --------------------------------------------------------------------------- inputs that aren't text PDFs

def test_an_image_is_refused_naming_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    png = build.write_png(_image(), tmp_path / "Photo.png")
    code, out, _ = call(capsys, "text", str(png), "--json")
    data = json.loads(out)
    assert code == EXIT_USAGE and data["error"]["code"] == "unsupported_input"
    assert "pdfintake run" in data["error"]["message"]


@pytest.mark.parametrize("kind,want", [("missing", "input_missing"), ("folder", "input_not_file"),
                                       ("words", "unsupported_input")])
def test_inputs_that_cant_be_read_are_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str, want: str):
    target = {"missing": tmp_path / "missing.pdf", "folder": tmp_path, "words": tmp_path / "notes.txt"}[kind]
    if kind == "words":
        target.write_text("plain made-up words", encoding="utf-8")
    code, out, _ = call(capsys, "text", str(target), "--json")
    assert code == EXIT_USAGE and json.loads(out)["error"]["code"] == want


def test_a_pdf_that_needs_a_password_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    plain = mixed_pdf(tmp_path / "plain.pdf")
    locked = tmp_path / "Locked.pdf"
    with pikepdf.open(plain) as pdf:
        pdf.save(locked, encryption=pikepdf.Encryption(user="made up open phrase", owner="made up owner phrase"))
    code, out, _ = call(capsys, "text", str(locked), "--json")
    data = json.loads(out)
    assert code == EXIT_REFUSED and data["error"]["code"] == "encrypted" and data["refusal"]["code"] == "encrypted"
    assert "made up" not in out


def test_an_edit_lock_alone_is_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    plain = mixed_pdf(tmp_path / "plain.pdf")
    locked = tmp_path / "EditLocked.pdf"
    with pikepdf.open(plain) as pdf:
        pdf.save(locked, encryption=pikepdf.Encryption(user="", owner="made up owner phrase",
                                                        allow=pikepdf.Permissions(modify_other=False)))
    code, out, _ = call(capsys, "text", str(locked))
    assert code == EXIT_OK and jsonl(out)[1][0]["text"] == f"{FIRST}\n{SECOND}"


def test_a_file_pdfium_cant_open_is_damaged(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    bad = tmp_path / "Broken.pdf"
    bad.write_bytes(b"%PDF-1.7\n" + b"\x00" * 200)
    code, out, _ = call(capsys, "text", str(bad), "--json")
    assert code == EXIT_REFUSED and json.loads(out)["error"]["code"] == "damaged"


def test_a_file_that_changes_while_it_is_read_is_stale(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                       monkeypatch: pytest.MonkeyPatch):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    real = verify.layer_text

    def edited(path: Path, pages: Any = None) -> Any:
        got = real(path, pages)
        with open(pdf, "ab") as fh:
            fh.write(b"\n% appended\n")
        return got

    monkeypatch.setattr(verify, "layer_text", edited)
    code, out, _ = call(capsys, "text", str(pdf), "--json")
    assert code == EXIT_STALE and json.loads(out)["error"]["code"] == "input_changed"


# --------------------------------------------------------------------------- -o FILE

def test_out_file_holds_the_export_and_the_summary_holds_no_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    dest = tmp_path / "Mixed.jsonl"
    code, out, err = call(capsys, "text", str(pdf), "-o", str(dest), "--json")
    data = json.loads(out)
    assert code == EXIT_OK and err == ""
    assert data["output"] == {"path": str(dest), "sha256": sha(dest), "bytes": dest.stat().st_size}
    assert data["input"]["sha256"] == sha(pdf) and data["layers"] == {"pdfintake": 1, "other": 2, "none": 2}
    assert data["flags"] == {"no_text_layer": [2]} and data["font_maps"] == "checked"
    for word in SECRET_WORDS:
        assert word not in out
    header, pages = jsonl(dest.read_text(encoding="utf-8"))
    assert header["source_sha256"] == sha(pdf) and pages[2]["text"] == OURS


def test_out_dash_is_standard_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    code, out, _ = call(capsys, "text", str(pdf), "-o", "-", "--format", "txt")
    assert code == EXIT_OK and out.startswith(FIRST)
    assert not (tmp_path / "-").exists()


def test_out_file_without_overwrite_is_exit_2_and_with_it_is_replaced(tmp_path: Path,
                                                                     capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    dest = tmp_path / "Mixed.txt"
    dest.write_text("older", encoding="utf-8")
    code, out, _ = call(capsys, "text", str(pdf), "-o", str(dest), "--format", "txt", "--json")
    assert code == EXIT_USAGE and json.loads(out)["error"]["code"] == "output_exists"
    assert dest.read_text(encoding="utf-8") == "older"
    code, out, _ = call(capsys, "text", str(pdf), "-o", str(dest), "--format", "txt", "--overwrite")
    assert code == EXIT_OK and dest.read_text(encoding="utf-8").startswith(FIRST)
    assert "pages 1-5: 1 pdfintake, 2 other, 2 none" in out


def test_the_output_is_never_the_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    before = sha(pdf)
    code, out, _ = call(capsys, "text", str(pdf), "-o", str(pdf), "--overwrite", "--json")
    assert code == EXIT_USAGE and json.loads(out)["error"]["code"] == "output_is_input"
    assert sha(pdf) == before


def test_out_file_goes_through_flow_commit(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                           monkeypatch: pytest.MonkeyPatch):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    seen: list[Path] = []
    real = flow.commit

    def spy(built: Path, dest: Path, *a: Any, **k: Any) -> Any:
        seen.append(Path(dest))
        assert Path(built).is_relative_to(tmp_path / "cache" / "staging")
        return real(built, dest, *a, **k)

    monkeypatch.setattr(flow, "commit", spy)
    assert call(capsys, "text", str(pdf), "-o", str(tmp_path / "out.jsonl"))[0] == EXIT_OK
    assert seen == [tmp_path / "out.jsonl"]


# --------------------------------------------------------------------------- nothing leaks

def test_an_unexpected_error_never_echoes_page_text(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                   monkeypatch: pytest.MonkeyPatch):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(f"failed near {OURS}")

    monkeypatch.setattr(classify, "classify", boom)
    for extra in ((), ("--json",)):
        code, out, err = call(capsys, "text", str(pdf), *extra)
        assert code == EXIT_FAILED
        for word in SECRET_WORDS:
            assert word not in out and word not in err


def test_a_failure_prints_no_text_before_the_error(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                   monkeypatch: pytest.MonkeyPatch):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")

    def stale(self: Any) -> None:
        raise InputChanged("input_changed", "The input changed; run again.")

    from pdfintake import integrity

    monkeypatch.setattr(integrity.InputSeal, "check", stale)
    code, out, _ = call(capsys, "text", str(pdf), "--json")
    assert code == EXIT_STALE and list(json.loads(out)) == ["exit", "error"]
    assert FIRST not in out


def test_help_and_parse_pages():
    assert layertext.parse_pages(None) is None
    assert layertext.parse_pages("4") == (4, 4) and layertext.parse_pages(" 2 - 9 ") == (2, 9)
    with pytest.raises(UsageError) as info:
        layertext.parse_pages("9-2")
    assert info.value.code == "bad_pages"
    assert cli.main(["text", "--help"]) == EXIT_OK


# --------------------------------------------------------------------------- one input keeps its form

def _as_ever(pdf: Path) -> tuple[list[str], str]:
    """What ``text`` printed for ``mixed_pdf`` before it took several inputs, as JSON lines and as plain
    text, written out here key by key: a line that moved, came or went shows."""
    version, engines = json.dumps(__version__), json.dumps(layertext._pdfium_versions())
    rows = [(1, f"{FIRST}\n{SECOND}", "other", []), (2, "", "none", ["no_text_layer"]), (3, OURS, "pdfintake", []),
            (4, "", "none", []), (5, OTHER, "other", [])]
    lines = [f'{{"format": "pdfintake-text", "format_version": 1, "source_sha256": "{sha(pdf)}", '
             f'"tool_version": {version}, "pages": 5, "range": [1, 5], "producer": {{"tool": "pdfintake", '
             f'"tool_version": {version}, "route": "layer", "engines": {engines}, "packs": []}}, '
             '"layers": {"pdfintake": 1, "other": 2, "none": 2}, "font_maps": "checked", "warnings": [], '
             '"record": null}\n']
    lines += [f'{{"page": {n}, "text": {json.dumps(text)}, "chars": {len(text)}, "layer": "{layer}", '
              f'"flags": {json.dumps(flags)}, "lang": null, "lang_basis": null, "pack": null}}\n'
              for n, text, layer, flags in rows]
    return lines, "".join((f"{text}\n" if text else "") + "\f" for _, text, _, _ in rows)


class _Console:
    """A standard output in front of bytes that writes ``\\r\\n`` for a line break, as Windows does."""

    def __init__(self) -> None:
        self.raw = io.BytesIO()
        self.text = io.TextIOWrapper(self.raw, encoding="utf-8", newline="\r\n")


def test_one_input_prints_what_it_always_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    lines, plain = _as_ever(pdf)
    for fmt, want in (("jsonl", "".join(lines)), ("txt", plain)):
        assert call(capsys, "text", str(pdf), "--format", fmt) == (EXIT_OK, want, "")
        assert call(capsys, "text", str(pdf), "--format", fmt, "--json") == (EXIT_OK, want, "")
        dest = tmp_path / f"out.{fmt}"
        code, out, err = call(capsys, "text", str(pdf), "--format", fmt, "-o", str(dest))
        assert dest.read_bytes() == want.encode("utf-8") and code == EXIT_OK and err == ""
        assert out == f"text: Mixed.pdf -> {dest} [pages 1-5: 1 pdfintake, 2 other, 2 none]\n"
        code, out, _ = call(capsys, "text", str(pdf), "--format", fmt, "-o", str(dest), "--overwrite", "--json")
        assert out == json.dumps({
            "exit": 0, "input": {"path": str(pdf), "sha256": sha(pdf), "pages": 5}, "range": [1, 5], "format": fmt,
            "output": {"path": str(dest), "sha256": sha(dest), "bytes": len(want.encode("utf-8"))},
            "layers": {"pdfintake": 1, "other": 2, "none": 2}, "font_maps": "checked", "flags": {"no_text_layer": [2]},
            "warnings": [], "record": None,
            "notes": [{"code": "input_unchanged", "message": "The input file was not modified."}]},
            ensure_ascii=False, indent=2) + "\n"


@pytest.mark.parametrize("command,many", [("text", False), ("text", True), ("read", True)])
def test_every_line_ends_in_a_bare_line_feed_on_windows_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str], command: str, many: bool):
    pdf = build.write_pdf(tmp_path / "Letter.pdf", [build.PageSpec(texts=(build.TextSpec(FIRST, y=720),
                                                                          build.TextSpec(SECOND, y=700)))])
    argv = [str(pdf)] * 2 if many else [str(pdf)]
    for fmt in ("jsonl", "txt"):
        given = argv if fmt == "jsonl" else argv[:1]
        want = call(capsys, command, *given, "--format", fmt)[1]
        console = _Console()
        with monkeypatch.context() as mp:
            mp.setattr(sys, "stdout", console.text)
            assert cli.main([command, *given, "--format", fmt]) == EXIT_OK
        got = console.raw.getvalue()
        assert b"\r" not in got and b"\n" in got and got == want.encode("utf-8")


# --------------------------------------------------------------------------- the format's own document

TEXT_DOC = Path(__file__).resolve().parents[1] / "docs" / "text-output.md"


def _doc_table(title: str) -> list[list[str]]:
    """The rows (cells, without the header and the rule) of the first table under ``### title`` or
    ``## title`` in docs/text-output.md."""
    lines = TEXT_DOC.read_text(encoding="utf-8").splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.lstrip("#").strip() == title and ln.startswith("#")]
    assert starts, f"docs/text-output.md has no '{title}' section"
    rows: list[list[str]] = []
    for ln in lines[starts[0] + 1:]:
        if ln.startswith("#"):
            break
        if ln.startswith("|"):
            rows.append([c.strip() for c in re.split(r"(?<!\\)\|", ln.strip().strip("|"))])
        elif rows:
            break
    assert len(rows) > 2, f"docs/text-output.md → {title} has no table"
    return rows[2:]


def _doc_keys(title: str, *, optional: bool = False) -> list[str]:
    """The keys a table names that every line has; with ``optional``, the ones whose row starts "Optional:"."""
    keys = []
    for row in _doc_table(title):
        m = re.fullmatch(r"`([a-z_0-9]+)`", row[0])
        assert m, f"docs/text-output.md → {title}: {row[0]!r} isn't one backticked key"
        if row[-1].startswith("Optional:") == optional:
            keys.append(m.group(1))
    return keys


def test_the_document_names_every_header_and_page_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    rid = saved_record(pdf)
    code, out, _ = call(capsys, "text", str(pdf), "--record", rid)
    assert code == EXIT_OK
    header, pages = jsonl(out)
    assert _doc_keys("Header keys") == list(header)
    assert _doc_keys("`producer`") == list(header["producer"])
    assert _doc_keys("`record`") == list(header["record"])
    for p in pages:
        assert _doc_keys("Page keys") == list(p)
    _, plain = jsonl(call(capsys, "text", str(pdf))[1])
    assert all(list(p) == _doc_keys("Page keys") for p in plain)
    assert _doc_keys("Header keys") == list(jsonl(call(capsys, "text", str(pdf))[1])[0])


def test_the_document_names_every_summary_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf = mixed_pdf(tmp_path / "Mixed.pdf")
    code, out, _ = call(capsys, "text", str(pdf), "-o", str(tmp_path / "Mixed.jsonl"), "--json")
    assert code == EXIT_OK
    assert _doc_keys("The `--json` summary") == list(json.loads(out))


def test_the_document_names_every_key_of_a_call_with_many_inputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    pdf, dest = mixed_pdf(tmp_path / "Mixed.pdf"), tmp_path / "out.jsonl"
    code, out, _ = call(capsys, "text", str(pdf), str(tmp_path / "Gone.pdf"), "-o", str(dest), "--json")
    summary = json.loads(out)
    assert code == EXIT_USAGE and _doc_keys("The `--json` summary for many inputs") == list(summary)
    row = next(r for r in _doc_table("The `--json` summary for many inputs") if r[0] == "`inputs`")
    good, failed = (set(m.split(", ")) for m in re.findall(r"`{([a-z0-9_, ]+)}`", row[1]))
    assert good == set(summary["inputs"][0]) and failed == set(summary["inputs"][1])
    header, *_, error, done = [json.loads(ln) for ln in dest.read_text(encoding="utf-8").splitlines()]
    assert set(header) == {*_doc_keys("Header keys"), *_doc_keys("Header keys", optional=True)}
    assert _doc_keys("Error lines") == list(error) and _doc_keys("`error`") == list(error["error"])
    assert _doc_keys("The last line") == list(done) and _doc_keys("`done`") == list(done["done"])


def test_the_document_lists_the_error_codes_in_their_order():
    from pdfintake import ocrtext
    from pdfintake.intake.sniff import MAX_IMAGE_PIXELS

    rows = {r[0].strip("`"): r for r in _doc_table("Error codes")}
    assert list(rows) == list(ocrtext.ERROR_MESSAGES)
    assert f"{MAX_IMAGE_PIXELS // 1_000_000} megapixels" in rows["too_many_pixels"][2]
    for name, exits in (("input_missing", "2 or 5"), ("encrypted", "4"), ("record_mismatch", "5"), ("bad_pages", "2")):
        assert rows[name][1] == exits


def test_the_document_lists_the_flags_in_their_order():
    rows = _doc_table("Flags")
    assert [re.fullmatch(r"`([a-z_]+)`", r[0]).group(1) for r in rows] == list(record.TEXT_FLAGS)
    pdf_side = {"no_text_layer", "garbled_text", "image_text_not_read"}
    for code, source, _ in rows:
        code = code.strip("`")
        # flow says layer_dropped_chars about the whole file, so no page of real output carries it.
        want = "the PDF" if code in pdf_side else "no page" if code == "layer_dropped_chars" else "`read`, or `--record`"
        assert source == want, code
    more = [r[0].strip("`") for r in _doc_table("Flags only `read` gives")]
    assert [*record.TEXT_FLAGS, *more] == list(record.READ_FLAGS)
    assert [r[0].strip("`") for r in _doc_table("`warnings`")] == list(record.HEADER_WARNINGS)


def test_the_document_pins_the_values_and_the_version():
    body = TEXT_DOC.read_text(encoding="utf-8")
    assert f"Always `{layertext.FORMAT}`" in body and f"`{layertext.FORMAT_VERSION}`" in body
    layer_row = next(r for r in _doc_table("Page keys") if r[0] == "`layer`")
    assert re.findall(r"`([a-z]+)`", layer_row[2]) == list(layertext.LAYER_KINDS)
    fmt_row = next(r for r in _doc_table("The `text` command") if r[0].startswith("`--format"))
    assert all(f"`{f}`" in fmt_row[1] for f in layertext.FORMATS)
    maps = [m for m in ("record", "checked", "failed") if f"- `{m}`:" in body]
    assert maps == ["record", "checked", "failed"]


# Exit-2 codes neither text nor read can give: apply's, those of run's own options, export's and packs', and the
# checks of values the two commands' argument parser or their own code has already settled.
NOT_FROM_TEXT_OR_READ = {
    "already_applied", "bad_choice", "no_offer", "no_output", "not_an_option", "one_answer",
    "add_only_and_layer_flag", "copy_never_overwrites", "mixed_inputs", "no_free_name", "out_and_outdir",
    "out_needs_one_output",
    "bad_provenance", "export_dest_invalid", "export_dest_outside_cache", "not_a_pdf",
    "bad_pack_id", "base_pack_kept", "unknown_pack",
    "bad_fetch", "bad_format", "bad_work_key", "bad_work_kind", "not_an_image", "prune_outside_cache",
}


def test_the_document_gives_every_exit_and_its_codes():
    from pdfintake import ocrtext, passwords, refusals
    from pdfintake.errors import EXIT_SETUP

    rows = {int(r[0]): set(re.findall(r"`([a-z_]+)`", r[2])) for r in _doc_table("Exit codes")}
    assert sorted(rows) == [EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_SETUP, EXIT_REFUSED, EXIT_STALE]
    exits = {r[0].strip("`"): r[1] for r in _doc_table("Error codes")}
    assert set(exits) == set(ocrtext.ERROR_MESSAGES)
    assert all(code in rows[int(exit_[0])] for code, exit_ in exits.items())
    assert rows[EXIT_OK] == set() and rows[EXIT_FAILED] == {code for code, exit_ in exits.items() if exit_ == "1"}
    assert rows[EXIT_SETUP] == {"base_pack_missing"}
    package = Path(__file__).resolve().parents[1] / "src" / "pdfintake"
    src = "\n".join(f.read_text(encoding="utf-8") for f in package.rglob("*.py") if f.parent.name != "kit")
    # bad_arguments is the argument parser's (cli._argument_error); every other code is a UsageError's.
    raised = set(re.findall(r'UsageError\(\s*"([a-z_]+)"', src)) | {passwords.UNSAFE, "bad_arguments"}
    assert "bad_arguments" in src and NOT_FROM_TEXT_OR_READ <= raised | set(record.USAGE_CODES)
    assert rows[EXIT_USAGE] == raised - NOT_FROM_TEXT_OR_READ, "the document says that this list is complete"
    assert rows[EXIT_REFUSED] == {"encrypted", "damaged"} and rows[EXIT_REFUSED] <= set(refusals.CODES)
    assert rows[EXIT_STALE] == {"record_mismatch", "input_changed"}


def _doc_section(title: str) -> str:
    """The text under ``### title`` or ``## title`` in docs/text-output.md, up to the next heading."""
    body = TEXT_DOC.read_text(encoding="utf-8")
    return re.split(r"^#+ ", re.split(rf"^#+ {re.escape(title)}\n", body, flags=re.M)[1], flags=re.M)[0]


def test_plain_text_leaves_out_the_page_flags_and_the_document_says_so(env: Env, tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch,
                                                                       capsys: pytest.CaptureFixture[str]):
    from pdfintake import passwords

    monkeypatch.setattr(passwords, "_config_root", lambda: tmp_path / "config")
    env.lines["*"] = []
    photo, dest = tmp_path / "photo.png", tmp_path / "photo.txt"
    page_image().save(photo)
    code, out, _ = call(capsys, "read", str(photo))
    assert code == EXIT_OK and "no_text_found" in json.loads(out.splitlines()[1])["flags"]
    assert call(capsys, "read", str(photo), "--format", "txt") == (EXIT_OK, "\f", "")
    code, out, _ = call(capsys, "read", str(photo), "--format", "txt", "-o", str(dest), "--json")
    assert code == EXIT_OK and json.loads(out)["inputs"][0]["flags"]["no_text_found"] == [1]
    said = _doc_section("Plain text")
    assert "Page flags are left out, and nothing prints them" in said and "`-o FILE --json`" in said


def test_the_document_says_when_read_warns_of_no_text_layer_and_where(env: Env, tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch,
                                                                      capsys: pytest.CaptureFixture[str]):
    from pdfintake import passwords

    monkeypatch.setattr(passwords, "_config_root", lambda: tmp_path / "config")
    photo = tmp_path / "photo.png"
    page_image().save(photo)
    env.lines["*"] = ["Zxq 48"]                          # too little to tell a language by
    for n, option in enumerate(("--lang", "--force-lang")):
        code, out, err = call(capsys, "read", str(photo), option, "none")
        header, page, _ = [json.loads(ln) for ln in out.splitlines()]
        assert code == EXIT_OK and (page["text"], page["flags"]) == ("", ["no_text_layer"]), option
        assert [w["code"] for w in header["warnings"]] == ["no_text_layer"] and "warning no_text_layer" in err
        for fmt in ("jsonl", "txt"):
            code, out, err = call(capsys, "read", str(photo), option, "none", "--format", fmt, "-o",
                                  str(tmp_path / f"{n}.{fmt}"))
            assert code == EXIT_OK and "warning no_text_layer" in out and err == "", fmt
        assert f"`{option} none`" in _doc_section("Flags")
        row = next(r for r in _doc_table("The `read` command") if r[0].startswith(f"`{option} "))
        assert "With `none`" in row[1], option
    env.lines["*"] = []                                  # nothing to find: only the page says so
    header, page, _ = [json.loads(ln) for ln in call(capsys, "read", str(photo))[1].splitlines()]
    assert header["warnings"] == [] and "no_text_found" in page["flags"] and "no_text_layer" not in page["flags"]
    row = next(r for r in _doc_table("`warnings`") if r[0] == "`no_text_layer`")
    assert "the flag `no_text_layer`" in row[1] and "`no_text_found`" in row[1]
    assert "on standard output when `-o FILE` takes the text" in _doc_section("`warnings`")


def test_the_document_names_the_cache_folders_the_first_clean_up_empties():
    from pdfintake import fsutil

    said = _doc_section("What `read` leaves behind")
    assert [kind for kind in fsutil.PRUNABLE_KINDS if f"`{kind}/`" not in said] == []


# --------------------------------------------------------------------------- the format's JSON Schema

SCHEMA = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "pdfintake-text.v1.schema.json"


def _schema() -> dict[str, Any]:
    return json.loads(SCHEMA.read_text(encoding="utf-8"))


def _validators() -> tuple[Any, Any, Any]:
    """jsonschema's Draft 2020-12 validators for any line, for the header line and for a page line."""
    jsonschema = pytest.importorskip("jsonschema")
    schema = _schema()
    jsonschema.Draft202012Validator.check_schema(schema)
    return (jsonschema.Draft202012Validator(schema), jsonschema.Draft202012Validator(schema["$defs"]["header"]),
            jsonschema.Draft202012Validator(schema["$defs"]["page"]))


def test_every_line_of_real_output_validates_against_the_schema(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    any_line, header_line, page_line = _validators()
    mixed = mixed_pdf(tmp_path / "Mixed.pdf")
    exports = [
        [str(mixed)],
        [str(mixed), "--record", saved_record(mixed)],
        [str(mixed), "--pages", "2-3"],
        [str(scan_pdf(tmp_path / "NoLayer.pdf", pages=3))],
        [str(_garbled(tmp_path))],
        [str(build.write_pdf(tmp_path / "Blank.pdf", 2))],
    ]
    for argv in exports:
        code, out, _ = call(capsys, "text", *argv)
        assert code == EXIT_OK, argv
        header, pages = jsonl(out)
        assert pages, argv
        for n, line in enumerate([header, *pages]):
            problems = [e.message for e in any_line.iter_errors(line)]
            assert problems == [], (Path(argv[0]).name, argv[1:], n, problems)
        # The top level's oneOf tells the two apart: the header is only a header, each page only a page.
        assert header_line.is_valid(header) and not page_line.is_valid(header)
        assert all(page_line.is_valid(p) and not header_line.is_valid(p) for p in pages)


def _doc_examples() -> list[tuple[list[str], list[dict[str, Any]]]]:
    """Each example of docs/text-output.md: the command's words, and the lines it is said to print."""
    found = re.findall(r"```\n(pdfintake [^\n]+)\n```\n+```jsonl\n(.*?)```", TEXT_DOC.read_text(encoding="utf-8"), flags=re.S)
    return [(shlex.split(command)[1:], [json.loads(ln) for ln in block.splitlines()]) for command, block in found]


def test_every_line_of_the_documents_examples_validates():
    any_line, header_line, page_line = _validators()
    examples = _doc_examples()
    assert [argv[0] for argv, _ in examples] == ["text", "read"]
    assert TEXT_DOC.read_text(encoding="utf-8").count("```jsonl") == len(examples), "an example without its command"
    for argv, lines in examples:
        for n, line in enumerate(lines):
            assert [e.message for e in any_line.iter_errors(line)] == [], (argv[0], n)
    _, alone = examples[0]
    assert header_line.is_valid(alone[0]) and len(alone) > 1 and all(page_line.is_valid(p) for p in alone[1:])
    _, many = examples[1]
    header, page, error, done = many[0], many[1], many[-2], many[-1]
    assert "error" in error and "done" in done
    for line in (header, page, error, done):
        kind = next(k for k in ("format", "page", "error", "done") if k in line)
        assert any_line.is_valid({**line, "added_later": True})      # a reader ignores a key it doesn't know
        assert not any_line.is_valid({k: v for k, v in line.items() if k != kind})        # a line without a kind
    assert not any_line.is_valid({})
    assert any_line.is_valid({**header, "producer": {**header["producer"], "added_later": 1}})
    assert not any_line.is_valid({k: v for k, v in page.items() if k != "chars"})
    assert any_line.is_valid({**page, "flags": ["not_a_flag"]})       # a code a later version added
    assert not any_line.is_valid({**page, "flags": ["Not a flag"]})
    assert not any_line.is_valid({**header, "producer": {**header["producer"], "route": "guessed"}})
    assert not any_line.is_valid({**header, "font_maps": "guessed"})
    assert not any_line.is_valid({**header, "format_version": 2})


# What the made-up scans of the examples say.
RECEIPT = ["Receipt 4711", "Two lamps and one table, delivered on the third of May",
           "Total amount 1290 units, paid in cash", "Example Furniture Company, Sample Street 12"]


def _masked(value: Any, key: str = "") -> Any:
    """``value`` with every id and version replaced, and the names of the engines and keys kept."""
    if key == "source_sha256":
        return "sha256" if re.fullmatch(r"[0-9a-f]{64}", value) else value
    if key == "engines":
        return dict.fromkeys(value, "version")
    if key == "tool" and isinstance(value, dict):                    # a record's: this computer's versions
        return sorted(value)
    if key in ("version", "tool_version"):
        return "version"
    if key == "id" and value.startswith("r-"):
        return "record id"
    if isinstance(value, dict):
        return {k: _masked(v, k) for k, v in value.items()}
    return [_masked(v) for v in value] if isinstance(value, list) else value


def test_the_documents_examples_are_what_the_commands_print(env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]):
    """Each example's own command, run on made-up files with the names it gives. Fake readers stand in for
    the two that read English on Linux and Windows, so the lines are the same on every computer."""
    from pdfintake import passwords
    from pdfintake.ocr import engines

    monkeypatch.setattr(passwords, "_config_root", lambda: tmp_path / "config")
    readers = env.base.manifest.readers
    renamed = {"fakeocr": "tesseract", "fakechk": "rapidocr"}
    for fake in (env.reader, env.checker):
        fake.name = renamed[fake.name]
        monkeypatch.setitem(engines._REGISTRY, fake.name, fake)
    named = {k: replace(rs, engines=tuple(replace(u, engine=renamed[u.engine]) for u in rs.engines))
             for k, rs in readers.items()}
    env.base = replace(env.base, manifest=replace(env.base.manifest, readers=named))
    env.lines["*"] = list(RECEIPT)

    folder = tmp_path / "files"
    folder.mkdir()
    monkeypatch.chdir(folder)
    page = build.ImageSpec(page_image())
    build.write_pdf(folder / "scan.pdf", [build.PageSpec(images=(page,)), build.PageSpec()])
    build.write_pdf(folder / "letter.pdf", [build.PageSpec(texts=(
        build.TextSpec("Dear Jane Doe,", y=720), build.TextSpec("your order 555-0123 has arrived.", y=700)))])
    page_image().save(folder / "receipt.png")
    ran = flow.run([folder / "scan.pdf"], flow.RunOptions(thorough=False))[0]
    assert ran.exit == EXIT_OK and (folder / "scan (searchable).pdf").is_file()

    for (argv, said), exit_ in zip(_doc_examples(), (EXIT_OK, EXIT_USAGE), strict=True):
        code, out, _ = call(capsys, *[ran.id if a.startswith("r-") else a for a in argv])
        printed = [json.loads(ln) for ln in out.splitlines()]
        assert code == exit_ and [list(ln) for ln in printed] == [list(ln) for ln in said]
        assert [_masked(ln) for ln in printed] == [_masked(ln) for ln in said]


def test_a_list_counts_as_many_inputs_wherever_the_format_says_so():
    """A list with one path gives the lines for many inputs too, so no sentence names several inputs alone."""
    for path, places in ((TEXT_DOC, 2), (SCHEMA, 4)):
        said = path.read_text(encoding="utf-8")
        assert said.count("text` with several inputs") == places, path.name
        assert said.count("text` with several inputs or `--paths-from`") == places, path.name


def test_the_schema_matches_the_document_and_the_code():
    schema = _schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == ("https://raw.githubusercontent.com/RazorII/pdfintake/main/docs/schemas/"
                             "pdfintake-text.v1.schema.json")
    assert f"v{layertext.FORMAT_VERSION}.schema.json" in SCHEMA.name
    header, page = schema["$defs"]["header"], schema["$defs"]["page"]
    assert schema["oneOf"] == [{"$ref": f"#/$defs/{kind}"} for kind in ("header", "page", "error", "done")]
    # Each kind of line needs a key no other kind has, so a line that is none of them is refused.
    error, done = schema["$defs"]["error"], schema["$defs"]["done"]
    needed = [set(kind["required"]) for kind in (header, page, error, done)]
    assert all(mine - set().union(*(o for o in needed if o is not mine)) for mine in needed)
    assert error["required"] == _doc_keys("Error lines") and done["required"] == _doc_keys("The last line")
    assert error["properties"]["error"]["required"] == _doc_keys("`error`")
    assert done["properties"]["done"]["required"] == _doc_keys("`done`")
    assert header["required"] == _doc_keys("Header keys") and page["required"] == _doc_keys("Page keys")
    props = header["properties"]
    assert props["producer"]["required"] == _doc_keys("`producer`")
    assert props["record"]["required"] == _doc_keys("`record`")
    # What only `read`, or `text` with several inputs or a list, gives is named, and never required.
    assert _doc_keys("Header keys", optional=True) == ["input"] and "input" in props
    assert _doc_keys("`producer`", optional=True) == ["options"]
    assert props["producer"]["properties"]["options"]["required"] == _doc_keys("`options`")
    assert set(props["producer"]["properties"]) == {*_doc_keys("`producer`"), "options"}
    assert props["producer"]["properties"]["route"]["enum"] == ["layer", "ocr"]
    assert props["warnings"]["items"]["properties"]["code"]["enum"] == list(record.HEADER_WARNINGS)
    assert props["format"]["const"] == layertext.FORMAT and props["format_version"]["const"] == layertext.FORMAT_VERSION
    assert props["font_maps"]["enum"] == ["record", "checked", "failed"]
    assert page["properties"]["layer"]["enum"] == list(layertext.LAYER_KINDS)
    assert page["properties"]["flags"]["items"]["anyOf"][0]["enum"] == list(record.READ_FLAGS)

    def closed(node: Any, where: str = "$") -> list[str]:
        if isinstance(node, dict):
            here = [where] if node.get("additionalProperties", True) is not True else []
            return here + [w for k, v in node.items() for w in closed(v, f"{where}.{k}")]
        if isinstance(node, list):
            return [w for i, v in enumerate(node) for w in closed(v, f"{where}[{i}]")]
        return []

    assert closed(schema) == [], "a reader ignores keys it doesn't know, so no object may refuse them"
    assert "schemas/pdfintake-text.v1.schema.json" in TEXT_DOC.read_text(encoding="utf-8")
