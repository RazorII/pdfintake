"""kit/corpus.py and ``kit init`` / ``kit corpus``: texts pinned by revision and hash, drift caught.

The network is never touched: ``corpus._http_get`` is replaced by ``FakeWeb``, which answers with
made-up bytes. ``kit init`` runs on a copy of the fixture packs (tests/fixtures/packs).
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import re
import shutil
from pathlib import Path

import pytest

from pdfintake.errors import IntegrityError, PackError, PdfIntakeError, UsageError
from pdfintake.kit import cli
from pdfintake.kit import corpus as C
from pdfintake.langpacks import manifest as M
from test_kit_render import (
    FONT2_URL,
    FONT_URL,
    PROOFREADER,
    THAI_FONT_URL,
    WIKITEXT,
    FakeWeb,
    ScanWeb,
    fake_pack,
    latin_font,
    latin_font2,
    scan_pdf,
    scan_raw,
    scan_web,
    thai_font,
)

FIXTURE_PACKS = Path(__file__).resolve().parent / "fixtures" / "packs"
PACKS = Path(__file__).resolve().parent.parent / "packs"
# The draft of `kit init es` with a made-up model, its requires_core set to 0.0.0, hashed before a pack could
# have several languages.
ES_DRAFT = "d8bfe2802929096a7e437dbbec873b5b932804b3c9ecb7084059299efbc58a05"


def test_wikitext_to_plain_keeps_only_words():
    plain = C.wikitext_to_plain(WIKITEXT + "<!-- hidden -->\n{| class=x\n| cell\n|}\n[[File:A.png|thumb|a [[b|caption]]]]\n"
                                "[https://example.com/a external label]\n")
    assert plain.startswith("Example is a made-up article.")
    for gone in ("Infobox", "A note", "Category", "hidden", "cell", "caption", "thumb", "<ref", "'''", "=="):
        assert gone not in plain
    assert "History" in plain and "external label" in plain
    assert C.wikitext_to_plain(WIKITEXT) == C.wikitext_to_plain(WIKITEXT)


def test_wikitext_keeps_the_space_between_a_number_and_its_unit():
    # Spanish Wikipedia writes the space as {{esd}}; dropping it drew "99,97°C" and "1atm" (kit trial es).
    raw = "El punto de ebullición de la muestra es de 99,97{{esd}}°C (373,12{{esd}}K) a 1{{esd}}atm.\n"
    assert C.wikitext_to_plain(raw) == "El punto de ebullición de la muestra es de 99,97 °C (373,12 K) a 1 atm."


def test_wikitext_keeps_numbers_dates_and_units_held_in_templates():
    raw = ("The example mill opened in {{date|March 1907}}, {{circa|1850}} by one count, and ran {{convert|3.5|km}} "
           "of belts at {{convert|40|C|F}}; it made {{formatnum:12500}} loaves a day, 5{{endash}}10 kg each, "
           "{{nowrap|[[Example unit|12 units]] apiece}}.{{citation needed|date=May 2026}}<ref>{{cite web|title=A note}}</ref>\n"
           "{{Infobox mill|length={{convert|3|km}}|year=1907}}\n"
           "Its rating is {{val|1.5|u=kW}}, never {{val|5.1|e=-10|u=Pa}}, in the {{lang|la|exemplum}} style.\n")
    assert C.wikitext_to_plain(raw) == (
        "The example mill opened in March 1907, c. 1850 by one count, and ran 3.5 km of belts at 40 °C; "
        "it made 12500 loaves a day, 5–10 kg each, 12 units apiece.\n"
        "Its rating is 1.5 kW, never , in the style.")
    assert C.wikitext_to_plain(raw) == C.wikitext_to_plain(raw)


@pytest.mark.parametrize("raw, want", [
    ("del {{siglo|XXI||s}} y del {{siglo|V|a|s}}, en el {{siglo|XX}}. {{Siglo|XIX||S}}",
     "del siglo XXI y del siglo V a. C., en el XX. Siglo XIX"),
    ("au {{s-|XIV}}, au {{-s-|V}}, en 1223 {{av JC}}, en {{date-|août 2018}}",
     "au XIVe siècle, au Ve siècle av. J.-C., en 1223 av. J.-C., en août 2018"),
    ("no {{séc|XVII}} e no {{-séc|III}}, em 204-{{AC|203|X}}, {{fmtn|332900}} vezes",
     "no século XVII e no século III a.C., em 204-203 a.C., 332900 vezes"),
    ("{{szám|0|C}} és {{unité|5000|tonnes}}, {{nombre|5.5|milliards}}, {{tmp|100|°C}}, {{chem|H|2|O}}",
     "0 °C és 5000 tonnes, 5.5 milliards, 100 °C, H2O"),
    ("L{{'}}esempio misura {{M|5777|u=K}} e {{Tutto attaccato|1 360 km}}, {{Citation|une phrase}} {{incise|en passant}}",
     "L'esempio misura 5777 K e 1 360 km, « une phrase » — en passant —"),
], ids=["es", "fr", "pt", "units", "it-fr"])
def test_wikitext_reads_dates_eras_and_values(raw: str, want: str):
    assert C.wikitext_to_plain(raw + "\n") == want


@pytest.mark.parametrize("raw, want", [
    # A unit's power is written against its unit, as the wiki's text reads without its <sup> tags.
    ("La masse molaire vaut {{Unité|18,5|g||mol|-1}}, la cuve tient {{unité|60|m|3}} et la plaque "
     "{{unité|7|m|2|s|-1}}; la masse volumique est de {{unité|1500 kg m -3}} ou {{Unité|8,5 J mol-1 K-1}}.",
     "La masse molaire vaut 18,5 g mol−1, la cuve tient 60 m3 et la plaque 7 m2 s−1; "
     "la masse volumique est de 1500 kg m−3 ou 8,5 J mol−1 K−1."),
    # A power of ten has no plain-text form ("2 e30" would read as the number 2, "×1030" as 1030): dropped.
    ("Une masse de {{unité|2 e30|kg}}, {{unité|4|e=5|m}}, {{unité|1 e14 m −3}} et {{unité|e38 réactions}}.",
     "Une masse de , , et ."),
    ("A lake of {{convert|380|e9m3}} and {{convert|1.5|e9km3|e6mi3}}, {{convert|50|au|e9km}} away.",
     "A lake of and , 50 au away."),
    ("Il Sole emette {{Converti|3,8e26|J|YJ}} e {{converti|40|K|C}}.", "Il Sole emette e 40 K."),
    ("Évi {{szám|2e6|tonna}} és {{szám|170|millió|tonnát}}.", "Évi és 170 millió tonnát."),
    # Range ends and the words the wiki shows between them.
    ("De {{unité|0|–=11|km}}, de {{unité|40|et=80|millions}}, de {{unité|5|à=7|km|2}}.",
     "De 0–11 km, de 40 et 80 millions, de 5 à 7 km2."),
    # {{=}} is an equals sign inside another template's argument.
    ("Its albedo is {{nowrap|0.3 {{=}} 0.3}} and {{nowrap|''E'' {{=}} ''mc''<sup>2</sup>}}; {{=}}.",
     "Its albedo is 0.3 = 0.3 and E = mc2; =."),
], ids=["unit-powers", "powers-of-ten-fr", "powers-of-ten-en", "powers-of-ten-it", "hu", "unite-ranges", "equals"])
def test_wikitext_writes_powers_ranges_and_equals_like_the_wiki(raw: str, want: str):
    assert C.wikitext_to_plain(raw + "\n") == want


@pytest.mark.parametrize("lang, raw, want", [
    ("en", "A ratio of {{val|0.52|–|0.54|u=°}}, {{val|5|–|30|u=%}}, {{val|10|-|20|u=K}}, {{val|1|to|2|u=m}}, "
           "{{val|3|x|4|u=m}}, {{val|1.5|u=%}} and {{val|100|u=°C}}.",
     "A ratio of 0.52°–0.54°, 5%–30%, 10–20 K, 1 to 2 m, 3 m × 4 m, 1.5% and 100 °C."),
    ("it", "Tra {{M|22|and|26|ul=°C}}, {{M|180|to|275|u=°C}}, {{M|5|-|7|u=%}} e {{val|1|to|2|u=g}}.",
     "Tra 22 e 26 °C, 180 fino a 275 °C, 5%-7% e 1 fino a 2 g."),
    ("pt", "De {{val|1|-|2|u=km}} e {{val|3|to|4|u=g}}.", "De 1–2 km e 3 a 4 g."),
    ("", "A range of {{val|10|-|20|u=K}} and {{val|1|to|2|u=m}}.", "A range of 10-20 K and 1 to 2 m."),
], ids=["en", "it", "pt", "other"])
def test_wikitext_reads_val_ranges_in_the_wikis_words(lang: str, raw: str, want: str):
    assert C.wikitext_to_plain(raw + "\n", lang) == want


def test_page_truth_keeps_whole_numbers_and_closes_brackets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # The truth used to drop every word without a letter: "ponad 300 piekarń" lost its number (kit trial
    # pl) and "(sống vào năm 23 đến 79)" its years and closing bracket (kit trial vi).
    from pdfintake.kit import render as R
    from test_kit_render import font_files, latin_font2

    raw = ("The example town had over 300 [[bakery|bakeries]] and 12 mills.\n"
           "The example writer (who lived from 23 to 79) and the example astronomer (about 150) wrote on it.\n"
           "The example dough holds some salt (0,5 %) and a gap ({{lang|la|exemplum}}) in it.\n")
    monkeypatch.setattr(C, "_http_get", FakeWeb(wikitext=raw))
    c = C.Corpus("test-v1", tuple(C.pin_wikipedia("en", ["Q1"])), (), {"prose": 1, "form": 1})
    fonts = font_files(tmp_path)
    (tmp_path / "ExampleSerif-Regular.ttf").write_bytes(latin_font2())
    pages = R.render_pages(c, [*fonts, tmp_path / "ExampleSerif-Regular.ttf"], tmp_path / "pages",
                           cache=tmp_path / "texts", scripts=["Latin"])
    prose = next(p for p in pages if p.id == "prose-0-clean").truth
    for number in ("300", "12", "23", "79)", "150)", "(0,5", "%)"):
        assert number in prose.split()
    assert prose.count("(") == prose.count(")") == 3          # the empty "()" a dropped template leaves is left out
    form = next(p for p in pages if p.id == "form-0-clean").truth
    labels = [part for line in form.splitlines() for part in line.split(":")[0].split()]
    assert labels and all(any(ch.isalpha() for ch in w) for w in labels)    # a form label is a word, never a number


def test_pin_wikipedia_pins_revision_and_hash(monkeypatch: pytest.MonkeyPatch):
    web = FakeWeb(revid=777)
    monkeypatch.setattr(C, "_http_get", web)
    (t,) = C.pin_wikipedia("es", ["Q1"])
    assert t.source == "wikipedia" and t.lang == "es" and t.revid == 777 and t.title == "Example Q1"
    assert t.url == "https://es.wikipedia.org/w/index.php?oldid=777&action=raw"
    assert t.sha256 == hashlib.sha256(WIKITEXT.encode()).hexdigest() and t.licence == "CC-BY-SA-4.0"
    with pytest.raises(UsageError):
        C.pin_wikipedia("es", ["283"])
    with pytest.raises(UsageError):
        C.pin_wikipedia("Spanish", ["Q1"])


def test_fetch_text_detects_drift_and_uses_its_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(C, "_http_get", FakeWeb())
    (t,) = C.pin_wikipedia("en", ["Q1"])
    assert "made-up article" in C.fetch_text(t, cache=tmp_path)
    assert (tmp_path / f"{t.sha256}.txt").is_file()
    drifted = FakeWeb(wikitext=WIKITEXT + "an edit")
    monkeypatch.setattr(C, "_http_get", drifted)
    assert "made-up article" in C.fetch_text(t, cache=tmp_path)        # the cached revision, no download
    assert drifted.calls == []
    with pytest.raises(IntegrityError, match="corpus.json pins"):
        C.fetch_text(t)


def test_corpus_json_is_checked_strictly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(C, "_http_get", FakeWeb({FONT_URL: latin_font()}))
    c = C.Corpus("public-v1", tuple(C.pin_wikipedia("en", ["Q1"])), (C.pin_font(FONT_URL),), dict(C.DEFAULT_PAGES))
    C.save(c, tmp_path / "corpus.json")
    again = C.load(tmp_path / "corpus.json")
    assert again == c and C.corpus_digest(again) == C.corpus_digest(c)
    assert C.corpus_ref(c) == f"public-v1@{C.corpus_digest(c)}"
    other = C.Corpus("public-v1", c.texts, c.fonts, {**c.pages, "prose": 9})
    assert C.corpus_digest(other) != C.corpus_digest(c)
    data = C.to_json(c)
    data["texts"][0]["licence"] = "CC-BY-ND-4.0"
    data["fonts"][0]["url"] = "https://example.com/font.ttf"
    data["pages"]["poster"] = 1
    with pytest.raises(PackError) as exc:
        C.from_json(data)
    text = " ".join(exc.value.detail["problems"])
    assert "licence" in text and "fonts[0].url" in text and "$.pages" in text


def test_only_allowed_licences_and_font_hosts(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(C, "_http_get", FakeWeb())
    with pytest.raises(UsageError, match="isn't one the kit allows"):
        C.pin_url("https://example.com/a.txt", lang="en", title="A", licence="all-rights-reserved")
    with pytest.raises(UsageError, match="allowed font source"):
        C.pin_font("https://example.com/Font-Regular.ttf")


def _packs(tmp: Path) -> Path:
    dest = tmp / "packs"
    shutil.copytree(FIXTURE_PACKS, dest)
    return dest


def test_kit_init_writes_a_draft_the_loader_accepts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    (packs / "en" / "NOTICE-tessdata").write_text("Example notice.\n", encoding="utf-8")
    model = b"made-up tessdata model bytes"
    url = cli.TESSDATA_URL.format(commit=cli.TESSDATA_BEST_COMMIT, name="spa")
    monkeypatch.setattr(C, "_http_get", FakeWeb({url: model}))
    code = cli.main(["kit", "init", "es", "--script", "Latin", "--packs", str(packs), "--json",
                     "--must-survive", "acute=áéíóúñ:word:0.9"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["ok"], out
    draft = json.loads((packs / "es" / "manifest.draft.json").read_text(encoding="utf-8"))
    assert draft["models"][0]["sha256"] == hashlib.sha256(model).hexdigest()
    assert draft["models"][0]["bytes"] == len(model) and draft["models"][0]["source"] == url
    assert draft["must_survive"] == [{"name": "acute", "chars": "áéíóúñ", "unit": "word", "floor": 0.9}]
    base = M.parse((packs / "en" / "manifest.json").read_bytes())
    assert M.check(draft, base=base) == []
    assert C.load(packs / "es" / "corpus.json").texts == ()
    assert (packs / "es" / "NOTICE-tessdata").is_file()
    assert cli.main(["kit", "init", "es", "--script", "Latin", "--packs", str(packs)]) == 2


def test_kit_init_stops_with_6_when_tesseract_has_no_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb())
    code = cli.main(["kit", "init", "xx", "--script", "Latin", "--iso639-3", "xxx", "--title", "Example",
                     "--packs", str(packs)])
    out = json.loads(capsys.readouterr().out)
    assert code == 6 and out["error"]["code"] == "kit_no_model"
    assert not (packs / "xx").exists()
    assert cli.main(["kit", "init", "zz", "--script", "Latin", "--packs", str(packs)]) == 2


def test_kit_corpus_pins_into_corpus_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({FONT_URL: latin_font()}))
    code = cli.main(["kit", "corpus", "hu", "--packs", str(packs), "--wikipedia", "Q1,Q2", "--font", FONT_URL,
                     "--pages", "prose=2", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["texts"] == 2 and out["fonts"] == 1 and out["pages"]["prose"] == 2
    c = C.load(packs / "hu" / "corpus.json")
    assert [t.lang for t in c.texts] == ["hu", "hu"] and out["ref"] == C.corpus_ref(c)
    assert cli.main(["kit", "corpus", "hu", "--packs", str(packs), "--wikipedia", "Q1"]) == 0   # no duplicate
    assert len(C.load(packs / "hu" / "corpus.json").texts) == 2
    capsys.readouterr()
    assert cli.main(["kit", "corpus", "hu", "--packs", str(packs), "--url", "https://example.com/a.txt",
                     "--title", "A", "--licence", "proprietary"]) == 2


def test_url_texts_come_only_from_allowlisted_hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # `kit verify --rebench` fetches corpus texts in CI, so a text host is allowlisted like a model
    # host, and corpus.json with any other host fails the check before anything is fetched.
    allowed = "https://www.gutenberg.org/cache/epub/0/example.txt"
    web = FakeWeb({allowed: b"An example text in the public domain."})
    monkeypatch.setattr(C, "_http_get", web)
    t = C.pin_url(allowed, lang="en", title="Example", licence="public-domain")
    assert t.source == "url" and t.revid == 0
    for url in ("https://example.com/a.txt", "https://www.gutenberg.org.example.com/a.txt",
                "https://user@www.gutenberg.org/a.txt", "https://www.gutenberg.org:8443/a.txt"):
        with pytest.raises(UsageError, match="isn't on a host"):
            C.pin_url(url, lang="en", title="A", licence="public-domain")
        assert not C.text_host_allowed(url)
    assert web.calls == [allowed]
    for ok in ("https://en.wikisource.org/wiki/Example?action=raw", "https://eur-lex.europa.eu/example.txt"):
        assert C.text_host_allowed(ok)
    data = C.to_json(C.Corpus("public-v1", (t,), (), dict(C.DEFAULT_PAGES)))
    C.from_json(data)
    data["texts"][0]["url"] = "https://example.com/a.txt"
    with pytest.raises(PackError, match=r"texts\[0\]\.url: not a host"):
        C.from_json(data)
    (tmp_path / "corpus.json").write_text(json.dumps(data), encoding="utf-8")
    from pdfintake.kit import verify as V

    problems = V._check_manifest(tmp_path, {}, None)
    assert any("corpus:" in p and "not a host" in p for p in problems)


def test_kit_init_lists_each_vision_language_list_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]):
    from pdfintake.ocr import engines

    class Vision:
        def candidate_params(self, tag, script, assets):
            return [{"languages": ["es-ES", "en-US"], "language_correction": flag} for flag in (True, False)]

    real_get = engines.get
    monkeypatch.setattr(engines, "get", lambda name, *a, **k: Vision() if name == "vision" else real_get(name, *a, **k))
    packs = _packs(tmp_path)
    url = cli.TESSDATA_URL.format(commit=cli.TESSDATA_BEST_COMMIT, name="spa")
    monkeypatch.setattr(C, "_http_get", FakeWeb({url: b"made-up tessdata model bytes"}))
    assert cli.main(["kit", "init", "es", "--script", "Latin", "--packs", str(packs)]) == 0
    assert json.loads(capsys.readouterr().out)["vision_languages"] == [["es-ES", "en-US"]]


def test_a_corpus_text_never_redirects_off_the_allowlist(monkeypatch: pytest.MonkeyPatch):
    import urllib.request

    captured: dict = {}

    def capture(*handlers):
        captured["h"] = next(h for h in handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
        raise PackError("test_stop", "no network in tests")

    monkeypatch.setattr(urllib.request, "build_opener", capture)

    def redirect(url: str, new: str) -> None:
        with pytest.raises(PackError):
            C._http_get(url, cap=10)                          # the capture stops it before any request
        captured["fp"] = io.BytesIO()
        captured["h"].redirect_request(urllib.request.Request(url), captured["fp"], 302, "Found", {}, new)

    text = "https://www.gutenberg.org/cache/epub/0/example.txt"
    with pytest.raises(PackError, match="redirects off the corpus text hosts"):
        redirect(text, "https://mirror.example.com/example.txt")
    assert captured["fp"].closed                                 # a refused answer isn't left open
    with pytest.raises(PackError, match="redirects off https"):
        redirect(text, "http://www.gutenberg.org/files/0/example.txt")
    assert captured["fp"].closed
    redirect(text, "https://www.gutenberg.org/files/0/example.txt")
    font = "https://github.com/notofonts/latin-greek-cyrillic/releases/download/example-v1/ExampleSans-Regular.ttf"
    redirect(font, "https://objects.example.com/ExampleSans-Regular.ttf")   # fonts are checked by their pin


# --------------------------------------------------------------------------- packs for several languages

def _model_url(name: str) -> str:
    return cli.TESSDATA_URL.format(commit=cli.TESSDATA_BEST_COMMIT, name=name)


GMQ = ["kit", "init", "gmq", "--script", "Latin", "--languages", "nb,nn,da,sv", "--title", "Scandinavian"]


def test_bokmaal_comes_from_the_norwegian_wikipedia(monkeypatch: pytest.MonkeyPatch):
    web = FakeWeb(revid=777)
    monkeypatch.setattr(C, "_http_get", web)
    (t,) = C.pin_wikipedia("nb", ["Q1"])
    assert "sitefilter=nowiki" in web.calls[0] and all("nbwiki" not in u and "//nb." not in u for u in web.calls)
    assert web.calls[1].startswith("https://no.wikipedia.org/w/api.php")
    assert t.lang == "nb" and t.url == "https://no.wikipedia.org/w/index.php?oldid=777&action=raw"
    assert C.pin_wikipedia("nn", ["Q1"])[0].url.startswith("https://nn.wikipedia.org/")
    data = C.to_json(C.Corpus("public-v1", (t,), (), dict(C.DEFAULT_PAGES)))
    assert C.from_json(data).texts == (t,)
    data["texts"][0]["url"] = "https://nb.wikipedia.org/w/index.php?oldid=777&action=raw"
    with pytest.raises(PackError):
        C.from_json(data)


@pytest.mark.parametrize("pack", sorted(p.parent.name for p in PACKS.glob("*/corpus.json")))
def test_a_shipped_corpus_still_has_the_digest_its_bench_names(pack: str):
    """The digest is over the whole ``corpus.json``: a field added to every text would make every bench stale."""
    raw = json.loads((PACKS / pack / "manifest.json").read_text(encoding="utf-8"))
    assert C.corpus_ref(C.load(PACKS / pack / "corpus.json")) == raw["bench"]["corpus"]


def test_kit_init_drafts_a_pack_for_several_languages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({_model_url(n): f"made-up {n} model".encode() for n in ("nor", "dan", "swe")}))
    assert cli.main([*GMQ, "--iso639-3", "nor,dan,swe", "--packs", str(packs)]) == 0
    out = json.loads(capsys.readouterr().out)
    files = ["nor.traineddata", "dan.traineddata", "swe.traineddata"]
    assert [m["file"] for m in out["models"]] == files and "model" not in out
    draft = json.loads((packs / "gmq" / "manifest.draft.json").read_text(encoding="utf-8"))
    assert [m["file"] for m in draft["models"]] == files
    assert draft["title"] == "Scandinavian" and draft["languages"] == [
        {"tag": t, "iso639_3": i, "role": "primary"} for t, i in (("nb", "nor"), ("nn", "nor"), ("da", "dan"), ("sv", "swe"))]
    assert draft["detect"]["langid"] == {"codes": ["no", "nn", "da", "sv"], "close_group": ["nb"]}
    tess = next(u for u in draft["readers"]["default"]["engines"] if u["engine"] == "tesseract")
    assert tess["params"] == {"lang": "nor+dan+swe", "psm": 3} and tess["models"] == ["nor", "dan", "swe"]
    assert M.check(draft, base=M.parse((packs / "en" / "manifest.json").read_bytes())) == []
    # The models follow from the languages when they aren't named.
    first = (packs / "gmq" / "manifest.draft.json").read_bytes()
    assert cli.main([*GMQ, "--force", "--packs", str(packs)]) == 0
    assert (packs / "gmq" / "manifest.draft.json").read_bytes() == first


def test_kit_init_writes_no_draft_when_one_of_several_models_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                       capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({_model_url(n): b"made-up model" for n in ("nor", "dan")}))
    assert cli.main([*GMQ, "--packs", str(packs)]) == 6
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "kit_no_model"
    assert not (packs / "gmq").exists()


@pytest.mark.parametrize("extra, words", [
    (["--languages", "nb,nn,nb"], "each once"), (["--languages", "nb,nn,da,sv,is"], "up to 4"),
    (["--languages", "Danish,sv"], "two or three letters"), (["--iso639-3", "nor,dan"], "sv is read by Tesseract's swe"),
    (["--iso639-3", "nor,nor,dan,swe"], "each model once"), (["--languages", "da,is"], "doesn't know 'is'"),
    (["--languages", "nb,nn,da,fo", "--iso639-3", "nor,dan"], "one of its own for each language the kit doesn't know"),
    (["--languages", "da,fo,is", "--iso639-3", "dan,fao"], "doesn't know 'fo', 'is'"),
    (["--title", ""], "needs --title"), (["--languages", "", "--iso639-3", "nor,dan"], "with --languages"),
])
def test_kit_init_refuses_languages_it_cant_draft(extra: list[str], words: str, tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    web = FakeWeb()
    monkeypatch.setattr(C, "_http_get", web)
    assert cli.main([*GMQ, *extra, "--packs", str(packs)]) == 2
    assert words in json.loads(capsys.readouterr().out)["error"]["message"]
    assert web.calls == [] and not (packs / "gmq").exists()


def test_a_language_the_kit_doesnt_know_takes_the_model_at_its_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({_model_url(n): b"made-up model" for n in ("dan", "xxx")}))
    assert cli.main(["kit", "init", "gmq", "--script", "Latin", "--languages", "da,xx", "--iso639-3", "dan,xxx",
                     "--title", "Example", "--packs", str(packs)]) == 0
    draft = json.loads((packs / "gmq" / "manifest.draft.json").read_text(encoding="utf-8"))
    assert [(x["tag"], x["iso639_3"]) for x in draft["languages"]] == [("da", "dan"), ("xx", "xxx")]
    assert draft["detect"]["langid"] == {"codes": ["da", "xx"]}


@pytest.mark.parametrize("languages, models, read_by", [
    ("nb,nn,da,xx", "nor,dan,xxx", ["nor", "nor", "dan", "xxx"]),              # two languages share a model
    ("xx,nb,yy,nn", "nor,xxx,yyy", ["xxx", "nor", "yyy", "nor"]),
])
def test_unknown_languages_take_the_models_no_other_language_is_read_by(
        languages: str, models: str, read_by: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({_model_url(n): b"made-up model" for n in models.split(",")}))
    assert cli.main(["kit", "init", "gmq", "--script", "Latin", "--languages", languages, "--iso639-3", models,
                     "--title", "Example", "--packs", str(packs)]) == 0
    draft = json.loads((packs / "gmq" / "manifest.draft.json").read_text(encoding="utf-8"))
    assert [(x["tag"], x["iso639_3"]) for x in draft["languages"]] == list(zip(languages.split(","), read_by))
    assert [m["key"] for m in draft["models"]] == models.split(",")


def test_a_draft_for_one_language_is_written_as_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({_model_url("spa"): b"made-up tessdata model bytes"}))
    assert cli.main(["kit", "init", "es", "--script", "Latin", "--packs", str(packs)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model"]["file"] == "spa.traineddata" and "models" not in out
    raw = (packs / "es" / "manifest.draft.json").read_text(encoding="utf-8")
    raw, floors = re.subn(r'"requires_core": ">=[0-9.]+"', '"requires_core": ">=0.0.0"', raw)     # this core's version
    assert floors == 1 and hashlib.sha256(raw.encode("utf-8")).hexdigest() == ES_DRAFT


def test_kit_corpus_takes_one_language_at_a_time_and_keeps_the_manifests_order(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({_model_url(n): b"made-up model" for n in ("nor", "dan", "swe")}))
    assert cli.main([*GMQ, "--packs", str(packs)]) == 0
    corpus = ["kit", "corpus", "gmq", "--packs", str(packs)]
    for lang, items in (("sv", "Q2,Q1"), ("nb", "Q1,Q2"), ("da", "Q3")):
        assert cli.main([*corpus, "--lang", lang, "--wikipedia", items]) == 0
    texts = C.load(packs / "gmq" / "corpus.json").texts
    assert [t.lang for t in texts] == ["nb", "nb", "da", "sv", "sv"]
    assert [t.title for t in texts if t.lang == "sv"] == ["Example Q2", "Example Q1"]      # as they were added
    capsys.readouterr()
    assert cli.main([*corpus, "--lang", "no", "--wikipedia", "Q1"]) == 2
    said = json.loads(capsys.readouterr().out)["error"]["message"]
    assert "'no'" in said and "nb, nn, da, sv" in said


def test_kit_corpus_takes_no_text_in_a_secondary_language(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]):
    """``kit init`` names English as secondary in every draft for another script. Every language of a corpus
    gets bench pages, so an English text would turn a Thai pack's pages English."""
    packs = _packs(tmp_path)
    web = FakeWeb({_model_url("tha"): b"made-up tessdata model bytes"})
    monkeypatch.setattr(C, "_http_get", web)
    assert cli.main(["kit", "init", "th", "--script", "Thai", "--packs", str(packs)]) == 0
    raw = json.loads((packs / "th" / "manifest.draft.json").read_text(encoding="utf-8"))
    assert [(x["tag"], x["role"]) for x in raw["languages"]] == [("th", "primary"), ("en", "secondary")]
    corpus = ["kit", "corpus", "th", "--packs", str(packs), "--wikipedia", "Q1"]
    asked = len(web.calls)
    capsys.readouterr()
    assert cli.main([*corpus, "--lang", "en"]) == 2
    said = json.loads(capsys.readouterr().out)["error"]["message"]
    assert "'en'" in said and said.endswith("--lang takes one of th")
    assert len(web.calls) == asked and C.load(packs / "th" / "corpus.json").texts == ()
    assert cli.main(corpus) == 0
    assert [t.lang for t in C.load(packs / "th" / "corpus.json").texts] == ["th"]


