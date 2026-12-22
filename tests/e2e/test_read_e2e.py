"""End to end: ``read``'s core with the real engines, held to its rule on made-up pages.

Nothing here replaces a seam but the saved passwords' folder: the packaged index, the installed English
data wheel and the real readers, as in ``test_run_e2e.py``, whose pages and skip this file uses. Each
file is read and then run, and ``test_read.assert_read_equals_run`` compares the two page by page, and
that reading left nothing in the cache. ``test_read.py`` has the same comparison with fake readers for
what a real one can't be made to do.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pikepdf")
pytest.importorskip("pypdfium2")

from fixtures import build  # noqa: E402
from fixtures import refusal_shells as rs  # noqa: E402

from test_read import assert_read_equals_run, assert_read_equals_text, codes_of, locked, with_xmp  # noqa: E402

from test_run_e2e import (MOON, PAGE_DPI, SUN, WATER, _network_blocked, _require_base_pack, photo,  # noqa: E402
                          png16, sixteen_bit, text_image, word_recall)

RECEIPT = ["Receipt 4711", "Two lamps and one table, delivered on the third of May",
           "Total amount 1290 units, paid in cash", "Guarantee until the end of next year",
           "Example Furniture Company, Sample Street 12"]
OLD_WORDS = "Old scanner words that only the old layer has"


@dataclass
class Real:
    """What the real engines work with: a cache of this file's own, and the base pack's font to draw pages."""

    cache: Path
    font: Path


@pytest.fixture(scope="module")
def used_cache(tmp_path_factory: pytest.TempPathFactory) -> Real:
    """A cache one run has used. A pack's first use keeps its self-check's result and links its models, for
    ``run`` and ``read`` alike and with nothing from a document; with that done, a read may leave nothing."""
    from pdfintake import flow

    font = _require_base_pack().asset_path("noto-sans")
    folder = tmp_path_factory.mktemp("read-e2e")
    first = folder / "First.png"
    first.write_bytes(build.png_bytes(text_image(MOON, font), dpi=PAGE_DPI))
    with _network_blocked() as attempts, pytest.MonkeyPatch.context() as mp:
        mp.setenv("PDFINTAKE_CACHE", str(folder / "cache"))
        rec = flow.run([first], flow.RunOptions(thorough=False))[0]
        assert rec.exit == 0 and rec.output is not None and attempts == []
    return Real(folder / "cache", font)


@pytest.fixture
def real(used_cache: Real, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network_attempts: list[tuple[str, str]]):
    from pdfintake import passwords

    monkeypatch.setenv("PDFINTAKE_CACHE", str(used_cache.cache))
    monkeypatch.setattr(passwords, "_config_root", lambda: tmp_path / "config")
    yield used_cache
    assert network_attempts == []


def page_of(img: Any, *texts: build.TextSpec, **spec: Any) -> build.PageSpec:
    """A page that is the picture ``img``, with any text drawn over it."""
    return build.PageSpec(width=img.width * 72.0 / PAGE_DPI, height=img.height * 72.0 / PAGE_DPI,
                          images=(build.ImageSpec(img),), texts=texts, **spec)


def hidden(*lines: str) -> tuple[build.TextSpec, ...]:
    return tuple(build.TextSpec(t, x=40.0, y=340.0 - 22 * i, size=9.0, mode=3) for i, t in enumerate(lines))


def printed(text: str = "Printed contract words for Jane Doe") -> build.PageSpec:
    return build.PageSpec(texts=(build.TextSpec(text),))


def faded(font: Path) -> Any:
    """A page whose heading is black and whose other lines have all but gone: 247 on paper of 250."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("L", (1600, 1100), 250)
    draw, face = ImageDraw.Draw(img), ImageFont.truetype(str(font), 44)
    for i, line in enumerate(RECEIPT):
        draw.text((90, 110 + 100 * i), line, font=face, fill=0 if i == 0 else 247)
    return img


def recall(want: list[str], text: str) -> bool:
    return word_recall(want, text) >= 0.9


def test_scans_blank_backs_photos_and_printed_pages(real: Real, tmp_path: Path):
    from PIL import Image

    src = build.write_pdf(tmp_path / "Pages.pdf", [
        page_of(text_image(WATER, real.font)), page_of(Image.new("L", (1600, 1100), 252)),
        page_of(photo().convert("L")), printed(), page_of(text_image(SUN, real.font))])
    got = assert_read_equals_run(src, real)
    assert recall(WATER, got.lines[0].text) and recall(SUN, got.lines[4].text)
    assert "no_text_found" in got.lines[1].flags and "no_text_layer" not in got.lines[1].flags
    assert got.route == "ocr" and "rapidocr" in (got.engines or {})


def test_a_mixed_pdf_of_five_pages(real: Real, tmp_path: Path):
    img = text_image(WATER, real.font)
    src = build.write_pdf(tmp_path / "Mixed.pdf", [
        printed(), page_of(img), page_of(img, *hidden("Old invisible words 999")), build.PageSpec(),
        page_of(img, build.TextSpec("Visible stamp COPY", x=60, y=40))])
    got = assert_read_equals_run(src, real)
    assert recall(WATER, got.lines[1].text) and recall(WATER, got.lines[2].text)
    assert "999" not in got.lines[2].text and "COPY" in got.lines[4].text


def test_turned_pages(real: Real, tmp_path: Path):
    img = text_image(WATER, real.font)
    src = build.write_pdf(tmp_path / "Turned.pdf", [
        page_of(img.rotate(90, expand=True)), page_of(img.rotate(180)), page_of(text_image(SUN, real.font))])
    got = assert_read_equals_run(src, real)
    assert all(recall(WATER, p.text) for p in got.lines[:2])


