"""Text normalisers and repairs: registered core code that packs name, never import.

Normalisers (``NORMALIZERS``) run on every engine's read in the pipeline, in the order the pack
lists them, so every engine gets the same treatment:

* ``nfc``: Unicode NFC.
* ``thai_sara_am``: Thai sara am put back together (``fix_sara_am``). Some engines write ำ
  (U+0E33) as nikhahit + sara aa (U+0E4D U+0E32), sometimes with a tone mark between them; a
  search for a word with ำ misses that spelling, so ``ํา`` becomes ``ำ`` and ``ํ่า`` becomes ``่ำ``.

Repairs (``REPAIRS``) run on the picked lines with the checker's read:

* ``diacritic_word`` v1: a reader that writes some letters of a word wrongly (a reader trained on
  one language reading a word of another, ä as á, ß as B) gets each such word back from the
  checker, which read it right. The pack's ``table`` maps each letter to the forms the reader
  writes it as. Every value is a literal, compiled with ``re.escape`` only. A checker word holding
  a table letter replaces its partner: a word on a picked line that shares the checker line's text
  row and differs from it only in those letters. Word by word, each picked word claimed once, so a
  repeated word repairs a different occurrence each time; whole lines are never swapped.
* ``diacritic_word`` v2: v1 limited to the pages, lines and words where the other language is
  really there (decided 2026-11-07). It runs only on a page whose detected languages include one
  of ``languages`` (the language the table's letters belong to); it takes words only from a
  checker line holding one of the ``context`` words (that language's function words, so the line
  is a sentence of it); and it never takes a checker word holding any of the ``never`` letters
  (the reader language's own letters, which the other language doesn't write). Each limit stops a
  word of the reader's language that the checker misread with a table letter, as RapidOCR reads
  Hungarian á as ä in tiny print: the page limit on a page of one language, the line limit on a
  line of the reader's language, the letter limit on a word that carries another of its letters.
  Counts: ``fixed``, ``unpartnered``, ``refused`` (words the ``never`` letters kept out) and
  ``no_context`` (words on a line without a ``context`` word).

* ``section_sign`` v1: the section sign for a reader whose model doesn't have it. Several
  tessdata_best models (deu, nor, swe, pol) write ``§ 28`` as ``8 28`` or ``$ 28``, a wrong number in
  a contract or a law. The sign comes back only where three things agree: the ``source`` read has
  it at that place of the same text row, the number beside it is the same in both reads, and the
  picked line holds one of the forms the models were seen to write there (``_SIGN_FORM``).
  Counts: ``fixed`` and ``unpartnered``.

* ``lost_marks`` v1: „ ‚ and ¡ at the start of a word, and ẞ inside one, for a reader that drops them
  or writes something else there (Tesseract often writes „ as a comma of its own). A mark comes back
  from the ``source`` read where the same word stands in the same text row, within three line heights.
  Counts: ``fixed`` and ``unpartnered``.

* ``dropped_accents`` v1: ``diacritic_word`` v1 the other way round, for a main reader that drops the
  accents of the pack's own language (PP-OCRv6 writes ł as l and ő as ö or õ), from a ``source`` that keeps
  them. A name of its own, because a pack may name a repair once and Hungarian uses both.

* ``foreign_letters`` v1: for a reader with one alphabet for many languages, which now and then writes a
  letter the page's languages don't have (PP-OCRv6 writes ő as õ or ô in Hungarian). ``table`` says
  which letter each such form stands for. It needs no second read. It runs only on a page whose detected
  languages are all in ``languages``, leaves a word alone that holds another accented letter not in
  ``own`` (a foreign name or quote), and changes a capitalised word only for the forms in ``names``.
  Count: ``fixed``.

Repairs take the page's detected languages (ISO 639-1 tags, primary first) as ``languages``;
``diacritic_word`` v1, ``dropped_accents``, ``section_sign`` and ``lost_marks`` ignore them.

``marks_from_same_line`` is the engine-side half of ``lost_marks``: RapidOCR's PP-OCRv6 recogniser has
no „ ‚ ¡ or ẞ in its alphabet, so a second recogniser reads the same line crops and gives them back.
It also writes small bullets as ·; one standing alone becomes • again where the second read has it.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, ClassVar

from ..errors import PackError
from ..params import Param, ParamTable
from ..protocols import Normalizer, Repair
from ..types import EngineRead, Line, Quad, Word

_SARA_AM = re.compile("\u0E4D([\u0E48-\u0E4B]?)\u0E32")


def fix_sara_am(text: str) -> str:
    """Thai nikhahit + sara aa (with an optional tone mark between them) as the composed sara am."""
    return _SARA_AM.sub("\\1\u0E33", text or "")


class _Nfc:
    name: ClassVar[str] = "nfc"

    def __call__(self, text: str) -> str:
        return unicodedata.normalize("NFC", text or "")


class _ThaiSaraAm:
    name: ClassVar[str] = "thai_sara_am"

    def __call__(self, text: str) -> str:
        return fix_sara_am(text)


NORMALIZERS: Mapping[str, Normalizer] = MappingProxyType({n.name: n for n in (_Nfc(), _ThaiSaraAm())})


def _normalizer(name: str) -> Normalizer:
    try:
        return NORMALIZERS[name]
    except KeyError:
        raise PackError("unknown_normalizer",
                        f"unknown normaliser {name!r}; this version of pdfintake knows {', '.join(NORMALIZERS)}",
                        normalizer=name, known=list(NORMALIZERS)) from None


def apply_normalizers(names: Sequence[str], lines: Sequence[Line]) -> list[Line]:
    """``lines`` with each normaliser applied in order to every line's and word's text; boxes untouched."""
    funcs = [_normalizer(n) for n in names]
    if not funcs:
        return list(lines)

    def norm(text: str) -> str:
        for f in funcs:
            text = f(text)
        return text

    out = []
    for ln in lines:
        words = tuple(Word(norm(w.text), w.conf, w.box) for w in ln.words)
        out.append(Line(norm(ln.text), ln.conf, ln.box, words))
    return out


# --------------------------------------------------------------------------- repairs

_LETTERS = re.compile(r"[^\W\d_]+")
_EDGE = re.compile(r"^\W+|\W+$")


def _core(tok: str) -> str:
    """A token without its leading and trailing punctuation."""
    return _EDGE.sub("", tok)


def _rect(box: Quad) -> tuple[float, float, float, float]:
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    return min(xs), min(ys), max(xs), max(ys)


def _same_row(a: Quad, b: Quad) -> bool:
    """Boxes that share a text row: they overlap across, and down by half the smaller height."""
    ax0, ay0, ax1, ay1 = _rect(a)
    bx0, by0, bx1, by1 = _rect(b)
    return (min(ax1, bx1) > max(ax0, bx0)
            and min(ay1, by1) - max(ay0, by0) > 0.5 * min(ay1 - ay0, by1 - by0))


def compile_word_pattern(word: str, table: Mapping[str, Sequence[str]]) -> re.Pattern[str]:
    """The forms a reader may have written ``word`` in: each table letter as itself or any of its
    variants, every other character as itself. Every piece goes through ``re.escape``."""
    out = []
    for ch in word:
        variants = table.get(ch)
        if variants:
            alts: list[str] = []
            for v in (ch, *variants):
                if v not in alts:
                    alts.append(v)
            out.append("(?:" + "|".join(re.escape(v) for v in alts) + ")")
        else:
            out.append(re.escape(ch))
    return re.compile("".join(out), re.IGNORECASE)


def _diacritic_words(lines: list[Line], checker: EngineRead | None, table: Mapping[str, Sequence[str]],
                     never: str = "", context: frozenset[str] | None = None) -> tuple[list[Line], dict[str, int]]:
    """The word repair both versions share: ``lines`` with partnered words replaced, and counts.

    A checker word holding any character of ``never`` is never taken (counted ``refused``). With
    ``context`` (lower-case words), only a checker line holding one of them gives words; the words
    of any other line are counted ``no_context``."""
    counts = {"fixed": 0, "unpartnered": 0}
    if never:
        counts["refused"] = 0
    if context is not None:
        counts["no_context"] = 0
    if checker is None or checker.status != "ok" or not table:
        return list(lines), counts
    keys = frozenset(table)
    banned = frozenset(never)
    texts = [ln.text for ln in lines]
    claimed: set[tuple[int, int]] = set()
    changed: set[int] = set()
    for cl in checker.lines:
        if not any(ch in keys for ch in cl.text or ""):
            continue
        in_context = context is None or any(_core(w).lower() in context for w in (cl.text or "").split())
        rows = [i for i, ln in enumerate(lines) if _same_row(cl.box, ln.box)]
        for w in (cl.text or "").split():
            core = _core(w)
            if not any(ch in keys for ch in core):
                continue
            if not in_context:
                counts["no_context"] += 1
                continue
            if banned and any(ch in banned for ch in core):
                counts["refused"] += 1
                continue
            pat = compile_word_pattern(core, table)
            hit: tuple[int, int, str, str] | None = None
            for exact in (True, False):
                for li in rows:
                    for k, tok in enumerate(texts[li].split(" ")):
                        c2 = _core(tok)
                        if (li, k) in claimed or not c2:
                            continue
                        if (c2 == core) if exact else bool(pat.fullmatch(c2)):
                            hit = (li, k, tok, c2)
                            break
                    if hit:
                        break
                if hit:
                    break
            if hit is None:
                counts["unpartnered"] += 1
                continue
            li, k, tok, c2 = hit
            claimed.add((li, k))
            if c2 != core:
                toks = texts[li].split(" ")
                toks[k] = tok.replace(c2, core, 1)
                texts[li] = " ".join(toks)
                changed.add(li)
                counts["fixed"] += 1
    out: list[Line] = []
    for i, ln in enumerate(lines):
        if i not in changed:
            out.append(ln)
            continue
        toks = texts[i].split(" ")
        words: tuple[Word, ...] = ()
        if ln.words and len(ln.words) == len(toks):
            words = tuple(Word(t, w.conf, w.box) for t, w in zip(toks, ln.words))
        # Words that can't be aligned with the repaired text are dropped rather than left stale.
        out.append(Line(texts[i], ln.conf, ln.box, words))
    return out, counts


class _DiacriticWordV1:
    name: ClassVar[str] = "diacritic_word"
    version: ClassVar[int] = 1
    PARAMS: ClassVar[ParamTable] = ParamTable(
        Param("source", "use_ref", required=True),       # the use whose read supplies the right words
        Param("table", "char_table", required=True),     # letter -> the forms the reader writes it as
    )

    def repair(self, lines: list[Line], checker: EngineRead | None, params: Mapping[str, Any], *,
               languages: Sequence[str] = ()) -> tuple[list[Line], dict[str, int]]:
        """The picked lines with partnered words replaced, and counts ``fixed`` and ``unpartnered``."""
        return _diacritic_words(lines, checker, params.get("table") or {})


class _DroppedAccentsV1(_DiacriticWordV1):
    name: ClassVar[str] = "dropped_accents"


class _DiacriticWordV2:
    name: ClassVar[str] = "diacritic_word"
    version: ClassVar[int] = 2
    PARAMS: ClassVar[ParamTable] = ParamTable(
        Param("source", "use_ref", required=True),       # the use whose read supplies the right words
        Param("table", "char_table", required=True),     # letter -> the forms the reader writes it as
        # run only on a page detected as one of these languages (the table letters' language)
        Param("languages", "str_list", required=True, pattern=r"[a-z]{2,3}", min=1, max=4),
        # a checker word holding any of these letters (the reader language's own) is never taken
        Param("never", "str", default="", pattern=r"[^\W\d_]{0,40}"),
        # words come only from a checker line holding one of these (matched ignoring case)
        Param("context", "str_list", pattern=r"[^\W\d_]{1,20}", min=1, max=64),
    )

    def repair(self, lines: list[Line], checker: EngineRead | None, params: Mapping[str, Any], *,
               languages: Sequence[str] = ()) -> tuple[list[Line], dict[str, int]]:
        """v1 on a page detected as one of ``params["languages"]``, from checker lines holding a
        ``context`` word, without checker words that hold a ``never`` letter; on any other page
        the lines come back as they were."""
        never = str(params.get("never") or "")
        words = params.get("context")
        context = frozenset(str(w).lower() for w in words) if words else None
        if not set(params.get("languages") or ()) & set(languages):
            return list(lines), {"fixed": 0, "unpartnered": 0, **({"refused": 0} if never else {}),
                                 **({"no_context": 0} if context is not None else {})}
        return _diacritic_words(lines, checker, params.get("table") or {}, never, context)


# What a model without the sign was seen to write for one: a digit or a symbol, or two symbols (measured on
# made-up pages in four fonts at 300, 200 and 110 dpi, 2026-12-26).
_SIGN_FORM = r"(?:[$&S]{2}|8\$|\$8|[8$&S59])"
_SIGNED = re.compile(r"([^\w§]*)(§+)(.*)", re.DOTALL)
_AFTER = re.compile(r"\W*\w*\d\w*\W*?(§+)\W*", re.DOTALL)
_SIGN_REACH = 3.0                                        # how far apart the two may stand, in line heights


def _placed(ln: Line) -> list[tuple[str, float]]:
    """The line's tokens, each with the middle of its place across: its own box, or its share of the line's."""
    toks = ln.text.split(" ")
    if len(ln.words) == len(toks):
        rects = [_rect(w.box) for w in ln.words]
        return [(t, (r[0] + r[2]) / 2) for t, r in zip(toks, rects)]
    x0, _, x1, _ = _rect(ln.box)
    step, at, out = (x1 - x0) / max(1, len(ln.text)), 0, []
    for t in toks:
        out.append((t, x0 + (at + len(t) / 2) * step))
        at += len(t) + 1
    return out


def _joined(toks: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """The tokens with a doubled sign the reader wrote apart (``§ § 38``) as one."""
    out: list[tuple[str, float]] = []
    for t, x in toks:
        if out and t.startswith("§") and re.fullmatch(r"[^\w§]*§", out[-1][0]):
            out[-1] = (out[-1][0] + t, (out[-1][1] + x) / 2)
        else:
            out.append((t, x))
    return out


def _beside(a: list[tuple[str, float]], i: int, b: list[tuple[str, float]], k: int) -> int:
    """How many of the two neighbours of ``a[i]`` and ``b[k]`` are the same word."""
    n = 0
    for d in (-1, 1):
        if 0 <= i + d < len(a) and 0 <= k + d < len(b):
            x, y = _core(a[i + d][0]).lower(), _core(b[k + d][0]).lower()
            n += bool(x) and x == y
    return n


def _number_beside(a: list[tuple[str, float]], i: int, b: list[tuple[str, float]], k: int) -> bool:
    """Whether ``a[i]`` and ``b[k]`` stand before or after the same number."""
    for d in (1, -1):
        if 0 <= i + d < len(a) and 0 <= k + d < len(b):
            x = _core(a[i + d][0])
            if any(c.isdigit() for c in x) and x == _core(b[k + d][0]):
                return True
    return False


def _section_signs(lines: list[Line], source: EngineRead | None) -> tuple[list[Line], dict[str, int]]:
    """``lines`` with the section signs ``source`` read put back, and counts."""
    counts = {"fixed": 0, "unpartnered": 0}
    if source is None or source.status != "ok":
        return list(lines), counts
    placed: dict[int, list[tuple[str, float]]] = {}
    claimed: set[tuple[int, int]] = set()
    new: dict[int, dict[int, str]] = {}
    for sl in source.lines:
        if "§" not in (sl.text or ""):
            continue
        rows = [i for i, ln in enumerate(lines) if _same_row(sl.box, ln.box)]
        for i in rows:
            placed.setdefault(i, _placed(lines[i]))
        theirs = _joined(_placed(sl))
        x0, y0, x1, y1 = _rect(sl.box)
        reach = _SIGN_REACH * (y1 - y0)
        for i, (tok, x) in enumerate(theirs):
            m = _SIGNED.fullmatch(tok)
            behind = None if m else _AFTER.fullmatch(tok)
            if m is None and behind is None:
                continue
            signs = (m[2] if m else behind[1])  # type: ignore[index]
            forms = f"{_SIGN_FORM}{{1,{len(signs)}}}"
            rest = _core(m[3]) if m else ""
            best: tuple[int, float, int, int, str] | None = None
            for li in rows:
                ours = placed[li]
                for k, (t, at) in enumerate(ours):
                    if (li, k) in claimed or abs(at - x) > reach:
                        continue
                    put, same = None, _beside(theirs, i, ours, k)
                    if "§" in t:
                        if same or _core(t.replace("§", "")) == _core(tok.replace("§", "")) != "":
                            put, same = t, same + 3                     # the reader has it already
                    elif m is None:                                     # 4§ in the source: 48 or 4$ in the line
                        num = _core(tok.replace("§", ""))
                        c = re.fullmatch(rf"(\W*{re.escape(num)}\W*?){forms}([^\w$&]*)", t)
                        if c:
                            put, same = f"{c[1]}{signs}{c[2]}", same + 1
                    elif rest and not any(ch.isdigit() for ch in rest):
                        continue                                        # a sign on a word: no number to agree on
                    elif rest:                                          # §4: 84, or 8 and 4 as two words
                        c = re.fullmatch(rf"([^\w$&]*){forms}({re.escape(rest)}[^\w$&]*)", t)
                        after = _core(ours[k + 1][0]) if k + 1 < len(ours) else ""
                        if c:
                            put, same = f"{c[1]}{signs}{c[2]}", same + 1
                        elif after == rest and (c := re.fullmatch(rf"([^\w$&]*){forms}", t)):
                            put, same = f"{c[1]}{signs}", same + 1
                    else:                                               # § 4, or 4 §
                        after = _core(theirs[i + 1][0]) if i + 1 < len(theirs) else ""
                        c = re.fullmatch(rf"([^\w$&]*){forms}([^\w$&]*)", t)
                        if c and _number_beside(theirs, i, ours, k):
                            put = f"{c[1]}{signs}{c[2]}"
                        elif after[:1].isdigit() and (
                                c := re.fullmatch(rf"([^\w$&]*){forms}({re.escape(after)}[^\w$&]*)", t)):
                            put, same = f"{c[1]}{signs}{c[2]}", same + 1     # § 4 read as one word, 84
                    if put is not None and (best is None or (same, -abs(at - x)) > best[:2]):
                        best = (same, -abs(at - x), li, k, put)
            if best is None:
                counts["unpartnered"] += 1
                continue
            _, _, li, k, put = best
            claimed.add((li, k))
            if put != placed[li][k][0]:
                new.setdefault(li, {})[k] = put
                counts["fixed"] += 1
    out: list[Line] = []
    for li, ln in enumerate(lines):
        if li not in new:
            out.append(ln)
            continue
        toks = [new[li].get(k, t) for k, t in enumerate(ln.text.split(" "))]
        words: tuple[Word, ...] = ()
        if len(ln.words) == len(toks):
            words = tuple(Word(t, w.conf, w.box) for t, w in zip(toks, ln.words))
        out.append(Line(" ".join(toks), ln.conf, ln.box, words))
    return out, counts


class _SectionSignV1:
    name: ClassVar[str] = "section_sign"
    version: ClassVar[int] = 1
    PARAMS: ClassVar[ParamTable] = ParamTable(
        Param("source", "use_ref", required=True),       # the use whose read has the sign
    )

    def repair(self, lines: list[Line], checker: EngineRead | None, params: Mapping[str, Any], *,
               languages: Sequence[str] = ()) -> tuple[list[Line], dict[str, int]]:
        """The picked lines with the source's section signs, and counts ``fixed`` and ``unpartnered``."""
        return _section_signs(lines, checker)


