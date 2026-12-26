"""kit/render.py: bench pages and canaries, rendered deterministically from the corpus.

This file also holds the helpers the other kit tests import: box fonts built with fontTools, a fake
web (``FakeWeb``) that answers the kit's downloads with made-up bytes, and ``fake_pack``, a base pack
in ``packs/en`` read by fake engines registered for the test. Every text is made up.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from fixtures import build
from pdfintake import platforms
from pdfintake.errors import PackError, PdfIntakeError, SetupError
from pdfintake.kit import corpus as C
from pdfintake.kit import render as R
from pdfintake.ocr import engines, scripts

pytest.importorskip("uharfbuzz")

TEXT = ("The example invoice lists seven sample items and a total of four thousand units for the test "
        "customer account. The company will send the order to the address given on the form before Friday, "
        "as agreed on the phone last week, and the invoice is attached for your records. ") * 12
WIKITEXT = ("'''Example''' is a [[sample|made-up]] article.<ref>A note</ref> {{Infobox|x=1}}\n"
            "== History ==\n* " + TEXT + "\n[[Category:Examples]]\n")
FONT_URL = "https://github.com/notofonts/latin-greek-cyrillic/releases/download/example-v1/ExampleSans-Regular.ttf"
FONT2_URL = "https://github.com/notofonts/latin-greek-cyrillic/releases/download/example-v1/ExampleSerif-Regular.ttf"
THAI_FONT_URL = "https://github.com/notofonts/thai/releases/download/example-v1/ExampleThai-Regular.ttf"


# --------------------------------------------------------------------------- helpers for every kit test

def latin_chars() -> str:
    cps = set(range(0x20, 0x7F)) | set(scripts.SCRIPTS["Latin"].required)
    return "".join(chr(c) for c in sorted(cps))


def latin_font() -> bytes:
    return build.box_font(latin_chars(), family="Example Sans")


def latin_font2() -> bytes:
    """A second Latin font: the bench needs two per script (DESIGN §3.6)."""
    return build.box_font(latin_chars(), family="Example Serif")


def thai_font() -> bytes:
    cps = set(scripts.SCRIPTS["Thai"].required) | {0x20}
    return build.box_font("".join(chr(c) for c in sorted(cps)), family="Example Thai")


class FakeWeb:
    """Answers the kit's downloads (Wikidata, Wikipedia, fonts, tessdata) with made-up bytes."""

    def __init__(self, files: dict[str, bytes] | None = None, *, wikitext: str = WIKITEXT, revid: int = 4242) -> None:
        self.files = dict(files or {})
        self.wikitext = wikitext
        self.in_lang: dict[str, str] = {}               # an article's text by its wiki's code, when it is another one
        self.revid = revid
        self.calls: list[str] = []

    def __call__(self, url: str, *, cap: int) -> bytes:
        self.calls.append(url)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if "wikidata.org" in url:
            item = q["ids"][0]
            site = q["sitefilter"][0]
            return json.dumps({"entities": {item: {"sitelinks": {site: {"title": f"Example {item}"}}}}}).encode()
        if "/w/api.php" in url:
            n = int("".join(ch for ch in q["titles"][0] if ch.isdigit()) or 0)   # one revision per item
            return json.dumps({"query": {"pages": [{"revisions": [{"revid": self.revid + n - 1}]}]}}).encode()
        if "action=raw" in url:
            wiki = str(urllib.parse.urlsplit(url).hostname).split(".")[0]
            return self.in_lang.get(wiki, self.wikitext).encode("utf-8")
        if url in self.files:
            return self.files[url]
        raise PackError("kit_download", f"couldn't download {url}: HTTP Error 404", url=url, status=404)


PROOFREADER = "Jane Doe Proofreader"                    # a made-up name, which must turn up nowhere
SCAN_TEXTS = ["En prøve på gården. Tallet er 4521.", "Åse så båten på fjorden.", "Café Olé står på Allé 7."]


def scan_pdf(pages: int = 3, *, size: tuple[float, float] = (300.0, 400.0), password: str = "",
             lines: int = 1) -> bytes:
    """A made-up book: ``n`` tenths of page ``n`` are black, in ``lines`` bars, so the pages can't be mistaken."""
    import pikepdf

    pdf = pikepdf.new()
    for n in range(1, pages + 1):
        page = pdf.add_blank_page(page_size=size)
        step = size[1] / lines
        bars = " ".join(f"0 {step * i} {size[0]} {step * n / 10} re f" for i in range(lines))
        page.Contents = pdf.make_stream(f"0 g {bars}".encode("ascii"))
    out = io.BytesIO()
    pdf.save(out, deterministic_id=not password,
             encryption=pikepdf.Encryption(owner=password, user=password) if password else False)
    return out.getvalue()


def scan_raw(body: str, *, level: int = 3) -> str:
    """A proofread page as Wikisource stores it, with its header, its footer and the proofreader's name."""
    return (f'<noinclude><pagequality level="{level}" user="{PROOFREADER}" />{{{{midtstilt|117 HEADER}}}}\n</noinclude>'
            f"{body}<noinclude>\n<references/> FOOTER</noinclude>")