@pytest.mark.parametrize("name", ["upright.png", "sideways.jpg", "upside-down.jpg", "deep.png", "photo.jpg"])
def test_images(real: Real, tmp_path: Path, name: str):
    img = text_image(WATER, real.font)
    src = tmp_path / name
    src.write_bytes({
        "upright.png": lambda: build.png_bytes(img, dpi=PAGE_DPI),
        "sideways.jpg": lambda: build.jpeg_bytes(img.convert("RGB").rotate(90, expand=True), orientation=6),
        "upside-down.jpg": lambda: build.jpeg_bytes(img.convert("RGB").rotate(180)),
        "deep.png": lambda: png16(sixteen_bit(img)),
        "photo.jpg": lambda: build.jpeg_bytes(photo()),
    }[name]())
    got = assert_read_equals_run(src, real)
    assert len(got.lines) == 1 and (name == "photo.jpg" or recall(WATER, got.lines[0].text))


def test_copies_of_signed_and_archival_scans(real: Real, tmp_path: Path):
    scan = page_of(text_image(MOON, real.font))
    files = {"Signed.pdf": rs._sign(build.pdf_bytes([scan]), box=(300, 40, 500, 90)),
             "SignedPrinted.pdf": rs._sign(build.pdf_bytes([printed(), scan]), box=(300, 50, 500, 100)),
             "Archive.pdf": with_xmp(build.pdf_bytes([scan]), rs.XMP_PDFA_2B)}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
        got = assert_read_equals_run(tmp_path / name, real)
        assert recall(MOON, got.lines[-1].text) and got.lines[-1].layer == "pdfintake"


def test_an_old_layer_over_an_unreadable_picture(real: Real, tmp_path: Path):
    scan, dim = page_of(text_image(WATER, real.font)), build.photo_like(1600, 1100, mode="L", seed=77)
    data = build.pdf_bytes([scan, page_of(dim, *hidden(OLD_WORDS))])
    src = tmp_path / "Two.pdf"
    src.write_bytes(data)
    got = assert_read_equals_run(src, real, old_words={2})
    assert OLD_WORDS in got.lines[1].text and got.lines[1].layer == "other"
    # The same file, locked: the old words come from the opened copy.
    src, pw, own = locked(tmp_path / "Locked.pdf", data, tmp_path)
    got = assert_read_equals_run(src, real, old_words={2}, own=own, passwords_file=pw)
    assert OLD_WORDS in got.lines[1].text
    # Alone, run has nothing to add and writes nothing.
    alone = build.write_pdf(tmp_path / "Alone.pdf", [page_of(dim, *hidden(OLD_WORDS))])
    assert OLD_WORDS in assert_read_equals_text(alone, real).lines[0].text


def test_a_faded_scan_keeps_its_old_layer(real: Real, tmp_path: Path):
    # The readers see the heading alone, too little to name a language by, so the longer old text stays.
    src = build.write_pdf(tmp_path / "Faded.pdf", [page_of(faded(real.font), *hidden(*RECEIPT))])
    got = assert_read_equals_run(src, real, old_words={1})
    assert recall(RECEIPT, got.lines[0].text) and got.route == "ocr"


def test_a_garbled_old_layer_gives_way_to_what_was_read(real: Real, tmp_path: Path):
    src = build.write_pdf(tmp_path / "Garbled.pdf", [
        page_of(faded(real.font), *hidden(*["\x01\x02\x03\x04\x05\x06" * 8] * 6))])
    got = assert_read_equals_run(src, real)
    assert "4711" in got.lines[0].text and "layer_shrank" in got.lines[0].flags


def test_a_scan_whose_language_has_no_pack_here_keeps_a_good_old_layer(real: Real, tmp_path: Path):
    # Cyrillic print, drawn with the base pack's own font; the old layer's letters are what a Latin
    # font can write of it. No pack reads the script, so the reader's Latin guess is no better.
    lines = ["\u0414\u043e\u0433\u043e\u0432\u043e\u0440 \u0430\u0440\u0435\u043d\u0434\u044b 4521",
             "\u0421\u0440\u043e\u043a \u043e\u0434\u0438\u043d \u0433\u043e\u0434"]
    old = [f"Dogovor arendy kvartiry nomer 4521, stroka {n} iz dvenadtsati" for n in range(1, 13)]
    src = build.write_pdf(tmp_path / "Lease.pdf", [page_of(text_image(lines, real.font), *hidden(*old))])
    got = assert_read_equals_run(src, real, old_words={1}, fetch="never")
    assert old[0] in got.lines[0].text


def test_a_broken_font_map_is_repaired(real: Real, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from fixtures import garbled as G
    from pdfintake import flow
    from pdfintake.pdf import fontprog

    chars = "".join(chr(c) for c in range(0x20, 0x7F))
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "ExampleSerif-Regular.ttf").write_bytes(G.shape_font(chars).data)
    refs = fontprog.ReferenceIndex([tmp_path / "fonts"])
    monkeypatch.setattr(flow, "_font_index", lambda: refs)
    lines = ["Quarterly figures for Jane Doe", "and a total of 4521 units"]
    src = G.garbled_pdf(tmp_path / "Report.pdf", [G.Page(G.lines_of(lines))],
                        [G.FontSpec(G.shape_font(chars, order=chars[::-1], cmap=False, names=False))])
    got = assert_read_equals_run(src, real)
    assert "Quarterly" in got.lines[0].text and "4521" in got.lines[0].text
    assert (got.options or {})["font_maps_repaired"] is True


def test_a_form_run_refuses(real: Real, tmp_path: Path):
    src = tmp_path / "Form.pdf"
    src.write_bytes(rs.xfa())
    got = assert_read_equals_text(src, real, code="xfa")
    assert codes_of(got) == ["xfa"] and got.route == "layer"
