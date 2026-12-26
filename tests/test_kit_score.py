"""kit/score.py: multiset recalls of words, trigrams, digit runs and must-survive units (made-up text)."""

from __future__ import annotations

import dataclasses
import unicodedata
from pathlib import Path

import pytest

from fixtures import build
from pdfintake.kit import score as S
from pdfintake.kit.render import BenchPage
from pdfintake.langpacks.manifest import MustSurvive
from pdfintake.types import EngineRead, Fill, LangCall, PageOCR, Pick, ScriptCall


def test_word_recall_is_a_multiset_recall():
    assert S.word_recall("the cat, the dog.", "The cat the DOG", "Latin") == 1.0
    assert S.word_recall("the the the cat", "the cat", "Latin") == pytest.approx(0.5)
    assert S.word_recall("", "anything", "Latin") == 1.0


def test_trigram_recall_ignores_spacing():
    truth = "บริษัทตัวอย่าง จำกัด"
    assert S.trigram_recall(truth, "บริษัท ตัวอย่างจำกัด", "Thai") == 1.0
    assert 0.0 < S.trigram_recall(truth, "บริษัท", "Thai") < 1.0


def test_digit_runs_count_any_script_digits():
    assert S.digit_run_recall("total 4521 and 17", "total ๔๕๒๑ and 17") == 1.0
    assert S.digit_run_recall("4521 4521", "4521") == pytest.approx(0.5)


def test_must_survive_keeps_case_and_needs_units():
    ms = MustSurvive("sharp-s", "ßäÄ", "word", 0.9)
    assert S.must_survive_recall("Straße und Äpfel", "Straße und Apfel", ms, "Latin") == pytest.approx(0.5)
    assert S.must_survive_recall("no such letters", "no such letters", ms, "Latin") is None
    tri = MustSurvive("tone-marks", "่้", "trigram", 0.75)
    assert S.must_survive_recall("ข้อความตัวอย่าง", "ขอความตัวอยาง", tri, "Thai") == 0.0
    # char groups count inside spans whose skeleton was read: "cafee" matches, the last é wasn't read.
    ch = MustSurvive("acute", "é", "char", 0.9)
    assert S.must_survive_counts("café éé", "cafe é", ch, "Latin") == (3, 2, 1)
    assert S.must_survive_recall("café éé", "cafe é", ch, "Latin") == pytest.approx(1 / 2)


def test_primary_metric():
    assert S.primary_metric("Latin") == "words"
    assert S.primary_metric("Thai") == "trigrams"


def _ocr(lines: list[str], fills: list[str] = (), seconds: float = 0.5) -> PageOCR:
    read = build.engine_read("tess", lines)
    read.seconds = seconds
    pick = Pick("single", 1, "tess", read.lines, {}, False, "made up")
    fs = [Fill("number", t, 0.9, build.quad(0, 0, 10, 10), "checker") for t in fills]
    return PageOCR(0, ScriptCall("Latin", 1.0, "hint", None), [LangCall("en", 1.0, "forced", 0)], "en", "forced",
                   [read], pick, fs, {}, {}, [])


def test_the_page_text_has_each_fill_where_the_layer_writes_it():
    ocr = _ocr(["first line here", "second line here"])
    ocr.fills = [Fill("word", "between them", 0.9, build.quad(100, 140, 300, 160), "dots"),
                 Fill("number", "4521", 0.9, None, "checker")]  # type: ignore[arg-type]
    assert S.read_text(ocr, True) == "first line here\nbetween them\nsecond line here\n4521"
    assert S.read_text(ocr, False) == "first line here\nsecond line here"