def test_vision_is_asked_for_english_for_a_pack_of_several_languages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                     capsys: pytest.CaptureFixture[str]):
    from pdfintake.kit import bench as B
    from pdfintake.ocr import engines

    asked: list[str] = []

    class Vision:
        name, platforms = "vision", ("darwin-arm64",)

        def candidate_params(self, tag, script, assets):
            asked.append(tag)
            return []

    real_get = engines.get
    monkeypatch.setattr(engines, "get", lambda name, *a, **k: Vision() if name == "vision" else real_get(name, *a, **k))
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({_model_url(n): b"made-up" for n in ("nor", "dan", "swe", "spa")}))
    for argv, pack, tag in ((GMQ, "gmq", "en"), (["kit", "init", "es", "--script", "Latin"], "es", "es")):
        assert cli.main([*argv, "--packs", str(packs)]) == 0
        m, _raw, _path = B.load_manifest(packs, pack)
        B._options(m, "darwin-arm64", None)
        assert asked == [tag, tag], pack                       # kit init's own list, and the bench's candidates
        asked.clear()


# --------------------------------------------------------------------------- bilingual pages

BILINGUAL = {"lang": "de", "pages": 8, "letters": "äÄß", "floor": 0.3}


def _bilingual_json(*langs: str, **change: object) -> dict:
    """A corpus.json with one made-up text per language and the ``bilingual`` key; None takes a field out."""
    texts = tuple(C.CorpusText("wikipedia", lang, f"Example {i}", i + 1, C.wikipedia_raw_url(lang, i + 1), "ab" * 32,
                               C.WIKIPEDIA_LICENCE) for i, lang in enumerate(langs or ("hu", "de")))
    data = C.to_json(C.Corpus("test-v1", texts, (), dict(C.DEFAULT_PAGES)))
    return {**data, "bilingual": {k: v for k, v in {**BILINGUAL, **change}.items() if v is not None}}