_LEAD_MARKS = "„‚¡"
_SHARP = "ẞ"
# What a model without the mark was seen to write in its place, right before the word.
_STAND_INS: Mapping[str, str] = MappingProxyType({"¡": "i!l1|jIJ;:", "„": ",'\"`´“”", "‚": ",'`´‘’"})


def _has_mark(tok: str) -> bool:
    """Whether a token holds a mark worth taking: one at its start, or ẞ in it, on a real word."""
    lead = re.match(r"\W*", tok)
    return bool(_core(tok)) and (_SHARP in tok or any(c in _LEAD_MARKS for c in (lead[0] if lead else "")))


def _folded(tok: str) -> str:
    """A word for comparing: no punctuation at its ends, and ẞ as the forms a model without it writes."""
    return _core(tok).upper().replace(_SHARP, "SS").replace("ß", "SS").replace("B", "SS")


def _marked(ours: str, theirs: str) -> str | None:
    """``ours`` with the marks ``theirs`` has, or None when the two aren't the same word."""
    lead = re.match(r"\W*", theirs)[0]                   # type: ignore[index]
    if not _core(ours) or _folded(ours) != _folded(theirs):
        return None
    if any(c in _LEAD_MARKS for c in lead) and not any(c in _LEAD_MARKS for c in ours):
        ours = lead + re.sub(r"^\W*", "", ours)
    if _SHARP in theirs and _SHARP not in ours:
        ours = ours.replace(_core(ours), _core(theirs), 1)
    return ours


