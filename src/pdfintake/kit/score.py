"""How well a read kept a bench page's text: recall of words, trigrams, digit runs and must-survive units.

Every metric is a multiset recall in [0, 1]: of the truth's units, the share the read holds, each
unit counted at most as often as the read has it. Text is NFC-normalised first, and words are
compared case-folded with their edge punctuation removed. Digits in any script count as their ASCII
value. A metric the truth gives nothing to measure (a page with no digits, no must-survive unit) is
None in a ``PageScore``, never a free 1.0.

* **words** for scripts written with spaces between words (``WORD_SCRIPTS``: Latin, Cyrillic, Greek);
* **trigrams** of the page's script for every script (``ocr.scripts.trigrams``, runs joined, so a
  reader's spacing doesn't count against it);
* **digits**: runs of digits;
* **must-survive**: the characters of each ``must_survive`` group that came through, counted only
  where an engine read the text around them (below).

The primary metric of a pack (what ``choose`` maximises) is word recall for spaced scripts and
trigram recall otherwise (DESIGN §4.5 step 6).

**Must-survive counts only what an engine read** (decided 2026-11-06, DESIGN questions item 6). A
page no engine reads loses every character on it, but it lost none of them to OCR: the group's
floor exists to catch an engine that reads the word and drops the accent. So:

* ``word`` groups: the truth's words and the read's words are folded (``fold``: NFD, combining marks
  dropped, case-folded, then ``FOLD_TABLE`` for the letters NFD doesn't take apart, such as ł, đ, ø
  and ß) and aligned (``difflib``). A truth word holding one of the group's characters is *read*
  when it is aligned with a read word of the same folded form; only read words count. Within a
  read word, each of the group's characters *survived* when the read word has exactly that
  character in the same place (the same code point after NFC: ő read as ö, or Ő as ő, is lost).
* ``trigram`` and ``char`` groups (scripts written without spaces, such as Thai): the text is cut
  into clusters (a base character and the marks on it), keeping the characters of the group's
  script, as the trigram metric does. The truth's and the read's *skeletons* (each cluster folded,
  so a tone mark or a dropped vowel sign doesn't break it) are aligned, and a run of at least
  ``MIN_SPAN`` clusters whose skeletons match is a *span the engine read*. Only the group's
  characters inside such spans count; one survived when the read's cluster in that place holds it.

``must_survive_counts`` gives, per page and group, ``(truth, read, survived)``: the group's
characters in the truth, those inside read words or spans, and those that survived. The bench adds
them up per condition (``bench._aggregate``): the condition's figure is survived / read, and a
condition with fewer than ``MIN_MEASURABLE`` read characters is *not measurable* there (None): its
floor doesn't apply there, and ``bench.json`` keeps its counts.

**Only the page's own lines count**: what the readers picked, without the words the fills add from another
reader (decided 2026-12-26). An added word stands beside the picked lines and never replaces a right letter, but
it moves the words around it out of line with the truth, and one written without its accents would count as a
letter the reader lost. ``added_counts`` holds the same counts with the added words in the text, on a page where
they differ, so an added word without its accents still shows.

**A bilingual page** (``render``) counts the words that hold one of the second language's letters and stand
exactly right in what the readers picked (``bilingual_words``). The fills are left out: they write a word the
pick got wrong once more, right, and a figure over both would hide that the page's own line is still wrong.

**A scanned page** (``render``) is print, and print splits words over two lines, while the proofread text it is
compared with has them whole. So the read's split words are put together first (``join_line_ends``), and every
figure is taken from that one text; the truth stays as it is. ``scan_counts`` holds its words and digit runs as
counts, because the bench adds the pages up. No other kind of page is touched.

**The second script's words** count for a pack that names two scripts, on its mixed pages only. The
page's main figure looks at the first script alone, so a reader that writes every English line of a
Thai page in Thai letters would lose nothing by it. A word here is a run of two or more letters of the
second script (``script_words``), in the truth and in the read alike, so it is found whether or not
the read has a space between the two scripts.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..ocr.rules.primary import WORD_SCRIPTS
from ..ocr.textfix import fix_sara_am

if TYPE_CHECKING:
    from ..langpacks.manifest import MustSurvive
    from ..types import PageOCR
    from .render import BenchPage

_EDGE = re.compile(r"^[\W_]+|[\W_]+$")
_DIGITS = re.compile(r"[0-9]+")
_LINE_HYPHENS = "-\u2010\u00ad"           # what a print's line may end with inside a word; the last is a soft hyphen

MIN_MEASURABLE = 20     # read characters a condition needs before a group's figure is measured there
MIN_SPAN = 4            # matching skeleton clusters in a row that make a span an engine read (trigram, char)
# Letters NFD doesn't take apart into a base letter and a mark, folded by hand (after case-folding).
# The launch packs' groups need ł, đ, ß, æ and œ; Thai sara am folds to sara aa, as if its nikhahit
# were a mark. Every launch pack's group characters fold away (tests/test_kit_rules.py checks it).
FOLD_TABLE: Mapping[str, str] = {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "ß": "ss", "æ": "ae", "œ": "oe",
                                 "ı": "i", "ħ": "h", "ŧ": "t", "ŀ": "l", "ำ": "า"}


@dataclass
class PageScore:
    page: str
    cond: str
    words: float | None
    trigrams: float | None
    digits: float | None
    must: dict[str, float | None] = field(default_factory=dict)
    seconds: float = 0.0
    # Per group: [characters in the truth, inside words or spans an engine read, survived].
    must_counts: dict[str, list[int]] = field(default_factory=dict)
    # The second script's words on a mixed page: [in the truth, found in the read], and their share.
    second_counts: list[int] | None = None
    words_second: float | None = None
    # A bilingual page's words with one of the second language's letters: [exactly right, in the truth].
    bilingual_counts: list[int] | None = None
    # A scanned page's words and digit runs: [found in the read, in the truth] each.
    scan_counts: dict[str, list[int]] | None = None
    # ``must_counts`` once more with the words the fills added; None when no group's counts differ.
    added_counts: dict[str, list[int]] | None = None


def primary_metric(script: str) -> str:
    """``words`` for a spaced script, ``trigrams`` otherwise."""
    return "words" if script in WORD_SCRIPTS else "trigrams"


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def _recall(truth: Counter[str], read: Counter[str]) -> float:
    total = sum(truth.values())
    if total == 0:
        return 1.0
    return sum(min(n, read.get(k, 0)) for k, n in truth.items()) / total


def _word_counts(text: str) -> Counter[str]:
    out: Counter[str] = Counter()
    for tok in _norm(text).split():
        w = _EDGE.sub("", tok).casefold()
        if w:
            out[w] += 1
    return out


def _ascii_digits(text: str) -> str:
    return "".join(str(unicodedata.digit(ch)) if ch.isdigit() and not ("0" <= ch <= "9") else ch for ch in text)


def _digit_runs(text: str) -> Counter[str]:
    return Counter(_DIGITS.findall(_ascii_digits(_norm(text))))


def _trigram_counts(text: str, script: str) -> Counter[str]:
    from ..ocr import scripts

    return scripts.trigrams(_norm(text), script)


def word_recall(truth: str, read: str, script: str) -> float:
    """Multiset recall of the truth's words (1.0 when it has none)."""
    return _recall(_word_counts(truth), _word_counts(read))