def test_the_bilingual_key_is_read_and_written_as_it_stands(tmp_path: Path):
    data = _bilingual_json()
    c = C.from_json(data)
    assert c.bilingual == C.Bilingual("de", 8, "äÄß", 0.3) and C.to_json(c) == data
    C.save(c, tmp_path / "corpus.json")
    assert C.load(tmp_path / "corpus.json") == c
    figure_only = _bilingual_json(letters=None, floor=None)
    assert C.to_json(C.from_json(figure_only)) == figure_only
    del data["bilingual"]
    without = C.from_json(data)
    assert without.bilingual is None and "bilingual" not in C.to_json(without)
    assert C.corpus_digest(without) != C.corpus_digest(c)


@pytest.mark.parametrize("langs, change, said", [
    ((), {"kind": "prose"}, "nothing else"),
    ((), {"lang": None}, "needs lang and pages"),
    ((), {"lang": "German"}, ".lang: a two- or three-letter code"),
    ((), {"lang": "DE"}, "in lower case"),
    ((), {"pages": 7}, ".pages: a whole number from 8 to 50"),
    ((), {"pages": 51}, ".pages: a whole number from 8 to 50"),
    ((), {"pages": True}, ".pages: a whole number"),
    ((), {"letters": "äÄßä"}, "none of them twice"),
    ((), {"letters": ""}, ".letters: 1 to 40"),
    ((), {"letters": "ä1"}, "single letters"),
    ((), {"letters": "a\u0308"}, "one composed character (NFC)"),
    ((), {"letters": "\u212b"}, "one composed character (NFC)"),                 # the sign for angstrom, a letter too
    ((), {"letters": "".join(map(chr, range(0x100, 0x129)))}, ".letters: 1 to 40"),
    ((), {"letters": None}, "letters and floor go together"),
    ((), {"floor": None}, "letters and floor go together"),
    ((), {"floor": 0}, ".floor: a number above 0"),
    ((), {"floor": 1.01}, ".floor: a number above 0 and at most 1"),
    (("hu",), {}, "no text in de"),
    (("hu",), {"lang": "hu"}, "the pack's own language needs texts too"),
    (("hu", "de", "sv"), {}, "these are in hu, sv"),
])
def test_the_bilingual_key_is_checked_strictly(langs: tuple[str, ...], change: dict, said: str):
    with pytest.raises(PackError) as exc:
        C.from_json(_bilingual_json(*langs, **change))
    problems = exc.value.detail["problems"]
    assert len(problems) == 1 and said in problems[0]


