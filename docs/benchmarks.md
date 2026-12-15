# Benchmarks

How well each release of pdfintake reads, how fast, and how big its output is, measured the same way for every release since 0.1.0. Each release is installed the way a user installs it and reads the same pages, so a change between two releases is a change in pdfintake (or in the libraries it pulled in that day), not in the test.

![Character accuracy, digit accuracy, seconds per page and output size per page, by release](benchmarks/history.svg)

<!-- bench-history:start -->
No releases are recorded yet.
<!-- bench-history:end -->

## Per pack

The newest measured release, a row per language pack. Every run file in [`benchmarks/`](benchmarks/) also breaks each pack down by page condition (clean, scan, small) and page kind (prose, form, microprint, mixed script), and gives each page's scores.

<!-- bench-packs:start -->
No release has been measured yet.
<!-- bench-packs:end -->

## What is measured

- **The pages.** Every pack's bench pages, drawn by the kit (`pdfintake kit render`) from the public texts its `packs/<id>/corpus.json` pins, with the pinned fonts and seed 0, in three conditions: clean at 300 dpi, a simulated scan at 200 dpi, and small print at 110 dpi. That is 24 pages for most packs and 45 for Thai, 261 in all. The pages are drawn once and every release reads the same bytes: the run checks each page against its SHA-256 before reading it. The pages are images, so the benchmark measures the path a scan or a photo takes. A born-digital PDF, whose text pdfintake keeps or repairs rather than reads, isn't on the measured path.
- **The dataset pin.** The `dataset` in `history.json` is the corpus id every pack pins (`public-v1`) and a revision made from all ten pins (each `public-v1@<sha256 of the corpus>`). A changed corpus changes the revision and starts a new line on the chart.
- **The install.** From 0.5.1 a release carries its wheel: it is downloaded from the release and checked against the release's SHA-256 digest. An older release is installed from its tag. Either way with `uv tool install --python 3.14` into a fresh tool folder, with the dependencies as they stood the day the release was published (uv's `--exclude-newer`). Each pack is fetched the way that release fetches it, from its own pack index. A release is measured before it's published, from the wheel built for it, so its numbers are in place when it's tagged; the wheel it publishes differs only in its description, which holds the README's table.
- **The run.** One page at a time: `pdfintake run PAGE -o OUT --force-lang PACK --fetch never --no-thorough --json` (`--no-thorough` where the release has it), in a cache made afresh for that page, holding the installed packs and nothing an earlier page left behind. Seconds per page is the wall time of that whole command, start-up included. When several releases are measured together, they take turns page by page: every release reads a page before any reads the next, and the release that goes first moves on by one each page, so whatever else the Mac is doing falls on every release alike.
- **The scores.** The output's text layer is compared with the text the page was drawn from. Character accuracy is 1 minus the character error rate: the edit distance between the two, with runs of whitespace folded to one space, over the length of the drawn text. Digit accuracy is the same over the digits alone. A page's errors count up to its own length, and a page that fails counts as read empty.
- **The figures.** Within a pack the accuracies are pooled over its pages (all errors over all characters) and seconds and KB are means per page. A release's figure in the chart and the table above is the plain mean of the ten packs' figures, so each language counts the same whatever its page count.
- **The variants.** `standard` is the default readers. `thorough` is thorough mode, which also reads every page with its model on a Mac with Apple silicon; it's its own series, measured from 0.5.6 on.
- **The Mac.** Each entry names the Mac it ran on. Runs on another Mac start their own line.

A release that can't be measured the same way, or that changed nothing a run touches, is listed with the reason instead of numbers.

## Measuring a release

From a checkout of this repo, with `pdfintake[kit]` installed and uv on the path:

```
python tools/bench_release.py render --out ~/bench/inputs
python tools/bench_release.py run --version X.Y.Z --inputs ~/bench/inputs --scratch ~/bench/work
python tools/bench_release.py backfill --versions X.Y.Z A.B.C --inputs ~/bench/inputs --scratch ~/bench/work --out-dir docs/benchmarks
python tools/bench_release.py record --run docs/benchmarks/run-X.Y.Z-standard-DATE.json --mac-id ID
python scripts/bench_history.py render
python tools/bench_release.py table
```

`render` draws the pages outside the repo (they hold the corpus text, which stays out of the repo). `run` installs the release in its own folder, reads every page and writes the run file; `--variant thorough` measures thorough mode instead, and `--candidate` measures a wheel built for a release that isn't published yet. `backfill` measures several releases together, turn by turn: it installs and sets up all of them first, keeps each scored page as it goes so a second start picks up where the first stopped, and writes how far it is to `progress.json` in the scratch folder. `record` adds the run to `history.json`, and `no-run` adds a release without a run, with the reason. The release script refuses to tag a version that has no entry, or while the chart isn't drawn from `history.json` as it stands; the tests do the same for the per-pack table.