def test_score_page_reads_the_pick_and_the_fills(tmp_path: Path):
    page = BenchPage("p-clean", "clean", "form", tmp_path / "p.png", "Total Café: 4521", 300.0)
    must = [MustSurvive("acute", "é", "word", 0.9)]
    without = S.score_page(page, _ocr(["Total Cafe:"]), False, must, "Latin")
    assert without.digits == 0.0 and without.must == {"acute": 0.0} and without.words == pytest.approx(1 / 3)
    assert without.must_counts == {"acute": [1, 1, 0]}
    with_fills = S.score_page(page, _ocr(["Total Café:"], ["4521"]), True, must, "Latin")
    assert with_fills.digits == 1.0 and with_fills.must == {"acute": 1.0} and with_fills.words == 1.0
    assert with_fills.seconds == 0.5 and with_fills.page == "p-clean" and with_fills.cond == "clean"
    thai = S.score_page(BenchPage("t", "scan", "prose", tmp_path / "t.png", "ตัวอย่าง", 200.0),
                        _ocr(["ตัวอย่าง"]), True, [], "Thai")
    assert thai.words is None and thai.trigrams == 1.0 and thai.digits is None


# --------------------------------------------------------------------------- the second script's words

def test_a_word_of_the_second_script_is_a_run_of_two_letters_or_more():
    assert S.script_words("Total 4521, the A4 page: Total", "Latin") == {"total": 2, "the": 1, "page": 1}
    # Thai has no word gaps, so a reader may leave none at an English word either.
    assert S.script_words("ตัวอย่างSample orderบริษัท", "Latin") == {"sample": 1, "order": 1}
    assert S.script_words("ข้อความตัวอย่าง ๔๕๒๑", "Latin") == {}
    assert S.script_words("cafe\u0301", "Latin") == S.script_words("CAFÉ", "Latin") == {"café": 1}
    # Counted as often as the truth has them, found as often as the read has them.
    assert S.second_script_counts("the page the page", "page the page x", "Latin") == (4, 3)


def _bench_page(tmp_path: Path, kind: str, truth: str) -> BenchPage:
    return BenchPage(f"{kind}-0-clean", "clean", kind, tmp_path / "p.png", truth, 300.0)  # type: ignore[arg-type]


def test_the_second_scripts_words_count_on_mixed_pages_only(tmp_path: Path):
    truth = "ข้อความตัวอย่าง\nPlease send the example form"
    read = _ocr(["ข้อความตัวอย่าง", "Please send the ตัวอย่าง form"])
    mixed = S.score_page(_bench_page(tmp_path, "mixed_script", truth), read, True, [], "Thai", "Latin")
    assert mixed.words is None and mixed.second_counts == [5, 4] and mixed.words_second == pytest.approx(0.8)
    for kind in ("prose", "form", "microprint"):
        other = S.score_page(_bench_page(tmp_path, kind, truth), read, True, [], "Thai", "Latin")
        assert (other.second_counts, other.words_second) == (None, None), kind
    # A Thai-only mixed page has nothing to look for, a pack with one script asks for nothing, and Thai as
    # the second script has no words to count.
    only_thai = _bench_page(tmp_path, "mixed_script", "ข้อความตัวอย่าง")
    assert S.score_page(only_thai, read, True, [], "Thai", "Latin").words_second is None
    page = _bench_page(tmp_path, "mixed_script", truth)
    assert S.score_page(page, read, True, [], "Thai").words_second is None
    assert S.score_page(page, read, True, [], "Latin", "Thai").words_second is None


# --------------------------------------------------------------------------- the words of a bilingual page

def test_a_bilingual_word_counts_only_when_every_letter_is_right():
    truth = "a kert zöld\nfür „Bäder“ heiß, Äpfel\na ház Straße"
    assert S.bilingual_words(truth, truth, "äÄß") == (4, 4)                 # zöld and für hold none of the three letters
    assert S.bilingual_words(truth, truth.replace("ä", "á").replace("ß", "B"), "äÄß") == (1, 4)
    for wrong in ("heiB", "heiss", "HEISS", "Heiß", "hei ß"):             # nothing is folded, and case counts
        assert S.bilingual_words(truth, truth.replace("heiß", wrong), "äÄß") == (3, 4), wrong
    assert S.bilingual_words(truth, truth.replace("Äpfel", "äpfel"), "äÄß") == (3, 4)
    assert S.bilingual_words(truth, unicodedata.normalize("NFD", truth), "äÄß") == (4, 4)
    assert S.bilingual_words(truth, "", "äÄß") == (0, 4)