class ScanWeb:
    """Wikisource, Commons and its file host, made up: ``books`` maps a file's name to its PDF, ``pages`` a page's
    title to its raw text. ``answer`` maps an address to a function that answers in its place. The addresses
    of files are asked for through the real opener with its redirects, everything else through ``_http_get``."""

    HOST = "https://upload.wikimedia.org/wikipedia/commons/a/ab/"

    def __init__(self, monkeypatch: pytest.MonkeyPatch, books: dict[str, bytes], pages: dict[str, str],
                 other: Any = None) -> None:
        import urllib.request

        self.books, self.pages, self.other = books, pages, other
        self.licence: dict[str, Any] = {"LicenseShortName": {"value": "Public domain"}}
        self.commons: dict[str, Any] = {}                # what Commons says otherwise about every file
        self.namespace = "Side"
        self.asked: list[str] = []                       # every address, in order
        self.files: list[str] = []                       # those of files
        self.answer: dict[str, Any] = {}
        self.open = 0                                    # answers of the file host that aren't closed yet
        self.read = 0                                    # the bytes read from them
        web = self

        class Https(urllib.request.BaseHandler):
            def __init__(self, *a: Any, **k: Any) -> None:
                pass

            def https_open(self, req: Any) -> Any:
                return web._file(req)

        monkeypatch.setattr(urllib.request, "HTTPSHandler", Https)
        monkeypatch.setattr(C, "_http_get", self)

    @classmethod
    def url(cls, name: str) -> str:
        return cls.HOST + urllib.parse.quote(name.replace(" ", "_"))

    def reply(self, url: str, body: Any = b"", code: int = 200, **headers: str) -> Any:
        import email.message
        import urllib.response

        web = self

        class Body:
            closed = False

            def __init__(self) -> None:
                self.f = io.BytesIO(body) if isinstance(body, bytes) else body

            def read(self, n: int = -1) -> bytes:
                got = self.f.read(n)
                web.read += len(got)
                return got

            def close(self) -> None:
                web.open -= not self.closed
                self.closed = True

        web.open += 1
        msg = email.message.Message()
        for k, v in headers.items():
            msg[k.replace("_", "-")] = v
        out = urllib.response.addinfourl(Body(), msg, url, code)       # type: ignore[arg-type]
        out.msg = "made up"                                            # type: ignore[attr-defined]
        return out

    def _file(self, req: Any) -> Any:
        url = req.full_url
        assert self.open == 0, "two files are fetched at the same time"
        assert req.get_header("User-agent") == C.USER_AGENT
        self.asked.append(url)
        self.files.append(url)
        if url in self.answer:
            return self.answer[url]()
        body = self.books[urllib.parse.unquote(url[len(self.HOST):]).replace("_", " ")]
        return self.reply(url, body, Content_Length=str(len(body)))

    def revid(self, title: str) -> int:
        return 9000 + list(self.pages).index(title)

    def __call__(self, url: str, *, cap: int) -> bytes:
        u = urllib.parse.urlsplit(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.hostname not in ("no.wikisource.org", "sv.wikisource.org", "commons.wikimedia.org"):
            return self.other(url, cap=cap)
        self.asked.append(url)
        if u.hostname == "commons.wikimedia.org":
            name = q["titles"].partition(":")[2]
            if name not in self.books:
                return json.dumps({"query": {"pages": [{"missing": True}]}}).encode()
            pdf = self.books[name]
            info = {"url": self.url(name) + "?utm_source=example", "size": len(pdf), "sha1": hashlib.sha1(pdf).hexdigest(),
                    "extmetadata": self.licence, **self.commons}
            return json.dumps({"query": {"pages": [{"imageinfo": [info]}]}}).encode()
        if q.get("action") == "raw":
            return self.pages[list(self.pages)[int(q["oldid"]) - 9000]].encode("utf-8")
        page = {"revisions": [{"revid": self.revid(q["titles"])}]} if q["titles"] in self.pages else {"missing": True}
        return json.dumps({"query": {"namespaces": {"104": {"name": self.namespace}}, "pages": [page]}}).encode()

    def scan(self, title: str, lang: str = "nb") -> C.CorpusScan:
        """The page's entry, made without a download."""
        name, number = title.partition(":")[2].rsplit("/", 1)
        pdf = self.books[name]
        raw = self.pages[title]
        return C.CorpusScan(lang, self.url(name), hashlib.sha256(pdf).hexdigest(), len(pdf), "public-domain",
                            int(number), "no", title, self.revid(title), hashlib.sha256(raw.encode()).hexdigest(),
                            "CC-BY-SA-4.0", int(C._page_quality(raw) or 0))


def scan_web(monkeypatch: pytest.MonkeyPatch, *, books: int = 3, texts: list[str] | None = None,
             other: Any = None, lines: int = 1) -> ScanWeb:
    """``books`` made-up books, page 2 of each proofread."""
    bodies = texts or SCAN_TEXTS
    return ScanWeb(monkeypatch, {f"Bok {i}.pdf": scan_pdf(3 + i, lines=lines) for i in range(books)},
                   {f"Side:Bok {i}.pdf/2": scan_raw(bodies[i % len(bodies)]) for i in range(books)}, other)


def all_platforms() -> frozenset[str]:
    return frozenset(p.key for p in platforms.PLATFORMS)


def register_fake(monkeypatch: pytest.MonkeyPatch, name: str = "fake", texts: list[str] | None = None) -> Any:
    eng = build.FakeEngine(languages=("en",), texts=texts, platforms=all_platforms())
    if name != "fake":
        eng.name = name
    monkeypatch.setitem(engines._REGISTRY, name, eng)
    return eng


def fake_manifest(font: bytes, *, engine: str = "fake", must: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "schema": 1, "id": "en", "version": "1.0.0", "requires_core": ">=0.1.0", "base": True, "title": "English",
        "languages": [{"tag": "en", "iso639_3": "eng", "role": "primary"}], "scripts": ["Latin"],
        "detect": {"osd_scripts": ["Latin"], "langid": {"codes": ["en"]}},
        "readers": {"default": {"engines": [{"id": engine, "engine": engine, "role": "reader",
                                             "params": {"lang": "en"}, "models": []}],
                                "pick": {"rule": "single", "version": 1, "params": {"reader": engine}},
                                "fallback": "none"}},
        "normalize": ["nfc"], "repairs": [], "fills": [], "models": [],
        "fonts": [{"key": "example-sans", "file": "ExampleSans-Regular.ttf", "covers": ["Latin"], "bytes": len(font),
                   "sha256": hashlib.sha256(font).hexdigest(), "source": FONT_URL, "licence": "OFL-1.1"}],
        "must_survive": must if must is not None else [{"name": "accents", "chars": "éá", "unit": "word", "floor": 0.0}],
        "bench": {"kit": "1.0", "corpus": "none", "platforms": {}},
    }


def fake_pack(tmp: Path, monkeypatch: pytest.MonkeyPatch, *, texts: list[str] | None = None,
              second: bool = False) -> tuple[Path, Path, FakeWeb]:
    """``packs/en`` read by fake engines, its font already in the work folder; (packs, work, web)."""
    register_fake(monkeypatch, "fake", texts)
    if second:
        register_fake(monkeypatch, "fakeb", texts)
    font = latin_font()
    packs, work = tmp / "packs", tmp / "work"
    (packs / "en").mkdir(parents=True)
    (packs / "en" / "manifest.json").write_text(json.dumps(fake_manifest(font), indent=2), encoding="utf-8")
    (packs / "en" / "OFL.txt").write_text("Example licence text for the test font.\n", encoding="utf-8")
    files = work / "en" / "files"
    files.mkdir(parents=True)
    (files / "ExampleSans-Regular.ttf").write_bytes(font)
    web = FakeWeb({FONT_URL: font, FONT2_URL: latin_font2(), THAI_FONT_URL: thai_font()})
    monkeypatch.setattr(C, "_http_get", web)
    return packs, work, web


def corpus_for(text: str = TEXT, *, pages: dict[str, int] | None = None, fonts: tuple = ()) -> C.Corpus:
    raw = text.encode("utf-8")
    t = C.CorpusText("url", "en", "Example", 0, "https://www.gutenberg.org/cache/epub/0/example.txt", hashlib.sha256(raw).hexdigest(),
                     "CC0-1.0")
    return C.Corpus("test-v1", (t,), fonts, pages or {"prose": 1, "form": 1, "microprint": 1, "mixed_script": 1})


def font_files(tmp: Path, *, thai: bool = False) -> list[Path]:
    out = [build.write_box_font(tmp / "ExampleSans-Regular.ttf", latin_chars(), family="Example Sans")]
    if thai:
        p = tmp / "ExampleThai-Regular.ttf"
        p.write_bytes(thai_font())
        out.append(p)
    return out


# --------------------------------------------------------------------------- the tests

def _render(tmp: Path, name: str, *, seed: int = 0, thai: bool = False) -> list[R.BenchPage]:
    c = corpus_for()
    (tmp / f"fonts-{name}").mkdir()
    fonts = font_files(tmp / f"fonts-{name}", thai=thai)
    return R.render_pages(c, fonts, tmp / name, seed=seed, texts={c.texts[0].sha256: TEXT})


def test_render_is_deterministic_for_a_seed(tmp_path: Path):
    a = _render(tmp_path, "a")
    b = _render(tmp_path, "b")
    assert [p.id for p in a] == [p.id for p in b]
    assert [p.truth for p in a] == [p.truth for p in b]
    assert [p.png.read_bytes() for p in a] == [p.png.read_bytes() for p in b]
    c = _render(tmp_path, "c", seed=7)
    assert [p.truth for p in c] != [p.truth for p in a]


def test_pages_cover_every_kind_and_condition(tmp_path: Path):
    pages = _render(tmp_path, "a", thai=True)
    kinds = {p.kind for p in pages}
    assert kinds == {"prose", "form", "microprint", "mixed_script"}
    for p in pages:
        assert p.dpi == R.CONDITIONS[p.cond]
        assert p.truth.strip()
        with Image.open(p.png) as im:
            assert im.mode == "L"
            assert abs(im.info["dpi"][0] - p.dpi) < 0.01
    clean = next(p for p in pages if p.id == "prose-0-clean")
    small = next(p for p in pages if p.id == "prose-0-small")
    with Image.open(clean.png) as a, Image.open(small.png) as b:
        assert a.size[0] > b.size[0] * 2
    form = next(p for p in pages if p.kind == "form")
    assert any(ch.isdigit() for ch in form.truth)
    mixed = next(p for p in pages if p.kind == "mixed_script")
    assert any(scripts.script_of(ch) == "Thai" for ch in mixed.truth)


def test_no_mixed_page_without_a_font_for_a_second_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(R, "MIXED_SAMPLES", {"Thai": R.MIXED_SAMPLES["Thai"]})
    pages = _render(tmp_path, "a", thai=False)
    assert not [p for p in pages if p.kind == "mixed_script"]


def test_load_pages_round_trips(tmp_path: Path):
    pages = _render(tmp_path, "a")
    again = R.load_pages(tmp_path / "a")
    assert [(p.id, p.truth, p.dpi, p.png) for p in pages] == [(p.id, p.truth, p.dpi, p.png) for p in again]
    with pytest.raises(PackError, match="kit render"):
        R.load_pages(tmp_path / "nothing")


def test_degrade_is_seeded():
    img = build.text_like(400, 300).convert("L")
    a, b, c = R.degrade(img, 1), R.degrade(img, 1), R.degrade(img, 2)
    assert a.mode == "L" and a.size == img.size
    assert a.tobytes() == b.tobytes()
    assert a.tobytes() != c.tobytes()


def test_canary_renders_to_the_same_bytes(tmp_path: Path):
    fonts = font_files(tmp_path, thai=True)
    text = "ตัวอย่าง example 4521"
    a = R.render_canary(text, fonts, tmp_path / "a.png")
    b = R.render_canary(text, list(fonts), tmp_path / "b.png")
    assert a.read_bytes() == b.read_bytes()
    with Image.open(a) as im:
        assert im.mode == "L" and round(im.info["dpi"][0]) == 300
    with pytest.raises(PackError, match="no font covers"):
        R.render_canary("中文", fonts, tmp_path / "c.png")


# --------------------------------------------------------------------------- shaping

THAI_LINE = "ที่ เมื่อ น้ำ ญี่ปุ่น"
UPPER_MARKS = (0x0E31, 0x0E34, 0x0E35, 0x0E36, 0x0E37, 0x0E47, 0x0E4D)   # above-base vowels and nikhahit
TONE_MARKS = (0x0E48, 0x0E49, 0x0E4A, 0x0E4B)


def shaping_font(tmp: Path) -> Path:
    """A box font (Latin and Thai) whose GPOS does what a real Thai font does to a tone mark: one
    that follows an upper vowel is lifted above it (+300 units), where unshaped text leaves it on the
    vowel. It also kerns "AV" (-250), so Latin runs need shaping too."""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.ttLib import TTFont

    chars = latin_chars() + "".join(chr(c) for c in sorted(scripts.SCRIPTS["Thai"].required))
    tt = TTFont(io.BytesIO(build.box_font(chars, family="Example Shaped")))
    upper = " ".join(build._glyph_name(c) for c in UPPER_MARKS)
    tone = " ".join(build._glyph_name(c) for c in TONE_MARKS)
    addOpenTypeFeaturesFromString(tt, f"""
languagesystem DFLT dflt;
languagesystem thai dflt;
languagesystem latn dflt;
@UPPER = [{upper}];
@TONE = [{tone}];
lookup LIFT {{ pos @TONE <0 300 0 0>; }} LIFT;
feature mark {{ pos @UPPER @TONE' lookup LIFT; }} mark;
feature kern {{ pos uni0041 uni0056 -250; }} kern;
""")
    path = tmp / "ExampleShaped-Regular.ttf"
    tt.save(str(path))
    return path


def _reference_line(font: Path, text: str, size: float, x: float, y: float, page: tuple[float, float],
                    dest: Path) -> Path:
    """``text`` drawn where HarfBuzz itself puts each glyph: shaped with uharfbuzz directly (not through
    fpdf2), then each glyph placed on its own with ``FPDF.text`` and rendered like a kit page."""
    import uharfbuzz as hb
    from fontTools.ttLib import TTFont
    from fpdf import FPDF

    face = hb.Face(font.read_bytes())
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hb.Font(face), buf, {})
    tt = TTFont(str(font))
    char_of = {tt.getGlyphID(name): chr(cp) for cp, name in tt.getBestCmap().items()}
    pdf = FPDF(unit="pt", format=page)
    pdf.set_margin(0)
    pdf.set_auto_page_break(False)
    pdf.add_page()
    pdf.add_font("Reference", fname=str(font))
    pdf.set_font("Reference", size=size)
    scale = size / face.upem
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        pdf.text(x + pos.x_offset * scale, y - pos.y_offset * scale, char_of[info.codepoint])
        x += pos.x_advance * scale
    pdf_path = dest.with_suffix(".pdf")
    pdf_path.write_bytes(bytes(pdf.output()))
    R._render_pdf(pdf_path, 300.0, dest)
    return dest


