"""``pdfintake read``: the text ``run`` would give a PDF or an image, without writing the PDF.

**The rule.** ``read_document`` gives, page by page, the text of the PDF that ``run --no-thorough``
would write for the same input (with ``thorough=True``, the one ``run --thorough`` would). It takes
the same steps, through the same functions: ``flow._build`` repairs font maps, turns pages, detects
the language, fetches packs, reads, writes the layer and draws a signature's text where ``run``
would. The words are then read back from that build with ``layertext.read``, never taken from the
readers' lines, because the layer writer drops characters its fonts can't carry. Shrinking, the
record, the commit and the offers are ``run``'s alone.

**Three exceptions.** In all of them only the words come from the file; the codes come from this call.

1. ``run`` would write nothing, or a file with the input's own words: the words ``text`` gives
   (``_adds_no_text``).
2. An old invisible layer was taken out and the new read is worse: the old words stay on that page
   when the new read found nothing, or has under 80% of their characters (``flow.LAYER_SHRANK_RATIO``,
   the test behind ``run``'s ``layer_shrank``) while the page's language wasn't named or its pack
   wasn't there (``_keeps_old_words``). A language the page only took from the document's other pages
   isn't named: only detection on the page itself, ``--lang`` or ``--force-lang`` names one
   (``_inherited``). Detection's best guess (``language_uncertain``) does name one. A garbled old
   layer never beats a read that wrote something.
3. A PDF ``run`` won't rewrite but ``text`` reads (``record.READ_REASONS``: an XFA form, unreadable
   XMP, disagreeing signature detectors, an old layer that can't be taken out, a failed check of the
   new text): the words ``text`` gives, with the reason's code in the header's ``warnings``. When a
   check failed and the file has no words of its own, or is an image, it is an error
   (``verify_failed``), never empty pages.

"The file" is the input's copy in the work folder; for a locked file a saved password opened, the
opened copy. A locked file none opened is refused (``encrypted``), as ``text`` refuses it.

**It leaves nothing behind.** No PDF, no record and no cache entry: the work folder goes when the
input is done, whatever happened, and ``reading`` starts by removing what a killed call left, as
``run`` does (``flow._prune_cache``: at once where a lock tells, after 14 days on Windows). What stays
is what using a pack always leaves, with nothing from a document in it: a fetched pack, its models'
links and its self-check's result. Nothing here writes a file, and no error, warning or log holds a
page's text. A saved thorough setting is ignored: only ``ReadOptions.thorough`` turns it on.

**Many inputs.** ``export_all`` is the loop behind ``read``, and behind ``text`` with several inputs or a
list of paths: each input's lines, or one error line (``error_line``), handed on as soon as the input
is done, and a last line that counts them. One input's failure never stops the others; a stop signal
always does, at the latest when the input being read is done (``_stops_kept``). An error line
holds a sentence from ``ERROR_MESSAGES``, never the exception's own, which may carry the path.
``reads`` and ``layers`` hold what a call of each command needs around that loop.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import flow, fsutil, integrity, record
from .errors import PdfIntakeError, Refused, VerifyFailed
from .intake.sniff import MAX_IMAGE_PIXELS
from .pdf import layertext
from .pdf.layertext import PageText, TextExport

__all__ = ["Call", "ERROR_MESSAGES", "Exported", "OTHER_ERROR", "ReadOptions", "error_line",
           "export_all", "layers", "read_document", "reading", "reads"]

# The page's language has no pack in this call, so another pack read it.
_NO_PACK = frozenset({"no_pack_for_language", "pack_not_installed", "pack_broken"})
# What this call says about a page's new text; wrong beside the words the file already had. The rule's
# own warning that main_reader_empty took the place of is said again there (_rule_said).
_NEW_TEXT_ONLY = frozenset({"layer_shrank", "font_map_partial", "main_reader_empty"})


@dataclass(frozen=True)
class ReadOptions:
    """What changes the text ``read`` gives, and how it works. ``lang``, ``force_lang``,
    ``keep_existing_layer``, ``fetch``, ``workers`` and ``passwords_file`` mean what they mean in
    ``flow.RunOptions``. ``thorough`` is on or off, never "the saved setting"."""

    lang: tuple[str, ...] = ()
    force_lang: tuple[str, ...] = ()
    keep_existing_layer: bool = False
    fetch: Literal["auto", "never"] = "auto"
    thorough: bool = False
    workers: int | None = None
    passwords_file: Path | None = None

    def run_options(self) -> flow.RunOptions:
        """The ``run`` this read stands for."""
        return flow.RunOptions(lang=self.lang, force_lang=self.force_lang, fetch=self.fetch,
                               keep_existing_layer=self.keep_existing_layer, thorough=bool(self.thorough),
                               workers=flow.DEFAULT_WORKERS if self.workers is None else self.workers,
                               passwords_file=self.passwords_file)

    def to_json(self, *, font_maps_repaired: bool) -> dict[str, Any]:
        """The producer's ``options``: always these keys, so a caller can compare two of them."""
        return {"font_maps_repaired": font_maps_repaired, "lang": _codes(self.lang),
                "force_lang": _codes(self.force_lang), "keep_existing_layer": bool(self.keep_existing_layer),
                "thorough": bool(self.thorough)}