def script_words(text: str, script: str) -> Counter[str]:
    """The words of ``text`` written in ``script``, case-folded: its runs of two or more letters of that
    script. Anything else ends a run, so a number is no word and no letter of another script joins one."""
    from ..ocr import scripts

    out: Counter[str] = Counter()
    run = ""
    letters = 0
    for ch in _norm(text) + " ":
        sc = scripts.script_of(ch)
        if sc == script or (run and sc == "Inherited"):
            run += ch
            letters += sc == script
            continue
        if letters >= 2:
            out[run.casefold()] += 1
        run, letters = "", 0
    return out


def second_script_counts(truth: str, read: str, script: str) -> tuple[int, int]:
    """``(in the truth, found in the read)`` for the words written in ``script``, each found at most as
    often as the read has it."""
    want, have = script_words(truth, script), script_words(read, script)
    return sum(want.values()), sum(min(n, have[w]) for w, n in want.items())


def trigram_recall(truth: str, read: str, script: str) -> float:
    """Multiset recall of the truth's character trigrams in ``script`` (1.0 when it has none)."""
    return _recall(_trigram_counts(truth, script), _trigram_counts(read, script))


def digit_run_recall(truth: str, read: str) -> float:
    """Multiset recall of the truth's digit runs (1.0 when it has none)."""
    return _recall(_digit_runs(truth), _digit_runs(read))


