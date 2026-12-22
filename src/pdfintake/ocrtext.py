"""``pdfintake read``: the text ``run`` would give a PDF or an image, without writing the PDF.

**The rule.** ``read_document`` gives, page by page, the text of the PDF that ``run --no-thorough``
would write for the same input (with ``thorough=True``, the one ``run --thorough`` would). It takes
the same steps, through the same functions: ``flow._build`` repairs font maps, turns pages, detects
the language, fetches packs, reads, writes the layer and draws a signature's text where ``run``
would. The words are then read back from that build with ``layertext.read``, never taken from the
readers' lines, because the layer writer drops characters its fonts can't carry. Shrinking, the
record, the commit and the offers are ``run``'s alone.

**Four exceptions.** In all of them only the words come from the file; the codes come from this call.

1. ``run`` would write nothing, or a file with the input's own words: the words ``text`` gives
   (``_adds_no_text``).
2. An old invisible layer was taken out and the new read is worse: the old words stay on that page
   when the new read found nothing, or has under 80% of their characters (``flow.LAYER_SHRANK_RATIO``,
   the test behind ``run``'s ``layer_shrank``) while the page's language wasn't named or its pack
   wasn't there (``_keeps_old_words``). A garbled old layer never beats a read that wrote something.
3. A PDF ``run`` won't rewrite but ``text`` reads (``record.READ_REASONS``: an XFA form, unreadable
   XMP, disagreeing signature detectors, an old layer that can't be taken out, a failed check of the
   new text): the words ``text`` gives, with the reason's code in the header's ``warnings``. When a
   check failed and the file has no words of its own, or is an image, it is an error
   (``verify_failed``), never empty pages.
4. An image on which the no-text stop found nothing: empty pages, ``no_text_found``.

"The file" is the input's copy in the work folder; for a locked file a saved password opened, the
opened copy. A locked file none opened is refused (``encrypted``), as ``text`` refuses it.

**It leaves nothing behind.** No PDF, no record and no cache entry: the work folder goes when the
input is done, whatever happened, and ``reading`` starts by removing what a killed call left, as
``run`` does (``flow._prune_cache``: at once where a lock tells, after 14 days on Windows). What stays
is what using a pack always leaves, with nothing from a document in it: a fetched pack, its models'
links and its self-check's result. Nothing here writes a file, and no error, warning or log holds a
page's text. A saved thorough setting is ignored: only ``ReadOptions.thorough`` turns it on.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import flow, integrity, record
from .errors import PdfIntakeError, Refused, VerifyFailed
from .pdf import layertext
from .pdf.layertext import PageText, TextExport

__all__ = ["NO_TEXT_STOP_DEFAULT", "ReadOptions", "read_document", "reading"]

NO_TEXT_STOP_DEFAULT = False         # set from the measurement before release
# The page's language has no pack in this call, so another pack read it.
_NO_PACK = frozenset({"no_pack_for_language", "pack_not_installed", "pack_broken"})
# What this call says about a page's new text; wrong beside the words the file already had.
_NEW_TEXT_ONLY = frozenset({"layer_shrank", "font_map_partial"})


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
    no_text_stop: bool = NO_TEXT_STOP_DEFAULT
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
                "no_text_stop": bool(self.no_text_stop), "thorough": bool(self.thorough)}


def _codes(given: Sequence[str]) -> list[str]:
    return [part.strip().lower() for raw in given for part in raw.split(",") if part.strip()]


@contextlib.contextmanager
def reading(options: ReadOptions, inputs: Sequence[Path]) -> Iterator[flow._Batch]:
    """Everything one call of ``read`` holds while it works through its inputs: no other program can
    start, SIGTERM and SIGHUP unwind (so the work folder goes), and the passwords, the index and the
    packs are loaded once. ``inputs`` are all of the call's inputs: the sweep of killed calls' work
    folders removes the partial files those noted, and must never take an input for one. UsageError
    for an option outside its values."""
    from .ocr import engines

    opts = options.run_options()
    flow._check_options(opts)
    paths = [_absolute(p) for p in inputs]
    engines.warm_up()
    with integrity.no_subprocess(), flow._stop_signals_unwind():
        flow._prune_cache(paths)
        yield flow._Batch(opts, paths)


def read_document(path: Path, options: ReadOptions, batch: flow._Batch, *, input_no: int) -> TextExport:
    """The text of one input, a PDF or an image, by the rule above. ``batch`` comes from ``reading``;
    ``input_no`` is the input's number in the call, from 1.

    Raises only PdfIntakeError: UsageError for an input that can't be read, Refused ``encrypted`` or
    ``damaged``, VerifyFailed when a check of the new text failed and the file has no words of its
    own, InputChanged when the input changed while it was read, and whatever stops a ``run``."""
    path = _absolute(path)
    kind, problem = flow._input_kind(path)
    if problem is not None:
        raise problem
    opts = options.run_options()
    d = flow._Doc([path], kind, opts, batch, flow._new_record([path], opts, batch), reading=True,
                  no_text_stop=options.no_text_stop)
    try:
        return _read(d, options, input_no)
    except Exception as exc:                           # noqa: BLE001 - one input's failure, by its code
        error = flow._as_error(exc)
    finally:
        flow._end_work(d)
    raise error


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(Path(path).expanduser()))


def _read(d: flow._Doc, options: ReadOptions, input_no: int) -> TextExport:
    reason: str | None = None                          # exception 3: why these are the file's own words
    b: flow._Built | None = None
    try:
        b = flow._build(d)
    except Refused as exc:
        if exc.code not in record.READ_REASONS:
            raise
        reason = exc.code
    if d.skipped:
        raise Refused("encrypted", f"{d.inputs[0].name} needs a password to open, and no saved password opened it.")
    if b is not None:
        flow._record_pages(d, b)
    _fonts, call, _info = layertext.record_parts(d.rec, record.READ_FLAGS)

    mapped = False
    font_maps = "checked"
    if d.no_text:
        assert d.assembled is not None
        lines = [PageText(i + 1, "", "none", layertext.ordered({"no_text_found", *_flags(call, i)}))
                 for i in range(len(d.assembled))]
    else:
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
            lines = [_own_page(p, call, looked=set() if reason else _looked(d), lost=_lost(b)) for p in own.lines]
    assert d.seal is not None
    d.seal.check()

    codes = {w.code for w in d.rec.warnings if w.page is None}
    if reason is not None:
        codes.add(reason)
    if not any(p.text for p in lines) and any("no_text_layer" in p.flags for p in lines):
        codes.add("no_text_layer")
    versions = d.rec.tool.get("engines") or {}
    return TextExport(d.inputs[0], d.seal.sha256[0], len(lines), 1, len(lines), lines,
                      [c for c in record.HEADER_WARNINGS if c in codes], None, d.seal, font_maps,
                      input=input_no, route="ocr" if d.looked else "layer",
                      engines={name: str(versions.get(name, "unknown")) for name in sorted(d.engines)},
                      packs=[{"id": i, "version": v} for i, v in sorted(d.used_packs.items())],
                      options=options.to_json(font_maps_repaired=mapped))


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
    looked, lost = _looked(d), _lost(b)
    shrunk = [i for i in b.stripped if "layer_shrank" in _flags(call, i)]
    old = {p.page - 1: p for p in _own_words(d).lines} if shrunk else {}
    out: list[PageText] = []
    for p in new.lines:
        i = p.page - 1
        if i in shrunk and i in old and _keeps_old_words(b, i, old[i].text, call.get(i, {})):
            out.append(_own_page(old[i], call, looked=looked, lost=lost))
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


def _keeps_old_words(b: flow._Built, i: int, old: str, said: Mapping[str, Any]) -> bool:
    """Exception 2, for a page whose old layer was taken out and whose new text is shorter by
    ``run``'s test (its ``layer_shrank``): the old words stay when nothing was written in their place,
    or when the page was read without knowing its language or without its pack, unless the old layer
    is garbled."""
    from .pdf import classify

    if not old:
        return False
    if i not in b.expected:
        return True
    unsure = not said.get("lang") or bool(_NO_PACK & set(said.get("flags", ())))
    return unsure and classify.garble_ratio(old) < classify.GARBLE_LIMIT


def _own_page(p: PageText, call: Mapping[int, Mapping[str, Any]], *, looked: set[int],
              lost: set[int]) -> PageText:
    """A page with the file's own words and this call's codes. A page with words keeps no language or
    pack, since no pack read them, and is ``garbled_text`` from classify's share of unreadable
    characters on, hidden text included. ``looked`` is empty when the read's result was dropped: a
    page without words then keeps ``text``'s own flag, because a reader may have found some."""
    from .pdf import classify

    i = p.page - 1
    flags = set(p.flags) | (_flags(call, i) - _NEW_TEXT_ONLY)
    if p.text:
        if classify.garble_ratio(p.text) >= classify.GARBLE_LIMIT:
            flags.add("garbled_text")
        return PageText(p.page, p.text, p.layer, layertext.ordered(flags))
    said = call.get(i, {}) if i in looked else {}
    return PageText(p.page, "", p.layer, layertext.ordered(_empty_page_flags(flags, i, looked, lost)),
                    said.get("lang"), said.get("lang_basis"), said.get("pack"))