def _codes(given: Sequence[str]) -> list[str]:
    return [part.strip().lower() for raw in given for part in raw.split(",") if part.strip()]


@contextlib.contextmanager
def reading(options: ReadOptions, inputs: Sequence[Path], lists: Sequence[Path] = ()) -> Iterator[flow._Batch]:
    """Everything one call of ``read`` holds while it works through its inputs: no other program can
    start, SIGTERM and SIGHUP unwind (so the work folder goes), and the passwords, the index and the
    packs are loaded once. ``inputs`` are all of the call's inputs: the sweep of killed calls' work
    folders removes the partial files those noted, and must never take an input for one, nor one of
    ``lists``, the files the input paths came from. UsageError
    for an option outside its values, a language no pack reads included, before any input is opened."""
    from .ocr import engines

    opts = options.run_options()
    flow._check_options(opts)
    paths = [fsutil.user_path(p) for p in inputs]
    engines.warm_up()
    with integrity.no_subprocess(), flow._stop_signals_unwind():
        flow._prune_cache(_real([*paths, *lists]))
        batch = flow._Batch(opts, paths)
        _check_languages(opts, batch)
        yield batch


def _check_languages(opts: flow.RunOptions, batch: flow._Batch) -> None:
    """UsageError for ``none`` beside a code, or a code no pack answers to, as ``run`` words it. ``run``
    finds it at the first page it has to read; a call of ``read`` would find it once per input."""
    from .ocr import langplan

    if not opts.lang and not opts.force_lang:
        return
    try:
        index = batch.index()
    except PdfIntakeError:
        return                                         # each input that needs the index says so itself
    for flag, codes in (("--lang", opts.lang), ("--force-lang", opts.force_lang)):
        langplan._parse_codes(codes, index, flag)


def read_document(path: Path, options: ReadOptions, batch: flow._Batch, *, input_no: int) -> TextExport:
    """The text of one input, a PDF or an image, by the rule above. ``batch`` comes from ``reading``;
    ``input_no`` is the input's number in the call, from 1.

    Raises only PdfIntakeError: UsageError for an input that can't be read, Refused ``encrypted`` or
    ``damaged``, VerifyFailed when a check of the new text failed and the file has no words of its
    own, InputChanged when the input changed while it was read, and whatever stops a ``run``."""
    path = fsutil.user_path(path)
    kind, problem = flow._input_kind(path)
    if problem is not None:
        raise problem
    opts = options.run_options()
    d = flow._Doc([path], kind, opts, batch, flow._new_record([path], opts, batch), reading=True)
    try:
        return _read(d, options, input_no)
    except Exception as exc:                           # noqa: BLE001 - one input's failure, by its code
        error = flow._as_error(exc)
    finally:
        flow._end_work(d)
    raise error


