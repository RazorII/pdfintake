"""The no-text stop: ``read`` asks the text detector once whether an image has any text at all.

Two halves. With a stub detector and test_flow's fake readers: who asks it, when, and that an error
in it never costs a page. With the real detector (the base pack's pinned models; those tests skip,
naming the files, without them): which pictures it stops and which it doesn't. Every picture is drawn
here and goes through the real assembly and render, so the detector sees what ``read`` would show it.
"""

from __future__ import annotations

import gc
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont, ImageOps, features

from conftest import pinned_asset
from fixtures import build
from pdfintake import flow, fsutil, ocrtext
from pdfintake.errors import EngineFailure, IntegrityError, PackError
from pdfintake.ocr.engines import rapid
from pdfintake.ocrtext import ReadOptions

from test_flow import Env, env, image_pdf, page_image, text_pdf, untouched  # noqa: F401
from test_read import codes_of, left_behind, read_all, read_one

SIZE = (2339, 1755)
PAPER = 235
LETTER = ("Dear Example, thanks", "see you on Friday", "Total 4521 units", "Reference AB123456")
LABEL = ("Example Street 21", "Opening hours 9 to 17")


@pytest.fixture(autouse=True)
def _no_saved_passwords(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Never this computer's saved password list."""
    from pdfintake import passwords

    monkeypatch.setattr(passwords, "_config_root", lambda: tmp_path / "config")


# --------------------------------------------------------------------------- with a stub detector

class Stub:
    """A detector that gives its answers in turn (the last one for good) and counts."""

    def __init__(self, *answers: Any) -> None:
        self.answers, self.sizes, self.closed = list(answers), [], 0

    def has_text(self, page: Any) -> bool:
        self.sizes.append(page.size)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def opens(monkeypatch: pytest.MonkeyPatch) -> Callable[[Any], list[str]]:
    """Give the batch this detector (or have the open raise this error); returns the list of opens."""
    def give(detector: Any) -> list[str]:
        opened: list[str] = []

        def open_it(base: Any) -> Any:
            opened.append(base.manifest.id)
            if isinstance(detector, Exception):
                raise detector
            return detector

        monkeypatch.setattr(flow, "_open_text_detector", open_it)
        return opened
    return give


def photo(path: Path) -> Path:
    page_image().save(path)
    return path


def ask_the_stop(paths: list[Path]) -> bool:
    """``flow._no_text`` on the document ``read`` would have assembled from ``paths``."""
    options = ReadOptions(no_text_stop=True)
    opts = options.run_options()
    batch = flow._Batch(opts, paths)
    d = flow._Doc(paths, "image", opts, batch, flow._new_record(paths, opts, batch), reading=True, no_text_stop=True)
    d.seal = flow.InputSeal.take(paths)
    d.work = fsutil.work_dir("work", "no-text-stop")
    try:
        flow._prepare_images(d)
        return flow._no_text(d)
    finally:
        flow._remove_work(d.work)


def test_run_never_asks_it(env: Env, tmp_path: Path, untouched, opens):
    stub = Stub(False)
    opened = opens(stub)
    inputs = [photo(tmp_path / "One.png"), photo(tmp_path / "Two.png"), image_pdf(tmp_path / "Scan.pdf"),
              text_pdf(tmp_path / "Printed.pdf")]
    untouched(*inputs)
    for paths, options in ((inputs[:2], {}), (inputs[:2], {"separate": True}), (inputs[2:], {}),
                           (inputs[:1], {"plan_only": True})):
        for rec in flow.run(paths, flow.RunOptions(overwrite=True, **options)):
            assert rec.exit == 0
    assert opened == [] and stub.sizes == []
    assert env.reader.reads != []


def test_only_an_image_is_asked_about_and_only_when_it_is_on(env: Env, tmp_path: Path, untouched, opens):
    stub = Stub(False)
    opened = opens(stub)
    picture, scan = photo(tmp_path / "Photo.png"), image_pdf(tmp_path / "Scan.pdf")
    untouched(picture, scan)
    assert "4521" in read_one(scan, no_text_stop=True).lines[0].text
    assert "4521" in read_one(picture).lines[0].text                      # off is the default
    assert "4521" in read_one(picture, no_text_stop=False).lines[0].text
    assert opened == []
    assert read_one(picture, no_text_stop=True).lines[0].text == ""
    assert opened == ["en"]


def test_a_stopped_image_is_finished(env: Env, tmp_path: Path, untouched, opens, monkeypatch: pytest.MonkeyPatch):
    stub = Stub(False)
    opens(stub)
    src = photo(tmp_path / "Photo.png")
    untouched(src)
    for name in ("_open_voter", "_open_osd", "_orient", "_language_plan", "_ensure_packs"):
        monkeypatch.setattr(flow, name, lambda *a, **k: pytest.fail("something ran after the stop"))
    got = read_one(src, no_text_stop=True)
    assert [(p.text, p.layer, p.flags) for p in got.lines] == [("", "none", ["no_text_found"])]
    assert (got.route, sorted(got.engines or {}), got.packs, codes_of(got)) == ("ocr", ["rapidocr"], [], [])
    assert got.options is not None and got.options["no_text_stop"] is True
    assert env.reader.reads == env.checker.reads == [] and env.fetches == []


def test_the_detector_sees_the_picture_at_the_size_the_orientation_vote_does(env: Env, tmp_path: Path, opens):
    stub = Stub(False)
    opens(stub)
    read_one(photo(tmp_path / "Photo.png"), no_text_stop=True)
    assert [max(size) for size in stub.sizes] == [pytest.approx(842 * flow.VOTE_DPI / 72, abs=2)]


@pytest.mark.parametrize("answers, stops", [((False, True), False), ((True,), False), ((False,), True)])
def test_the_stop_speaks_for_every_page(env: Env, tmp_path: Path, opens, answers: tuple[bool, ...], stops: bool):
    """``read`` makes one page of one image; if a document ever has more, one with text is enough."""
    opens(Stub(*answers))
    assert ask_the_stop([photo(tmp_path / "One.png"), photo(tmp_path / "Two.png")]) is stops


def test_one_detector_serves_the_call_and_is_closed_after_it(env: Env, tmp_path: Path, untouched, opens):
    stub = Stub(False, True, False)
    opened = opens(stub)
    paths = [photo(tmp_path / f"Photo {n}.png") for n in (1, 2, 3)]
    untouched(*paths)
    before = left_behind(env.cache)
    options = ReadOptions(no_text_stop=True)
    with ocrtext.reading(options, paths) as batch:
        got = [ocrtext.read_document(p, options, batch, input_no=n) for n, p in enumerate(paths, start=1)]
        assert stub.closed == 0
    del batch
    gc.collect()
    assert opened == ["en"] and stub.closed == 1
    assert ["4521" in g.lines[0].text for g in got] == [False, True, False]
    assert env.work_left() == [] and left_behind(env.cache) == before


@pytest.mark.parametrize("problem", [
    EngineFailure("rapidocr_unavailable", "made up", engine="rapidocr", use_id="no_text_stop", state="missing_model"),
    PackError("pack_broken", "made up", pack="en"), IntegrityError("hash_mismatch", "made up"),
    ImportError("made up")], ids=lambda e: type(e).__name__)
def test_a_detector_that_cant_open_means_read_it(env: Env, tmp_path: Path, untouched, opens, problem: Exception):
    opened = opens(problem)
    paths = [photo(tmp_path / f"Photo {n}.png") for n in (1, 2)]
    untouched(*paths)
    got = read_all(*paths, no_text_stop=True)
    assert all("4521" in g.lines[0].text for g in got)
    assert opened == ["en"]                                               # and it isn't tried for every input


def test_a_detector_that_fails_means_read_it(env: Env, tmp_path: Path, untouched, opens):
    opens(Stub(RuntimeError("made up")))
    src = photo(tmp_path / "Photo.png")
    untouched(src)
    assert "4521" in read_one(src, no_text_stop=True).lines[0].text


def test_a_page_that_cant_be_rendered_for_it_means_read_it(env: Env, tmp_path: Path, untouched, opens,
                                                          monkeypatch: pytest.MonkeyPatch):
    from pdfintake.pdf.render import Renderer

    opens(Stub(False))
    src = photo(tmp_path / "Photo.png")
    untouched(src)
    original = Renderer.render_scaled

    def fail_once(self: Any, *args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(Renderer, "render_scaled", original)
        raise MemoryError
    monkeypatch.setattr(Renderer, "render_scaled", fail_once)
    assert "4521" in read_one(src, no_text_stop=True).lines[0].text


# --------------------------------------------------------------------------- with the real detector

@pytest.fixture
def stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Whether the stop fires on a picture: the real assembly, render and detector, through ``_no_text``."""
    models = {f"en:{key}": pinned_asset("en", key) for key in (rapid.VOTER_DET_KEY, rapid.VOTER_REC_KEY)}
    detector = rapid.open_detector(models)
    monkeypatch.setattr(flow._Batch, "text_detector", lambda self: detector)

    def ask(picture: Image.Image, name: str = "picture.png", **save: Any) -> bool:
        path = tmp_path / name
        picture.save(path, **save)
        return ask_the_stop([path])
    yield ask
    detector.close()


def font(size: int) -> Any:
    if not features.check("freetype2"):
        pytest.skip("Pillow was built without FreeType, so it can't draw a readable test page")
    return ImageFont.truetype(str(pinned_asset("en", "noto-sans")), size)


def write(img: Image.Image, lines: Sequence[str], size: int, fill: Any, xy: tuple[int, int]) -> Image.Image:
    draw, face = ImageDraw.Draw(img), font(size)
    for n, line in enumerate(lines):
        draw.text((xy[0], xy[1] + n * size * 1.7), line, fill=fill, font=face)
    return img


def paper() -> Image.Image:
    return Image.new("RGB", SIZE, (PAPER, PAPER, PAPER - 6))


def scene(seed: int) -> Image.Image:
    return build.photo_like(*SIZE, seed=seed)


@pytest.mark.parametrize("levels", [12, 10, 8, 6])
def test_print_a_few_levels_darker_than_the_paper_isnt_stopped(stopped, levels: int):
    assert not stopped(write(paper(), LETTER, 36, (PAPER - levels,) * 3, (500, 600)), dpi=(200, 200))


@pytest.mark.parametrize("levels", [18, 12, 8])
def test_a_faded_receipt_on_a_dark_table_isnt_stopped(stopped, levels: int):
    """The picture uses the full range already, so stretching it as a whole would change nothing."""
    img = scene(5)
    ImageDraw.Draw(img).rectangle((700, 300, 1500, 1500), fill=(PAPER, PAPER, PAPER - 6))
    write(img, LETTER, 36, (PAPER - levels,) * 3, (800, 500))
    assert ImageOps.grayscale(img).getextrema()[0] < 40
    assert not stopped(img, dpi=(200, 200))


@pytest.mark.parametrize("seed", range(6))
def test_a_photo_without_text_is_stopped(stopped, seed: int):
    assert stopped(scene(seed))


def test_blank_paper_is_stopped(stopped):
    assert stopped(paper())
    assert stopped(Image.new("L", (850, 1100), 255))


@pytest.mark.parametrize("noise", [2, 6, 12])
def test_a_grey_wall_with_camera_noise_is_stopped(stopped, noise: int):
    import numpy as np

    grain = np.random.default_rng(1).normal(0, noise, (SIZE[1], SIZE[0], 1))
    wall = np.clip(np.full((SIZE[1], SIZE[0], 3), 150.0) + grain, 0, 255).astype("uint8")
    assert stopped(Image.fromarray(wall))


@pytest.mark.parametrize("slant", [0, 12])
@pytest.mark.parametrize("size", [60, 40, 30, 24, 20, 16])
def test_small_print_on_a_sign_in_a_photo_isnt_stopped(stopped, size: int, slant: int):
    img = build.photo_like(4032, 3024, seed=1)
    sign = Image.new("RGB", (size * 13, size * 4), (245, 245, 245))
    write(sign, LABEL, size, (20, 20, 20), (size, size // 2))
    mask = Image.new("L", sign.size, 255)
    if slant:
        sign, mask = (i.rotate(slant, expand=True, resample=Image.Resampling.BICUBIC) for i in (sign, mask))
    img.paste(sign, (1800, 1400), mask)
    assert not stopped(img, "picture.jpg", quality=92, dpi=(300, 300))


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_turned_page_isnt_stopped(stopped, turn: int):
    page = write(paper(), LETTER, 30, (30, 30, 30), (500, 600))
    assert not stopped(page.rotate(turn, expand=True))


def test_transparency_is_judged_as_it_is_assembled(stopped):
    """Words hidden in fully transparent pixels aren't on the page; words drawn in the alpha channel are."""
    hidden = write(paper(), LETTER, 36, (0, 0, 0), (500, 600)).convert("RGBA")
    hidden.putalpha(0)
    drawn = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    drawn.putalpha(ImageOps.invert(ImageOps.grayscale(write(Image.new("RGB", SIZE, "white"), LETTER, 36, "black",
                                                            (500, 600)))))
    assert stopped(hidden)
    assert not stopped(drawn)


# --------------------------------------------------------------------------- beside the real readers

def test_the_stop_leaves_every_reader_as_it_was(tmp_path: Path, untouched, monkeypatch: pytest.MonkeyPatch):
    """rapidocr keeps a call's ``use_rec=False`` in the object, so a session the stop shared with a
    reader or the orientation check would read nothing afterwards, without an error. The page is
    upside down, and Tesseract's second opinion is off: only an orientation check that still reads
    turns it. The detector's own answers are counted, because a stop that never opened would give the
    same texts: every page would simply be read."""
    from pdfintake.langpacks import store

    try:
        store.base()
    except PackError as exc:
        pytest.skip(f"the English base pack (pdfintake-data-en) can't be loaded: {exc.code}")
    monkeypatch.setattr(flow, "_open_osd", lambda base: None)
    empty, page, last = tmp_path / "Empty.png", tmp_path / "Page.png", tmp_path / "Last.png"
    scene(3).save(empty)
    write(paper(), LETTER, 40, (30, 30, 30), (300, 300)).rotate(180).save(page, dpi=(200, 200))
    scene(4).save(last)
    untouched(empty, page, last)
    alone = read_one(page, no_text_stop=False)
    assert "4521" in alone.lines[0].text and "Friday" in alone.lines[0].text
    answers: list[bool] = []
    has_text = rapid._Detector.has_text

    def counted(self: Any, *args: Any, **kwargs: Any) -> bool:
        answers.append(has_text(self, *args, **kwargs))
        return answers[-1]
    monkeypatch.setattr(rapid._Detector, "has_text", counted)
    for order in ([empty, page, last], [page, empty], [page, page]):
        answers.clear()
        results = read_all(*order, no_text_stop=True)
        assert answers == [path == page for path in order]
        for path, got in zip(order, results):
            want = alone.lines[0].text if path == page else ""
            assert bool(got.packs) == (path == page)                      # no reader ran on a stopped photo
            assert got.lines[0].text == want and ("no_text_found" in got.lines[0].flags) == (path != page)
    assert not [t for t in threading.enumerate() if t.name == f"rapidocr-{rapid.DETECTOR_USE_ID}"]