def test_a_bilingual_word_must_stand_in_its_place():
    truth = "eins heiß zwei drei vier heiß fünf"
    assert S.bilingual_words(truth, "eins heiB zwei drei vier heiß fünf", "ß") == (1, 2)
    assert S.bilingual_words(truth, "heiß heiß eins heiB zwei drei vier heiB fünf", "ß") == (0, 2)      # the right words, elsewhere


def test_a_bilingual_page_is_counted_before_the_fills(tmp_path: Path):
    """A fill writes the word the pick got wrong once more. The page's own line is still wrong."""
    truth = "alma für körte\nsehr heiß heute"
    page = dataclasses.replace(_bench_page(tmp_path, "bilingual", truth), languages=("hu", "de"), letters="äÄß")
    ocr = _ocr(["alma für körte", "sehr heiB heute"], ["heiß"])
    got = S.score_page(page, ocr, True, [], "Latin")
    assert got.bilingual_counts == [0, 1] and got.words == 1.0
    assert S.score_page(_bench_page(tmp_path, "prose", truth), ocr, True, [], "Latin").bilingual_counts is None


# --------------------------------------------------------------------------- words split over two lines on a scan

@pytest.mark.parametrize(("read", "truth", "want"), [
    ("Vi fore-\ntrekker det", "Vi foretrekker det", "Vi foretrekker\ndet"),
    ("Vi fore\u2010\n\n  trekker det", "Vi foretrekker det", "Vi foretrekker\ndet"),
    ("Vi fore\u00ad\ntrekker, det", "Vi foretrekker, det", "Vi foretrekker,\ndet"),
    ("en nord-\nnorsk by", "en nord-norsk by", "en nord-norsk\nby"),
    ("en nord\u2010\nnorsk by", "en nord-norsk by", "en nord-norsk\nby"),
    ("nord-\nog sørover", "nord- og sørover", "nord-\nog sørover"),
    ("Fore-\nTrekker", "foretrekker", "ForeTrekker"),                        # compared as the words are, any case
    ("Vi fere-\ntrekker det", "Vi foretrekker det", "Vi feretrekker\ndet"),   # a misread half stays misread
    ("mellom-\nliggen-\nde", "mellomliggende", "mellomliggende"),
    ("Hun kom -\nog gikk", "Hun kom - og gikk", "Hun kom -\nog gikk"),
    ("Hun kom \u2013\nog gikk", "Hun kom \u2013 og gikk", "Hun kom \u2013\nog gikk"),
    ("side 1914-\n1918", "side 1914-1918", "side 1914-\n1918"),
    ("del A-\n12", "del A-12", "del A-\n12"),
    # With a word or a number misread beside it, the truth holds none of the forms, and it is still no split.
    ("Hun kqm -\nog gikk", "Hun kom - og gikk", "Hun kqm -\nog gikk"),
    ("fra 1914-\nog ut", "fra 1916- og ut", "fra 1914-\nog ut"),
    ("slutt-", "slutt-", "slutt-"), ("", "x", "")])
def test_a_word_split_over_two_lines_takes_the_form_the_truth_has(read: str, truth: str, want: str):
    assert S.join_line_ends([(read, True)], S._word_counts(truth)) == want


