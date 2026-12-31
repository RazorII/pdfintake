"""ocr/textfix.py: the normalisers and the repairs (synthetic reads only)."""

from __future__ import annotations

import pytest

from fixtures import build
from pdfintake.errors import PackError
from pdfintake.ocr.textfix import NORMALIZERS, REPAIRS, apply_normalizers, compile_word_pattern, fix_sara_am, marks_from_same_line
from pdfintake.params import ValidationContext
from pdfintake.protocols import Normalizer, Repair
from pdfintake.types import Line, Word

DE_TABLE = {"ä": ["a", "á", "ä"], "Ä": ["A", "Á", "Ä"], "ß": ["ß", "B", "ss", "fs", "8"]}


def box(x: float, y: float, w: float = 600, h: float = 30):
    return build.quad(x, y, x + w, y + h)


def ln(text: str, b, conf: float = 0.9) -> Line:
    return Line(text, conf, b)


HU_OWN = "áéíóúőűÁÉÍÓÚŐŰ"           # letters Hungarian writes and German doesn't


def repair(lines, checker_lines, table=DE_TABLE, status="ok"):
    rep = REPAIRS[("diacritic_word", 1)]
    read = build.engine_read("rapidocr", role="checker", lines=checker_lines, status=status)
    ctx = ValidationContext(frozenset({"tesseract", "rapidocr"}), frozenset(), {}, frozenset(), "repairs[0].params")
    params = rep.PARAMS.validate({"source": "rapidocr", "table": table}, ctx)
    return rep.repair(list(lines), read, params)


DE_CONTEXT = ["und", "der", "die", "das", "für", "von", "ist", "nicht"]


def repair_v2(lines, checker_lines, *, page_languages, never=HU_OWN, languages=("de",), table=DE_TABLE,
              context=None):
    rep = REPAIRS[("diacritic_word", 2)]
    read = build.engine_read("rapidocr", role="checker", lines=checker_lines)
    ctx = ValidationContext(frozenset({"tesseract", "rapidocr"}), frozenset(), {}, frozenset(), "repairs[0].params")
    raw = {"source": "rapidocr", "table": table, "languages": list(languages)}
    if never is not None:
        raw["never"] = never
    if context is not None:
        raw["context"] = list(context)
    params = rep.PARAMS.validate(raw, ctx)
    return rep.repair(list(lines), read, params, languages=list(page_languages))


# --------------------------------------------------------------------------- normalisers

def test_registry_members_follow_the_protocols() -> None:
    assert set(NORMALIZERS) == {"nfc", "thai_sara_am"}
    for name, n in NORMALIZERS.items():
        assert isinstance(n, Normalizer) and n.name == name
    assert set(REPAIRS) == {("diacritic_word", 1), ("diacritic_word", 2), ("section_sign", 1), ("lost_marks", 1), ("dropped_accents", 1),
                            ("foreign_letters", 1)}
    for (name, version), r in REPAIRS.items():
        assert isinstance(r, Repair) and (r.name, r.version) == (name, version)


def test_sara_am_both_orders() -> None:
    assert fix_sara_am("จํากัด") == "จำกัด"                      # nikhahit, sara aa
    assert fix_sara_am("นํ้า") == "น้ำ"           # nikhahit, tone, sara aa
    assert fix_sara_am("น้ํา") == "น้ำ"           # tone, nikhahit, sara aa
    assert fix_sara_am("สำนักงาน ํ") == "สำนักงาน ํ"             # composed ำ and a lone nikhahit stay
    assert fix_sara_am("") == ""


def test_apply_normalizers_in_order_and_keeps_boxes() -> None:
    b = box(10, 10)
    lines = [Line("é จํา", 0.8, b, (Word("é", 0.8, b), Word("จํา", 0.7, b)))]
    out = apply_normalizers(["nfc", "thai_sara_am"], lines)
    assert out[0].text == "é จำ"
    assert [w.text for w in out[0].words] == ["é", "จำ"]
    assert out[0].box == b and out[0].conf == 0.8 and out[0].words[1].conf == 0.7
    assert apply_normalizers([], lines) == lines
    with pytest.raises(PackError) as err:
        apply_normalizers(["nfkd"], lines)
    assert err.value.code == "unknown_normalizer"