def test_kit_corpus_asks_for_bilingual_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                             capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    web = FakeWeb({FONT_URL: latin_font()})
    monkeypatch.setattr(C, "_http_get", web)
    corpus = ["kit", "corpus", "hu", "--packs", str(packs)]
    cfile = packs / "hu" / "corpus.json"

    def run(*argv: str) -> tuple[int, dict]:
        code = cli.main([*corpus, *argv])
        return code, json.loads(capsys.readouterr().out)

    assert run("--wikipedia", "Q1")[0] == 0
    before, asked = cfile.read_bytes(), len(web.calls)
    for argv, said in (
            (["--lang", "de", "--wikipedia", "Q1"], "--bilingual LANG=PAGES"),
            (["--lang", "de", "--wikipedia", "Q1", "--bilingual", "de=7"], "from 8 to 50"),
            (["--lang", "de", "--wikipedia", "Q1", "--bilingual", "de"], "such as de=8"),
            (["--lang", "sv", "--wikipedia", "Q1", "--bilingual", "de=8"], "--lang takes one of hu, de"),
            (["--lang", "de", "--wikipedia", "Q1", "--bilingual", "de=\u00b2"], "such as de=8"),
            (["--pages", "prose=\u00b2"], "--pages takes KIND=N"),
            (["--wikipedia", "Q2", "--bilingual", "hu=8"], "hu is the pack's own language"),
            (["--lang", "de", "--wikipedia", "Q2", "--bilingual", "hu=8"], "hu is the pack's own language"),
            (["--wikipedia", "Q2", "--bilingual", "de=8"], "no text in de yet; add --lang de and --wikipedia or --url"),
            (["--bilingual", "de=8"], "no text in de yet; add --lang de"),
            (["--lang", "de", "--wikipedia", "Q1", "--bilingual", "de=8", "--bilingual-letters", "ß"], "go together"),
            (["--bilingual-floor", "0.3"], "--bilingual-floor needs --bilingual")):
        code, out = run(*argv)
        assert code == 2 and said in out["error"]["message"], out
    assert cfile.read_bytes() == before and len(web.calls) == asked           # refused before anything is fetched

    cfile.unlink()
    code, out = run("--lang", "de", "--wikipedia", "Q1", "--bilingual", "de=8")
    assert code == 2 and "no text in the pack's own language (hu) yet; pin one first" in out["error"]["message"], out
    assert len(web.calls) == asked
    cfile.write_bytes(before)

    # Decomposed letters, as some keyboards and files give them, are stored composed.
    code, out = run("--lang", "de", "--wikipedia", "Q1,Q2", "--bilingual", "de=8",
                    "--bilingual-letters", "a\u0308A\u0308ß", "--bilingual-floor", "0.01")
    want = {"lang": "de", "pages": 8, "letters": "äÄß", "floor": 0.01}
    assert code == 0 and out["bilingual"] == want and out["pages"] == dict(C.DEFAULT_PAGES), out
    raw = json.loads(cfile.read_text(encoding="utf-8"))
    assert raw["bilingual"] == want and [t["lang"] for t in raw["texts"]] == ["hu", "de", "de"]
    # The floor alone, once it is measured; and another of the pack's own texts goes before the German ones.
    code, out = run("--bilingual-floor", "0.3", "--wikipedia", "Q3")
    assert code == 0 and out["bilingual"] == {**want, "floor": 0.3}
    assert [t.lang for t in C.load(cfile).texts] == ["hu", "hu", "de", "de"]
    # Another second language: no option takes the first one's texts back, so the message says how.
    code, out = run("--lang", "sv", "--wikipedia", "Q1", "--bilingual", "sv=8")
    assert code == 2 and "texts in de" in out["error"]["message"], out
    assert "take those texts out of corpus.json by hand, and its `bilingual` key" in out["error"]["message"]


def test_bilingual_pages_are_for_a_pack_with_one_language():
    c = C.from_json(_bilingual_json())
    assert C.pack_problem(c, ["hu"]) is None
    assert "one primary language" in str(C.pack_problem(c, ["hu", "sv"]))
    assert "de is the pack's own language" in str(C.pack_problem(c, ["de"]))
    assert "texts in hu" in str(C.pack_problem(c, ["pl"]))
    assert C.pack_problem(C.empty(), ["hu", "sv"]) is None


def test_a_bilingual_floor_belongs_to_the_corpus_the_claims_name():
    c, lower = (C.from_json(_bilingual_json(floor=floor)) for floor in (0.3, 0.01))
    bench = {"corpus": C.corpus_ref(c), "platforms": {"linux-x86_64": {}}}
    assert C.claims_problem(c, bench) is None and C.claimed_floor(c, bench) == 0.3
    assert "made with another corpus" in str(C.claims_problem(lower, bench))
    with pytest.raises(UsageError, match="put corpus.json back"):
        C.claimed_floor(lower, bench)
    # No claims yet, or no bilingual pages: nothing the floor could contradict.
    assert C.claimed_floor(lower, {**bench, "platforms": {}}) == C.claimed_floor(lower, None) == 0.01
    assert C.claimed_floor(C.empty(), bench) is None


# --------------------------------------------------------------------------- pages for the mixed-script sweep

SWEEP = {"script": "Thai", "pages": 2, "font": "ExampleThai"}


def _font_entry(url: str) -> dict:
    return {"family": C.font_family(url), "url": url, "sha256": "ab" * 32, "bytes": 100, "licence": C.FONT_LICENCE}


def _sweep_json(*urls: str, **change: object) -> dict:
    """A corpus.json with the fonts at ``urls`` and the ``sweep_mixed`` key; None takes a field out."""
    data = C.to_json(C.Corpus("test-v1", (), tuple(_font_entry(u) for u in urls or (FONT_URL, THAI_FONT_URL)),
                              dict(C.DEFAULT_PAGES)))
    return {**data, "sweep_mixed": {k: v for k, v in {**SWEEP, **change}.items() if v is not None}}


def test_the_sweep_key_is_read_and_written_as_it_stands(tmp_path: Path):
    data = _sweep_json()
    c = C.from_json(data)
    assert c.sweep_mixed == C.SweepMixed("Thai", 2, "ExampleThai") and C.to_json(c) == data
    C.save(c, tmp_path / "corpus.json")
    assert C.load(tmp_path / "corpus.json") == c
    del data["sweep_mixed"]
    without = C.from_json(data)
    assert without.sweep_mixed is None and C.to_json(without) == data          # no key, not a null one
    assert C.corpus_digest(without) != C.corpus_digest(c)


@pytest.mark.parametrize("urls, change, said", [
    ((), {"cond": "clean"}, "needs exactly script, pages and font"),
    ((), {"font": None}, "needs exactly script, pages and font"),
    ((), {"script": "Klingon"}, ".script: one of Greek, Cyrillic, Thai"),
    ((), {"script": "Latin"}, ".script: one of Greek, Cyrillic, Thai"),            # the pages are Latin ones
    ((), {"script": ["Thai"]}, ".script: one of"),
    ((), {"pages": 0}, ".pages: a whole number from 1 to 50"),
    ((), {"pages": 51}, ".pages: a whole number from 1 to 50"),
    ((), {"pages": True}, ".pages: a whole number"),
    ((), {"font": 7}, ".font: the family of one of the fonts"),
    ((), {"font": "ExampleSerif"}, "none of them is of the family 'ExampleSerif'; put its font back, or delete"),
    ((THAI_FONT_URL, THAI_FONT_URL.replace("Regular", "Bold")), {}, "2 of them are of the family 'ExampleThai'; leave only the one"),
])
def test_the_sweep_key_is_checked_strictly(urls: tuple[str, ...], change: dict, said: str):
    with pytest.raises(PackError) as exc:
        C.from_json(_sweep_json(*urls, **change))
    problems = exc.value.detail["problems"]
    assert len(problems) == 1 and said in problems[0]


