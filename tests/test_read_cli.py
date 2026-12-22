"""``pdfintake read``, and ``pdfintake text`` with several inputs: the command, its lines and its file.

What the words of one input are is test_read.py's. Here it is the call: which lines come out for good
and failed inputs, when they come out, what is refused before anything is opened, and what ``-o``
writes. The engines are test_flow's fakes; every page, text and password is made up.
"""

from __future__ import annotations

import argparse
import ast
import ctypes
import gc
import io
import json
import os
import signal
import subprocess
import sys
import threading
import weakref
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from conftest import pinned_asset
from fixtures import build
from pdfintake import cli, errors, flow, integrity, ocrtext, record
from pdfintake.errors import (EXIT_FAILED, EXIT_OK, EXIT_REFUSED, EXIT_SETUP, EXIT_STALE, EXIT_USAGE, PdfIntakeError,
                              SetupError)
from pdfintake.ocr import engines
from pdfintake.ocr.engines import rapid
from pdfintake.pdf import layertext, verify

from test_flow import (EN_LINES, PASSWORD, REPO, Env, _locked_pdf, env, image_pdf, page_image, private_file,  # noqa: F401
                       text_pdf, untouched)
from test_no_text_stop import LETTER, paper, scene, write

SCHEMA = REPO / "docs" / "schemas" / "pdfintake-text.v1.schema.json"
WORD = "Zanzibarblau"                                  # in no message of pdfintake's
COMMANDS = ("read", "text")
REAL = {name: getattr(flow, name) for name in ("_platform_key", "_load_index", "_ensure", "_installed", "_open_voter")}