def _real(paths: Sequence[Path]) -> list[Path]:
    """The paths a file can have. One with a NUL in it, or a symbolic link that leads back to itself, can't
    be read or hit by a write, and can't be compared (``Path.resolve`` raises for such a link up to
    Python 3.12)."""
    out: list[Path] = []
    for p in paths:
        try:
            p.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if "\x00" not in str(p):
            out.append(p)
    return out


class _ReadExport(TextExport):
    """``read``'s own export: its ``no_text_layer`` can't send anyone to ``read``, as ``text``'s does."""

    def warning_messages(self) -> list[dict[str, Any]]:
        return [{**w, "message": record.READ_NO_TEXT_LAYER} if w["code"] == "no_text_layer" else w
                for w in super().warning_messages()]


def _read(d: flow._Doc, options: ReadOptions, input_no: int) -> TextExport:
    reason: str | None = None                          # exception 3: why these are the file's own words
    b: flow._Built | None = None
    try:
        b = flow._build(d)
    except Refused as exc:
        if exc.code != "damaged" and exc.code not in record.READ_REASONS:
            raise
        reason = exc.code
    if reason == "damaged":                            # run's sentence is about the copy it won't make
        raise Refused("damaged", f"{d.inputs[0].name} is damaged and can't be read.")
    if d.skipped:
        raise Refused("encrypted", f"{d.inputs[0].name} needs a password to open, and no saved password opened it.")
    if b is not None:
        flow._record_pages(d, b)
    _fonts, call, _info = layertext.record_parts(d.rec, record.READ_FLAGS)

    mapped = False
    font_maps = "checked"
    new = None
    if b is not None and not _adds_no_text(d, b):
        failed = _failed_text_checks(d, b)
        if not failed:
            new = layertext.read(b.built, work=d.work, made_by=d.rec)
            mapped, font_maps = b.mapped, new.font_maps
            lines = _new_words(d, b, new, call)
        else:
            reason = "verify_failed"
    if new is None:
        own = _own_words(d)
        font_maps = own.font_maps
        if reason == "verify_failed" and not any(p.text for p in own.lines):   # an image never has any
            raise _check_failed(failed)
        lines = [_own_page(p, call, looked=set() if reason else _looked(d), lost=_lost(b), rule_said=_rule_said(b))
                 for p in own.lines]
    assert d.seal is not None
    d.seal.check()

    codes = {w.code for w in d.rec.warnings if w.page is None}
    if reason is not None:
        codes.add(reason)
    if not any(p.text for p in lines) and any("no_text_layer" in p.flags for p in lines):
        codes.add("no_text_layer")
    versions = d.rec.tool.get("engines") or {}
    return _ReadExport(d.inputs[0], d.seal.sha256[0], len(lines), 1, len(lines), lines,
                       [c for c in record.HEADER_WARNINGS if c in codes], None, d.seal, font_maps,
                       input=input_no, route="ocr" if d.looked else "layer",
                       engines={name: str(versions.get(name, "unknown")) for name in sorted(d.engines)},
                       packs=[{"id": i, "version": v} for i, v in sorted(d.used_packs.items())],
                       options=options.to_json(font_maps_repaired=mapped))


# --------------------------------------------------------------------------- many inputs in one call