# --------------------------------------------------------------------------- diacritic_word

def test_diacritic_word_repairs() -> None:
    reader = [ln("Wir pflegen das Gewáchshaus auBerhalb der Saison", box(10, 10)),
              ln("Bäckerin Doe und Backerin Roe", box(10, 40)),
              ln("Hinweis gemáß Seite 4, Szőlőszemek", box(10, 70)),
              ln("a feltételeket megtalálja az oldalon", box(10, 100))]
    checker = [ln("Wir pflegen das Gewächshaus außerhalb der Saison", box(12, 12), 0.98),
               ln("Bäckerin Doe und Bäckerin Roe", box(12, 42), 0.98),
               ln("Hinweis gemäß Seite 4, Szölöszemek", build.quad(900, 72, 1500, 102), 0.98),   # another column
               ln("a feltételeket megtaláßa az oldalon", box(12, 102), 0.95)]
    out, counts = repair(reader, checker)
    assert "Gewächshaus" in out[0].text and "außerhalb" in out[0].text
    # a repeated word repairs a different occurrence each time: the right one claims its own partner
    assert out[1].text == "Bäckerin Doe und Bäckerin Roe"
    # a word on another row is not repaired
    assert "gemáß" in out[2].text
    # the checker's ß in a word of another language doesn't replace the reader's word
    assert "megtalálja" in out[3].text
    assert "Szőlőszemek" in out[2].text                     # the reader's own diacritics are untouched
    assert counts == {"fixed": 3, "unpartnered": 2}
    assert [o.box for o in out] == [r.box for r in reader]


def test_diacritic_word_repeated_word_fixed_at_both_places() -> None:
    reader = [ln("Doe Gártnerin und Roe Gártnerin", box(10, 10))]
    checker = [ln("Doe Gärtnerin und Roe Gärtnerin", box(10, 10))]
    out, counts = repair(reader, checker)
    assert out[0].text.count("Gärtnerin") == 2 and counts["fixed"] == 2


def test_diacritic_word_exact_match_claims_its_partner_first() -> None:
    # the correctly read occurrence takes the checker's one word, so the misread one stays
    reader = [ln("Backerin und Bäckerin", box(10, 10))]
    checker = [ln("Bäckerin", box(10, 10))]
    out, counts = repair(reader, checker)
    assert out[0].text == "Backerin und Bäckerin"
    assert counts == {"fixed": 0, "unpartnered": 0}


def test_diacritic_word_skips_a_word_with_an_extra_letter() -> None:
    reader = [ln("die Gaártnerin Doe", box(10, 10))]
    checker = [ln("die Gärtnerin Doe", box(10, 10))]
    out, counts = repair(reader, checker)
    assert out[0].text == "die Gaártnerin Doe"
    assert counts == {"fixed": 0, "unpartnered": 1}


def test_diacritic_word_rejects_hungarian_words_with_eszett() -> None:
    reader = [ln("az ügyfél megtalálja", box(10, 10))]
    checker = [ln("az ügyfél megtaláßa", box(10, 10))]
    out, counts = repair(reader, checker)
    assert out[0].text == "az ügyfél megtalálja" and counts["unpartnered"] == 1


def test_table_values_are_matched_literally() -> None:
    table = {"ä": [".*"]}
    pat = compile_word_pattern("bär", table)
    assert pat.fullmatch("b.*r") and pat.fullmatch("bär")
    assert not pat.fullmatch("bxyzr") and not pat.fullmatch("br")
    reader = [ln("eins bxyzr zwei b.*r", box(10, 10))]
    checker = [ln("bär", box(10, 10))]
    out, counts = repair(reader, checker, table=table)
    assert out[0].text == "eins bxyzr zwei bär" and counts["fixed"] == 1