@pytest.fixture(autouse=True)
def _nothing_left(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """No saved password list of this computer's, and after each test no work folder and no staged file."""
    from pdfintake import passwords

    monkeypatch.setattr(passwords, "_config_root", lambda: tmp_path / "config")
    e: Env = request.getfixturevalue("env")
    yield
    assert e.work_left() == []
    assert [p for p in (e.cache / "staging").rglob("*") if p.is_file()] == []


def call(capsys: pytest.CaptureFixture[str], *argv: Any) -> tuple[int, str, str]:
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def rows_of(out: str) -> list[dict[str, Any]]:
    assert out.endswith("\n")
    return [json.loads(line) for line in out[:-1].split("\n")]


def kind_of(row: dict[str, Any]) -> str:
    (kind,) = {"format", "page", "error", "done"} & set(row)
    return kind


def by_input(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """Each input's lines, by its number; page lines go with the header before them."""
    out: dict[int, list[dict[str, Any]]] = {}
    for row in rows[:-1]:
        if kind_of(row) != "page":
            current = out[row["input"]] = []
        current.append(row)
    return out


def list_file(folder: Path, *paths: Path) -> Path:
    listed = folder / "paths.txt"
    listed.write_text("".join(f"{p}\n" for p in paths), encoding="utf-8")
    return listed


def two_page_tiff(path: Path) -> Path:
    first = page_image(200, 260)
    first.save(path, save_all=True, append_images=[first.copy()])
    return path


def damaged_pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.7\nnothing here\n")
    return path


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the inputs a call opened, in order: both commands seal each one before they read it."""
    names: list[str] = []
    real = integrity.InputSeal.take.__func__           # type: ignore[attr-defined]

    def take(cls: Any, paths: Sequence[Path]) -> Any:
        names.extend(Path(p).name for p in paths if flow.platforms.cache_root() not in Path(p).parents)
        return real(cls, paths)

    monkeypatch.setattr(integrity.InputSeal, "take", classmethod(take))
    return names


# --------------------------------------------------------------------------- good and failed inputs

def test_every_input_gets_its_lines_or_one_error_line(env: Env, tmp_path: Path, untouched,
                                                      capsys: pytest.CaptureFixture[str]):
    good = [image_pdf(tmp_path / "One.pdf"), text_pdf(tmp_path / "Two.pdf"), image_pdf(tmp_path / "Three.pdf", 2)]
    locked, tiff = _locked_pdf(tmp_path / "Locked.pdf"), two_page_tiff(tmp_path / "Two pages.tif")
    broken = damaged_pdf(tmp_path / "Broken.pdf")
    untouched(*good, locked, tiff, broken)
    inputs = [good[0], tmp_path / "Gone.pdf", broken, good[1], locked, tiff, good[2]]
    alone = {n: [json.loads(ln) for ln in layertext.jsonl_lines(got)] for n, got in _read_alone(inputs, (1, 4, 7))}
    code, out, _ = call(capsys, "read", *inputs)
    rows = rows_of(out)
    lines = by_input(rows)
    assert list(lines) == [1, 2, 3, 4, 5, 6, 7]
    for n in (1, 4, 7):
        assert lines[n] == alone[n]                    # complete, and the same as when it is the only input
    assert "4521" in lines[1][1]["text"] and len(lines[7]) == 3
    failed = {n: lines[n] for n in (2, 3, 5, 6)}
    assert all(len(got) == 1 for got in failed.values())
    assert {n: (got[0]["error"]["code"], got[0]["error"]["exit"]) for n, got in failed.items()} == {
        2: ("input_missing", EXIT_USAGE), 3: ("damaged", EXIT_REFUSED), 5: ("encrypted", EXIT_REFUSED),
        6: ("multi_frame", EXIT_FAILED)}
    assert rows[-1] == {"done": {"inputs": 7, "read": 3, "failed": 4}}
    assert code == EXIT_USAGE


def _read_alone(paths: Sequence[Path], numbers: Sequence[int]) -> list[tuple[int, layertext.TextExport]]:
    options = ocrtext.ReadOptions()
    with ocrtext.reading(options, paths) as batch:
        return [(n, ocrtext.read_document(paths[n - 1], options, batch, input_no=n)) for n in numbers]


def test_text_with_several_inputs_prints_the_same_form(env: Env, tmp_path: Path, untouched,
                                                       capsys: pytest.CaptureFixture[str]):
    letter, scan = text_pdf(tmp_path / "Letter.pdf"), image_pdf(tmp_path / "Scan.pdf")
    photo, locked = tmp_path / "Photo.png", _locked_pdf(tmp_path / "Locked.pdf")
    page_image().save(photo)
    untouched(letter, scan, photo, locked)
    single = [rows_of(call(capsys, "text", p)[1]) for p in (letter, scan)]
    code, out, err = call(capsys, "text", letter, photo, locked, scan)
    rows = rows_of(out)
    lines = by_input(rows)
    for n, alone in ((1, single[0]), (4, single[1])):
        assert "input" not in alone[0]                 # one argument keeps the form it always had
        assert lines[n] == [{**alone[0], "input": n}, *alone[1:]]
        assert "options" not in lines[n][0]["producer"]
    assert [lines[n][0]["error"]["code"] for n in (2, 3)] == ["unsupported_input", "encrypted"]
    assert rows[-1] == {"done": {"inputs": 4, "read": 2, "failed": 2}} and code == EXIT_USAGE
    assert "input 2: " in err and "input 4: warning no_text_layer: " in err
    assert env.reader.reads == []                      # text never reads a page with OCR


def test_a_list_with_one_path_prints_the_form_for_many(env: Env, tmp_path: Path, untouched,
                                                       capsys: pytest.CaptureFixture[str]):
    letter = text_pdf(tmp_path / "Letter.pdf")
    untouched(letter)
    listed = list_file(tmp_path, letter)
    for command in COMMANDS:
        rows = rows_of(call(capsys, command, "--paths-from", listed)[1])
        assert [kind_of(r) for r in rows] == ["format", "page", "done"] and rows[0]["input"] == 1
    assert [kind_of(r) for r in rows_of(call(capsys, "read", letter)[1])] == ["format", "page", "done"]
    assert [kind_of(r) for r in rows_of(call(capsys, "text", letter)[1])] == ["format", "page"]


def test_arguments_come_before_the_list_and_every_header_has_its_number(env: Env, tmp_path: Path, untouched,
                                                                        capsys: pytest.CaptureFixture[str]):
    files = [build.write_pdf(tmp_path / f"{n}.pdf", [build.PageSpec(texts=(build.TextSpec(f"Example {n}"),))])
             for n in range(1, 5)]
    untouched(*files)
    listed = list_file(tmp_path, *files[2:])
    for command in COMMANDS:                           # options between inputs, as run takes them
        rows = rows_of(call(capsys, command, files[0], "--paths-from", listed, "--format", "jsonl", files[1])[1])
        lines = by_input(rows)
        assert [lines[n][1]["text"] for n in lines] == [f"Example {n}" for n in range(1, 5)]
        assert all(("options" in got[0]["producer"]) == (command == "read") for got in lines.values())


@pytest.mark.parametrize("name", ["text_retention", "off_page_glyphs"])
def test_a_scan_whose_check_fails_is_one_error_line(env: Env, tmp_path: Path, untouched, name: str,
                                                    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    first, scan, last = text_pdf(tmp_path / "A.pdf"), image_pdf(tmp_path / "B.pdf"), text_pdf(tmp_path / "C.pdf")
    untouched(first, scan, last)
    failed = verify.Check(name, False, "made up")
    monkeypatch.setattr(verify, name, lambda *a, **k: [failed] if name == "text_retention" else failed)
    code, out, _ = call(capsys, "read", first, scan, last)
    rows = rows_of(out)
    assert [kind_of(r) for r in rows] == ["format", "page", "error", "format", "page", "done"]
    assert (rows[2]["input"], rows[2]["error"]["code"], rows[2]["error"]["exit"]) == (2, "verify_failed", EXIT_FAILED)
    assert code == EXIT_FAILED and rows[-1]["done"] == {"inputs": 3, "read": 2, "failed": 1}
    assert not any(line in out for line in EN_LINES)


def test_the_exit_code_is_the_one_run_would_choose(env: Env):
    def raised(kind: type[PdfIntakeError]) -> Callable[[Path, int], Any]:
        def read(path: Path, n: int) -> Any:
            raise kind("made_up", "made up")

        return read

    of = {k.exit_code: k for k in (errors.UsageError, SetupError, errors.VerifyFailed, errors.Refused,
                                   errors.StaleRecord)}
    assert sorted(of) == [1, 2, 3, 4, 5]
    order = [EXIT_USAGE, EXIT_SETUP, EXIT_FAILED, EXIT_REFUSED, EXIT_STALE]
    for at in range(len(order)):
        given = list(reversed(order[at:]))
        done = ocrtext.export_all([Path(str(c)) for c in given],
                                  lambda path, n: raised(of[int(path.name)])(path, n), lambda lines: None)
        assert done.exit == order[at] and done.counts() == {"inputs": len(given), "read": 0, "failed": len(given)}


# --------------------------------------------------------------------------- what an error line says

def raised_codes() -> set[str]:
    """Every code a module of pdfintake can raise with one of errors.py's classes, read from the source."""
    kinds = {name for name, value in vars(errors).items()
             if isinstance(value, type) and issubclass(value, PdfIntakeError)}
    codes: set[str] = set(record.USAGE_CODES) | set(record.READ_REASONS)
    for file in (REPO / "src" / "pdfintake").rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in kinds
                    and node.args and isinstance(node.args[0], ast.Constant)):
                codes.add(node.args[0].value)
    return codes


def test_no_code_puts_a_path_into_an_error_line(env: Env, tmp_path: Path):
    codes = raised_codes()
    assert set(ocrtext.ERROR_MESSAGES) <= codes and {"download_failed", "base_pack_missing"} <= codes
    path = tmp_path / WORD / f"{WORD}.pdf"
    for code in sorted(codes):
        said = ocrtext.error_line(3, PdfIntakeError(code, f"{path}: made up"))
        message = said["error"]["message"]
        assert said["input"] == 3 and said["error"]["code"] == code and said["error"]["exit"] == EXIT_FAILED
        assert message == ocrtext.ERROR_MESSAGES.get(code, ocrtext.OTHER_ERROR)
        assert not any(bad in message for bad in ("/", "\\", WORD, "{")) and message.endswith("."), code
    for code in ("input_changed", "unreadable_image", "assemble_check", "too_many_pixels", "jpeg_precision",
                 "jpeg_process", "multi_frame", "image_mode", "bit_depth", "sub_images", "associated_alpha",
                 "input_missing", "input_not_file", "unsupported_input", "damaged", "encrypted", "verify_failed",
                 "internal_error"):
        assert code in ocrtext.ERROR_MESSAGES


def test_a_failed_input_is_never_named(env: Env, tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch,
                                       capsys: pytest.CaptureFixture[str]):
    folder = tmp_path / f"{WORD} folder"
    (folder / f"{WORD}.d").mkdir(parents=True)
    notes = folder / f"{WORD}.txt"
    notes.write_text("made up notes\n", encoding="utf-8")
    cut = folder / f"{WORD}.jpg"
    cut.write_bytes(b"\xff\xd8\xff\xe0" + b"\0" * 200)
    odd = image_pdf(folder / f"{WORD} odd.pdf")
    inputs = [folder / f"{WORD} gone.pdf", folder / f"{WORD}.d", notes, cut, two_page_tiff(folder / f"{WORD}.tif"),
              damaged_pdf(folder / f"{WORD} cut.pdf"), _locked_pdf(folder / f"{WORD} locked.pdf"), odd]
    untouched(*inputs[2:])
    real = layertext.read

    def boom(path: Path, *a: Any, **k: Any) -> Any:
        if k.get("made_by") is not None or Path(path) == odd:
            raise RuntimeError(f"{odd}: {WORD}")
        return real(path, *a, **k)

    monkeypatch.setattr(layertext, "read", boom)
    for command in COMMANDS:
        for extra in ((), ("--json",)):
            code, out, err = call(capsys, command, *inputs, *extra)
            rows = rows_of(out)
            assert [kind_of(r) for r in rows] == ["error"] * len(inputs) + ["done"], command
            assert rows[-2]["error"]["code"] == "internal_error" and code == EXIT_USAGE
            assert WORD not in out + err and str(tmp_path) not in out + err
            assert (err == "") == bool(extra)


# --------------------------------------------------------------------------- when the lines come out

class _ClosedPipe(io.TextIOBase):
    """A standard output whose reader has gone: like a pipe, it only says so when it is flushed."""

    def __init__(self) -> None:
        self.waiting = 0

    def write(self, text: str) -> int:
        self.waiting += len(text)
        return len(text)

    def flush(self) -> None:
        if self.waiting:
            self.waiting = 0
            raise BrokenPipeError


@pytest.mark.parametrize("command", COMMANDS)
def test_a_closed_pipe_stops_the_call_before_the_next_input(env: Env, tmp_path: Path, untouched, opened: list[str],
                                                            command: str, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]):
    first, second = text_pdf(tmp_path / "First.pdf"), text_pdf(tmp_path / "Second.pdf")
    untouched(first, second)
    monkeypatch.setattr(sys, "stdout", _ClosedPipe())
    assert cli.main([command, str(first), str(second)]) == EXIT_FAILED
    assert set(opened) == {"First.pdf"}
    assert capsys.readouterr().err == ""