_SAVE_AGAIN = "Save it as a PNG in another program and use that file."
# What an error line says, by its code. A caller may log or show these lines, so no sentence names the file
# or its folder: the line's ``input`` says which one it was.
ERROR_MESSAGES: Mapping[str, str] = {
    "input_missing": "This input doesn't exist or can't be read.",
    "input_not_file": record.USAGE_MESSAGES["input_not_file"],
    "unsupported_input": ("This command can't read this kind of file: pdfintake text reads PDFs, and pdfintake read "
                          "reads PDFs and images."),
    "input_changed": "This input changed while it was being read, so its text isn't given. Run the command again.",
    "encrypted": ("This PDF needs a password to open. pdfintake read can open it once its password is saved with "
                  "pdfintake passwords add."),
    "damaged": "This PDF is damaged and can't be read.",
    "verify_failed": "The text read from this input didn't pass its check, so none is given.",
    "unreadable_image": f"This image can't be decoded. {_SAVE_AGAIN}",
    "assemble_check": f"This image couldn't be put on a page unchanged, so it wasn't read. {_SAVE_AGAIN}",
    "too_many_pixels": (f"This image has more than {MAX_IMAGE_PIXELS // 1_000_000} megapixels, the most pdfintake reads. "
                        "Make it smaller or cut it into parts."),
    "jpeg_precision": f"This JPEG doesn't have 8 bits per color, the only kind pdfintake reads. {_SAVE_AGAIN}",
    "jpeg_process": f"This is a lossless or hierarchical JPEG, which pdfintake can't read. {_SAVE_AGAIN}",
    "multi_frame": "This file holds several images, and pdfintake reads one image per file. Save each one as its own file.",
    "image_mode": f"This image stores its colors in a way pdfintake can't read. {_SAVE_AGAIN}",
    "bit_depth": f"This image has more bits per color than pdfintake can read without losing some. {_SAVE_AGAIN}",
    "sub_images": ("This TIFF holds a preview or more than one version of its picture, as camera raw files do, so pdfintake "
                   f"can't tell which one to read. {_SAVE_AGAIN}"),
    "associated_alpha": ("This TIFF stores its transparency in a way pdfintake can't read exactly. Save it without "
                         "transparency and use that file."),
    "passwords_file_unsafe": record.USAGE_MESSAGES["passwords_file_unsafe"],
    "bad_pages": "This PDF doesn't have the pages --pages asks for.",
    "bad_record_id": "What --record was given isn't a record id.",
    "unknown_record": "There is no saved record with the id --record was given.",
    "record_mismatch": "This PDF isn't the one the record given with --record describes. Run the command without --record.",
    "internal_error": ("pdfintake hit an unexpected error with this input, so its text isn't given. Please report it with "
                       "the command you ran."),
}
OTHER_ERROR = ("This input couldn't be read; the code says why. Run pdfintake doctor to see whether something is missing "
               "on this computer.")


@dataclass
class _Done:
    """What is kept of one input once its lines are out: codes, counts and page numbers, never text."""

    input: int
    path: Path
    exit: int
    said: dict[str, Any]                               # its part of the ``--json`` summary


@dataclass
class Exported:
    """What a call gave, input by input."""

    inputs: list[_Done] = field(default_factory=list)
    seal: integrity.InputSeal = field(default_factory=lambda: integrity.InputSeal([], [], [], []))   # of the inputs read

    @property
    def exit(self) -> int:
        return record.overall_exit(self.inputs)        # type: ignore[arg-type]  # it reads only ``exit``

    def add(self, input_no: int, path: Path, got: TextExport) -> None:
        self.inputs.append(_Done(input_no, path, 0, {
            "input": input_no, "sha256": got.source_sha256, "pages": got.pages, "range": [got.first, got.last],
            "layers": got.layers(), "font_maps": got.font_maps, "flags": got.flagged(),
            "warnings": got.warning_messages()}))
        for name in ("paths", "sha256", "sizes", "mtimes_ns"):
            getattr(self.seal, name).extend(getattr(got.seal, name))

    def counts(self) -> dict[str, int]:
        failed = sum(1 for d in self.inputs if "error" in d.said)
        return {"inputs": len(self.inputs), "read": len(self.inputs) - failed, "failed": failed}


@dataclass
class Call:
    """One call's reader for ``export_all``, and its locked folder in ``<cache>/work``, when it has one.
    ``check_stop`` ends the call when a stop signal came that didn't: ask before writing a file."""

    read: Callable[[Path, int], TextExport]
    folder: Path | None
    lock: int | None
    check_stop: Callable[[], None]


def error_line(input_no: int, error: PdfIntakeError) -> dict[str, Any]:
    """An input's error line: the code and exit are the error's own, the sentence is the table's."""
    return {"input": input_no, "error": {"code": error.code, "exit": error.exit_code,
                                         "message": ERROR_MESSAGES.get(error.code, OTHER_ERROR)}}