def _bare(text: str) -> str:
    """``text`` in lower case without accents, one character for each of its own."""
    return "".join(unicodedata.normalize("NFD", c)[0].lower()[:1] or c for c in text)


def _word_in(text: str, other: str, at: int, there: Mapping[int, int]) -> int | None:
    """Where the word of ``other`` that starts at ``at`` starts in ``text``, or None when it isn't there.
    ``there`` maps the characters both reads share. Three in five of the word's letters must be shared."""
    end = at
    while end < len(other) and other[end].isalnum():
        end += 1
    shared = [(k, there[k]) for k in range(at, end) if k in there]
    if not shared or 5 * len(shared) < 3 * (end - at) or shared[0][0] - at > 2:
        return None
    start = shared[0][1] - (shared[0][0] - at)
    return start if start >= 0 and text[start].isalnum() and " " not in text[start:shared[-1][1]] else None


def marks_from_same_line(text: str, other: str) -> str:
    """``text`` with the marks ``other`` has, where both are reads of the same line crop. The two are
    aligned letter by letter, so a word the readers wrote a little differently still gets its mark, and
    nothing but the marks, a bullet the first read has as ``·``, and a space it left out before a mark,
    comes from ``other``."""
    if _SHARP in other and _SHARP not in text:
        ours, theirs = text.split(" "), other.split(" ")
        if len(ours) == len(theirs):
            text = " ".join((_marked(a, b) or a) if _SHARP in b else a for a, b in zip(ours, theirs))
    if "•" in other and "•" not in text:
        ours, dots = text.split(" "), [t for t in other.split(" ") if t in ("•", "·")]
        at = [i for i, t in enumerate(ours) if t == "·"]
        if len(at) == len(dots):                         # a bullet PP-OCRv6 wrote as a middle dot
            for i, dot in zip(at, dots):
                ours[i] = dot
            text = " ".join(ours)
    if not any(c in other for c in _LEAD_MARKS):
        return text
    blocks = difflib.SequenceMatcher(None, _bare(other), _bare(text), autojunk=False).get_matching_blocks()
    there = {m.a + i: m.b + i for m in blocks for i in range(m.size)}
    puts: list[tuple[int, int, str]] = []                # (from, to, what stands there now)
    for run in re.finditer(r"[^\w\s]*([„‚¡])[^\w\s]*\s?(?=\w)", other):
        mark, after = run[1], other[run.end(1):run.end()].rstrip()
        start = _word_in(text, other, run.end(), there)
        if start is None:
            continue
        left = start
        while left and not text[left - 1].isalnum() and not text[left - 1].isspace():
            left -= 1
        lead = text[left:start]
        if any(c in _LEAD_MARKS for c in lead):
            continue
        if after and lead.endswith(after):
            lead = lead[:-len(after)]
        if not lead and left and text[left - 1] in _STAND_INS[mark] and (left == 1 or not text[left - 2].isalnum()):
            left -= 1                                    # iHola, —iHola: the i stands for ¡
            while left and not text[left - 1].isalnum() and not text[left - 1].isspace():
                left -= 1
            lead = text[left:start - 1]
        elif lead and lead[-1] in _STAND_INS[mark] and (left == 0 or text[left - 1].isspace()):
            lead = lead.rstrip(_STAND_INS[mark])
        glued = bool(left) and not text[left - 1].isspace() and run.start() > 0 and other[run.start() - 1].isspace()
        puts.append((left, start, lead + (" " if glued else "") + mark + after))
    for left, start, put in reversed(puts):
        text = text[:left] + put + text[start:]
    return text