def test_an_output_that_cant_be_written_is_said(env: Env, tmp_path: Path, untouched, opened: list[str],
                                                monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    first, second = text_pdf(tmp_path / "First.pdf"), text_pdf(tmp_path / "Second.pdf")
    untouched(first, second)

    class Full(io.StringIO):
        def flush(self) -> None:
            raise OSError(28, "No space left on device")

        def close(self) -> None:
            pass

    monkeypatch.setattr(sys, "stdout", Full())
    assert cli.main(["read", str(first), str(second)]) == EXIT_FAILED
    assert set(opened) == {"First.pdf"}
    assert "isn't complete" in capsys.readouterr().err


def test_an_inputs_lines_are_out_while_the_next_is_read(env: Env, tmp_path: Path, untouched,
                                                        monkeypatch: pytest.MonkeyPatch):
    letter, scan = text_pdf(tmp_path / "Letter.pdf"), image_pdf(tmp_path / "Scan.pdf")
    untouched(letter, scan)
    reading, go_on = threading.Event(), threading.Event()

    def waits(lang: str, page: int) -> list[str]:
        reading.set()
        assert go_on.wait(120)
        return list(EN_LINES)

    env.reader.text = waits
    r, w = os.pipe()
    codes: list[int] = []
    with open(r, encoding="utf-8", newline="") as pipe, open(w, "w", encoding="utf-8", newline="") as stdout:
        monkeypatch.setattr(sys, "stdout", stdout)

        def work() -> None:
            codes.append(cli.main(["read", str(letter), str(scan)]))
            stdout.close()

        worker = threading.Thread(target=work)
        worker.start()
        try:
            assert reading.wait(120)                   # the second input is being read, and will be until go_on
            got: list[str] = []
            taker = threading.Thread(target=lambda: got.extend([pipe.readline(), pipe.readline()]), daemon=True)
            taker.start()
            taker.join(20)
            early = list(got)
        finally:
            go_on.set()
        taker.join(120)
        rest = pipe.read()
        worker.join(120)
    assert [kind_of(json.loads(line)) for line in early] == ["format", "page"]
    assert [kind_of(r) for r in rows_of(rest)] == ["format", "page", "done"] and codes == [EXIT_OK]


def test_the_loop_keeps_no_text_of_a_finished_input(env: Env, tmp_path: Path, untouched,
                                                    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(4)]
    untouched(*files)
    for command, name in (("read", "read_document"), ("text", None)):
        given: list[weakref.ref[Any]] = []
        alive: list[int] = []
        owner, attr = (ocrtext, name) if name else (layertext, "read")
        real = getattr(owner, attr)

        def noted(*a: Any, _real: Any = real, **k: Any) -> Any:
            gc.collect()
            alive.append(sum(1 for ref in given if ref() is not None))
            got = _real(*a, **k)
            given.extend(weakref.ref(p) for p in (got, *got.lines))
            return got

        with monkeypatch.context() as mp:
            mp.setattr(owner, attr, noted)
            for extra in ((), ("-o", tmp_path / f"{command}.jsonl", "--json")):
                given.clear()
                alive.clear()
                assert call(capsys, command, *files, *extra)[0] == EXIT_OK
                assert alive == [0, 0, 0, 0]


# --------------------------------------------------------------------------- -o FILE

def test_o_writes_every_line_and_the_summary_lists_the_inputs(env: Env, tmp_path: Path, untouched,
                                                              capsys: pytest.CaptureFixture[str]):
    letter, scan = text_pdf(tmp_path / "Letter.pdf"), image_pdf(tmp_path / "Scan.pdf")
    untouched(letter, scan)
    inputs = [letter, tmp_path / "Gone.pdf", scan]
    for command in COMMANDS:
        printed = call(capsys, command, *inputs)[1]
        dest = tmp_path / f"{command}.jsonl"
        code, out, err = call(capsys, command, *inputs, "-o", dest, "--json")
        assert dest.read_bytes() == printed.encode("utf-8") and code == EXIT_USAGE and err == ""
        summary = json.loads(out)
        assert summary["exit"] == code and summary["done"] == {"inputs": 3, "read": 2, "failed": 1}
        assert [i["input"] for i in summary["inputs"]] == [1, 2, 3]
        assert [i["path"] for i in summary["inputs"]] == [str(p) for p in inputs]
        assert summary["inputs"][0]["sha256"] == integrity.sha256_file(letter)
        assert summary["inputs"][1]["error"]["code"] == "input_missing"
        assert summary["output"] == {"path": str(dest), "sha256": integrity.sha256_file(dest),
                                     "bytes": dest.stat().st_size}
        assert not any(line in out for line in EN_LINES)
        code, out, _ = call(capsys, command, *inputs, "-o", dest, "--overwrite")
        assert f"{command}: 3 inputs -> {dest} [2 read, 1 failed]" in out and "input 2 (Gone.pdf): " in out


def test_o_is_written_with_its_last_line_when_every_input_failed(env: Env, tmp_path: Path,
                                                                 capsys: pytest.CaptureFixture[str]):
    dest = tmp_path / "out.jsonl"
    assert call(capsys, "read", tmp_path / "A.pdf", tmp_path / "B.pdf", "-o", dest)[0] == EXIT_USAGE
    rows = rows_of(dest.read_text(encoding="utf-8"))
    assert [kind_of(r) for r in rows] == ["error", "error", "done"]


@pytest.mark.parametrize("command", COMMANDS)
def test_o_is_never_one_of_the_inputs(env: Env, tmp_path: Path, untouched, opened: list[str], command: str,
                                      capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"File {n}.pdf") for n in range(1, 9)]
    linked = tmp_path / "Linked.jsonl"
    os.link(files[4], linked)
    untouched(*files)
    listed = list_file(tmp_path, *files[4:])
    before = integrity.sha256_file(files[6])
    for out in (files[6], linked, tmp_path / "FILE 7.PDF"):
        for given in (files, [*files[:4], "--paths-from", listed]):
            code, printed, _ = call(capsys, command, *given, "-o", out, "--overwrite", "--json")
            assert code == EXIT_USAGE and json.loads(printed)["error"]["code"] == "output_is_input", out
    assert opened == [] and integrity.sha256_file(files[6]) == before