def export_all(paths: Sequence[Path], read: Callable[[Path, int], TextExport],
           write: Callable[[Iterable[str]], None]) -> Exported:
    """Give the text of ``paths``, in order: ``write`` gets each input's lines when that input is done
    (a header and its pages, or one error line), then the last line. No text of a finished input is kept.

    ``write`` hands its lines on before it returns, and what it raises ends the call: the next input
    isn't opened, and there is no last line."""
    out = Exported()
    for n, path in enumerate(paths, start=1):
        failed: PdfIntakeError | None = None
        try:
            got = read(path, n)
        except Exception as exc:                       # noqa: BLE001 - one input's failure, by its code
            failed = flow._as_error(exc)
        if failed is not None:
            line = error_line(n, failed)
            out.inputs.append(_Done(n, path, failed.exit_code, line))
            failed = None                              # its traceback holds the input's frames
            write([_json_line(line)])
            continue
        out.add(n, path, got)
        write(layertext.jsonl_lines(got))
        del got                                        # before the next input is read
    write([_json_line({"done": out.counts()})])
    return out


def _json_line(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False) + "\n"


@contextlib.contextmanager
def reads(paths: Sequence[Path], options: ReadOptions, *, folder: bool, lists: Sequence[Path] = ()) -> Iterator[Call]:
    """A call of ``read``: ``reading``, with a folder of the call's own when ``folder`` says it builds a file."""
    with reading(options, paths, lists) as batch, _stops_kept() as check_stop, _call_folder(folder, folder) as (work, lock):
        def read(path: Path, n: int) -> TextExport:
            try:
                return read_document(path, options, batch, input_no=n)
            finally:
                check_stop()

        yield Call(read, work, lock, check_stop)


@contextlib.contextmanager
def layers(paths: Sequence[Path], *, pages: tuple[int, int] | None = None, record_id: str | None = None,
           folder: bool, lists: Sequence[Path] = ()) -> Iterator[Call]:
    """A call of ``text`` with several inputs or a list: ``layertext.read`` on each, under the guards
    ``reading`` holds. The font check works in the call's folder; a cache that can't hold one only
    matters when ``folder`` says the call builds a file."""
    with integrity.no_subprocess(), flow._stop_signals_unwind(), _stops_kept() as check_stop:
        flow._prune_cache(_real([*paths, *lists]))
        with _call_folder(True, folder) as (work, lock):
            def read(path: Path, n: int) -> TextExport:
                try:
                    got = layertext.read(path, pages=pages, record_id=record_id, work=work)
                finally:
                    check_stop()
                got.input = n
                return got

            yield Call(read, work, lock, check_stop)


@contextlib.contextmanager
def _stops_kept() -> Iterator[Callable[[], None]]:
    """Notes every stop signal that arrives while it is held; the function it yields raises the first one again.

    Ctrl-C, SIGTERM and SIGHUP end a call by an exception out of their handler, and that can be lost:
    ctypes turns one raised inside pypdfium2's ``_as_parameter_`` into an ordinary ArgumentError, which
    the code around it takes for a page it can't read. The call would then go on with every other input
    and write its file. Only wraps Python's own handler and ``flow``'s, and only in the main thread;
    enter it inside ``flow._stop_signals_unwind``."""
    import signal
    import threading

    asked: list[tuple[Any, int]] = []
    before: dict[int, Any] = {}

    def noted(signum: int, frame: Any) -> None:
        asked.append((before[signum], signum))
        before[signum](signum, frame)

    def check() -> None:
        if asked:
            handler, signum = asked[0]
            handler(signum, None)

    try:
        if threading.current_thread() is threading.main_thread():
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                sig = getattr(signal, name, None)
                if sig is not None and signal.getsignal(sig) in (signal.default_int_handler, flow._end_the_call):
                    before[sig] = signal.getsignal(sig)
                    signal.signal(sig, noted)
        yield check
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)