def test_table_with_regex_metacharacters_everywhere() -> None:
    table = {"ä": ["(", "[a", "\\"], "+": ["?"]}
    pat = compile_word_pattern("ä+", table)
    assert pat.fullmatch("(?") and pat.fullmatch("[a+") and pat.fullmatch("\\?")
    assert not pat.fullmatch("a+")


def test_diacritic_word_needs_a_working_checker() -> None:
    reader = [ln("Gewáchshaus", box(10, 10))]
    out, counts = repair(reader, [], status="empty")
    assert out == reader and counts == {"fixed": 0, "unpartnered": 0}
    rep = REPAIRS[("diacritic_word", 1)]
    out, counts = rep.repair(reader, None, {"source": "rapidocr", "table": DE_TABLE})
    assert out == reader


def test_diacritic_word_keeps_words_aligned_or_drops_them() -> None:
    b = box(10, 10)
    aligned = build.line("das Gewáchshaus Doe", b, with_words=True)
    out, _ = repair([aligned], [ln("Gewächshaus", b)])
    assert [w.text for w in out[0].words] == ["das", "Gewächshaus", "Doe"]
    assert [w.box for w in out[0].words] == [w.box for w in aligned.words]
    unaligned = Line("das Gewáchshaus Doe", 0.9, b, (Word("dasGewáchshaus", 0.9, b),))
    out, _ = repair([unaligned], [ln("Gewächshaus", b)])
    assert out[0].text == "das Gewächshaus Doe" and out[0].words == ()


# --------------------------------------------------------------------------- diacritic_word v2

# A Hungarian page in small print: the checker reads á as ä in Hungarian words, and German words
# the reader wrote with Hungarian letters sit beside them.
HU_READER = [ln("Doe a pályája mellett, az apály idején", box(10, 10)),
             ln("Gártnerin Jane Doe, gemáB Plan", box(10, 40))]
HU_CHECKER = [ln("Doe a pälyája mellett, az apäly idején", box(12, 12)),
              ln("Gärtnerin Jane Doe, gemäß Plan", box(12, 42))]


def test_v2_repairs_german_words_on_a_page_detected_as_german_too() -> None:
    out, counts = repair_v2(HU_READER, HU_CHECKER, page_languages=["hu", "de"])
    assert out[1].text == "Gärtnerin Jane Doe, gemäß Plan"
    # pälyája holds á, a letter German never writes, so it's refused; apäly holds no such letter
    # and is taken: what's left of the risk on a bilingual page in small print
    assert "pályája" in out[0].text and "apäly" in out[0].text
    assert counts == {"fixed": 3, "unpartnered": 0, "refused": 1}


def test_v2_leaves_a_page_detected_as_one_language_alone() -> None:
    for page_languages in (["hu"], [], ["en"]):
        out, counts = repair_v2(HU_READER, HU_CHECKER, page_languages=page_languages)
        assert [o.text for o in out] == [r.text for r in HU_READER]
        assert counts == {"fixed": 0, "unpartnered": 0, "refused": 0}


def test_v2_without_never_letters_is_v1_on_its_pages() -> None:
    v2, c2 = repair_v2(HU_READER, HU_CHECKER, page_languages=["hu", "de"], never=None)
    v1, c1 = repair(HU_READER, HU_CHECKER)
    assert [o.text for o in v2] == [o.text for o in v1] and c2 == c1 and "refused" not in c2