@pytest.mark.parametrize("command", COMMANDS)
def test_o_never_replaces_a_file_without_overwrite(env: Env, tmp_path: Path, untouched, opened: list[str], command: str,
                                                   capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(2)]
    dest = tmp_path / "out.jsonl"
    dest.write_text("keep me", encoding="utf-8")
    untouched(*files, dest)
    code, out, _ = call(capsys, command, *files, "-o", dest, "--json")
    assert code == EXIT_USAGE and json.loads(out)["error"]["code"] == "output_exists" and opened == []


@pytest.mark.parametrize("command", COMMANDS)
def test_o_writes_nothing_when_an_input_that_was_read_changed(env: Env, tmp_path: Path, command: str,
                                                              monkeypatch: pytest.MonkeyPatch,
                                                              capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(3)]
    real = ocrtext.export_all

    def changed_meanwhile(*a: Any, **k: Any) -> Any:
        done = real(*a, **k)
        image_pdf(files[1], 2)
        return done

    monkeypatch.setattr(ocrtext, "export_all", changed_meanwhile)
    dest = tmp_path / "out.jsonl"
    code, out, _ = call(capsys, command, *files, "-o", dest, "--json")
    assert code == EXIT_STALE and json.loads(out)["error"]["code"] == "input_changed"
    assert not dest.exists()


def test_o_is_built_in_the_calls_locked_folder_and_noted_there(env: Env, tmp_path: Path, untouched,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(2)]
    untouched(*files)
    real, seen = flow.commit, []

    def commit(built: Path, dest: Path, seal: Any, report: Any, provenance: str, **k: Any) -> Any:
        seen.append((built.parent, k["journal"], list(seal.paths), k["inputs"]))
        assert (built.parent / flow.LOCK_NAME).is_file() or sys.platform == "win32"
        return real(built, dest, seal, report, provenance, **k)

    monkeypatch.setattr(flow, "commit", commit)
    gone = tmp_path / "Gone.pdf"
    for command in COMMANDS:
        call(capsys, command, *files, gone, "-o", tmp_path / f"{command}.jsonl")
    for folder, lock, sealed, inputs in seen:
        assert folder.parent == env.cache / "work" and sealed == files and inputs == [*files, gone]
        assert (lock is None) == (sys.platform == "win32")
    assert len(seen) == 2


def test_an_interrupted_call_writes_no_file(env: Env, tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(2)]
    untouched(*files)
    real = ocrtext.read_document

    def stops(path: Path, *a: Any, **k: Any) -> Any:
        if path == files[1]:
            raise KeyboardInterrupt
        return real(path, *a, **k)

    monkeypatch.setattr(ocrtext, "read_document", stops)
    dest = tmp_path / "out.jsonl"
    assert call(capsys, "read", *files, "-o", dest)[0] == cli.EXIT_INTERRUPTED and not dest.exists()
    code, out, _ = call(capsys, "read", *files)
    assert code == cli.EXIT_INTERRUPTED and [kind_of(r) for r in rows_of(out)] == ["format", "page"]   # no last line


class _StopsInside:
    """An argument that is asked for its value, as pypdfium2's handles are, and gets a stop signal meanwhile."""

    def __init__(self, number: int) -> None:
        self.number = number

    @property
    def _as_parameter_(self) -> None:
        signal.raise_signal(self.number)


@pytest.fixture
def stop_signals() -> Iterator[list[Any]]:
    """The two stop signals as a program started in a terminal has them: one started in the background of a
    script ignores SIGINT."""
    numbers = (signal.SIGINT, signal.SIGTERM)
    before = [signal.getsignal(n) for n in numbers]
    usual = [signal.default_int_handler, signal.SIG_DFL]
    for n, handler in zip(numbers, usual):
        signal.signal(n, handler)
    yield usual
    for n, handler in zip(numbers, before):
        signal.signal(n, handler)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("name,code", [("SIGINT", cli.EXIT_INTERRUPTED), ("SIGTERM", 128 + 15)])
@pytest.mark.parametrize("last", [False, True])
def test_a_stop_signal_a_library_swallowed_still_ends_the_call(env: Env, tmp_path: Path, untouched, opened: list[str],
                                                               stop_signals: list[Any], command: str, name: str,
                                                               code: int, last: bool,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(3)]
    untouched(*files)
    number = getattr(signal, name)
    at = files[-1 if last else 0]
    lost: list[str] = []
    real = integrity.InputSeal.check

    def check(seal: integrity.InputSeal) -> None:      # both commands call it while they read an input
        if seal.paths == [at] and not lost:
            take = ctypes.pythonapi.PyObject_Repr
            was, take.argtypes = take.argtypes, [ctypes.c_void_p]
            try:
                take(_StopsInside(number))
            except ctypes.ArgumentError:
                lost.append("lost")
            finally:
                take.argtypes = was
        real(seal)

    monkeypatch.setattr(integrity.InputSeal, "check", check)
    for extra in (("-o", tmp_path / "out.jsonl"), ()):
        lost.clear()
        opened.clear()
        try:
            got = cli.main([command, *map(str, files), *map(str, extra)])
        except SystemExit as exc:
            got = exc.code
        out = capsys.readouterr().out
        assert lost == ["lost"] and got == code and "done" not in out and "3 read" not in out
        assert opened == [f.name for f in files][:3 if last else 1]
        assert not (tmp_path / "out.jsonl").exists()
        assert len([r for r in rows_of(out) if "format" in r] if out else []) == (2 if last and not extra else 0)
    assert [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)] == stop_signals