def test_an_empty_sweep_key_is_no_way_to_say_none():
    with pytest.raises(PackError, match="needs exactly script, pages and font"):
        C.from_json({**_sweep_json(), "sweep_mixed": None})


def test_the_sweeps_pages_are_for_a_latin_pack_and_another_script():
    c = C.from_json(_sweep_json())
    assert C.sweep_problem(c, ["Latin"]) is None and C.sweep_problem(C.empty(), ["Thai", "Latin"]) is None
    assert "for a pack in Latin script, and this one is in Greek" in str(C.sweep_problem(c, ["Greek", "Latin"]))
    assert "Thai is one of the pack's own scripts" in str(C.sweep_problem(c, ["Latin", "Thai"]))


def test_kit_corpus_asks_for_the_sweeps_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    web = FakeWeb({FONT_URL: latin_font(), THAI_FONT_URL: thai_font()})
    monkeypatch.setattr(C, "_http_get", web)
    cfile = packs / "hu" / "corpus.json"

    def run(*argv: str, pack: str = "hu") -> tuple[int, dict]:
        code = cli.main(["kit", "corpus", pack, "--packs", str(packs), *argv])
        return code, json.loads(capsys.readouterr().out)

    assert run("--wikipedia", "Q1", "--font", FONT_URL)[0] == 0
    before, asked = cfile.read_bytes(), len(web.calls)
    for pack, argv, said in (
            ("hu", ["--sweep-mixed", "Thai=2"], "--sweep-mixed needs --font URL, a font that has Thai"),
            ("hu", ["--sweep-mixed", "Thai"], "such as Thai=2"),
            ("hu", ["--sweep-mixed", "Thai=\u00b2", "--font", THAI_FONT_URL], "such as Thai=2"),
            ("hu", ["--sweep-mixed", "Thai=0", "--font", THAI_FONT_URL], "from 1 to 50"),
            ("hu", ["--sweep-mixed", "Latin=2", "--font", FONT_URL], "one of Greek, Cyrillic, Thai"),
            ("hu", ["--sweep-mixed", "Thai=2", "--font", FONT_URL, "--font", THAI_FONT_URL], "takes one --font"),
            ("th", ["--sweep-mixed", "Greek=2", "--font", FONT_URL], "for a pack in Latin script")):
        code, out = run(*argv, pack=pack)
        assert code == 2 and said in out["error"]["message"], out
    assert cfile.read_bytes() == before and len(web.calls) == asked           # refused before anything is fetched

    code, out = run("--sweep-mixed", "Thai=2", "--font", THAI_FONT_URL)
    assert code == 0 and out["sweep_mixed"] == SWEEP and out["added"] == [THAI_FONT_URL], out
    assert json.loads(cfile.read_text(encoding="utf-8"))["sweep_mixed"] == SWEEP
    # The font stays while the script does, and another call leaves the key alone.
    code, out = run("--sweep-mixed", "Thai=3")
    assert code == 0 and out["sweep_mixed"] == {**SWEEP, "pages": 3} and out["fonts"] == 2, out
    code, out = run("--wikipedia", "Q2")
    assert code == 0 and out["sweep_mixed"] == {**SWEEP, "pages": 3}, out
    code, out = run("--sweep-mixed", "Greek=1")
    assert code == 2 and "a font that has Greek" in out["error"]["message"], out


def test_kit_corpus_keeps_the_sweeps_font_and_the_packs_own_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  capsys: pytest.CaptureFixture[str]):
    """A font of the pack's own that drew the sweep's lines would be missing on the older pages, and a former font
    of the sweep that stayed in the corpus would draw them."""
    thai2 = THAI_FONT_URL.replace("Regular", "Bold")
    release2 = FONT_URL.replace("ExampleSans-Regular", "ExampleSans-Bold")
    packs = _packs(tmp_path)
    web = FakeWeb({FONT_URL: latin_font(), FONT2_URL: latin_font2(), THAI_FONT_URL: thai_font(), thai2: thai_font(),
                   release2: latin_font()})
    monkeypatch.setattr(C, "_http_get", web)
    cfile = packs / "hu" / "corpus.json"

    def run(*argv: str) -> tuple[int, dict]:
        code = cli.main(["kit", "corpus", "hu", "--packs", str(packs), *argv])
        return code, json.loads(capsys.readouterr().out)

    def refused(said: str, *argv: str) -> None:
        before, asked = cfile.read_bytes(), len(web.calls)
        code, out = run(*argv)
        assert code == 2 and said in out["error"]["message"], out
        assert cfile.read_bytes() == before and len(web.calls) == asked       # before anything is fetched

    def fonts() -> list[str]:
        return [f["url"] for f in C.load(cfile).fonts]

    code, plain = run("--wikipedia", "Q1", "--font", FONT_URL, "--font", FONT2_URL)
    assert code == 0, plain
    # Neither the pinned file nor another one of its family.
    for url in (FONT_URL, release2):
        refused("already lists the font ExampleSans for the pack's own pages", "--sweep-mixed", "Thai=2", "--font", url)

    code, out = run("--sweep-mixed", "Thai=2", "--font", THAI_FONT_URL)
    assert code == 0 and "removed" not in out and fonts() == [FONT_URL, FONT2_URL, THAI_FONT_URL], out
    asked = C.load(cfile)
    code, out = run("--sweep-mixed", "Thai=2", "--font", THAI_FONT_URL)                      # the same call again
    assert code == 0 and out["added"] == [] and "removed" not in out and C.load(cfile) == asked, out
    refused("already lists the font ExampleSerif", "--sweep-mixed", "Thai=2", "--font", FONT2_URL)
    refused("give --sweep-mixed Thai=2 in the same call", "--font", thai2)

    # Another file of the same family takes the first one's place.
    code, out = run("--sweep-mixed", "Thai=3", "--font", thai2)
    assert code == 0 and out["added"] == [thai2] and out["removed"] == [THAI_FONT_URL], out
    assert fonts() == [FONT_URL, FONT2_URL, thai2] and C.load(cfile).sweep_mixed == C.SweepMixed("Thai", 3, "ExampleThai")

    # Taking the pages back as the help says gives the corpus there was before.
    data = json.loads(cfile.read_text(encoding="utf-8"))
    del data["sweep_mixed"]
    data["fonts"] = [f for f in data["fonts"] if f["family"] != "ExampleThai"]
    assert C.corpus_ref(C.from_json(data)) == plain["ref"]
    assert cli.main(["kit", "corpus", "--help"]) == 0
    assert "delete the sweep_mixed key and its font from corpus.json" in " ".join(capsys.readouterr().out.split())


def test_a_wrong_font_for_the_sweep_leaves_the_corpus_with_the_right_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                         capsys: pytest.CaptureFixture[str]):
    packs = _packs(tmp_path)
    monkeypatch.setattr(C, "_http_get", FakeWeb({FONT_URL: latin_font(), FONT2_URL: latin_font2(), THAI_FONT_URL: thai_font()}))
    cfile = packs / "hu" / "corpus.json"
    refs = []
    for name, first in (("wrong", [FONT2_URL, THAI_FONT_URL]), ("right", [THAI_FONT_URL])):
        cfile.unlink(missing_ok=True)
        for argv in (["--wikipedia", "Q1", "--font", FONT_URL], *(["--sweep-mixed", "Thai=2", "--font", u] for u in first)):
            assert cli.main(["kit", "corpus", "hu", "--packs", str(packs), *argv]) == 0, name
            capsys.readouterr()
        refs.append(C.corpus_ref(C.load(cfile)))
    assert refs[0] == refs[1]


# --------------------------------------------------------------------------- pages of scanned books

NO = ["Side:Bok 0.pdf/2", "Side:Bok 1.pdf/2", "Side:Bok 2.pdf/2"]


def _scans_json(web: ScanWeb, **change: object) -> dict:
    data = C.to_json(dataclasses.replace(C.empty(), scans=tuple(web.scan(t) for t in web.pages)))
    data["scans"][1].update(change)
    return data


def test_the_scans_key_is_read_and_written_as_it_stands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data = _scans_json(scan_web(monkeypatch))
    c = C.from_json(data)
    assert C.to_json(c) == data and [s.page for s in c.scans] == [2, 2, 2]
    C.save(c, tmp_path / "corpus.json")
    assert C.load(tmp_path / "corpus.json") == c
    # A corpus without scans has no such key, so its digest is the one it had before there was one.
    none = dataclasses.replace(c, scans=())
    assert "scans" not in C.to_json(none) and C.corpus_digest(none) != C.corpus_digest(c)
    assert C.corpus_digest(C.empty()) == "c390ab70bf2a4f63078e2f97f28aed3c2ceec6d777e8fc3c6c36c851e5cc4a34"


HOST = "https://upload.wikimedia.org/wikipedia/commons/a/ab/"