def chars_script(chars: str) -> str | None:
    """The script most of ``chars`` belong to (None when none is a script this core knows)."""
    from ..ocr import scripts

    counts: Counter[str] = Counter()
    for ch in chars:
        s = scripts.script_of(ch)
        if s is not None and s in scripts.SCRIPTS:
            counts[s] += 1
    if not counts:
        return None
    return sorted(counts.items(), key=lambda t: (-t[1], t[0]))[0][0]


def fold(text: str) -> str:
    """``text`` with its marks gone: NFD, combining marks (Mn, Mc, Me) dropped, case-folded, then
    ``FOLD_TABLE`` for the letters NFD leaves whole. ``fold("Őrlő") == fold("orlo")``."""
    kept = "".join(ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.category(ch).startswith("M"))
    return "".join(FOLD_TABLE.get(ch, ch) for ch in kept.casefold())


def _prep(text: str) -> str:
    """NFC, with Thai sara am written as nikhahit + sara aa (a tone mark between them or not) put
    back together as the ``thai_sara_am`` normaliser does (NFC doesn't: the trigram metric's NFKC goes
    the other way, which would make sara am two characters here)."""
    return fix_sara_am(_norm(text))


def _clusters(text: str) -> list[str]:
    """``text`` cut into clusters: a base character and the marks after it."""
    out: list[str] = []
    for ch in text:
        if out and unicodedata.category(ch).startswith("M"):
            out[-1] += ch
        else:
            out.append(ch)
    return out


def _kept(cluster: str, chars: frozenset[str]) -> Counter[str]:
    return Counter(ch for ch in cluster if ch in chars)


def _survived(truth: str, read: str | None, chars: frozenset[str]) -> int:
    """The group's characters in the truth's cluster that the read's cluster in its place holds."""
    if read is None:
        return 0
    have = Counter(read)
    return sum(min(n, have[ch]) for ch, n in _kept(truth, chars).items())


def _placed(word: str) -> list[tuple[int, int, str]]:
    """A word's clusters, each with the span of the folded word it folds to."""
    out = []
    pos = 0
    for c in _clusters(word):
        n = len(fold(c))
        out.append((pos, pos + n, c))
        pos += n
    return out


def _edged(text: str) -> list[str]:
    """The words of ``text`` in order, without the punctuation at their edges."""
    return [w for w in (_EDGE.sub("", tok) for tok in text.split()) if w]


def _in_order(truth: Sequence[str], read: Sequence[str]) -> Iterator[tuple[int, int]]:
    """The places of the items of ``truth`` that ``read`` holds in the same order, with their places there."""
    for a, b, size in difflib.SequenceMatcher(None, truth, read, autojunk=False).get_matching_blocks():
        yield from ((a + k, b + k) for k in range(size))


def bilingual_words(truth: str, text: str, letters: str) -> tuple[int, int]:
    """``(right, total)``: the truth's words that hold one of ``letters``, and how many of them ``text`` has
    in their place, letter for letter (NFC, nothing folded, case kept): a ``ß`` read as ``B`` or ``ss``
    is wrong."""
    want, have = _edged(_norm(truth)), _edged(_norm(text))
    chars = set(_norm(letters))
    counted = {i for i, w in enumerate(want) if chars & set(w)}
    return sum(1 for i, _j in _in_order(want, have) if i in counted), len(counted)