# --------------------------------------------------------------------------- names no file has, and "~"

@pytest.mark.parametrize("command", COMMANDS)
def test_a_link_to_itself_is_one_error_line(env: Env, tmp_path: Path, untouched, command: str,
                                            capsys: pytest.CaptureFixture[str]):
    letter, loop, dest = text_pdf(tmp_path / "Letter.pdf"), tmp_path / "Loop.pdf", tmp_path / "out.jsonl"
    try:
        loop.symlink_to(loop.name)
    except OSError:
        pytest.skip("this account can't make symbolic links")
    untouched(letter)
    printed = call(capsys, command, letter, loop)
    assert printed[0] == EXIT_USAGE and call(capsys, command, letter, loop, "-o", dest)[0] == EXIT_USAGE
    for out in (printed[1], dest.read_text(encoding="utf-8")):
        rows = rows_of(out)
        assert [kind_of(r) for r in rows] == ["format", "page", "error", "done"]
        assert rows[2]["error"]["code"] == "input_missing"


@pytest.mark.parametrize("command", COMMANDS)
def test_a_name_may_start_with_a_tilde(env: Env, tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch, command: str,
                                       capsys: pytest.CaptureFixture[str]):
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.chdir(tmp_path)
    draft, two, at_home = text_pdf(Path("~draft.pdf")), text_pdf(Path("two.pdf")), text_pdf(home / "Letter.pdf")
    untouched(draft, two, at_home)
    listed = list_file(tmp_path, draft, Path("~/Letter.pdf"), two, Path("~no\0one.pdf"))
    code, out, _ = call(capsys, command, "--paths-from", listed)
    assert code == EXIT_USAGE and rows_of(out)[-1] == {"done": {"inputs": 4, "read": 3, "failed": 1}}
    assert call(capsys, command, two, two, "-o", "~out.jsonl")[0] == EXIT_OK and Path("~out.jsonl").is_file()


# --------------------------------------------------------------------------- what is refused, and the options

@pytest.mark.parametrize("command", COMMANDS)
def test_everything_after_two_dashes_is_an_input(env: Env, tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch,
                                                 command: str, capsys: pytest.CaptureFixture[str]):
    monkeypatch.chdir(tmp_path)
    dashed, letter = text_pdf(Path("-a.pdf")), text_pdf(Path("Letter.pdf"))
    untouched(dashed, letter)
    real = argparse.ArgumentParser.parse_intermixed_args

    def as_in_3_11(self: argparse.ArgumentParser, args: Any = None, namespace: Any = None) -> Any:
        if "--" in args:                               # it refuses the dashed names after one
            self.error("unrecognized arguments: -a.pdf")
        return real(self, args, namespace)

    for parse in (real, as_in_3_11):
        monkeypatch.setattr(argparse.ArgumentParser, "parse_intermixed_args", parse)
        plain = call(capsys, command, "--format", "txt", "--", "-a.pdf")
        assert plain[0] == EXIT_OK and plain[1].count("\f") == 1
        code, out, _ = call(capsys, command, "Letter.pdf", "--", "-a.pdf", "--json")
        assert code == EXIT_USAGE and rows_of(out)[-1]["done"] == {"inputs": 3, "read": 2, "failed": 1}


def test_a_language_no_pack_reads_is_refused_before_anything_is_opened(env: Env, tmp_path: Path, untouched,
                                                                       opened: list[str],
                                                                       capsys: pytest.CaptureFixture[str]):
    letter, scan = text_pdf(tmp_path / "Letter.pdf"), image_pdf(tmp_path / "Scan.pdf")
    untouched(letter, scan)
    for flag in ("--lang", "--force-lang"):
        for codes, want, says in (("none,de", "lang_none_with_codes", f"{flag} none"), ("xx", "unknown_language", "'xx'")):
            code, out, _ = call(capsys, "read", letter, scan, flag, codes, "--json")
            assert code == EXIT_USAGE and json.loads(out)["error"]["code"] == want
            assert says in json.loads(out)["error"]["message"]
        assert opened == []
        assert call(capsys, "read", letter, flag, "none")[0] == EXIT_OK
        opened.clear()


def test_a_broken_index_stops_only_the_inputs_that_need_it(env: Env, tmp_path: Path, untouched,
                                                           monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]):
    letter, scan = text_pdf(tmp_path / "Letter.pdf"), image_pdf(tmp_path / "Scan.pdf")
    untouched(letter, scan)

    def broken() -> Any:
        raise errors.PackError("index_missing", "made up")

    monkeypatch.setattr(flow, "_load_index", broken)
    code, out, err = call(capsys, "read", letter, scan, "--lang", "de")
    rows = rows_of(out)
    assert code == EXIT_SETUP and [kind_of(r) for r in rows] == ["format", "page", "error", "done"]
    assert "input 2: error index_missing: " in err     # the sentence says to look at the code


def test_a_damaged_file_as_plain_text_isnt_told_what_run_does(env: Env, tmp_path: Path,
                                                              capsys: pytest.CaptureFixture[str]):
    code, out, err = call(capsys, "read", damaged_pdf(tmp_path / "Broken.pdf"), "--format", "txt")
    assert code == EXIT_REFUSED and out == "" and err == "pdfintake: Broken.pdf is damaged and can't be read.\n"


def test_a_read_page_has_a_language_without_a_record(env: Env, tmp_path: Path, untouched,
                                                     capsys: pytest.CaptureFixture[str]):
    scan = image_pdf(tmp_path / "Scan.pdf")
    untouched(scan)
    header, page, _ = rows_of(call(capsys, "read", scan)[1])
    assert header["record"] is None and page["lang"] and page["lang_basis"] and page["pack"]
    said = (REPO / "docs" / "text-output.md").read_text(encoding="utf-8")
    for key in ("lang", "pack"):
        assert "call" in next(ln for ln in said.splitlines() if ln.startswith(f"| `{key}` | ") and "null |" in ln)


def test_a_page_too_short_to_tell_its_language_still_names_its_pack(env: Env, tmp_path: Path, untouched,
                                                                    capsys: pytest.CaptureFixture[str]):
    env.lines["*"] = ["Full moon"]
    scan = image_pdf(tmp_path / "Scan.pdf")
    untouched(scan)
    header, page, _ = rows_of(call(capsys, "read", scan)[1])
    assert header["producer"]["route"] == "ocr" and page["layer"] == "pdfintake" and page["flags"] == []
    assert (page["lang"], page["lang_basis"], page["pack"]) == (None, None, "en")
    said = (REPO / "docs" / "text-output.md").read_text(encoding="utf-8")
    row = next(ln for ln in said.splitlines() if ln.startswith("| `lang` | array or null |"))
    assert "too little text" in row and "`pack`" in row