def test_v2_takes_words_only_from_a_line_of_the_other_language() -> None:
    reader = [ln("Doe a pályája mellett, az apály idején", box(10, 10)),
              ln("Die Gártnerin Jane Doe ist gemáB Plan", box(10, 40)),
              ln("Gártnerin", box(10, 70))]
    checker = [ln("Doe a pälyája mellett, az apäly idején", box(12, 12)),
               ln("Die Gärtnerin Jane Doe ist gemäß Plan", box(12, 42)),
               ln("Gärtnerin", box(12, 72))]
    out, counts = repair_v2(reader, checker, page_languages=["hu", "de"], context=DE_CONTEXT)
    assert out[0].text == reader[0].text                    # a Hungarian line: apäly isn't taken
    assert out[1].text == "Die Gärtnerin Jane Doe ist gemäß Plan"
    assert out[2].text == "Gártnerin"                  # a line of one word has no context: left as read
    assert counts == {"fixed": 2, "unpartnered": 0, "refused": 0, "no_context": 3}
    # context words match ignoring case; off the page's languages nothing counts at all
    upper = [ln("DIE Gärtnerin", box(12, 42))]
    out, counts = repair_v2([ln("DIE Gártnerin", box(10, 40))], upper, page_languages=["de"], context=["die"])
    assert out[0].text == "DIE Gärtnerin" and counts["fixed"] == 1
    out, counts = repair_v2(reader, checker, page_languages=["hu"], context=DE_CONTEXT)
    assert counts == {"fixed": 0, "unpartnered": 0, "refused": 0, "no_context": 0}


def test_v2_params() -> None:
    rep = REPAIRS[("diacritic_word", 2)]
    ctx = ValidationContext(frozenset({"rapidocr"}), frozenset(), {}, frozenset(), "repairs[0].params")
    ok = {"source": "rapidocr", "table": DE_TABLE, "languages": ["de"], "never": HU_OWN}
    assert rep.PARAMS.validate(ok, ctx)["never"] == HU_OWN
    assert rep.PARAMS.validate({k: v for k, v in ok.items() if k != "never"}, ctx)["never"] == ""
    assert rep.PARAMS.validate({**ok, "context": ["und", "Die"]}, ctx)["context"] == ["und", "Die"]
    for bad in ({**ok, "languages": []}, {**ok, "languages": ["DE"]}, {**ok, "languages": ["de", "de"]},
                {k: v for k, v in ok.items() if k != "languages"}, {**ok, "never": "a.*"}, {**ok, "never": "a b"},
                {**ok, "never": "1"}, {**ok, "never": "á" * 41}, {**ok, "context": []}, {**ok, "context": ["a b"]},
                {**ok, "context": ["1"]}, {**ok, "context": ["und", "und"]}, {**ok, "context": [f"w{'a' * i}" for i in range(65)]}):
        with pytest.raises(PackError):
            rep.PARAMS.validate(bad, ctx)


def test_diacritic_word_params() -> None:
    rep = REPAIRS[("diacritic_word", 1)]
    ctx = ValidationContext(frozenset({"rapidocr"}), frozenset(), {}, frozenset(), "repairs[0].params")
    with pytest.raises(PackError):
        rep.PARAMS.validate({"source": "nobody", "table": DE_TABLE}, ctx)
    with pytest.raises(PackError):
        rep.PARAMS.validate({"source": "rapidocr", "table": {"ab": ["x"]}}, ctx)
    with pytest.raises(PackError):
        rep.PARAMS.validate({"source": "rapidocr"}, ctx)


# --------------------------------------------------------------------------- lost_marks