def _lost_marks(lines: list[Line], source: EngineRead | None) -> tuple[list[Line], dict[str, int]]:
    """``lines`` with the marks ``source`` read put back, and counts."""
    counts = {"fixed": 0, "unpartnered": 0}
    if source is None or source.status != "ok":
        return list(lines), counts
    placed: dict[int, list[tuple[str, float]]] = {}
    new: dict[int, dict[int, str]] = {}
    gone: dict[int, set[int]] = {}
    claimed: set[tuple[int, int]] = set()
    for sl in source.lines:
        if not any(c in (sl.text or "") for c in _LEAD_MARKS + _SHARP):
            continue
        rows = [i for i, ln in enumerate(lines) if _same_row(sl.box, ln.box)]
        for i in rows:
            placed.setdefault(i, _placed(lines[i]))
        _, y0, _, y1 = _rect(sl.box)
        reach = _SIGN_REACH * (y1 - y0)
        for tok, x in _placed(sl):
            if not _has_mark(tok):
                continue
            best: tuple[float, int, int, str] | None = None
            for li in rows:
                for k, (t, at) in enumerate(placed[li]):
                    if (li, k) in claimed or abs(at - x) > reach or (best is not None and abs(at - x) >= best[0]):
                        continue
                    put = _marked(t, tok)
                    if put is not None:
                        best = (abs(at - x), li, k, put)
            if best is None:
                counts["unpartnered"] += 1
                continue
            _, li, k, put = best
            claimed.add((li, k))
            if put == placed[li][k][0]:
                continue
            new.setdefault(li, {})[k] = put
            counts["fixed"] += 1
            if put[:1] in "„‚" and k and placed[li][k - 1][0] == ",":
                gone.setdefault(li, set()).add(k - 1)    # Tesseract's comma where „ stands
    out: list[Line] = []
    for li, ln in enumerate(lines):
        if li not in new:
            out.append(ln)
            continue
        was = ln.text.split(" ")
        keep = [k for k in range(len(was)) if k not in gone.get(li, ())]
        toks = [new[li].get(k, was[k]) for k in keep]
        words: tuple[Word, ...] = ()
        if len(ln.words) == len(was):
            words = tuple(Word(t, ln.words[k].conf, ln.words[k].box) for t, k in zip(toks, keep))
        out.append(Line(" ".join(toks), ln.conf, ln.box, words))
    return out, counts