@pytest.mark.parametrize("command,extra", [
    ("read", ("--format", "txt")), ("text", ("--format", "txt")), ("text", ("--pages", "1")), ("text", ("--pages", "")),
    ("text", ("--record", "r-20261105-1a2b3c4d")), ("text", ("--record", ""))])
def test_what_takes_one_input_is_refused_with_two(env: Env, tmp_path: Path, untouched, opened: list[str], command: str,
                                                  extra: tuple[str, ...], capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(2)]
    untouched(*files)
    for given in (files, [files[0], "--paths-from", list_file(tmp_path, files[1])]):
        code, out, _ = call(capsys, command, *given, *extra, "--json")
        assert code == EXIT_USAGE and json.loads(out)["error"]["code"] == "one_input_only"
        code, out, err = call(capsys, command, *given, *extra)
        assert code == EXIT_USAGE and out == "" and extra[0] in err
    assert opened == []


def test_no_input_at_all_and_bad_options_are_exit_2(env: Env, tmp_path: Path, opened: list[str],
                                                    capsys: pytest.CaptureFixture[str]):
    letter = text_pdf(tmp_path / "Letter.pdf")
    (tmp_path / "lists").mkdir()
    empty, one = list_file(tmp_path), list_file(tmp_path / "lists", letter)
    for argv, want in ((["read"], "no_inputs"), (["text"], "no_inputs"), (["read", "--paths-from", empty], "no_inputs"),
                       (["text", "--paths-from", empty], "no_inputs"),
                       (["read", letter, "--paths-from", tmp_path / "none.txt"], "paths_from_missing"),
                       (["read", letter, "--lang", ""], "bad_language_code"),
                       (["read", letter, "--lang", "german"], "bad_language_code"),
                       (["read", letter, "--workers", "0"], "bad_workers"),
                       (["read", letter, "--lang", "de", "--force-lang", "de"], "bad_arguments"),
                       (["read", letter, "--no-text-stop", "maybe"], "bad_arguments"),
                       (["read", letter, "--pages", "1"], "bad_arguments"),
                       (["text", "--pages", "x", "--paths-from", one], "bad_pages")):
        code, out, _ = call(capsys, *argv, "--json")
        assert (code, json.loads(out)["error"]["code"]) == (EXIT_USAGE, want), argv
    assert opened == []


def test_plain_text_of_one_input_has_no_other_line(env: Env, tmp_path: Path, untouched,
                                                   capsys: pytest.CaptureFixture[str]):
    scan, letter = image_pdf(tmp_path / "Scan.pdf", 2), text_pdf(tmp_path / "Letter.pdf")
    untouched(scan, letter)
    code, out, err = call(capsys, "read", scan, "--format", "txt")
    assert code == EXIT_OK and err == "" and out.count("\f") == 2 and "4521" in out.split("\f")[1] and "{" not in out
    for command in COMMANDS:
        plain = call(capsys, "text", letter, "--format", "txt")[1]
        listed = list_file(tmp_path, letter)
        assert call(capsys, command, "--paths-from", listed, "--format", "txt")[1] == plain
        dest = tmp_path / f"{command}.txt"
        code, out, _ = call(capsys, command, "--paths-from", listed, "--format", "txt", "-o", dest, "--json")
        assert code == EXIT_OK and dest.read_text(encoding="utf-8") == plain
        assert json.loads(out)["done"] == {"inputs": 1, "read": 1, "failed": 0} and json.loads(out)["format"] == "txt"
        # A failure has no line to go into, so it is the command's own, as from text with one input.
        gone = list_file(tmp_path, tmp_path / "Gone.pdf")
        code, out, err = call(capsys, command, "--paths-from", gone, "--format", "txt")
        assert code == EXIT_USAGE and out == "" and "Gone.pdf" in err
        dest.unlink()
        code, out, _ = call(capsys, command, "--paths-from", gone, "--format", "txt", "-o", dest, "--json")
        assert json.loads(out)["error"]["code"] == "input_missing" and not dest.exists()
    assert "warning no_text_layer" in call(capsys, "text", "--paths-from", list_file(tmp_path, scan), "--format", "txt")[2]


def test_text_from_a_list_of_one_takes_pages(env: Env, tmp_path: Path, untouched, capsys: pytest.CaptureFixture[str]):
    scan = image_pdf(tmp_path / "Scan.pdf", 3)
    untouched(scan)
    listed = list_file(tmp_path, scan)
    rows = rows_of(call(capsys, "text", "--paths-from", listed, "--pages", "2-3")[1])
    assert rows[0]["range"] == [2, 3] and [r["page"] for r in rows[1:-1]] == [2, 3]
    code, out, _ = call(capsys, "text", "--paths-from", listed, "--pages", "4")
    assert code == EXIT_USAGE and rows_of(out)[0]["error"]["code"] == "bad_pages"


def test_read_hands_every_option_on(env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str]):
    seen: list[ocrtext.ReadOptions] = []

    def reads(paths: Any, options: ocrtext.ReadOptions, *, folder: bool) -> Any:
        seen.append(options)
        raise SetupError("made_up", "made up")

    monkeypatch.setattr(ocrtext, "reads", reads)
    assert call(capsys, "read", "a.pdf")[0] == EXIT_SETUP
    call(capsys, "read", "a.pdf", "--lang", "de,fr", "--keep-existing-layer", "--fetch", "never", "--thorough",
         "--no-text-stop", "on", "--passwords-file", "list.txt", "--workers", "2")
    call(capsys, "read", "a.pdf", "--force-lang", "none", "--no-text-stop", "off")
    monkeypatch.setattr(ocrtext, "NO_TEXT_STOP_DEFAULT", True)
    call(capsys, "read", "a.pdf")
    assert seen == [ocrtext.ReadOptions(),
                    ocrtext.ReadOptions(lang=("de", "fr"), keep_existing_layer=True, fetch="never", thorough=True,
                                        no_text_stop=True, passwords_file=Path("list.txt"), workers=2),
                    ocrtext.ReadOptions(force_lang=("none",)), ocrtext.ReadOptions(no_text_stop=True)]


def test_the_help_names_the_default_that_holds(env: Env, capsys: pytest.CaptureFixture[str]):
    code, out, _ = call(capsys, "read", "--help")
    said = " ".join(out.split())
    assert code == EXIT_OK and "photos without text" in said
    assert ("off reads every image (default)" in said) == (not ocrtext.NO_TEXT_STOP_DEFAULT)