def _kit_line(font: Path, text: str, size: float, x: float, y: float, page: tuple[float, float], dest: Path, *,
              unshaped: bool = False) -> Path:
    """``text`` drawn by the kit's own line drawing (or, ``unshaped``, by a single ``FPDF.text``)."""
    fonts = R._load_fonts([font])
    pdf = R._new_pdf(fonts)
    pdf.add_page(format=page)
    if unshaped:
        pdf.set_font(fonts[0].family, size=size)
        pdf.text(x, y, text)
    else:
        R._draw_line(pdf, x, y, text, fonts, fonts[0], size)
    pdf_path = dest.with_suffix(".pdf")
    pdf_path.write_bytes(bytes(pdf.output()))
    R._render_pdf(pdf_path, 300.0, dest)
    return dest


def _ink_mismatch(got: Path, want: Path) -> float:
    """Pixels inked in one image and not the other, as a share of ``want``'s ink."""
    import numpy as np

    with Image.open(got) as a, Image.open(want) as b:
        x, y = np.asarray(a.convert("L")) < 128, np.asarray(b.convert("L")) < 128
    assert x.shape == y.shape and y.sum() > 1000
    return float((x ^ y).sum()) / float(y.sum())


@pytest.mark.parametrize("text", [THAI_LINE, "AVA example VAT 4521"], ids=["thai-marks", "latin-kerning"])
def test_lines_are_drawn_shaped(tmp_path: Path, text: str):
    font = shaping_font(tmp_path)
    geometry = (24.0, 12.0, 50.0, (420.0, 80.0))
    ref = _reference_line(font, text, *geometry, tmp_path / "reference.png")
    kit = _kit_line(font, text, *geometry, tmp_path / "kit.png")
    assert _ink_mismatch(kit, ref) < 0.005
    # The font's GPOS really moves glyphs: the same line drawn unshaped (the kit before 2026-11-06,
    # which lost the Thai pack's tone marks) is far off.
    unshaped = _kit_line(font, text, *geometry, tmp_path / "unshaped.png", unshaped=True)
    assert _ink_mismatch(unshaped, ref) > 0.03