@contextlib.contextmanager
def _call_folder(wanted: bool, needed: bool) -> Iterator[tuple[Path | None, int | None]]:
    """A locked work folder for the whole call, removed with it, or by a later call's sweep when this one
    is killed. ``(None, None)`` when it isn't ``wanted``, or can't be made and isn't ``needed``."""
    work: Path | None = None
    lock: int | None = None
    try:
        if wanted:
            try:
                work = fsutil.work_dir("work", f"call-{secrets.token_hex(6)}")
                lock = flow._lock_work(work / flow.LOCK_NAME, create=True)
            except OSError:
                if needed:
                    raise
        yield work, lock
    finally:
        if work is not None:
            flow._remove_work(work)
        if lock is not None:
            os.close(lock)


# --------------------------------------------------------------------------- which words

def _adds_no_text(d: flow._Doc, b: flow._Built) -> bool:
    """Whether ``run`` adds no text to this PDF, so its words are the ones ``text`` gives (exception 1).

    ``run`` decides some of these files only after shrinking them: it writes the file when that saved
    enough, and nothing otherwise. ``read`` stops before that and doesn't need to know. With no layer
    added and no font map repaired, the file ``run`` would write holds the input's own words, whether
    it writes it or not. The one written file whose words can differ is the unlocked copy of an
    encrypted PDF, where a signature's text may be drawn into the page, so that one is read from the
    build (and a page whose old layer was taken out there falls under exception 2). An image is
    always read from its build: it has no words of its own.
    """
    return d.kind == "pdf" and not b.layered and not b.mapped and not (b.copy and d.encrypted)


def _failed_text_checks(d: flow._Doc, b: flow._Built) -> list[Any]:
    """The checks of ``verify.verify_build`` that are about text, on the build: the failed ones."""
    from .pdf import verify

    checks: list[Any] = []
    if b.expected:
        checks.extend(verify.text_retention(b.built, b.expected))
    checks.append(verify.off_page_glyphs(b.built, pages=flow._touched(b.orient_rep, b.expected) | set(b.expected)))
    if b.mapped and b.fm is not None and b.fm.expected:
        checks.append(verify.fonts_mapped(b.built, dict(b.fm.expected)))
    return [c for c in checks if not c.ok]


def _check_failed(failed: Sequence[Any]) -> VerifyFailed:
    return VerifyFailed("verify_failed", "The text pdfintake read didn't pass its check, and the file has no text of "
                                         "its own, so none is given.", checks=list(failed))


def _own_words(d: flow._Doc) -> TextExport:
    """What ``text`` gives for the file: the input's work copy, or the opened copy of a locked one."""
    assert d.reference is not None
    refused: Refused | None = None
    try:
        return layertext.read(d.reference, work=d.work)
    except Refused as exc:                             # named for the user's file, not for the work copy
        name = d.inputs[0].name
        refused = Refused(exc.code, f"{name} needs a password to open." if exc.code == "encrypted" else
                          f"{name} can't be read as a PDF.")
    raise refused


# --------------------------------------------------------------------------- one page

def _flags(call: Mapping[int, Mapping[str, Any]], i: int) -> set[str]:
    return set(call.get(i, {}).get("flags", ()))


def _looked(d: flow._Doc) -> set[int]:
    """The pages (0-based) at least one working reader read, from the record in memory."""
    from .ocr import pipeline

    return {int(e["page"]) - 1 for e in d.rec.pages if any(r["status"] in pipeline.WORKING for r in e["readers"])}


def _lost(b: flow._Built | None) -> set[int]:
    """The pages (0-based) with words for the layer of which its fonts could carry none."""
    from .ocr import pipeline

    if b is None:
        return set()
    return {o.index for o in b.ocr if o.index not in b.expected and pipeline._layer_lines(o.pick.lines, o.fills)}


def _rule_said(b: flow._Built | None) -> dict[int, set[str]]:
    """By page (0-based), the pick rule's own warnings where ``main_reader_empty`` took their place."""
    if b is None:
        return {}
    return {o.index: set(o.pick.warnings) for o in b.ocr if "main_reader_empty" in o.warnings}