def test_a_saved_password_opens_a_locked_input(env: Env, tmp_path: Path, untouched, capsys: pytest.CaptureFixture[str]):
    locked, letter = _locked_pdf(tmp_path / "Locked.pdf"), text_pdf(tmp_path / "Letter.pdf")
    untouched(locked, letter)
    saved = private_file(tmp_path / "passwords", [PASSWORD])
    code, out, err = call(capsys, "read", locked, letter, "--passwords-file", saved)
    assert code == EXIT_OK and "4521" in rows_of(out)[1]["text"] and PASSWORD not in out + err


def test_a_path_no_file_can_have_is_one_error_line(env: Env, tmp_path: Path, untouched,
                                                   capsys: pytest.CaptureFixture[str]):
    letter = text_pdf(tmp_path / "Letter.pdf")
    untouched(letter)
    listed = list_file(tmp_path, tmp_path / "No\0where.pdf", letter)
    for command in COMMANDS:
        dest = tmp_path / f"{command}.jsonl"
        code, _, _ = call(capsys, command, "--paths-from", listed, "-o", dest)
        rows = rows_of(dest.read_text(encoding="utf-8"))
        assert code == EXIT_USAGE and [kind_of(r) for r in rows] == ["error", "format", "page", "done"]


def test_text_works_where_the_cache_cant_be_written(env: Env, tmp_path: Path, untouched,
                                                    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(2)]
    untouched(*files)
    in_the_way = tmp_path / "in the way"
    in_the_way.write_text("a file where the cache should be", encoding="utf-8")
    monkeypatch.setenv("PDFINTAKE_CACHE", str(in_the_way))
    rows = rows_of(call(capsys, "text", *files)[1])
    assert [r["font_maps"] for r in rows if "format" in r] == ["failed", "failed"] and "done" in rows[-1]
    code, out, _ = call(capsys, "text", *files, "-o", tmp_path / "out.jsonl", "--json")
    assert code == EXIT_FAILED and json.loads(out)["error"]["code"] == "internal_error"


def test_both_commands_run_under_the_guards(env: Env, tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]):
    letter, other = text_pdf(tmp_path / "Letter.pdf"), text_pdf(tmp_path / "Other.pdf")
    untouched(letter, other)
    real = layertext.read
    seen: list[Any] = []

    def guarded(*a: Any, **k: Any) -> Any:
        assert k["work"].parent == env.cache / "work"
        assert sys.platform == "win32" or (k["work"] / flow.LOCK_NAME).is_file()
        seen.append(signal.getsignal(signal.SIGTERM))
        with pytest.raises(PermissionError):
            subprocess.Popen([sys.executable, "-c", "pass"])
        return real(*a, **k)

    monkeypatch.setattr(layertext, "read", guarded)
    for command in COMMANDS:
        assert call(capsys, command, letter, other)[0] == EXIT_OK
    assert seen and signal.SIG_DFL not in seen


@pytest.mark.skipif(sys.platform == "win32", reason="the work-folder lock is POSIX only")
@pytest.mark.parametrize("command", COMMANDS)
def test_a_killed_calls_folder_goes_with_the_next_call(env: Env, tmp_path: Path, untouched, command: str,
                                                       capsys: pytest.CaptureFixture[str]):
    files = [text_pdf(tmp_path / f"{n}.pdf") for n in range(2)]
    untouched(*files)
    dead = env.cache / "work" / "call-000000000000"
    dead.mkdir(parents=True)
    (dead / flow.LOCK_NAME).touch()                    # nobody holds it
    (dead / "text.jsonl").write_text("made up", encoding="utf-8")
    assert call(capsys, command, *files)[0] == EXIT_OK and not dead.exists()


# --------------------------------------------------------------------------- the lines and their schema

def test_every_kind_of_real_line_validates(env: Env, tmp_path: Path, untouched, capsys: pytest.CaptureFixture[str]):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    any_line = jsonschema.Draft202012Validator(schema)
    kinds = {key: jsonschema.Draft202012Validator(schema["$defs"][name])
             for key, name in (("format", "header"), ("page", "page"), ("error", "error"), ("done", "done"))}
    letter, scan = text_pdf(tmp_path / "Letter.pdf"), image_pdf(tmp_path / "Scan.pdf")
    untouched(letter, scan)
    found: dict[str, dict[str, Any]] = {}
    for command in COMMANDS:
        for row in rows_of(call(capsys, command, letter, tmp_path / "Gone.pdf", scan)[1]):
            assert [e.message for e in any_line.iter_errors(row)] == []
            assert [key for key, check in kinds.items() if check.is_valid(row)] == [kind_of(row)]
            found[kind_of(row)] = row
    assert set(found) == set(kinds)
    for row in found.values():
        assert any_line.is_valid({**row, "added_later": 1})
        for key in row:
            if key != "input" or "error" in row:       # the one key a header may leave out
                assert not any_line.is_valid({k: v for k, v in row.items() if k != key}), (key, row)
    for key in ("error", "done"):
        for inner in found[key][key]:
            short = {k: v for k, v in found[key][key].items() if k != inner}
            assert not any_line.is_valid({**found[key], key: short}), (key, inner)
    head = found["format"]
    assert not any_line.is_valid({**head, "producer": {**head["producer"], "route": "guessed"}})
    assert not any_line.is_valid({"input": 1}) and not any_line.is_valid({})
    assert not any_line.is_valid({**found["error"], "error": {**found["error"]["error"], "exit": 0}})


# --------------------------------------------------------------------------- the no-text stop, through the command

@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Every answer the real detector gave in the test, in order: whether it found text."""
    answers: list[bool] = []
    has_text = rapid._Detector.has_text

    def counted(self: Any, *args: Any, **kwargs: Any) -> bool:
        answers.append(has_text(self, *args, **kwargs))
        return answers[-1]

    monkeypatch.setattr(rapid._Detector, "has_text", counted)
    return answers


def test_a_stopped_photo_between_other_inputs_has_its_header_and_number(env: Env, tmp_path: Path, untouched,
                                                                        looks: list[bool],
                                                                        monkeypatch: pytest.MonkeyPatch,
                                                                        capsys: pytest.CaptureFixture[str]):
    """The real detector, and test_flow's readers, which read something on every page they are given."""
    models = {f"en:{key}": pinned_asset("en", key) for key in (rapid.VOTER_DET_KEY, rapid.VOTER_REC_KEY)}
    monkeypatch.setattr(flow, "_open_text_detector", lambda base: rapid.open_detector(models))
    empty, page, letter = tmp_path / "Empty.png", tmp_path / "Page.png", text_pdf(tmp_path / "Letter.pdf")
    scene(3).save(empty)
    write(paper(), LETTER, 40, (30, 30, 30), (300, 300)).save(page, dpi=(200, 200))
    untouched(empty, page, letter)
    code, out, _ = call(capsys, "read", "--no-text-stop", "on", empty, page, letter)
    rows = rows_of(out)
    assert code == EXIT_OK and looks == [False, True]  # the PDF is never asked about
    assert [kind_of(r) for r in rows] == ["format", "page"] * 3 + ["done"]
    assert [r["input"] for r in rows[::2][:3]] == [1, 2, 3]
    assert [r["producer"]["route"] for r in rows[::2][:3]] == ["ocr", "ocr", "layer"]
    assert all(r["producer"]["options"]["no_text_stop"] is True for r in rows[::2][:3])
    assert (rows[1]["text"], rows[1]["layer"], rows[1]["flags"]) == ("", "none", ["no_text_found"])
    assert "4521" in rows[3]["text"] and "no_text_found" not in rows[3]["flags"]
    assert rows[5]["text"] == "Example text that is printed."
    assert rows[-1] == {"done": {"inputs": 3, "read": 3, "failed": 0}}