def test_canary_is_drawn_shaped(tmp_path: Path):
    font = shaping_font(tmp_path)
    png = R.render_canary(THAI_LINE, [font], tmp_path / "canary.png")
    fonts = R._load_fonts([font])
    sizer = R._new_pdf(fonts)
    sizer.add_page()
    width = R._text_width(sizer, R._runs(THAI_LINE, fonts, fonts[0]) or [], R.CANARY_SIZE) + 2 * 24.0
    ref = _reference_line(font, THAI_LINE, R.CANARY_SIZE, 24.0, R.CANARY_SIZE * 1.55,
                          (max(width, 72.0), R.CANARY_SIZE * 2.4), tmp_path / "reference.png")
    assert _ink_mismatch(png, ref) < 0.005


def test_shaping_needs_the_kit_extra(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, "uharfbuzz", None)
    with pytest.raises(SetupError, match=r"pdfintake\[kit\]"):
        R.render_canary("example", font_files(tmp_path), tmp_path / "c.png")


def test_kit_render_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    from pdfintake.kit import cli

    packs, work, web = fake_pack(tmp_path, monkeypatch)
    common = ["--packs", str(packs), "--work", str(work)]
    assert cli.main(["kit", "corpus", "en", *common, "--wikipedia", "Q1", "--font", FONT_URL,
                     "--pages", "prose=1,form=1,microprint=0,mixed_script=0"]) == 0
    capsys.readouterr()
    # One Latin font: the bench needs two per script (DESIGN §3.6), so render stops before drawing.
    assert cli.main(["kit", "render", "en", *common, "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["error"]["code"] == "kit_fonts_too_few" and out["error"]["problems"] == [
        "Latin: 1 corpus font covers it, the bench needs at least 2"]
    assert not (work / "en" / "pages" / R.PAGES_FILE).exists()
    assert cli.main(["kit", "corpus", "en", *common, "--font", FONT2_URL]) == 0
    capsys.readouterr()
    assert cli.main(["kit", "render", "en", *common, "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["pages"] == 6 and out["by_kind"] == {"prose": 3, "form": 3}
    pages = R.load_pages(work / "en" / "pages")
    assert "Infobox" not in pages[0].truth and "Category" not in pages[0].truth
    # One seed for every render, so CI re-renders exactly these pages: there is no --seed.
    assert json.loads((work / "en" / "pages" / R.PAGES_FILE).read_text(encoding="utf-8"))["seed"] == R.BENCH_SEED
    assert cli.main(["kit", "render", "en", *common, "--seed", "7"]) == 2


def test_font_coverage_counts_fonts_per_script(tmp_path: Path):
    fonts = font_files(tmp_path, thai=True)
    assert R.font_coverage_problems(fonts, ["Latin"]) == ["Latin: 1 corpus font covers it, the bench needs at least 2"]
    second = build.write_box_font(tmp_path / "ExampleSerif-Regular.ttf", latin_chars(), family="Example Serif")
    assert R.font_coverage_problems([*fonts, second], ["Latin"]) == []
    assert R.font_coverage_problems([*fonts, second], ["Thai", "Latin"]) == [
        "Thai: 1 corpus font covers it, the bench needs at least 2"]
    c = corpus_for()
    with pytest.raises(PdfIntakeError) as exc:
        R.render_pages(c, fonts, tmp_path / "p", texts={c.texts[0].sha256: TEXT}, scripts=["Thai", "Latin"])
    assert exc.value.code == "kit_fonts_too_few" and exc.value.exit_code == 1


# --------------------------------------------------------------------------- the canary's PNG encoding

def _pattern(w: int = 40, h: int = 12) -> bytes:
    return bytes(((x * 7 + y * 13) % 256) if (x // 5 + y // 3) % 2 else 255 for y in range(h) for x in range(w))


@pytest.mark.parametrize("data", [b"", b"a", b"abcabcabcabc" * 100, bytes(range(256)) * 9, b"\xff" * 70000 + b"x"])
def test_deflate_fixed_round_trips_through_any_inflater(data: bytes):
    import zlib

    assert zlib.decompress(R.deflate_fixed(data), -15) == data


def test_the_canary_png_is_the_same_bytes_from_any_zlib_build():
    """The Linux CI runners drew canary-en.png with the same pixels as macOS and Windows (one pixel
    digest on all three) but 7412 bytes against 7333: Pillow's wheels compress with zlib-ng on macOS
    and Windows and classic zlib on Linux. png_bytes writes its own deflate stream, so this digest
    is what every OS gets. Changing it re-pins every pack's canary (`pdfintake kit wheel <id>`)."""
    png = R.png_bytes(_pattern(), 40, 12, dpi=300)
    assert hashlib.sha256(png).hexdigest() == "1ace8e66e2c30797199fb6c1cf78dd805fe3fc73e3126321ef7bc06256b17087"
    with Image.open(io.BytesIO(png)) as im:
        assert (im.mode, im.size, im.tobytes()) == ("L", (40, 12), _pattern())
        assert im.info["dpi"] == pytest.approx((300, 300), abs=0.01)


def test_render_canary_never_saves_the_png_through_pillow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Pillow's PNG encoder compresses with the platform's zlib build; the canary goes through
    png_bytes instead. (fpdf2 still deflates the throwaway PDF, which only changes how the pages are
    stored, not the pixels pdfium draws from them.)"""
    def no(*a: Any, **k: Any) -> Any:
        raise AssertionError("the canary was saved through Pillow")

    monkeypatch.setattr(Image.Image, "save", no)
    fonts = font_files(tmp_path)
    png = R.render_canary("Sunlight 4521", fonts, tmp_path / "canary-xx.png")
    first = png.read_bytes()
    assert first.startswith(b"\x89PNG") and R.render_canary("Sunlight 4521", fonts, tmp_path / "again.png").read_bytes() == first


# --------------------------------------------------------------------------- texts in several languages

def made_up(lang: str, count: int = 400) -> str:
    """``count`` words that only ``lang`` has: ``nbord1 nbord2 ...``."""
    return " ".join(f"{lang}ord{i}" for i in range(count))


def corpus_in(order: list[str], pages: dict[str, int] | None = None) -> tuple[C.Corpus, dict[str, str]]:
    """A corpus with one made-up text per entry of ``order`` (languages), and the texts by their hash."""
    texts, by_sha = [], {}
    for i, lang in enumerate(order):
        body = made_up(lang) if order.count(lang) == 1 else f"{made_up(lang)} {lang}del{i}"
        sha = hashlib.sha256(body.encode()).hexdigest()
        texts.append(C.CorpusText("url", lang, f"Example {i}", 0, f"https://www.gutenberg.org/cache/epub/0/{i}.txt", sha,
                                  "CC0-1.0"))
        by_sha[sha] = body
    return C.Corpus("test-v1", tuple(texts), (), pages or dict(C.DEFAULT_PAGES)), by_sha


def two_fonts(tmp: Path, *, thai: bool = False) -> list[Path]:
    second = tmp / "ExampleSerif-Regular.ttf"
    second.write_bytes(latin_font2())
    return [*font_files(tmp, thai=thai), second]


FOUR = ["nb", "nn", "da", "sv"]
# The truths of a one-language corpus' pages, hashed before a corpus could have several languages.
ONE_LANGUAGE_TRUTH = "54c0e5ab9e856892c98da91caa3f1d164a9a890b185a035f2984961150c02026"


def fonts_drawn(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Fills with (image name, the fonts its page is drawn with) as ``render_pages`` runs."""
    drawn: list[tuple[str, str]] = []
    real_png = R._render_pdf

    def spy(pdf: Path, dpi: float, dest: Path) -> Any:
        import pikepdf

        with pikepdf.open(pdf) as doc:
            names = {str(f["/BaseFont"]) for page in doc.pages for f in page.Resources.Font.values()}
        drawn.append((dest.name, " ".join(sorted(names))))
        return real_png(pdf, dpi, dest)

    monkeypatch.setattr(R, "_render_pdf", spy)
    return drawn


def test_each_page_holds_one_language_of_several(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    drawn = fonts_drawn(monkeypatch)
    c, texts = corpus_in(FOUR, {"prose": 8, "form": 4, "microprint": 4, "mixed_script": 2})
    pages = R.render_pages(c, two_fonts(tmp_path, thai=True), tmp_path / "pages", texts=texts)
    assert len({p.id for p in pages}) == len(pages)
    turns: dict[str, list[str]] = {}
    for p in pages:
        assert len(p.languages) == 1, p.id
        words = {w[:2] for w in p.truth.split() if w[2:5] == "ord"}
        assert words == set(p.languages), p.id                      # the truth holds words of the page's language only
        if p.cond == "clean":
            turns.setdefault(p.kind, []).append(p.languages[0])
    assert turns["prose"] == FOUR * 2
    assert turns["form"] == turns["microprint"] == FOUR and turns["mixed_script"] == ["nb", "nn"]
    # Prose has two pages a language: one with each font.
    fonts: dict[str, set[str]] = {}
    for (_name, font), p in zip(drawn, pages):
        if p.kind == "prose":
            fonts.setdefault(p.languages[0], set()).add(font)
    assert {lang: len(f) for lang, f in fonts.items()} == dict.fromkeys(FOUR, 2)


@pytest.mark.parametrize("order", [["nb", "sv"], ["sv", "nb"]])
def test_a_font_draws_the_pages_only_if_it_has_the_letters_of_every_language(tmp_path: Path, order: list[str],
                                                                             monkeypatch: pytest.MonkeyPatch):
    """A page leaves out the words its font can't draw, so a font that lacks one language's letters would
    give that language empty or foreign pages."""
    drawn = fonts_drawn(monkeypatch)
    c, texts = corpus_in(order, {"prose": 6, "form": 2, "microprint": 2, "mixed_script": 0})
    swedish = next(t.sha256 for t in c.texts if t.lang == "sv")
    texts[swedish] = " ".join(f"svörd{i}" for i in range(400))
    plain = build.write_box_font(tmp_path / "ExamplePlain-Regular.ttf", [chr(x) for x in range(0x20, 0x7F)],
                                 family="Example Plain")
    pages = R.render_pages(c, [plain, *two_fonts(tmp_path)], tmp_path / "pages", texts=texts)
    assert len(pages) == len(drawn) == 30
    assert not [name for name, font in drawn if "Plain" in font]
    assert all({w[:2] for w in p.truth.split() if w[2:5] in ("ord", "örd")} == set(p.languages) for p in pages)


def test_texts_no_font_can_draw_together_are_refused(tmp_path: Path):
    """An English text among a Thai pack's: neither font has the letters of both languages."""
    c, texts = corpus_in(["th", "en"])
    texts[c.texts[0].sha256] = "กขค งจฉ ชซฌ " * 100
    with pytest.raises(PdfIntakeError, match=r"every one of their languages \(th, en\)") as info:
        R.render_pages(c, two_fonts(tmp_path, thai=True), tmp_path / "pages", texts=texts)
    assert info.value.code == "kit_fonts_too_few" and info.value.exit_code == 1
    assert not (tmp_path / "pages" / R.PAGES_FILE).exists()


def test_one_languages_pages_say_nothing_new(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A corpus in one language keeps its texts' own order, its fonts' turns, and writes the ``pages.json`` it
    always wrote."""
    drawn = fonts_drawn(monkeypatch)
    c, texts = corpus_in(["sv", "sv", "sv"], {"prose": 3, "form": 1, "microprint": 0, "mixed_script": 0})
    joined = " ".join(texts[t.sha256] for t in c.texts).split()
    pages = R.render_pages(c, two_fonts(tmp_path), tmp_path / "pages", texts=texts)
    assert {p.languages for p in pages} == {()}
    rows = json.loads((tmp_path / "pages" / R.PAGES_FILE).read_text(encoding="utf-8"))["pages"]
    assert {tuple(r) for r in rows} == {("id", "cond", "kind", "png", "dpi", "truth")}
    assert hashlib.sha256("\n".join(p.truth for p in pages).encode()).hexdigest() == ONE_LANGUAGE_TRUTH
    # The fonts take turns page by page, and every kind starts with the first one.
    assert len(drawn) == len(pages)
    turns = {name.rsplit("-", 1)[0]: "Serif" if "Serif" in font else "Sans" for name, font in drawn}
    assert turns == {"prose-0": "Sans", "prose-1": "Serif", "prose-2": "Sans", "form-0": "Sans"}
    assert joined.index("svdel0") < joined.index("svdel1") < joined.index("svdel2")


def test_pages_json_keeps_each_pages_language(tmp_path: Path):
    c, texts = corpus_in(["nb", "sv"], {"prose": 2, "form": 0, "microprint": 0, "mixed_script": 0})
    pages = R.render_pages(c, two_fonts(tmp_path), tmp_path / "pages", texts=texts)
    again = R.load_pages(tmp_path / "pages")
    assert [p.languages for p in again] == [p.languages for p in pages] == [("nb",)] * 3 + [("sv",)] * 3
    # A file from before pages named a language still loads.
    path = tmp_path / "pages" / R.PAGES_FILE
    raw = json.loads(path.read_text(encoding="utf-8"))
    for row in raw["pages"]:
        del row["languages"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert {p.languages for p in R.load_pages(tmp_path / "pages")} == {()}


def test_a_language_without_words_is_named(tmp_path: Path):
    c, texts = corpus_in(["nb", "sv"])
    texts[c.texts[1].sha256] = "\n"
    with pytest.raises(PackError, match="no words to render in sv") as info:
        R.render_pages(c, two_fonts(tmp_path), tmp_path / "pages", texts=texts)
    assert info.value.code == "kit_corpus_empty"


# --------------------------------------------------------------------------- bilingual pages

OLD_KINDS = {"prose": 4, "form": 2, "microprint": 1, "mixed_script": 1}


def bilingual_corpus(pages: int = 8) -> tuple[C.Corpus, C.Corpus, dict[str, str]]:
    """A made-up Hungarian corpus, the same one with German texts and bilingual pages, and the texts by
    their hash. The German words hold a letter that no Hungarian one has."""
    c, texts = corpus_in(["hu", "hu", "de"], OLD_KINDS)
    texts[c.texts[2].sha256] = " ".join(f"deörd{i} ß{i}ä" for i in range(400))
    asked = C.Bilingual("de", pages, "äÄß", 0.3)
    return dataclasses.replace(c, texts=c.texts[:2]), dataclasses.replace(c, bilingual=asked), texts


def test_bilingual_pages_come_after_the_others_and_change_none_of_them(tmp_path: Path):
    alone, with_german, texts = bilingual_corpus()
    # A font without the German letters draws the old pages as before, and no bilingual one.
    plain = build.write_box_font(tmp_path / "ExamplePlain-Regular.ttf", [chr(x) for x in range(0x20, 0x7F)],
                                 family="Example Plain")
    fonts = [plain, *two_fonts(tmp_path, thai=True)]
    before = R.render_pages(alone, fonts, tmp_path / "before", texts=texts)
    after = R.render_pages(with_german, fonts, tmp_path / "after", texts=texts)
    assert len(before) == 24 and len(after) == 24 + 24
    for old, new in zip(before, after):
        assert dataclasses.replace(new, png=old.png) == old and new.png.read_bytes() == old.png.read_bytes()
    for pdf in sorted((tmp_path / "before" / "pdf").iterdir()):
        assert (tmp_path / "after" / "pdf" / pdf.name).read_bytes() == pdf.read_bytes(), pdf.name
    assert [p.id for p in after[24:]] == [f"bilingual-{i}-{cond}" for i in range(8) for cond in R.CONDITIONS]
    rows = [json.loads((tmp_path / d / R.PAGES_FILE).read_text(encoding="utf-8"))["pages"] for d in ("before", "after")]
    assert rows[1][:24] == rows[0]


def test_a_bilingual_page_takes_turns_of_four_lines_in_one_font(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    layouts: list[Any] = []
    draw = R._draw
    monkeypatch.setattr(R, "_draw", lambda layout, *a: (layouts.append(layout), draw(layout, *a))[1])
    _alone, c, texts = bilingual_corpus()
    pages = [p for p in R.render_pages(c, two_fonts(tmp_path), tmp_path / "pages", texts=texts) if p.kind == "bilingual"]
    drawn = layouts[-8:]
    for layout, p in zip(drawn, pages[::3]):
        assert len({(font.path, size) for _text, font, size in layout.lines}) == 1
        assert {size for _text, _font, size in layout.lines} == {R.PROSE_SIZE}
        lines = p.truth.split("\n")
        assert lines == [text for text, _font, _size in layout.lines] and len(lines) > 40
        for i, line in enumerate(lines):
            assert ("ß" in line) is (i // 4 % 2 == 1) and ("huord" in line) is (i // 4 % 2 == 0), (p.id, i)
    assert len({layout.lines[0][1].path for layout in drawn}) == 2                  # the fonts take turns page by page
    assert len({p.truth for p in pages}) == 8
    assert {(p.languages, p.letters) for p in pages} == {(("hu", "de"), "äÄß")}
    assert [p for p in R.load_pages(tmp_path / "pages") if p.kind == "bilingual"] == pages


def test_bilingual_pages_need_a_shared_script_and_a_font_for_both(tmp_path: Path):
    _alone, c, texts = bilingual_corpus()
    german = c.texts[2].sha256
    plain = build.write_box_font(tmp_path / "ExamplePlain-Regular.ttf", [chr(x) for x in range(0x20, 0x7F)],
                                 family="Example Plain")
    for body, fonts, code in ((texts[german], [plain], "kit_fonts_too_few"),
                              # It draws every word but one: the letters it lacks are the ones that count.
                              (f"{made_up('de')} heiß", [plain], "kit_fonts_too_few"),
                              ("กขค งจฉ ชซฌ " * 100, two_fonts(tmp_path, thai=True), "kit_bilingual"),
                              ("\n", two_fonts(tmp_path), "kit_corpus_empty")):
        with pytest.raises(PdfIntakeError) as info:
            R.render_pages(c, fonts, tmp_path / "pages", texts={**texts, german: body})
        assert info.value.code == code
        assert not (tmp_path / "pages" / R.PAGES_FILE).exists()
    # Without letters to count, the font must still draw the second language's words.
    figure_only = dataclasses.replace(c, bilingual=C.Bilingual("de", 8))
    with pytest.raises(PdfIntakeError, match="no font that can draw both hu and de"):
        R.render_pages(figure_only, [plain], tmp_path / "pages", texts=texts)


def test_letters_that_the_packs_own_texts_hold_are_refused(tmp_path: Path):
    """The pack's readers write them anyway, so the floor would pass with the repair taken out."""
    _alone, c, texts = bilingual_corpus()
    own = c.texts[0].sha256
    asked = dataclasses.replace(c, bilingual=C.Bilingual("de", 8, "äÄÖß", 0.3))
    # A few names from the other language are no reason to refuse.
    stray = {**texts, own: texts[own] + " Gößchen" * C.STRAY_WORDS}
    fonts = two_fonts(tmp_path)                 # once: Windows can't write over a font that is still in use
    drawn = R.render_pages(asked, fonts, tmp_path / "pages", texts=stray)
    assert sum(p.kind == "bilingual" for p in drawn) == 24
    with pytest.raises(PdfIntakeError, match="hold the letters Ö too.*only letters that hu doesn't have") as info:
        R.render_pages(asked, fonts, tmp_path / "none", texts={**texts, own: texts[own] + " zöld" * 6})
    assert info.value.code == "kit_bilingual" and not list((tmp_path / "none").iterdir())   # before any page is drawn


def test_a_letter_is_shared_when_more_than_stray_words_hold_it():
    assert C.shared_letters("äÖß", ["zöld"] * 6 + ["ház"] * 5994) == []                         # one word of a thousand
    assert C.shared_letters("äÖß", ["zöld"] * 6 + ["ház"] * 5993) == ["Ö"]
    assert C.shared_letters("äÖß", ["zöld"] * 5) == [] and C.shared_letters("", ["zöld"] * 6) == []


# --------------------------------------------------------------------------- pages for the mixed-script sweep

def _entry(path: Path, url: str) -> dict[str, Any]:
    raw = path.read_bytes()
    return {"family": C.font_family(url), "url": url, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "licence": C.FONT_LICENCE}


def sweep_corpus(tmp: Path, order: list[str], pages: dict[str, int] | None = None, *,
                 foreign: str | None = None) -> tuple[C.Corpus, C.Corpus, dict[str, str], list[Path]]:
    """A corpus with a Latin font that has Greek too, the same one with two pages for the sweep and their font
    first in its list, the texts by their hash, and the fonts of the second corpus. ``foreign``: the letters of
    that font (default Thai ones and no others)."""
    c, texts = corpus_in(order, pages or OLD_KINDS)
    greek = "".join(sorted({ch for s in R.MIXED_SAMPLES["Greek"] for ch in s}))
    own = build.write_box_font(tmp / "ExampleSans-Regular.ttf", latin_chars() + greek, family="Example Sans")
    serif = tmp / "ExampleSerif-Regular.ttf"
    serif.write_bytes(latin_font2())
    thai = tmp / "ExampleThai-Regular.ttf"
    thai.write_bytes(thai_font() if foreign is None else build.box_font(foreign, family="Example Thai"))
    fonts = (_entry(own, FONT_URL), _entry(serif, FONT2_URL))
    without = dataclasses.replace(c, fonts=fonts)
    asked = dataclasses.replace(c, fonts=(_entry(thai, THAI_FONT_URL), *fonts),
                                sweep_mixed=C.SweepMixed("Thai", 2, "ExampleThai"))
    assert C.from_json(C.to_json(asked)) == asked
    return without, asked, texts, [thai, own, serif]


def _scripts_in(text: str) -> set[str]:
    return {s for ch in text if (s := scripts.script_of(ch)) in scripts.SCRIPTS}


@pytest.mark.parametrize("latin_too", [False, True], ids=["thai-font", "thai-and-latin-font"])
def test_the_sweeps_pages_come_last_and_change_none_of_the_others(tmp_path: Path, latin_too: bool):
    """Their font would draw the older pages too if it could: a Thai one the lines of the mixed page where no
    other font has a second script, one with Latin letters any page."""
    foreign = latin_chars() + "".join(map(chr, sorted(scripts.SCRIPTS["Thai"].required))) if latin_too else None
    without, asked, texts, fonts = sweep_corpus(tmp_path, ["hu", "hu"], foreign=foreign)
    before = R.render_pages(without, fonts[1:], tmp_path / "before", texts=texts, scripts=["Latin"])
    after = R.render_pages(asked, fonts, tmp_path / "after", texts=texts, scripts=["Latin"])
    assert len(before) == 24 and [p.id for p in after[24:]] == [f"mixed_sweep-{i}-{c}" for i in range(2) for c in R.CONDITIONS]
    for old, new in zip(before, after):
        assert dataclasses.replace(new, png=old.png) == old and new.png.read_bytes() == old.png.read_bytes(), old.id
    for pdf in sorted((tmp_path / "before" / "pdf").iterdir()):
        assert (tmp_path / "after" / "pdf" / pdf.name).read_bytes() == pdf.read_bytes(), pdf.name
    rows = [json.loads((tmp_path / d / R.PAGES_FILE).read_text(encoding="utf-8"))["pages"] for d in ("before", "after")]
    assert rows[1][:24] == rows[0]
    # The older mixed page keeps the script it always had.
    assert [_scripts_in(p.truth) for p in after if p.kind == "mixed_script"] == [{"Latin", "Greek"}] * 3


def test_the_sweeps_font_never_fills_an_empty_mixed_page(tmp_path: Path):
    """The pack's own fonts have no second script here, so the corpus has no mixed page, with the key or not."""
    _without, asked, texts, fonts = sweep_corpus(tmp_path, ["hu"])
    font_files(tmp_path)                                                       # ExampleSans, without Greek
    pages = R.render_pages(asked, fonts, tmp_path / "pages", texts=texts)
    assert {p.kind for p in pages} == {"prose", "form", "microprint", "mixed_sweep"}


def test_the_sweeps_font_is_none_of_the_packs_two(tmp_path: Path):
    every = latin_chars() + "".join(map(chr, sorted(scripts.SCRIPTS["Thai"].required)))
    _without, asked, texts, fonts = sweep_corpus(tmp_path, ["hu"], foreign=every)
    asked = dataclasses.replace(asked, fonts=asked.fonts[:2])
    with pytest.raises(PdfIntakeError, match="Latin: 1 corpus font covers it.*; ExampleThai isn't counted") as info:
        R.render_pages(asked, fonts[:2], tmp_path / "pages", texts=texts, scripts=["Latin"])
    assert info.value.code == "kit_fonts_too_few"
    # Without Thai it is the wrong font: another Latin one wouldn't help.
    fonts[0].write_bytes(build.box_font(latin_chars(), family="Example Thai"))
    with pytest.raises(PdfIntakeError, match=r"ExampleThai-Regular\.ttf \(ExampleThai\) can't draw the Thai lines"):
        R.render_pages(asked, fonts[:2], tmp_path / "pages", texts=texts, scripts=["Latin"])


def test_a_page_for_the_sweep_is_prose_with_thai_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    drawn = fonts_drawn(monkeypatch)
    _without, asked, texts, fonts = sweep_corpus(tmp_path, FOUR)
    everything = R.render_pages(asked, fonts, tmp_path / "pages", texts=texts)
    pages = [p for p in everything if p.kind == "mixed_sweep"]
    assert [p.languages for p in pages] == [("nb",)] * 3 + [("nn",)] * 3
    assert [p.dpi for p in pages[:3]] == list(R.CONDITIONS.values())
    for p in pages:
        lines = p.truth.split("\n")
        thai = [ln for ln in lines if "Thai" in _scripts_in(ln)]
        assert len(lines) == 16 and thai == list(R.MIXED_SAMPLES["Thai"]) * 2, p.id
        assert {w[:2] for ln in lines if ln not in thai for w in ln.split()} == set(p.languages), p.id
        assert _scripts_in(p.truth) == {"Latin", "Thai"}
    assert len({p.truth for p in pages}) == 2
    # The Thai font has no digits: those of its second line come from a font of the pack.
    assert all("Thai" in font and "Sans" in font for name, font in drawn if name.startswith("mixed_sweep"))
    assert not [name for name, font in drawn if "Thai" in font and not name.startswith("mixed_sweep")]
    assert R.load_pages(tmp_path / "pages") == everything


def test_a_font_without_the_sweeps_script_is_an_error_that_names_it(tmp_path: Path):
    _without, asked, texts, fonts = sweep_corpus(tmp_path, ["hu"], foreign=latin_chars())
    with pytest.raises(PdfIntakeError, match=r"ExampleThai-Regular\.ttf \(ExampleThai\) can't draw the Thai lines") as info:
        R.render_pages(asked, fonts, tmp_path / "pages", texts=texts)
    assert info.value.code == "kit_fonts_too_few" and not list((tmp_path / "pages").iterdir())   # before any page
    # Another font of the corpus that has the script doesn't stand in for it.
    also = tmp_path / "ExampleSerif-Regular.ttf"
    also.write_bytes(build.box_font(latin_chars() + "".join(map(chr, sorted(scripts.SCRIPTS["Thai"].required))),
                                    family="Example Serif"))
    with pytest.raises(PdfIntakeError, match="can't draw the Thai lines"):
        R.render_pages(asked, fonts, tmp_path / "pages", texts=texts)
    with pytest.raises(PackError, match=r"ExampleThai-Regular\.ttf \(ExampleThai\) isn't among"):
        R.render_pages(asked, fonts[1:], tmp_path / "pages", texts=texts)


def test_the_sweeps_pages_need_a_latin_pack_and_enough_words(tmp_path: Path):
    _without, asked, _texts, fonts = sweep_corpus(tmp_path, ["hu"], {"prose": 0, "form": 0, "microprint": 0, "mixed_script": 0})
    only = asked.texts[0].sha256
    with pytest.raises(PackError, match="too few words in hu for a page with lines in Thai") as info:
        R.render_pages(asked, fonts, tmp_path / "pages", texts={only: "huord1 huord2"})
    assert info.value.code == "kit_corpus_empty" and not (tmp_path / "pages" / R.PAGES_FILE).exists()
    # Texts in Greek, and no manifest at hand to name the scripts: the texts say it.
    with pytest.raises(PdfIntakeError, match="this one is in Greek") as refused:
        R.render_pages(asked, fonts, tmp_path / "pages", texts={only: "Ένα παράδειγμα κειμένου " * 90})
    assert refused.value.code == "kit_sweep_mixed"


# --------------------------------------------------------------------------- scanned pages

def _bar(png: Path) -> float:
    """The share of the page's height that is black: page ``n`` of a made-up book has ``n`` tenths."""
    with Image.open(png) as im:
        assert im.mode == "L"
        hist = im.histogram()
    return round(sum(hist[:128]) / sum(hist), 2)


def test_scanned_pages_come_last_and_change_none_of_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """After the sweep's pages too, whose font and texts they share nothing with."""
    web = scan_web(monkeypatch)
    _plain, asked, texts, fonts = sweep_corpus(tmp_path, ["hu", "hu"])
    with_scans = dataclasses.replace(asked, scans=tuple(web.scan(t, "hu") for t in web.pages))
    before = R.render_pages(asked, fonts, tmp_path / "before", texts=texts, scripts=["Latin"])
    after = R.render_pages(with_scans, fonts, tmp_path / "after", texts=texts, scripts=["Latin"], cache=tmp_path / "cache")
    n = len(before)
    assert n == 24 + 6 and [p.id for p in after[n:]] == [f"scan-{i}-real" for i in range(3)]
    for old, new in zip(before, after):
        assert dataclasses.replace(new, png=old.png) == old and new.png.read_bytes() == old.png.read_bytes(), old.id
    rows = [json.loads((tmp_path / d / R.PAGES_FILE).read_text(encoding="utf-8"))["pages"] for d in ("before", "after")]
    assert rows[1][:n] == rows[0] and all("book" not in row for row in rows[0])
    assert R.load_pages(tmp_path / "after") == after
    assert C.PAGE_KINDS == ("prose", "form", "microprint", "mixed_script") and list(R.CONDITIONS) == ["clean", "scan", "small"]


def test_a_scanned_page_is_the_page_it_names_drawn_once_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 network_attempts: list[tuple[str, str]]):
    web = scan_web(monkeypatch)
    c = dataclasses.replace(corpus_for(), scans=tuple(web.scan(t, lang) for t, lang in zip(web.pages, ("nb", "da", "nb"))))
    pages = [p for p in R.render_pages(c, font_files(tmp_path), tmp_path / "pages", texts={c.texts[0].sha256: TEXT},
                                       cache=tmp_path / "cache") if p.kind == "scan"]
    assert [(p.cond, p.dpi, p.languages, p.letters) for p in pages] == [("real", 300.0, (lang,), "") for lang in ("nb", "da", "nb")]
    assert [p.truth for p in pages] == SCAN_TEXTS and [p.book for p in pages] == [s.sha256 for s in c.scans]
    for p in pages:
        assert _bar(p.png) == 0.2                                     # page 2, not 1 and not 3
        with Image.open(p.png) as im:
            assert im.size == (1250, 1667) and round(im.info["dpi"][0]) == 300
    assert len(list((tmp_path / "pages").glob("scan-*"))) == 3
    written = (tmp_path / "pages" / R.PAGES_FILE).read_text(encoding="utf-8")
    assert "HEADER" not in written and "FOOTER" not in written and PROOFREADER not in written
    assert not network_attempts


@pytest.mark.parametrize(("side", "dpi"), [(2000.0, 278.0), (2800.0, None)])
def test_a_very_large_page_says_its_real_dpi_or_is_refused(side: float, dpi: float | None, tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch):
    """The renderer keeps to 60 megapixels: 2000 points a side come out at 278 dpi, 2800 at 199."""
    web = ScanWeb(monkeypatch, {"Bok.pdf": scan_pdf(1, size=(side, side))}, {"Side:Bok.pdf/1": scan_raw("Et ord.")})
    c = dataclasses.replace(corpus_for(pages={"prose": 1}), scans=(web.scan("Side:Bok.pdf/1"),))
    out = tmp_path / "pages"

    def render() -> list[R.BenchPage]:
        return R.render_pages(c, font_files(tmp_path), out, texts={c.texts[0].sha256: TEXT})

    if dpi is None:
        with pytest.raises(PackError, match=r"scans\[0\].*: the page is so large that it can only be drawn at 199 dpi.* needs 200"):
            render()
        assert not list(out.glob("scan-*"))
        return
    page = render()[-1]
    assert page.kind == "scan" and page.dpi == dpi and R.load_pages(out)[-1].dpi == dpi
    with Image.open(page.png) as im:
        assert im.size[0] == pytest.approx(side * dpi / 72, abs=1)


@pytest.mark.parametrize(("pdf", "page", "said"), [
    (scan_pdf(2), 3, "page 3 of a PDF with 2 pages"), (b"%PDF-1.7 nothing more", 1, "can't be opened as a PDF"),
    (scan_pdf(1, password="made-up"), 1, "can't be opened as a PDF .*need a password")], ids=["short", "broken", "locked"])
def test_a_scan_that_cant_be_drawn_is_named_by_its_place(pdf: bytes, page: int, said: str, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch):
    title = f"Side:Bok.pdf/{page}"
    web = ScanWeb(monkeypatch, {"Good.pdf": scan_pdf(3), "Bok.pdf": pdf},
                  {"Side:Good.pdf/1": scan_raw("Et ord."), title: scan_raw("Et ord.")})
    c = dataclasses.replace(corpus_for(pages={"prose": 1}), scans=tuple(web.scan(t) for t in web.pages))
    with pytest.raises(PackError, match=rf"^\$\.scans\[1\] of corpus\.json: .*{said}") as info:
        R.render_pages(c, font_files(tmp_path), tmp_path / "pages", texts={c.texts[0].sha256: TEXT})
    assert info.value.code == "kit_scan" and not (tmp_path / "pages" / R.PAGES_FILE).exists()