def _empty_page_flags(flags: set[str], i: int, looked: set[int], lost: set[int]) -> set[str]:
    """The flags of a page without any text. Where a reader looked it is ``no_text_found``, never
    ``no_text_layer``; where every reader failed, ``no_layer_readers_failed`` says so instead. A page
    whose words were all ``lost`` keeps ``no_text_layer``: something was found there."""
    if "no_layer_readers_failed" in flags:
        return flags - {"no_text_layer"}
    if i in looked and i not in lost:
        return (flags - {"no_text_layer"}) | {"no_text_found"}
    return flags


def _new_words(d: flow._Doc, b: flow._Built, new: TextExport, call: Mapping[int, Mapping[str, Any]]
               ) -> list[PageText]:
    """The build's pages, each with its old words back where exception 2 says so."""
    looked, lost, rule_said = _looked(d), _lost(b), _rule_said(b)
    shrunk = [i for i in b.stripped if "layer_shrank" in _flags(call, i)]
    old = {p.page - 1: p for p in _own_words(d).lines} if shrunk else {}
    inherited = _inherited(d) if shrunk else set()
    out: list[PageText] = []
    for p in new.lines:
        i = p.page - 1
        if i in shrunk and i in old and _keeps_old_words(b, i, old[i].text, call.get(i, {}), i in inherited):
            out.append(_own_page(old[i], call, looked=looked, lost=lost, rule_said=rule_said))
            continue
        flags = set(p.flags)
        if not p.text:
            flags = _empty_page_flags(flags, i, looked, lost)
        elif i in looked:                              # this call read it, whatever else is drawn on the page
            flags.discard("image_text_not_read")
            if i in b.expected:
                p.layer = "pdfintake"
        p.flags = layertext.ordered(flags)
        out.append(p)
    return out


def _inherited(d: flow._Doc) -> set[int]:
    """The pages (0-based) whose language or script only the document's other pages gave (``langplan``'s
    document rule and its script vote). A language ``--lang`` names too is the caller's own."""
    index = d.batch.index()
    asked = _codes(d.opts.lang)
    named = {*asked, *(e.id for code in asked for e in index.for_language(code)[:1])}
    return {int(e["page"]) - 1 for e in d.rec.pages if e["languages"] and e["pack"] not in named and
            (e["languages"][0]["by"] == "document"
             or (e["languages"][0]["by"] == "pack_script" and e["script"]["by"] == "vote"))}


def _keeps_old_words(b: flow._Built, i: int, old: str, said: Mapping[str, Any], inherited: bool) -> bool:
    """Exception 2, for a page whose old layer was taken out and whose new text is shorter by
    ``run``'s test (its ``layer_shrank``): the old words stay when nothing was written in their place,
    or when the page was read without knowing its language (one it only ``inherited`` isn't known, one
    detection guessed on the page is) or without its pack, unless the old layer is garbled."""
    from .pdf import classify

    if not old:
        return False
    if i not in b.expected:
        return True
    unsure = not said.get("lang") or inherited or bool(_NO_PACK & set(said.get("flags", ())))
    return unsure and classify.garble_ratio(old) < classify.GARBLE_LIMIT


def _own_page(p: PageText, call: Mapping[int, Mapping[str, Any]], *, looked: set[int],
              lost: set[int], rule_said: Mapping[int, set[str]]) -> PageText:
    """A page with the file's own words and this call's codes. A page with words keeps no language or
    pack, since no pack read them, and is ``garbled_text`` from classify's share of unreadable
    characters on, hidden text included. ``looked`` is empty when the read's result was dropped: a
    page without words then keeps ``text``'s own flag, because a reader may have found some."""
    from .pdf import classify

    i = p.page - 1
    flags = set(p.flags) | (_flags(call, i) - _NEW_TEXT_ONLY) | rule_said.get(i, set())
    if p.text:
        if classify.garble_ratio(p.text) >= classify.GARBLE_LIMIT:
            flags.add("garbled_text")
        return PageText(p.page, p.text, p.layer, layertext.ordered(flags))
    said = call.get(i, {}) if i in looked else {}
    return PageText(p.page, "", p.layer, layertext.ordered(_empty_page_flags(flags, i, looked, lost)),
                    said.get("lang"), said.get("lang_basis"), said.get("pack"))