@pytest.mark.parametrize(("text", "other", "want"), [
    ("Er sagte Hallo zu ihr", "Er sagte „Hallo zu ihr", "Er sagte „Hallo zu ihr"),
    ("Er sagte ,Hallo zu ihr", "Er sagte ‚Hallo zu ihr", "Er sagte ‚Hallo zu ihr"),
    ("siehe (Haus)", "siehe („Haus)", "siehe („Haus)"),
    ("Hola amigo", "¡Hola amigo", "¡Hola amigo"),
    ("iHola amigo!", "¡Hola amigo!", "¡Hola amigo!"),               # what a model without ¡ writes
    ("!Hola amigo!", "¡Hola amigo!", "¡Hola amigo!"),
    ("HAUPTSTRASSE 4", "HAUPTSTRAẞE 4", "HAUPTSTRAẞE 4"),
    ("„Hallo Welt", "„Hallo Welt", "„Hallo Welt"),                  # there already
    ("Hallo Welt", "Hallo Wolt", "Hallo Welt"),                     # nothing but marks comes over
    ("Hallo Welt", "„Wetter heute", "Hallo Welt"),                  # another word
    ("iPhone neu", "iPhone neu", "iPhone neu"),
    ("das Haus das Haus", "das Haus das „Haus", "das Haus das „Haus"),
    ("", "„Hallo", ""),
    ("—iOh, señor! -exclamo la dama. iQue", "—¡Oh, señor! —exclamó la dama. ¡Qué", "—¡Oh, señor! -exclamo la dama. ¡Que"),
    ("«iHola!», dijo", "«¡Hola!», dijo", "«¡Hola!», dijo"),
    ("Ay de mí!Cuánto he", "¡Ay de mí! ¡Cuánto he", "¡Ay de mí! ¡Cuánto he"),          # the space was lost too
    ("iIncreible! iEso no!", "¡Increíble! ¡Eso no!", "¡Increible! ¡Eso no!"),             # the accents stay ours
    ("Y gritó: Viva!", "Y gritó: ¡ Viva!", "Y gritó: ¡Viva!"),
    (";Ay de mi!", "¡Ay de mi!", "¡Ay de mi!"),
    ("lmposible!", "¡Imposible!", "¡lmposible!"),
    ('sagte: "Hallo', "sagte: „Hallo", "sagte: „Hallo"),
    ("er kam,sagte Hallo", "er kam, sagte „Hallo", "er kam,sagte „Hallo"),
    ("Preis 12 Euro", "Preis „12 Euro", "Preis „12 Euro"),
    ("Ali viene", "¡Viene", "Ali viene"[:4] + "¡viene"),
    ("Skin · Oil ·", "Skin • Oil •", "Skin • Oil •"),
    ("Skin · Oil", "Skin • Oil •", "Skin · Oil"),                                         # not the same count: left alone
    ("kW·h · 3·4", "kW•h • 3•4", "kW·h • 3·4"),                                           # only a dot standing alone
    ("a · b", "a · b", "a · b"),
])
def test_marks_from_same_line(text: str, other: str, want: str) -> None:
    assert marks_from_same_line(text, other) == want


def marks(line: str, source: str | None, *, at: float = 10, status: str = "ok"):
    rep = REPAIRS[("lost_marks", 1)]
    ctx = ValidationContext(frozenset({"tesseract", "rapidocr"}), frozenset(), {}, frozenset(), "repairs[0].params")
    params = rep.PARAMS.validate({"source": "rapidocr"}, ctx)
    read = None if source is None else build.engine_read(
        "rapidocr", role="checker", lines=[ln(source, box(at, 10, 12 * len(source)))], status=status)
    out, counts = rep.repair([ln(line, box(10, 10, 12 * len(line)))], read, params, languages=["de"])
    return out[0].text, counts["fixed"], counts["unpartnered"]


def test_lost_marks_come_back_from_the_other_reader() -> None:
    assert marks("Er sagte Hallo zu ihr", "Er sagte „Hallo zu ihr") == ("Er sagte „Hallo zu ihr", 1, 0)
    assert marks("Er sagte , Hallo zu ihr", "Er sagte „Hallo zu ihr") == ("Er sagte „Hallo zu ihr", 1, 0)
    assert marks("Er sagte „Hallo zu ihr", "Er sagte „Hallo zu ihr") == ("Er sagte „Hallo zu ihr", 0, 0)