class _LostMarksV1:
    name: ClassVar[str] = "lost_marks"
    version: ClassVar[int] = 1
    PARAMS: ClassVar[ParamTable] = ParamTable(
        Param("source", "use_ref", required=True),       # the use whose read has the marks
    )

    def repair(self, lines: list[Line], checker: EngineRead | None, params: Mapping[str, Any], *,
               languages: Sequence[str] = ()) -> tuple[list[Line], dict[str, int]]:
        """The picked lines with the source's marks, and counts ``fixed`` and ``unpartnered``."""
        return _lost_marks(lines, checker)


class _ForeignLettersV1:
    name: ClassVar[str] = "foreign_letters"
    version: ClassVar[int] = 1
    PARAMS: ClassVar[ParamTable] = ParamTable(
        Param("table", "char_table", required=True),     # letter -> the forms the reader writes it as
        # run only on a page whose detected languages are all among these; none of them has the forms
        Param("languages", "str_list", required=True, pattern=r"[a-z]{2,3}", min=1, max=4),
        Param("own", "str", default="", pattern=r"[^\W\d_]{0,40}"),     # the languages' other accented letters
        Param("names", "str", default="", pattern=r"[^\W\d_]{0,40}"),   # forms changed in a capitalised word too
    )

    def repair(self, lines: list[Line], checker: EngineRead | None, params: Mapping[str, Any], *,
               languages: Sequence[str] = ()) -> tuple[list[Line], dict[str, int]]:
        """The picked lines with the table's letters for their forms, and the words ``fixed``."""
        table = params.get("table") or {}
        right = {form: letter for letter, forms in table.items() for form in forms}
        if not right or not languages or not set(languages) <= set(params.get("languages") or ()):
            return list(lines), {"fixed": 0}
        known = frozenset(str(params.get("own") or "")) | frozenset(table) | frozenset(right)
        names = frozenset(str(params.get("names") or ""))
        swap = str.maketrans(right)
        fixed = 0

        def mend(m: re.Match[str]) -> str:
            nonlocal fixed
            word = m[0]
            forms = {ch for ch in word if ch in right}
            if not forms or any(ord(ch) > 127 and ch not in known for ch in word):
                return word
            if word[0].isupper() and not word.isupper() and not forms <= names:
                return word
            fixed += 1
            return word.translate(swap)

        out = []
        for ln in lines:
            text = _LETTERS.sub(mend, ln.text)
            if text == ln.text:
                out.append(ln)
                continue
            # One letter for one letter, so each word keeps its place.
            toks = text.split(" ")
            words = tuple(Word(t, w.conf, w.box) for t, w in zip(toks, ln.words)) if len(ln.words) == len(toks) else ()
            out.append(Line(text, ln.conf, ln.box, words))
        return out, {"fixed": fixed}


REPAIRS: Mapping[tuple[str, int], Repair] = MappingProxyType({
    (r.name, r.version): r for r in (_DiacriticWordV1(), _DiacriticWordV2(), _SectionSignV1(), _LostMarksV1(),
                                    _DroppedAccentsV1(), _ForeignLettersV1())
})