@pytest.mark.parametrize(("kind", "added"), [("number", "4521"), ("id", "ABCDE234FG")])
def test_a_fill_beside_a_split_word_doesnt_part_its_halves(kind: str, added: str, tmp_path: Path):
    """The layer writes it between the two lines, and a scan's figures must only gain by it."""
    page = dataclasses.replace(_bench_page(tmp_path, "scan", f"et sted {added} og han foretrekker det"), cond="real")
    ocr = _ocr(["et sted og han fore-", "trekker det"])
    (x0, y0), _, (x1, y1), _ = ocr.pick.lines[0].box
    ocr.fills = [Fill(kind, added, 0.9, build.quad(x0, y0, x1, y1), "checker")]  # type: ignore[arg-type]
    assert S.read_text(ocr, True) == f"et sted og han fore-\n{added}\ntrekker det"
    alone, filled = (S.score_page(page, ocr, on, [], "Latin").scan_counts for on in (False, True))
    assert alone is not None and filled is not None
    assert alone["words"] == [6, 7] and filled["words"] == [7, 7]
    assert filled["digits"] == [1, 1]


def test_a_line_a_fill_brings_back_is_joined_like_any_other(tmp_path: Path):
    page = dataclasses.replace(_bench_page(tmp_path, "scan", "han foretrekker det"), cond="real")
    ocr = _ocr(["han fore-", "trekker det"])
    first, *others = ocr.pick.lines
    ocr.pick = dataclasses.replace(ocr.pick, lines=others)
    ocr.fills = [Fill("line", first.text, 0.9, first.box, "checker")]
    got = S.score_page(page, ocr, True, [], "Latin").scan_counts
    assert got is not None and got["words"] == [3, 3]


def test_every_figure_of_a_scan_sees_the_joined_text(tmp_path: Path):
    ring = MustSurvive("a-ring", "åÅ", "word", 0.9)
    page = dataclasses.replace(_bench_page(tmp_path, "scan", "Vi går bortover mot gården 4521 meter"), cond="real")
    s = S.score_page(page, _ocr(["Vi går bort-", "over mot går-", "den 4521 meter"]), True, [ring], "Latin")
    assert s.scan_counts == {"words": [7, 7], "digits": [1, 1]} and s.words == s.digits == 1.0
    assert s.must_counts == {"a-ring": [2, 2, 2]}
    # A letter that was misread before the hyphen is still lost, and the word with it.
    lost = S.score_page(page, _ocr(["Vi går bort-", "over mot gar-", "den 4521 meter"]), True, [ring], "Latin")
    assert lost.scan_counts == {"words": [6, 7], "digits": [1, 1]} and lost.must_counts == {"a-ring": [2, 2, 1]}


@pytest.mark.parametrize("kind", ["prose", "form", "microprint", "mixed_script", "bilingual", "mixed_sweep"])
def test_a_hyphen_at_a_line_end_stays_on_every_other_page(kind: str, tmp_path: Path):
    s = S.score_page(_bench_page(tmp_path, kind, "Vi foretrekker det"), _ocr(["Vi fore-", "trekker det"]), True, [], "Latin")
    assert s.words == pytest.approx(2 / 3) and s.scan_counts is None


def test_letters_are_counted_in_the_pages_own_lines_and_the_added_words_apart(tmp_path):
    """A word another reader adds without its accents is no letter the page's own reader lost."""
    from pdfintake.kit import bench as B

    ring = MustSurvive("ring", "ő", "word", 0.9)
    page = BenchPage("p0", "small", "prose", tmp_path / "p.png", "erdő mező tető", 200.0)
    read = _ocr(["erdő mező t3t0"], ["teto"])
    s = S.score_page(page, read, True, [ring], "Latin")
    assert s.must_counts == {"ring": [3, 2, 2]} and s.must == {"ring": 1.0}
    assert s.added_counts == {"ring": [3, 3, 2]}
    assert s.words == S.word_recall(page.truth, "erdő mező t3t0 teto", "Latin")       # the other figures keep the fills
    assert B.added_coverage([s], ["ring"])["ring"]["small"] == {"read": 3, "survived": 2}
    assert B.must_coverage([s], "ring", "small")["read"] == 2
    # An added word that changes no count leaves nothing behind.
    same = S.score_page(page, _ocr(["erdő mező tető"], ["4521"]), True, [ring], "Latin")
    assert same.added_counts is None and B.added_coverage([same], ["ring"]) == {}