def join_line_ends(read: Iterable[tuple[str, bool]], truth_words: Collection[str]) -> str:
    """The text of ``read`` with the words put together that the print splits over two lines. ``read`` has the
    lines in order, each with whether it is a line of the page. One that isn't (a number a fill adds beside a line)
    is stepped over and stays where it is. ``truth_words`` are the truth's (``_word_counts``).

    A split is a line that ends in a letter and a hyphen before a line that starts with a letter; empty lines
    between them don't count. Of its three forms, joined, joined with the hyphen (``nord-norsk``) and left as it
    is, the first one that the truth holds is taken, and joined when it holds none. No letter is changed, so a
    half that was misread stays misread."""
    def held(word: str) -> bool:
        return _EDGE.sub("", _norm(word)).casefold() in truth_words

    out: list[str] = []
    at = -1                                    # the place in ``out`` of the last line of the page
    for line, of_page in ((ln.strip(), of_page) for text, of_page in read for ln in text.splitlines()):
        if not line:
            continue
        if not of_page:
            out.append(line)
            continue
        last = out[at] if at >= 0 else ""
        if not (len(last) > 1 and last[-1] in _LINE_HYPHENS and last[-2].isalpha() and line[0].isalpha()):
            out.append(line)
            at = len(out) - 1
            continue
        first, *rest = line.split(None, 1)
        half = last[:-1].rsplit(None, 1)[-1]
        joint = ""
        if not held(half + first):
            hyphen = next((h for h in "-\u2010\u2011" if held(f"{half}{h}{first}")), None)
            if hyphen is not None:
                joint = hyphen
            elif held(half) and held(first):
                out.append(line)
                at = len(out) - 1
                continue
        out[at] = f"{last[:-1]}{joint}{first}"
        if rest:
            out += rest
            at = len(out) - 1
    return "\n".join(out)


def _found(truth: Counter[str], read: Counter[str]) -> list[int]:
    return [sum(min(n, read.get(k, 0)) for k, n in truth.items()), sum(truth.values())]


def _word_counts_for(truth: str, read: str, chars: frozenset[str]) -> tuple[int, int, int]:
    tw, rw = _edged(_prep(truth)), _edged(_prep(read))
    total = sum(sum(_kept(w, chars).values()) for w in tw)
    if not total:
        return 0, 0, 0
    got = done = 0
    for i, j in _in_order([fold(w) for w in tw], [fold(w) for w in rw]):
        n = sum(_kept(tw[i], chars).values())
        if not n:
            continue
        got += n
        # The folded words are equal, so each cluster of the truth word has its place in the
        # read word: the same span of the folded form (ß and a read "ss" have no common place).
        places = {(lo, hi): c for lo, hi, c in _placed(rw[j])}
        done += sum(_survived(c, places.get((lo, hi)), chars) for lo, hi, c in _placed(tw[i]))
    return total, got, done


def _span_counts_for(truth: str, read: str, chars: frozenset[str], script: str) -> tuple[int, int, int]:
    from ..ocr import scripts

    sc = scripts.SCRIPTS.get(script)

    def clusters(text: str) -> list[str]:
        return _clusters("".join(ch for ch in _prep(text) if sc is None or sc.counts_for_trigrams(ch)))

    tc, rc = clusters(truth), clusters(read)
    total = sum(sum(_kept(c, chars).values()) for c in tc)
    if not total:
        return 0, 0, 0
    got = done = 0
    sm = difflib.SequenceMatcher(None, [fold(c) for c in tc], [fold(c) for c in rc], autojunk=False)
    for a, b, size in sm.get_matching_blocks():
        if size < MIN_SPAN:
            continue
        for k in range(size):
            n = sum(_kept(tc[a + k], chars).values())
            if n:
                got += n
                done += _survived(tc[a + k], rc[b + k], chars)
    return total, got, done