@pytest.mark.parametrize(("change", "said"), [
    ({"url": "https://mirror.wikimedia.org/Bok_1.pdf"}, "url: an https address on upload.wikimedia.org"),
    ({"url": "https://upload.wikimedia.org.example.com/Bok_1.pdf"}, "url: an https address on upload.wikimedia.org"),
    ({"url": "https://someone@upload.wikimedia.org/Bok_1.pdf"}, "url: an https address on upload.wikimedia.org"),
    ({"url": "https://upload.wikimedia.org:8443/Bok_1.pdf"}, "url: an https address on upload.wikimedia.org"),
    ({"url": "http://upload.wikimedia.org/Bok_1.pdf"}, "url: an https address on upload.wikimedia.org"),
    ({"url": HOST + "Bok_1.pdf?utm_source=example"}, "url: nothing may follow the file's name"),
    ({"url": HOST + "Bok_1.pdf#page=2"}, "url: nothing may follow the file's name"),
    ({"url": HOST + "Bok_1.djvu"}, "url: pdfium can't open a DjVu file"),
    ({"url": HOST + "Bok_1.jpg"}, "url: a PDF: the address must end in .pdf"),
    ({"url": HOST.replace(".org", ".org:443") + "Bok_1.pdf"}, "url: written as Commons gives it"),
    ({"url": HOST.replace("upload", "UPLOAD") + "Bok_1.pdf"}, "url: written as Commons gives it"),
    ({"url": HOST + "Bok\n_1.pdf"}, "url: written as Commons gives it"),
    ({"url": HOST + "Bok 1.pdf"}, "url: written as Commons gives it"),
    ({"url": HOST + "Bøk_1.pdf"}, "url: written as Commons gives it"),
    ({"url": HOST + "%2E%2E/ab/Bok_1.pdf"}, "url: written as Commons gives it"),
    ({"url": HOST + "/Bok_1.pdf"}, "url: written as Commons gives it"),
    ({"lang": "Norwegian"}, "lang: a two- or three-letter code"),
    ({"sha256": "ABC"}, "sha256: 64 hex"), ({"text_sha256": None}, "text_sha256: 64 hex"),
    ({"bytes": 0}, "bytes: a size from 1 to 60000000"), ({"bytes": 60000001}, "bytes: a size from 1 to 60000000"),
    ({"bytes": True}, "bytes: a size from 1 to 60000000"),
    ({"file_licence": "CC-BY-4.0"}, "file_licence: one of public-domain, CC0-1.0"),
    ({"file_licence": "government-public"}, "file_licence: one of public-domain, CC0-1.0"),
    ({"licence": "GFDL"}, "licence: the text of no.wikisource.org is CC-BY-SA-4.0"),
    ({"quality": 2}, "quality: 3 or 4"), ({"quality": 3.0}, "quality: 3 or 4"),
    ({"page": 0}, "page: a whole number from 1"), ({"page": 3}, "page: 3, and the title is that of page 2"),
    ({"revid": 0}, "revid: a whole number from 1"), ({"wiki": "example.com/x"}, "wiki: one of no, da, sv, hu, th, vi"),
    ({"title": "Side:Bok 1.pdf"}, "title: a scanned page's title"), ({"title": "Bok 1.pdf/2"}, "title: a scanned page's title"),
    ({"title": "Side:Annen bok.pdf/2"}, "title: it names another file than the url"),
    ({"title": "Side:Bok 0.pdf/3", "page": 3, "url": HOST + "Bok_0.pdf"}, "an earlier page of the same url has another sha256"),
    ({"note": "x"}, "needs exactly")])
def test_the_scans_key_is_checked_strictly(change: dict, said: str, monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(PackError, match=r"\$\.scans\[1\]") as info:
        C.from_json(_scans_json(scan_web(monkeypatch), **change))
    (problem,) = info.value.detail["problems"]
    assert problem.startswith("$.scans[1]") and said in problem


def test_the_same_scanned_page_twice_or_none_at_all_is_refused(monkeypatch: pytest.MonkeyPatch):
    data = _scans_json(scan_web(monkeypatch))
    data["scans"].append(dict(data["scans"][0]))
    with pytest.raises(PackError, match=r"scans\[3\]: the same page of the same url twice"):
        C.from_json(data)
    # Another spelling of the address is the same address.
    data["scans"][3]["url"] = data["scans"][3]["url"].replace("Bok", "%42ok").replace("/ab/", "/a%62/")
    with pytest.raises(PackError, match=r"scans\[3\]: the same page of the same url twice"):
        C.from_json(data)
    data["scans"][3].update(page=3, title="Side:Bok 0.pdf/3")
    assert len(C.from_json(data).scans) == 4
    data["scans"][3]["sha256"] = "0" * 64
    with pytest.raises(PackError, match=r"scans\[3\]: an earlier page of the same url has another sha256"):
        C.from_json(data)
    for nothing in ([], None, {}):
        with pytest.raises(PackError, match="leave the key out"):
            C.from_json({**data, "scans": nothing})


def test_a_file_name_is_the_same_however_the_address_writes_it(monkeypatch: pytest.MonkeyPatch):
    web = ScanWeb(monkeypatch, {"Året (1927).pdf": scan_pdf(2)}, {"Side:Året (1927).pdf/2": scan_raw("Et ord.")})
    data = _scans_json(scan_web(monkeypatch))
    data["scans"] = [dataclasses.asdict(web.scan("Side:Året (1927).pdf/2"))]
    assert "%C3%85ret_%281927%29.pdf" in data["scans"][0]["url"] and C.from_json(data).scans


def _corpus_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kw: object) -> tuple[Path, ScanWeb, tuple[str, ...]]:
    packs, work, web = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    scans = scan_web(monkeypatch, other=web, **kw)                                                  # type: ignore[arg-type]
    return packs / "en", scans, ("kit", "corpus", "en", "--packs", str(packs), "--work", str(work), "--json")


SCAN = ("--wiki", "no", "--lang", "en", "--file-licence", "public-domain")


def test_kit_corpus_pins_a_scanned_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    pdir, web, common = _corpus_pack(tmp_path, monkeypatch)
    assert cli.main([*common, "--scan", "Side:Bok_1.pdf/2", *SCAN]) == 0
    said = capsys.readouterr().out
    raw = (pdir / "corpus.json").read_text(encoding="utf-8")
    want = dataclasses.replace(web.scan(NO[1]), lang="en")
    assert C.load(pdir / "corpus.json").scans == (want,)                    # its address without ?utm_source=example
    out = json.loads(said)
    assert out["added"] == [C.scan_text_url("no", want.revid)]
    assert out["scans"] == [{"title": NO[1], "lang": "en", "wiki": "no", "revid": want.revid, "quality": 3,
                             "file_licence": "public-domain", "licence": "CC-BY-SA-4.0", "url": want.url}]
    assert PROOFREADER not in said + raw
    # The bench finds the book in the work folder, and pinning the page again changes nothing.
    web.files.clear()
    assert C.fetch_scan(want, place="page", cache=tmp_path / "work" / "en" / "texts").is_file() and not web.files
    assert cli.main([*common, "--scan", NO[1], *SCAN]) == 0
    assert json.loads(capsys.readouterr().out)["added"] == [] and len(C.load(pdir / "corpus.json").scans) == 1


@pytest.mark.parametrize(("args", "said"), [
    ((NO[0], "--wiki", "de", *SCAN[2:]), "isn't a Wikisource the kit takes scanned pages from"),
    ((NO[0], *SCAN[:4], "--file-licence", "CC-BY-4.0"), "must be in the public domain or CC0"),
    ((NO[0], *SCAN[:4]), "--scan needs --wiki"), ((NO[0], *SCAN[2:]), "--scan needs --wiki"),
    ((NO[0], *SCAN[:2], "--lang", "nb", *SCAN[4:]), "the en pack doesn't name 'nb'"),
    ((NO[0], *SCAN, "--wikipedia", "Q1"), "in a call of their own"),
    (("Side:Bok 0.djvu/2", *SCAN), "pdfium can't open a DjVu file"),
    (("Bok 0", *SCAN), "takes the title of a scanned page"),
    (("Page:Bok 0.pdf/2", *SCAN), "is called Side:Bok 0.pdf/2")])
def test_kit_corpus_refuses_a_scan_it_cant_take(args: tuple[str, ...], said: str, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    pdir, web, common = _corpus_pack(tmp_path, monkeypatch)
    assert cli.main([*common, "--scan", *args]) == 2
    assert said in json.loads(capsys.readouterr().out)["error"]["message"]
    assert not (pdir / "corpus.json").exists() and not web.files


def test_the_options_of_a_scan_say_so_without_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str]):
    _pdir, _web, common = _corpus_pack(tmp_path, monkeypatch)
    for flag, value in (("--wiki", "no"), ("--file-licence", "public-domain")):
        assert cli.main([*common, flag, value]) == 2
        assert f"{flag} goes with --scan" in json.loads(capsys.readouterr().out)["error"]["message"]


def _side(n: int) -> str:
    return f"Side:Bok.pdf/{n}"