def test_the_help_says_that_the_no_text_stop_can_lose_text(capsys: pytest.CaptureFixture[str]):
    text = " ".join(call(capsys, "read", "--help")[1].split())
    said = text[text.index("for photos without text"):text.index("off reads every image (default)")]
    assert "print can be lost" in said


@pytest.mark.parametrize("option", [(), ("--no-text-stop", "off")], ids=["no option", "off"])
def test_every_image_is_read_unless_the_stop_is_on(env: Env, tmp_path: Path, untouched, option: tuple[str, ...],
                                                   monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    class FindsNothing:
        def has_text(self, page: Any) -> bool:
            return False

        def close(self) -> None:
            pass

    opened: list[str] = []
    monkeypatch.setattr(flow, "_open_text_detector", lambda base: opened.append(base.manifest.id) or FindsNothing())
    photos = [tmp_path / f"Photo {n}.png" for n in (1, 2, 3)]
    for path in photos:
        page_image().save(path)
    untouched(*photos)
    rows = rows_of(call(capsys, "read", *option, *photos)[1])
    assert ["4521" in r["text"] for r in rows if kind_of(r) == "page"] == [True] * 3
    assert [r["producer"]["options"]["no_text_stop"] for r in rows if kind_of(r) == "format"] == [False] * 3
    assert opened == []
    rows = rows_of(call(capsys, "read", "--no-text-stop", "on", *photos)[1])
    assert [r["text"] for r in rows if kind_of(r) == "page"] == [""] * 3 and opened == ["en"]


def test_the_stop_and_the_real_readers_share_nothing_over_ten_images(env: Env, tmp_path: Path, untouched,
                                                                     looks: list[bool],
                                                                     monkeypatch: pytest.MonkeyPatch,
                                                                     capsys: pytest.CaptureFixture[str]):
    """rapidocr keeps the detector's ``use_rec=False`` in the object it was given to. If a reader or the
    orientation check had the same object, the pages after the first look would come out empty or upside
    down, so the same ten images are read with the stop off and on. Tesseract's second opinion on the
    orientation is off: only the check that uses rapidocr can turn a page."""
    from pdfintake.langpacks import store

    try:
        store.base()
    except PdfIntakeError as exc:
        pytest.skip(f"the English base pack (pdfintake-data-en) can't be loaded: {exc.code}")
    for name, function in REAL.items():
        monkeypatch.setattr(flow, name, function)
    written = {2, 3, 5, 8, 9}                          # after an empty photo, after a page, and before both
    paths = [tmp_path / f"{n}.png" for n in range(1, 11)]
    for n, path in enumerate(paths, start=1):
        if n in written:
            page = write(paper(), (*LETTER[:2], f"Total {4520 + n} units"), 40, (30, 30, 30), (300, 300))
            (page.rotate(180) if n in (3, 8) else page).save(path, dpi=(200, 200))
        else:
            scene(n).save(path)
    untouched(*paths)
    read = {}
    for option in ("off", "on"):
        code, out, _ = call(capsys, "read", "--no-text-stop", option, "--fetch", "never", *paths)
        rows = rows_of(out)
        assert code == EXIT_OK and rows[-1] == {"done": {"inputs": 10, "read": 10, "failed": 0}}
        read[option] = by_input(rows)
        assert list(read[option]) == list(range(1, 11))
        assert looks == ([] if option == "off" else [n in written for n in range(1, 11)])
    for n in range(1, 11):
        got = read["on"][n][1]
        if n in written:
            assert got == read["off"][n][1] and f"{4520 + n}" in got["text"] and "Friday" in got["text"]
        else:
            assert (got["text"], got["flags"]) == ("", ["no_text_found"])


# --------------------------------------------------------------------------- doctor's names, standard input

def test_doctor_names_everything_a_producer_can(env: Env, tmp_path: Path, untouched,
                                                capsys: pytest.CaptureFixture[str]):
    from pdfintake import doctor

    scan = image_pdf(tmp_path / "Scan.pdf")
    untouched(scan)
    engines_said = doctor.report()["engines"]
    made = rows_of(call(capsys, "read", scan)[1])[0]["producer"]["engines"]
    assert set(made) == {"pdfium", "pypdfium2", "fakeocr", "fakechk"}
    assert set(engines_said) == {*engines.names(), *layertext.producer()["engines"]}
    for name, version in made.items():
        assert engines_said[name] == {**engines_said[name], "version": version}
        assert {"available", "state", "version"} <= set(engines_said[name])
    for name in ("pdfium", "pypdfium2"):
        assert engines_said[name] == {"available": True, "state": "available", "version": made[name]}
    assert f"engine pdfium: {made['pdfium']} ok" in call(capsys, "doctor")[1]


@pytest.mark.cli_subprocess
def test_read_never_waits_on_an_open_stdin(env: Env, tmp_path: Path):
    """stdin is a pipe nobody writes to: a command that read it would hang until the timeout."""
    child = {k: v for k, v in os.environ.items() if not k.startswith("PYTHONIOENCODING")}
    child.update(PYTHONPATH=str(REPO / "src"), PYTHONDONTWRITEBYTECODE="1")
    for argv in (["read"], ["text"], ["read", str(tmp_path / "Gone.pdf"), "--fetch", "never"], ["read", "-"],
                 ["text", "-", str(tmp_path / "Gone.pdf")], ["read", "--paths-from", "-"]):
        out_file = tmp_path / "out.txt"
        with open(out_file, "wb") as out:
            proc = subprocess.Popen([sys.executable, "-m", "pdfintake", *argv, "--json"], stdin=subprocess.PIPE,
                                    stdout=out, stderr=subprocess.DEVNULL, env=child, cwd=tmp_path)
            try:
                proc.wait(timeout=180)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                pytest.fail(f"{argv} waited on stdin")
            finally:
                assert proc.stdin is not None
                proc.stdin.close()
        assert proc.returncode == EXIT_USAGE and out_file.stat().st_size, argv