def must_survive_counts(truth: str, read: str, ms: "MustSurvive", script: str) -> tuple[int, int, int]:
    """``(truth, read, survived)`` for ``ms`` on one page: the group's characters in the truth, those
    inside words (``word``) or spans (``trigram``, ``char``) the engine read, and those that survived.
    See the module docstring."""
    chars = frozenset(_norm(ms.chars))
    if ms.unit == "word":
        return _word_counts_for(truth, read, chars)
    return _span_counts_for(truth, read, chars, chars_script(ms.chars) or script)


def must_survive_recall(truth: str, read: str, ms: "MustSurvive", script: str) -> float | None:
    """The share of the group's read characters that survived; None when the read holds none of
    them (the truth has none, or nothing around them was read)."""
    _total, got, done = must_survive_counts(truth, read, ms, script)
    return done / got if got else None


def _read_lines(ocr: "PageOCR", fills: bool) -> list[tuple[str, bool]]:
    """The lines of ``read_text``, each with whether it is a whole line of the page: a chosen one, or one the pick
    dropped and a fill brings back. The other fills are values, written beside the line they belong to."""
    if not fills or not ocr.fills:
        return [(ln.text, True) for ln in ocr.pick.lines]
    from ..ocr.pipeline import in_reading_order
    from ..types import LayerLine

    base = [LayerLine(ln.text, ln.box) for ln in ocr.pick.lines]
    adds = [LayerLine(f.text, f.box) for f in ocr.fills]
    values = {id(a) for a, f in zip(adds, ocr.fills) if f.kind != "line"}
    return [(ln.text, id(ln) not in values) for ln in in_reading_order(base, adds)]


def read_text(ocr: "PageOCR", fills: bool) -> str:
    """The page's final text: the chosen lines, with the fills when ``fills`` written where the layer writes them
    (``pipeline.in_reading_order``): trigrams run across line breaks, so the order counts."""
    return "\n".join(text for text, _of_page in _read_lines(ocr, fills))


def score_page(page: "BenchPage", ocr: "PageOCR", fills: bool, must: Sequence["MustSurvive"], script: str,
               second: str | None = None) -> PageScore:
    """The page's scores against its truth, and the seconds its reads took. ``second`` is the pack's second
    script; its words are looked for on a mixed page, when it is a script written with spaces."""
    text, own = read_text(ocr, fills), read_text(ocr, False)
    truth = page.truth
    scan: dict[str, list[int]] | None = None
    if page.kind == "scan":
        text = join_line_ends(_read_lines(ocr, fills), _word_counts(truth))
        own = join_line_ends(_read_lines(ocr, False), _word_counts(truth))
        scan = {"words": _found(_word_counts(truth), _word_counts(text)) if script in WORD_SCRIPTS else [0, 0],
                "digits": _found(_digit_runs(truth), _digit_runs(text))}
    words = word_recall(truth, text, script) if script in WORD_SCRIPTS and _word_counts(truth) else None
    tri = trigram_recall(truth, text, script) if _trigram_counts(truth, script) else None
    digits = digit_run_recall(truth, text) if _digit_runs(truth) else None
    seconds = sum(float(r.seconds or 0.0) for r in ocr.reads if not (r.meta or {}).get("pass1"))
    counts = {ms.name: list(must_survive_counts(truth, own, ms, script)) for ms in must}
    added = {ms.name: list(must_survive_counts(truth, text, ms, script)) for ms in must} if text != own else counts
    figures = {name: (round(c[2] / c[1], 4) if c[1] else None) for name, c in counts.items()}
    found: list[int] | None = None
    if page.kind == "mixed_script" and second in WORD_SCRIPTS:
        n, got = second_script_counts(truth, text, second)
        found = [n, got] if n else None
    both = list(bilingual_words(truth, read_text(ocr, False), page.letters)) if page.letters else None
    return PageScore(page.id, page.cond, words, tri, digits, figures, round(seconds, 4), counts, found,
                     found[1] / found[0] if found else None, both, scan, added if added != counts else None)