def test_lost_marks_need_the_same_word_in_the_same_place() -> None:
    assert marks("Er sagte Hallo zu ihr", "Er sagte „Wetter zu ihr") == ("Er sagte Hallo zu ihr", 0, 1)
    assert marks("Er sagte Hallo zu ihr", "Er sagte „Hallo zu ihr", at=900) == ("Er sagte Hallo zu ihr", 0, 1)
    assert marks("Er sagte Hallo zu ihr", None) == ("Er sagte Hallo zu ihr", 0, 0)
    assert marks("Er sagte Hallo zu ihr", "Er sagte „Hallo zu ihr", status="failed") == ("Er sagte Hallo zu ihr", 0, 0)


def test_lost_marks_keep_the_other_words_boxes() -> None:
    b = box(10, 10, 300)
    words = tuple(Word(t, 0.9, box(x, 10, 40)) for t, x in (("sagte", 60), (",", 170), ("Hallo", 200)))
    src = build.engine_read("rapidocr", role="checker", lines=[ln("sagte „Hallo", b)])
    out, _ = REPAIRS[("lost_marks", 1)].repair([Line("sagte , Hallo", 0.9, b, words)], src, {"source": "rapidocr"})
    assert [w.text for w in out[0].words] == ["sagte", "„Hallo"]
    assert [w.box for w in out[0].words] == [words[0].box, words[2].box]


# --------------------------------------------------------------------------- section_sign

def signs(line: str, source: str | None, *, at: float = 10, status: str = "ok"):
    rep = REPAIRS[("section_sign", 1)]
    ctx = ValidationContext(frozenset({"tesseract", "rapidocr"}), frozenset(), {}, frozenset(), "repairs[0].params")
    params = rep.PARAMS.validate({"source": "rapidocr"}, ctx)
    read = None if source is None else build.engine_read(
        "rapidocr", role="checker", lines=[ln(source, box(at, 10, 12 * len(source)))], status=status)
    out, counts = rep.repair([ln(line, box(10, 10, 12 * len(line)))], read, params, languages=["de"])
    return out[0].text, counts["fixed"], counts["unpartnered"]


@pytest.mark.parametrize(("line", "source", "want"), [
    ("nach 8 28 des Gesetzes", "nach § 28 des Gesetzes", "nach § 28 des Gesetzes"),
    ("nach $ 28 des Gesetzes", "nach § 28 des Gesetzes", "nach § 28 des Gesetzes"),
    ("nach & 28 des Gesetzes", "nach § 28 des Gesetzes", "nach § 28 des Gesetzes"),
    ("nach $S 28 des Gesetzes", "nach § 28 des Gesetzes", "nach § 28 des Gesetzes"),
    ("nach 88 38 und 39", "nach §§ 38 und 39", "nach §§ 38 und 39"),
    ("nach 88 38 und 39", "nach § § 38 und 39", "nach §§ 38 und 39"),              # the source wrote them apart
    ("siehe (88 38a) und", "siehe (§ §38a) und", "siehe (§§ 38a) und"),
    ("nach 828 des Gesetzes", "nach §28 des Gesetzes", "nach §28 des Gesetzes"),
    ("nach 828 des Gesetzes", "nach § 28 des Gesetzes", "nach §28 des Gesetzes"),
    ("nach 8 28 des Gesetzes", "nach §28 des Gesetzes", "nach § 28 des Gesetzes"),
    ("siehe (8 7) und", "siehe (§ 7) und", "siehe (§ 7) und"),
    ("enligt 4 8 lagen", "enligt 4 § lagen", "enligt 4 § lagen"),
    ("enligt 4$ lagen", "enligt 4§ lagen", "enligt 4§ lagen"),
])
def test_section_sign_comes_back_from_the_other_reader(line: str, source: str, want: str) -> None:
    assert signs(line, source) == (want, 1, 0)


@pytest.mark.parametrize(("line", "source"), [
    ("nach 8 28 des Gesetzes", "nach § 31 der Ordnung"),          # nothing beside it agrees
    ("Preis 8 Euro 28", "des § Rechts"),                          # another text
    ("nach 7 28 des Gesetzes", "nach § 28 des Gesetzes"),         # not a form the models write
    ("des 8 Rechts", "des § Rechts"),                             # no number beside it
    ("nach 838 des Gesetzes", "nach §28 des Gesetzes"),           # the numbers differ
])
def test_section_sign_needs_agreement(line: str, source: str) -> None:
    assert signs(line, source) == (line, 0, 1)