def test_a_replaced_book_moves_with_all_its_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str]):
    """The bench says to pin the page again. That has to work for a book with several pages, whichever is taken."""
    packs, work, other = fake_pack(tmp_path, monkeypatch, texts=["example 4521"])
    web = ScanWeb(monkeypatch, {"Bok.pdf": scan_pdf(3), "Annen.pdf": scan_pdf(4)},
                  {**{_side(n): scan_raw(f"Side {n}.") for n in (1, 2, 3)}, "Side:Annen.pdf/1": scan_raw("Annen.")}, other)
    common = ("kit", "corpus", "en", "--packs", str(packs), "--work", str(work), "--json")
    for title in web.pages:
        assert cli.main([*common, "--scan", title, *SCAN]) == 0
        assert "moved" not in json.loads(capsys.readouterr().out)
    before = C.load(packs / "en" / "corpus.json").scans
    for again, pages in ((2, 5), (1, 6)):
        web.books["Bok.pdf"] = scan_pdf(pages)
        bench = tmp_path / f"bench-{again}"
        with pytest.raises(IntegrityError, match="pin the page again"):
            C.fetch_scan(C.load(packs / "en" / "corpus.json").scans[0], place="page", cache=bench)
        assert cli.main([*common, "--scan", _side(again), *SCAN]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["moved"] == [_side(n) for n in (1, 2, 3) if n != again]
        after = C.load(packs / "en" / "corpus.json").scans
        file = {"sha256": hashlib.sha256(web.books["Bok.pdf"]).hexdigest(), "bytes": len(web.books["Bok.pdf"])}
        # Each page keeps its number, its text and its language, and the other book is left alone.
        assert after == (*(dataclasses.replace(s, **file) for s in before[:3]), before[3])
        assert C.fetch_scan(after[0], place="page", cache=bench).is_file()


def test_pinning_more_pages_of_a_book_fetches_it_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    web = ScanWeb(monkeypatch, {"Bok.pdf": scan_pdf(3)}, {_side(n): scan_raw(f"Side {n}.") for n in (1, 2, 3)})

    def pin(n: int) -> C.CorpusScan:
        got = C.pin_scan(_side(n), wiki="no", lang="nb", file_licence="public-domain", cache=tmp_path)
        assert got == web.scan(_side(n)) and [p.name for p in tmp_path.iterdir()] == [f"{got.sha256}.pdf"]
        return got

    book = tmp_path / f"{pin(1).sha256}.pdf"
    pin(2)
    assert len(web.files) == 1
    # A file that isn't the one its name says, or not the one Commons has, is no reason to skip the download.
    book.write_bytes(b"x" * book.stat().st_size)
    pin(3)
    assert len(web.files) == 2
    other = web.books["Bok.pdf"][:-1] + b" "                        # as long, and another file
    book.unlink()
    for content, name in ((other, hashlib.sha256(other).hexdigest()), (web.books["Bok.pdf"], "0" * 64)):
        (tmp_path / f"{name}.pdf").write_bytes(content)
        web.files.clear()
        assert C.pin_scan(_side(1), wiki="no", lang="nb", file_licence="public-domain", cache=tmp_path) == web.scan(_side(1))
        assert len(web.files) == 1
        book.unlink()


def _pin(tmp_path: Path) -> C.CorpusScan:
    return C.pin_scan(NO[0], wiki="no", lang="nb", file_licence="public-domain", cache=tmp_path / "cache")


def test_a_download_cut_short_is_never_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The answer names no length, so only the size Commons gives shows it."""
    web = scan_web(monkeypatch)
    url, size = web.url("Bok 0.pdf"), len(web.books["Bok 0.pdf"])
    web.answer[url] = lambda: web.reply(url, web.books["Bok 0.pdf"][:200])
    with pytest.raises(PackError, match=f"arrived with 200 bytes, and Commons names {size}") as info:
        _pin(tmp_path)
    assert info.value.code == "kit_download" and not list((tmp_path / "cache").iterdir())


def test_a_book_over_the_limit_isnt_asked_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    web.commons = {"size": C.MAX_SCAN_BYTES + 1000000}
    with pytest.raises(UsageError, match="has 61 MB, and a scan may have 60"):
        _pin(tmp_path)
    assert not web.files


def test_a_file_commons_calls_otherwise_isnt_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The entry goes through the same checks as one read from corpus.json, before the book gets its name."""
    web = scan_web(monkeypatch)
    pdf = web.books["Bok 0.pdf"]
    web.books["Annet navn.pdf"] = pdf
    web.commons = {"url": web.url("Annet navn.pdf")}
    with pytest.raises(UsageError, match="can't be pinned: .*names another file than the url"):
        _pin(tmp_path)
    assert len(web.files) == 1 and not list((tmp_path / "cache").iterdir())


@pytest.mark.parametrize(("licence", "stated", "ok"), [
    ({"License": {"value": "cc-by-sa-4.0"}, "LicenseShortName": {"value": "CC BY-SA 4.0"}}, "public-domain", False),
    ({"LicenseShortName": {"value": "CC0"}}, "public-domain", False), ({"License": {"value": "pd"}}, "CC0-1.0", False),
    ({"License": {"value": "cc0"}}, "CC0-1.0", True), ({"License": {"value": "pd"}}, "public-domain", True),
    ({}, "public-domain", True)])
def test_commons_must_not_name_another_licence(licence: dict, stated: str, ok: bool, tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    web.licence = licence
    ask = lambda: C.pin_scan(NO[0], wiki="no", lang="nb", file_licence=stated, cache=tmp_path)     # noqa: E731
    if ok:
        assert ask().file_licence == stated
        return
    with pytest.raises(UsageError, match="Commons names another licence"):
        ask()
    assert not web.files


def test_a_page_nobody_proofread_or_the_kit_cant_read_isnt_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    raws = {"Side:Bok.pdf/1": scan_raw("Et ord.", level=1), "Side:Bok.pdf/2": scan_raw("Et {{ukjent|hemmelig ord}}.")}
    web = ScanWeb(monkeypatch, {"Bok.pdf": scan_pdf(3)}, raws)
    for title, said in (("Side:Bok.pdf/1", "isn't proofread yet"), ("Side:Bok.pdf/2", "{{ukjent}}"),
                        ("Side:Bok.pdf/3", "has no page"), ("Side:Annen.pdf/1", "has no page")):
        with pytest.raises(PdfIntakeError) as info:
            C.pin_scan(title, wiki="no", lang="nb", file_licence="public-domain", cache=tmp_path)
        message = str(info.value) + json.dumps(info.value.detail)
        assert said in message and PROOFREADER not in message and "hemmelig" not in message
    assert not web.files


# --------------------------------------------------------------------------- fetching a scanned book

def _fetch(web: ScanWeb, tmp_path: Path, title: str = NO[0], **change: object) -> Path:
    return C.fetch_scan(dataclasses.replace(web.scan(title), **change), place="$.scans[0] of corpus.json",   # type: ignore[arg-type]
                        cache=tmp_path / "cache")


@pytest.mark.parametrize("hop", [1, 2])
def test_a_scan_never_redirects_off_its_host(hop: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    here, there = web.url("Bok 0.pdf"), web.url("Moved.pdf")
    web.books["Moved.pdf"] = web.books["Bok 0.pdf"]
    web.answer[here] = lambda: web.reply(here, code=302, Location=there)
    assert _fetch(web, tmp_path).read_bytes() == web.books["Bok 0.pdf"]                    # on the host it may
    shutil.rmtree(tmp_path / "cache")
    for off in ("https://mirror.wikimedia.org/x.pdf", "http://upload.wikimedia.org/x.pdf"):
        web.answer[here if hop == 1 else there] = lambda off=off: web.reply(here, code=302, Location=off)
        web.files.clear()
        with pytest.raises(PackError, match=r"scans\[0\].* redirects off upload.wikimedia.org") as _held:
            _fetch(web, tmp_path)
        assert web.open == 0                                     # closed, not left to the garbage collector
        assert len(web.files) == hop and not list((tmp_path / "cache").iterdir())


class _Endless:
    """A body far over the limit. It fails by itself, so that a reader without a limit can't fill the disk."""

    given = 0

    def read(self, n: int = -1) -> bytes:
        self.given += n
        assert 0 < n and self.given < C.MAX_SCAN_BYTES + (1 << 22), "read without a limit"
        return b"%PDF" + b"x" * (n - 4)


@pytest.mark.parametrize("said", [None, "1000", "70000000"])
def test_a_scan_over_the_limit_is_never_read_to_its_end(said: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The size the server names stops it before the first byte; without one, or with a false one, the limit does."""
    web = scan_web(monkeypatch)
    url = web.url("Bok 0.pdf")
    web.answer[url] = lambda: web.reply(url, _Endless(), **({"Content_Length": said} if said else {}))
    with pytest.raises(PackError, match="larger than 60 MB") as info:
        _fetch(web, tmp_path)
    assert info.value.code == "kit_download" and not list((tmp_path / "cache").iterdir())
    assert web.read == (0 if said == "70000000" else C.MAX_SCAN_BYTES + 1)


def test_a_wrong_scan_says_what_is_wrong_and_stays_nowhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    size = len(web.books["Bok 0.pdf"])
    url = web.url("Bok 0.pdf")
    seen = set()
    for change, code, said in (({"bytes": size + 1}, "corpus_drift", f"has {size} bytes, and corpus.json pins {size + 1}"),
                               ({"sha256": "0" * 64}, "corpus_drift", "has SHA-256"),
                               ({}, "kit_scan", "isn't a PDF"), ({}, "kit_download", "stopped after 9 of 20 bytes")):
        if code == "kit_scan":
            web.answer[url] = lambda: web.reply(url, b"<html>sorry</html>")
        if code == "kit_download":
            web.answer[url] = lambda: web.reply(url, b"%PDF-1.7\n", Content_Length="20")
        with pytest.raises(PackError, match=r"^\$\.scans\[0\] of corpus\.json: ") as info:
            _fetch(web, tmp_path, **change)
        assert info.value.code == code and said in info.value.message and info.value.exit_code == 3
        assert not list((tmp_path / "cache").iterdir())
        seen.add(info.value.message)
    assert len(seen) == 4


def test_a_book_is_fetched_once_for_all_its_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from test_kit_render import R, TEXT, corpus_for, font_files

    raws = {f"Side:Bok 0.pdf/{n}": scan_raw(f"Side {n} av boken.") for n in (1, 2, 3)}
    web = ScanWeb(monkeypatch, {"Bok 0.pdf": scan_pdf(3), "Bok 1.pdf": scan_pdf(4)},
                  {**raws, "Side:Bok 1.pdf/1": scan_raw("En annen bok.")})
    c = dataclasses.replace(corpus_for(pages={"prose": 1}), scans=tuple(web.scan(t) for t in web.pages))
    fonts = font_files(tmp_path)                # once: Windows can't write over a font that is still in use
    for _again in range(2):                     # the web refuses two files at a time (``ScanWeb._file``)
        pages = R.render_pages(c, fonts, tmp_path / "pages", texts={c.texts[0].sha256: TEXT},
                               cache=tmp_path / "cache")
        assert web.files == [web.url("Bok 0.pdf"), web.url("Bok 1.pdf")] and len(web.asked) == 2 + 4
        assert sum(p.kind == "scan" for p in pages) == 4
    # A file somebody changed in the cache is fetched again.
    (tmp_path / "cache" / f"{c.scans[0].sha256}.pdf").write_bytes(b"x" * c.scans[0].bytes)
    C.fetch_scan(c.scans[0], place="page", cache=tmp_path / "cache")
    assert len(web.files) == 3


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    out: list[float] = []
    monkeypatch.setattr(C.time, "sleep", out.append)
    return out


@pytest.mark.parametrize("code", [429, 503])
def test_a_busy_wikimedia_is_waited_for_and_never_called_drift(code: int, waits: list[float], tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    url = web.url("Bok 0.pdf")
    replies = [lambda: web.reply(url, code=code, Retry_After="7"), lambda: web.reply(url, code=code)]

    def answer() -> object:
        return replies.pop(0)() if replies else web.reply(url, web.books["Bok 0.pdf"])

    web.answer[url] = answer
    assert _fetch(web, tmp_path).is_file() and waits == [7.0, C.BUSY_WAIT_S] and len(web.files) == 3
    shutil.rmtree(tmp_path / "cache")
    waits.clear()
    web.files.clear()
    web.answer[url] = lambda: web.reply(url, code=code, Retry_After="86400")
    with pytest.raises(PackError, match="Wikimedia is busy, try again later") as info:
        _fetch(web, tmp_path)
    assert (info.value.code, info.value.exit_code) == ("kit_download", 3)
    assert waits == [C.MAX_BUSY_WAIT_S] * 2 and len(web.files) == 3 and not list((tmp_path / "cache").iterdir())
    # Any other failure is told at once.
    web.answer[url] = lambda: web.reply(url, code=404)
    web.files.clear()
    with pytest.raises(PackError, match="HTTP Error 404"):
        _fetch(web, tmp_path)
    assert len(web.files) == 1


@pytest.mark.parametrize("busy", ["no.wikisource.org/w/api.php", "commons.wikimedia.org/w/api.php", "action=raw",
                                  "upload.wikimedia.org"])
def test_pinning_waits_for_a_busy_wikimedia_at_every_step(busy: str, waits: list[float], tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    real, url = web.__call__, web.url("Bok 0.pdf")
    refusals = [429, 503]

    def get(address: str, *, cap: int) -> bytes:
        if busy in address and refusals:
            raise PackError("kit_download", "busy", url=address, status=refusals.pop(0), retry_after="7")
        return real(address, cap=cap)

    monkeypatch.setattr(C, "_http_get", get)
    if busy in url:
        web.answer[url] = lambda: (web.reply(url, code=refusals.pop(0), Retry_After="7") if refusals
                                   else web.reply(url, web.books["Bok 0.pdf"]))
    assert _pin(tmp_path) == web.scan(NO[0]) and waits == [7.0, 7.0] and not refusals


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit, OSError])
def test_a_download_somebody_stops_leaves_nothing(stop: type[BaseException], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    url = web.url("Bok 0.pdf")
    seen: list[int] = []

    class Stopped:
        def read(self, n: int = -1) -> bytes:
            seen.append(len(list((tmp_path / "cache").iterdir())))
            if len(seen) == 2:
                raise stop
            return b"%PDF" + b"x" * 1000

    web.answer[url] = lambda: web.reply(url, Stopped())
    with pytest.raises(PackError if stop is OSError else stop):
        _fetch(web, tmp_path)
    assert seen == [1, 1] and not list((tmp_path / "cache").iterdir())


def test_a_page_s_text_waits_for_a_busy_wikimedia_too(waits: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    real = C._http_get
    web = scan_web(monkeypatch)
    monkeypatch.setattr(C, "_http_get", real)
    s = web.scan(NO[0])
    replies = [web.reply(NO[0], code=429, Retry_After="3")]
    monkeypatch.setattr(web, "_file", lambda req: replies.pop() if replies else web.reply(req.full_url, web.pages[NO[0]].encode()))
    assert C.fetch_scan_text(s, place="page", cache=tmp_path) == "En prøve på gården. Tallet er 4521." and waits == [3.0]


def test_a_wait_may_be_named_as_a_date():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    soon = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60))
    assert 50 < C._wait_s(soon) <= 60 and C._wait_s("Mon, 01 Jan 2001 00:00:00 GMT") == 0
    assert C._wait_s("soon") == C._wait_s(None) == C.BUSY_WAIT_S
    assert C._wait_s("Fri, 01 Jan 2100 00:00:00 +99999999999999") == C.BUSY_WAIT_S


def test_a_changed_text_is_drift_and_no_message_names_the_proofreader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    web = scan_web(monkeypatch)
    s = web.scan(NO[0])
    for change, code in (({"text_sha256": "0" * 64}, "corpus_drift"), ({"quality": 4}, "invalid_corpus")):
        with pytest.raises(PackError, match=r"scans\[0\]") as info:
            C.fetch_scan_text(dataclasses.replace(s, **change), place="$.scans[0] of corpus.json", cache=tmp_path)
        assert info.value.code == code and PROOFREADER not in str(info.value) + repr(info.value.detail)


# --------------------------------------------------------------------------- the text of a proofread page

@pytest.mark.parametrize(("raw", "want"), [
    ("Første linje\nandre  linje\n\ntredje", "Første linje\nandre linje\ntredje"),
    ("'''Kursiv''' og ''''''fet'''''' skrift", "Kursiv og fet skrift"),
    ("en [[Forfatter:Jane Doe|dikter]] og [[Oslo]]", "en dikter og Oslo"),
    ("R&oslash;d &amp; bl&aring;&nbsp;b&#229;t", "Rød & blå båt"),
    ("ord<ref>en note</ref> og<ref name=a /> mer<!-- skjult -->", "ord og mer"),
    ("{{sentrert|KAPITTEL II}}\n{{blank linje|2em}}{{nowrap|Kr. 4521}}{{linje}}slutt", "KAPITTEL II\nKr. 4521\nslutt"),
    ("{{mindre|{{midtstilt|liten [[Oslo|by]]}}}}", "liten by"),
    ("<poem>Et vers\npå to linjer</poem>[[Kategori:Bøker]]", "Et vers\npå to linjer"),
    ("en<br />to<section begin=a /> H<sub>2</sub>O", "en\nto H2O"),
    ("== Overskrift ==\n* ett\n4521", "Overskrift\nett\n4521"),
    ("== 12 ==\n* 7\n", "12\n7"),
    ("fore\u00adtrekke bla\u030a", "foretrekke blå"),
    ('ord<ref name="s. 3/4" /> mer tekst her<ref>note</ref> slutt', "ord mer tekst her slutt"),
    ('ord<ref name="a>b">note</ref> mer', "ord mer"),
    ("ord<ref name=a>http://example.com/</ref> mer<ref name=a/> slutt", "ord mer slutt"),
    # A centred line is a line of its own, like <center>.
    ("{{sentrert|KAPITTEL II}}Det var en gang", "KAPITTEL II\nDet var en gang"),
    ("Slutt{{midtstilt|I.}}{{midtstilt|1=Det var en gang}}", "Slutt\nI.\nDet var en gang"),
    # The wiki keeps the spaces of an argument without a name, and drops those of one with it.
    ("side{{mindre| 5}} og{{nowrap| Kr. }}7", "side 5 og Kr. 7"), ("side {{mindre|1= 5 }}. slutt", "side 5. slutt"),
    ("se [[Oslo\n|byen]] | her", "se byen | her"),
    ("""et <span title="d'Arc" class='a "b"'>ord</span> 3 < 4<!-- <b --> her""", "et ord 3 < 4 her")])
def test_a_proofread_page_keeps_the_words_the_scan_shows(raw: str, want: str):
    assert C.wikisource_page_text(scan_raw(raw), "page") == want


@pytest.mark.parametrize(("raw", "said"), [
    ("{{ukjent mal|hemmelig}}", "the template {{ukjent mal}}"), ("{{rettelse|hemmelg|hemmelig}}", "the template {{rettelse}}"),
    ("{{bindestrek1|hem|hemmelig}}", "the template {{bindestrek1}}"),
    ("{{midtstilt|hemmelig|2em}}", "the template {{midtstilt}} with more than its text"),
    ("{{mindre|a=hemmelig}}", "the template {{mindre}} with more than its text"),
    ("{|\n| hemmelig\n|}", "a table"), ("<table><tr><td>hemmelig</td></tr></table>", "the tag <table>"),
    ("<score>hemmelig</score>", "the tag <score>"), ("<math>hemmelig</math>", "the tag <math>"),
    ("<hemmelig>", "a tag the kit doesn't know"),
    ("[[Fil:hemmelig.jpg|thumb|hemmelig]]", "a picture"), ("[[Xyz:hemmelig.png]]", "a picture"),
    ("[[Forfatter:hemmelig]]", "a link without words of its own"), ("hemmelig }}", "markup the kit can't read"),
    ("<!-- hemmelig", "a comment without an end"), ("<!-- a --> ord <!-- hemmelig <b>ord</b>", "a comment without an end"),
    # A tag cut short by its own value, or by the next tag, would leave a part of itself as words.
    ('<span title="hem>melig">ord</span>', "markup the kit can't read"),
    ("<span title='hem>melig'>ord</span>", "markup the kit can't read"),
    ('<span title="hem<b">ord</span>', "markup the kit can't read"), ("hemmelig <span ord", "markup the kit can't read"),
    # A note like that, or one without an end, takes the page's words with it up to the next note's end.
    ('<ref name="hem>melig" /> ord<ref>note</ref>', "markup the kit can't read"),
    ('ord<ref name="hem/>melig" /> ord', "markup the kit can't read"),
    ("<ref>hemmelig ord <ref>note</ref>", "markup the kit can't read")])
def test_a_page_the_kit_cant_compare_is_refused_without_its_words(raw: str, said: str):
    with pytest.raises(PackError) as info:
        C.wikisource_page_text(scan_raw(f"Et ord. {raw}"), "$.scans[4] of corpus.json")
    message = info.value.message
    assert info.value.code == "kit_scan" and message.startswith(f"$.scans[4] of corpus.json: the page has {said}")
    assert "hemmelig" not in message and PROOFREADER not in message


@pytest.mark.parametrize(("header", "body", "footer"), [
    ('{| class="wikitable"', '|-\n|Olsen||12\n|- style="vertical-align:top"\n|Hansen|| align="right" | 14', "|}"),   # its middle
    ("", "|-\n| Olsen || 12\n|}\nEtter tabellen", ""),                                                                # its end
    ("", " | {{nowrap|Olsen}}", ""),
    ('{| class="wikitable"', "! Navn !! Tall", "|}")])
def test_a_page_from_the_middle_of_a_table_is_refused(header: str, body: str, footer: str):
    """The table is opened in the page's header, which is dropped, and only its rows are left."""
    raw = (f'<noinclude><pagequality level="3" user="{PROOFREADER}" />{header}\n</noinclude>{body}'
           f"<noinclude>\n{footer}</noinclude>")
    with pytest.raises(PackError, match="^page: the page has a table") as info:
        C.wikisource_page_text(raw, "page")
    assert "Olsen" not in info.value.message and PROOFREADER not in info.value.message


def test_a_table_that_stays_in_the_header_is_dropped_with_it():
    raw = f'<noinclude><pagequality level="3" user="{PROOFREADER}" />\n{{|\n| 117 || {{{{linje|}}}}\n|}}\n</noinclude>Et ord.'
    assert C.wikisource_page_text(raw, "page") == "Et ord."


@pytest.mark.parametrize("raw", ["", "<!-- bare en merknad -->", "* * *"])
def test_a_page_without_words_is_refused(raw: str):
    with pytest.raises(PackError, match="has no text of its own"):
        C.wikisource_page_text(scan_raw(raw), "page")


def test_the_articles_cleaner_stays_as_it_was():
    """Every corpus text goes through it: another word would change the pages of every pack."""
    samples = [scan_raw("Kropp"), WIKITEXT, "{{midtstilt|x}} {{nowrap|4 521}} <math>x</math> tail\n4521\n| cell",
               "{|\n| a\n|}\n[[Fil:x.jpg|thumb|b]] '''c''' &amp; &oslash; <poem>d</poem>", "fore-\ntrekker<ref>e</ref>"]
    got = [C.wikitext_to_plain(s, "no") for s in samples]
    assert hashlib.sha256("\0".join(got).encode()).hexdigest() == "54d81a32764eef75f31f110f4effadde968860ae96caa83e8efe2e5feed6ca5f"
    assert "HEADER" not in got[0] and "FOOTER" in got[0]             # which is why a scanned page has its own