def test_section_sign_leaves_the_rest_alone() -> None:
    assert signs("nach § 28 des Gesetzes", "nach § 28 des Gesetzes") == ("nach § 28 des Gesetzes", 0, 0)
    assert signs("nach 8 28 Euro", "nach 8 28 Euro") == ("nach 8 28 Euro", 0, 0)          # the source has no sign
    assert signs("nach 8 28 des", None) == ("nach 8 28 des", 0, 0)
    assert signs("nach 8 28 des", "nach § 28 des", status="failed") == ("nach 8 28 des", 0, 0)
    assert signs("nach 8 28 des", "nach § 28 des", at=900) == ("nach 8 28 des", 0, 1)     # elsewhere on the row


def test_section_sign_takes_the_right_one_of_two() -> None:
    assert signs("8 Euro nach 8 8 und 8 Tage", "8 Euro nach § 8 und 8 Tage")[0] == "8 Euro nach § 8 und 8 Tage"
    assert signs("nach 8 4 und 8 4", "nach § 4 und § 4") == ("nach § 4 und § 4", 2, 0)


def test_section_sign_keeps_word_boxes() -> None:
    b = box(10, 10, 300)
    words = tuple(Word(t, 0.9, box(x, 10, 40)) for t, x in (("nach", 60), ("8", 175), ("28", 260)))
    src = build.engine_read("rapidocr", role="checker", lines=[ln("nach § 28", b)])
    out, _ = REPAIRS[("section_sign", 1)].repair([Line("nach 8 28", 0.9, b, words)], src, {"source": "rapidocr"})
    assert [w.text for w in out[0].words] == ["nach", "§", "28"]
    assert [w.box for w in out[0].words] == [w.box for w in words]


def own_letters(line: str, languages: list[str]) -> tuple[str, int]:
    rep = REPAIRS[("foreign_letters", 1)]
    ctx = ValidationContext(frozenset({"rapidocr"}), frozenset(), {}, frozenset(), "repairs[0].params")
    raw = {"table": {"ő": ["õ", "ô"], "ű": ["û", "ũ"], "Ő": ["Õ", "Ô"], "Ű": ["Û", "Ũ"]},
           "languages": ["hu", "de", "en"], "own": "áéíóöúüÁÉÍÓÖÚÜäßÄ", "names": "õÕ"}
    out, counts = rep.repair([ln(line, box(10, 10, 12 * len(line)))], None, rep.PARAMS.validate(raw, ctx),
                             languages=languages)
    return out[0].text, counts["fixed"]


@pytest.mark.parametrize(("line", "want", "fixed"), [
    ("mérõállás, tûz.", "mérőállás, tűz.", 2),
    ("BEJELENTÔ Bejelentõ", "BEJELENTŐ Bejelentő", 2),
    ("Côte d'Azur, Rhône", "Côte d'Azur, Rhône", 0),        # a name keeps ô
    ("crêpe, São, garçon", "crêpe, São, garçon", 0),        # another accent: a foreign word
    ("août", "aoűt", 1),                                    # the price: its only accent is one of the forms
    ("a mérőállás", "a mérőállás", 0),
])
def test_foreign_letters_become_the_languages_own(line: str, want: str, fixed: int) -> None:
    assert own_letters(line, ["hu"]) == (want, fixed)


def test_foreign_letters_only_where_every_language_lacks_them() -> None:
    assert own_letters("a mérõállás", ["hu", "de"]) == ("a mérőállás", 1)
    assert own_letters("a mérõállás", ["hu", "pt"]) == ("a mérõállás", 0)
    assert own_letters("a mérõállás", []) == ("a mérõállás", 0)
