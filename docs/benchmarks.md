# Benchmarks

How well each release of pdfintake reads, how fast, and how big its output is, measured the same way for every release since 0.1.0. Each release is installed the way a user installs it and reads the same pages, so a change between two releases is a change in pdfintake (or in the libraries it pulled in that day), not in the test.

![Character accuracy, digit accuracy, seconds per page and output size per page, by release](benchmarks/history.svg)

<!-- bench-history:start -->
| Version | Date | Mac | Dataset | Character accuracy (%) ↑ | Digit accuracy (%) ↑ | Seconds per page (s) ↓ | Output size per page (KB) ↓ | Raw run |
|---|---|---|---|---|---|---|---|---|
| 0.1.0 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.54 | 97.12 | 14.24 | 1019.8 | [`run-0.1.0-standard-2026-12-15.json`](benchmarks/run-0.1.0-standard-2026-12-15.json) |
| 0.2.0 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.54 | 97.12 | 9.51 | 1019.8 | [`run-0.2.0-standard-2026-12-15.json`](benchmarks/run-0.2.0-standard-2026-12-15.json) |
| 0.3.0 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.54 | 97.12 | 9.54 | 1019.8 | [`run-0.3.0-standard-2026-12-15.json`](benchmarks/run-0.3.0-standard-2026-12-15.json) |
| 0.4.0 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.4 | 97.16 | 9.36 | 1019.7 | [`run-0.4.0-standard-2026-12-15.json`](benchmarks/run-0.4.0-standard-2026-12-15.json) |
| 0.4.1 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.4 | 97.16 | 9.33 | 1019.7 | [`run-0.4.1-standard-2026-12-15.json`](benchmarks/run-0.4.1-standard-2026-12-15.json) |
| 0.5.0 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.4 | 97.16 | 9.34 | 1019.7 | [`run-0.5.0-standard-2026-12-15.json`](benchmarks/run-0.5.0-standard-2026-12-15.json) |
| 0.5.1 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.4 | 97.16 | 9.24 | 1020.1 | [`run-0.5.1-standard-2026-12-15.json`](benchmarks/run-0.5.1-standard-2026-12-15.json) |
| 0.5.2 | 2026-11-29 | no run: Only help text and install hints changed; nothing a run reads. |  |  |  |  |  |  |
| 0.5.3 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.4 | 97.16 | 9.28 | 1020.1 | [`run-0.5.3-standard-2026-12-15.json`](benchmarks/run-0.5.3-standard-2026-12-15.json) |
| 0.5.4 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.63 | 97.16 | 9.21 | 1018.6 | [`run-0.5.4-standard-2026-12-15.json`](benchmarks/run-0.5.4-standard-2026-12-15.json) |
| 0.5.5 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.63 | 97.16 | 9.12 | 1018.6 | [`run-0.5.5-standard-2026-12-15.json`](benchmarks/run-0.5.5-standard-2026-12-15.json) |
| 0.5.6 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.63 | 97.16 | 9.23 | 1018.6 | [`run-0.5.6-standard-2026-12-15.json`](benchmarks/run-0.5.6-standard-2026-12-15.json) |
| 0.5.6 | 2026-12-15 | MacBook Pro, Apple M5 Pro, 64 GB (thorough) | `public-v1` @`7df6bfc9dfb5` | 95.24 | 96.09 | 21.83 | 1018.7 | [`run-0.5.6-thorough-2026-12-15.json`](benchmarks/run-0.5.6-thorough-2026-12-15.json) |
| 0.5.7 | 2026-12-16 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.84 | 97.5 | 8.58 | 1018.6 | [`run-0.5.7-standard-2026-12-16.json`](benchmarks/run-0.5.7-standard-2026-12-16.json) |
| 0.5.7 | 2026-12-16 | MacBook Pro, Apple M5 Pro, 64 GB (thorough) | `public-v1` @`7df6bfc9dfb5` | 95.77 | 96.47 | 21.23 | 1018.7 | [`run-0.5.7-thorough-2026-12-16.json`](benchmarks/run-0.5.7-thorough-2026-12-16.json) |
| 0.5.8 | 2026-12-18 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.91 | 97.36 | 8.63 | 1018.6 | [`run-0.5.8-standard-2026-12-18.json`](benchmarks/run-0.5.8-standard-2026-12-18.json) |
| 0.5.8 | 2026-12-18 | MacBook Pro, Apple M5 Pro, 64 GB (thorough) | `public-v1` @`7df6bfc9dfb5` | 95.83 | 96.21 | 21.19 | 1018.7 | [`run-0.5.8-thorough-2026-12-18.json`](benchmarks/run-0.5.8-thorough-2026-12-18.json) |
| 0.5.9 | 2026-12-24 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.91 | 97.33 | 8.68 | 1018.6 | [`run-0.5.9-standard-2026-12-24.json`](benchmarks/run-0.5.9-standard-2026-12-24.json) |
| 0.5.9 | 2026-12-25 | MacBook Pro, Apple M5 Pro, 64 GB (thorough) | `public-v1` @`7df6bfc9dfb5` | 95.83 | 96.19 | 21.2 | 1018.7 | [`run-0.5.9-thorough-2026-12-25.json`](benchmarks/run-0.5.9-thorough-2026-12-25.json) |
| 0.6.0 | 2026-12-27 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`7df6bfc9dfb5` | 95.91 | 97.25 | 8.7 | 1018.6 | [`run-0.6.0-standard-old-pages.json`](benchmarks/run-0.6.0-standard-old-pages.json) |
| 0.6.0 | 2026-12-27 | MacBook Pro, Apple M5 Pro, 64 GB | `public-v1` @`8a49cdb9411a` | 95.66 | 97.23 | 9.08 | 1019.4 | [`run-0.6.0-standard-2026-12-27.json`](benchmarks/run-0.6.0-standard-2026-12-27.json) |
| 0.6.0 | 2026-12-28 | MacBook Pro, Apple M5 Pro, 64 GB (thorough) | `public-v1` @`7df6bfc9dfb5` | 95.83 | 96.13 | 21.24 | 1018.7 | [`run-0.6.0-thorough-old-pages.json`](benchmarks/run-0.6.0-thorough-old-pages.json) |
| 0.6.0 | 2026-12-28 | MacBook Pro, Apple M5 Pro, 64 GB (thorough) | `public-v1` @`8a49cdb9411a` | 95.58 | 96.04 |  | 1019.5 | [`run-0.6.0-thorough-2026-12-28.json`](benchmarks/run-0.6.0-thorough-2026-12-28.json) |
| 0.6.0 | 2026-12-29 | MacBook Air, Apple M1, 16 GB | `public-v1` @`8a49cdb9411a` | 95.66 | 97.27 | 22.23 | 1019.4 | [`run-0.6.0-standard-2026-12-29.json`](benchmarks/run-0.6.0-standard-2026-12-29.json) |

The chart joins a line only between runs on the same Mac and the same dataset revision (and variant, where one is named), so a changed machine or dataset starts a new line.
<!-- bench-history:end -->

## Per pack

The newest measured release, a row per language pack. Every run file in [`benchmarks/`](benchmarks/) also breaks each pack down by page condition (clean, scan, small) and page kind (prose, form, microprint, mixed script), and gives each page's scores. Where the newest release was measured on two sets of pages, each table says which.

Hungarian digit accuracy falls from 95.97 to 95.18 % in 0.6.0. On one page the main reader gets "1972–1975" wrong, and pdfintake now adds the right years beside it, which this score counts as errors. On two pages it adds a wrong number, "2–12", where "½–½" is printed.

<!-- bench-packs:start -->
0.6.0, standard readers, on the pages of 0.6.0, on MacBook Pro, Apple M5 Pro, 64 GB (`mac17-8`), 2026-12-27:

| Pack | Pages | Character accuracy (%) | Digit accuracy (%) | Seconds per page | KB per page |
|---|---:|---:|---:|---:|---:|
| de | 24 | 99.37 | 99.49 | 9.58 | 1023 |
| en | 24 | 99.34 | 96.72 | 7.25 | 1012 |
| es | 24 | 99.35 | 98.87 | 7.18 | 1004 |
| fr | 24 | 99.41 | 99.90 | 7.02 | 1009 |
| hu | 24 | 90.48 | 95.18 | 9.72 | 1026 |
| it | 24 | 99.34 | 93.92 | 7.19 | 1007 |
| nor | 42 | 93.38 | 96.35 | 10.87 | 1019 |
| pl | 24 | 93.25 | 97.85 | 9.08 | 1032 |
| pt | 24 | 99.34 | 98.28 | 7.23 | 1006 |
| sv | 27 | 95.48 | 97.90 | 11.27 | 1027 |
| th | 45 | 81.77 | 99.66 | 13.31 | 1050 |
| vi | 24 | 97.44 | 92.65 | 9.21 | 1017 |

Test conditions:

| Condition | |
|---|---|
| The Mac | MacBook Pro, Apple M5 Pro, 18 CPU cores (6 Super, 12 Performance), 20 GPU cores, 64 GB, macOS 27.3 (26C62) |
| Setup | on mains power, Energy Mode high power, lid open, nice 0, scheduling priority 31 |
| Started cool and idle | yes, after waiting 364 s |
| Chip temperature | 79.5 °C on average, 93.1 at most |
| Fans | 2050 rpm on average, 2619 at most |
| System power | 40.7 W on average, 94.5 at most; 10.9 Wh per 100 pages |
| pdfintake's peak memory | 2.46 GiB (memory footprint, as Activity Monitor counts it) |
| Sensors | the Mac's own sensors, read through IOKit and the SMC, without root |

0.6.0, thorough readers, on the pages of 0.6.0, on MacBook Pro, Apple M5 Pro, 64 GB (`mac17-8`), 2026-12-28:

| Pack | Pages | Character accuracy (%) | Digit accuracy (%) | Seconds per page | KB per page |
|---|---:|---:|---:|---:|---:|
| de | 24 | 99.27 | 98.41 | – | 1024 |
| en | 24 | 99.27 | 95.57 | – | 1012 |
| es | 24 | 99.28 | 97.33 | – | 1005 |
| fr | 24 | 99.33 | 98.47 | – | 1009 |
| hu | 24 | 90.41 | 95.11 | – | 1026 |
| it | 24 | 99.24 | 91.23 | – | 1007 |
| nor | 42 | 93.27 | 94.74 | – | 1019 |
| pl | 24 | 93.16 | 97.37 | – | 1032 |
| pt | 24 | 99.23 | 96.87 | – | 1007 |
| sv | 27 | 95.39 | 96.49 | – | 1027 |
| th | 45 | 81.77 | 99.66 | – | 1050 |
| vi | 24 | 97.37 | 91.28 | – | 1017 |

Test conditions:

| Condition | |
|---|---|
| The Mac | MacBook Pro, Apple M5 Pro, 18 CPU cores (6 Super, 12 Performance), 20 GPU cores, 64 GB, macOS 27.3 (26C62) |
| Setup | on mains power, Energy Mode high power, lid open, nice 0, scheduling priority 31 |
| Started cool and idle | no, after waiting 1818 s |
| Chip temperature | 72 °C on average, 90.4 at most |
| Fans | 2601 rpm on average, 3055 at most |
| System power | 56.8 W on average, 116 at most |
| pdfintake's peak memory | not published: the run wasn't clean |
| Sensors | the Mac's own sensors, read through IOKit and the SMC, without root |
| Not clean, so its timings, energy and memory aren't published | didn't start cool and idle |

0.6.0, standard readers, on the pages of 0.6.0, on MacBook Air, Apple M1, 16 GB (`macbookair10-1`), 2026-12-29:

| Pack | Pages | Character accuracy (%) | Digit accuracy (%) | Seconds per page | KB per page |
|---|---:|---:|---:|---:|---:|
| de | 24 | 99.37 | 99.49 | 21.71 | 1023 |
| en | 24 | 99.35 | 96.93 | 18.30 | 1012 |
| es | 24 | 99.35 | 98.87 | 18.61 | 1004 |
| fr | 24 | 99.41 | 99.90 | 19.79 | 1009 |
| hu | 24 | 90.48 | 95.18 | 23.95 | 1026 |
| it | 24 | 99.33 | 93.80 | 19.65 | 1007 |
| nor | 42 | 93.38 | 96.35 | 25.23 | 1019 |
| pl | 24 | 93.25 | 97.85 | 22.78 | 1032 |
| pt | 24 | 99.35 | 98.66 | 19.86 | 1006 |
| sv | 27 | 95.48 | 97.90 | 26.34 | 1027 |
| th | 45 | 81.62 | 99.66 | 28.81 | 1050 |
| vi | 24 | 97.50 | 92.65 | 21.72 | 1017 |

Test conditions:

| Condition | |
|---|---|
| The Mac | MacBook Air, Apple M1, 8 CPU cores (4 Performance, 4 Efficiency), 7 GPU cores, 16 GB, macOS 27.3 (26C62) |
| Setup | on mains power, lid open, nice 0, scheduling priority 31 |
| Started cool and idle | yes, after waiting 731 s |
| Chip temperature | 81.1 °C on average, 87.6 at most |
| Fans | not recorded |
| System power | 12.2 W on average, 24.9 at most; 7.86 Wh per 100 pages |
| pdfintake's peak memory | 2.9 GiB (memory footprint, as Activity Monitor counts it) |
| Sensors | the Mac's own sensors, read through IOKit and the SMC, without root |

0.6.0, standard readers, on the pages used until 0.5.9, on MacBook Pro, Apple M5 Pro, 64 GB (`mac17-8`), 2026-12-27:

| Pack | Pages | Character accuracy (%) | Digit accuracy (%) | Seconds per page | KB per page |
|---|---:|---:|---:|---:|---:|
| de | 24 | 99.37 | 99.49 | 9.62 | 1023 |
| en | 24 | 99.34 | 96.72 | 7.25 | 1012 |
| es | 24 | 99.35 | 98.87 | 7.20 | 1004 |
| fr | 24 | 99.41 | 99.90 | 7.05 | 1009 |
| hu | 24 | 90.48 | 95.18 | 9.75 | 1026 |
| it | 24 | 99.34 | 93.92 | 7.21 | 1007 |
| pl | 24 | 93.25 | 97.85 | 9.03 | 1032 |
| pt | 24 | 99.34 | 98.28 | 7.25 | 1006 |
| th | 45 | 81.77 | 99.66 | 13.43 | 1050 |
| vi | 24 | 97.44 | 92.65 | 9.21 | 1017 |

Test conditions:

| Condition | |
|---|---|
| The Mac | MacBook Pro, Apple M5 Pro, 18 CPU cores (6 Super, 12 Performance), 20 GPU cores, 64 GB, macOS 27.3 (26C62) |
| Setup | on mains power, Energy Mode high power, lid open, nice 0, scheduling priority 31 |
| Started cool and idle | yes, after waiting 365 s |
| Chip temperature | 80.1 °C on average, 93.5 at most |
| Fans | 2034 rpm on average, 2549 at most |
| System power | 42.4 W on average, 92.3 at most; 10.7 Wh per 100 pages |
| pdfintake's peak memory | 2.58 GiB (memory footprint, as Activity Monitor counts it) |
| Sensors | the Mac's own sensors, read through IOKit and the SMC, without root |

0.6.0, thorough readers, on the pages used until 0.5.9, on MacBook Pro, Apple M5 Pro, 64 GB (`mac17-8`), 2026-12-28:

| Pack | Pages | Character accuracy (%) | Digit accuracy (%) | Seconds per page | KB per page |
|---|---:|---:|---:|---:|---:|
| de | 24 | 99.27 | 98.41 | 20.64 | 1024 |
| en | 24 | 99.27 | 95.57 | 17.56 | 1012 |
| es | 24 | 99.28 | 97.33 | 19.35 | 1005 |
| fr | 24 | 99.33 | 98.47 | 19.99 | 1009 |
| hu | 24 | 90.41 | 95.11 | 22.49 | 1026 |
| it | 24 | 99.24 | 91.23 | 22.35 | 1007 |
| pl | 24 | 93.16 | 97.37 | 24.12 | 1032 |
| pt | 24 | 99.23 | 96.87 | 20.84 | 1007 |
| th | 45 | 81.77 | 99.66 | 25.17 | 1050 |
| vi | 24 | 97.37 | 91.28 | 19.88 | 1017 |

Test conditions:

| Condition | |
|---|---|
| The Mac | MacBook Pro, Apple M5 Pro, 18 CPU cores (6 Super, 12 Performance), 20 GPU cores, 64 GB, macOS 27.3 (26C62) |
| Setup | on mains power, Energy Mode high power, lid open, nice 0, scheduling priority 31 |
| Started cool and idle | yes, after waiting 364 s |
| Chip temperature | 71.1 °C on average, 89.2 at most |
| Fans | 2837 rpm on average, 3242 at most |
| System power | 56.2 W on average, 104 at most; 33.7 Wh per 100 pages |
| pdfintake's peak memory | 7.54 GiB (memory footprint, as Activity Monitor counts it) |
| Sensors | the Mac's own sensors, read through IOKit and the SMC, without root |
<!-- bench-packs:end -->

## Why these readers

A pack's readers are picked by measuring, not by name. The kit tries every set of readers the pack could use on the same pages, and `packs/<id>/bench.json` lists the sets it compared with their figures, the ones that lost too. The pages are public and pinned, so you can repeat it. Where we ship another set than the kit ranks first, the reason is in the pack's `manifest.json`, under `override_reason`.

**Norwegian and Danish, and Swedish (new in 0.6.0).** The question was who gets æ, ø, å, ä and ö right. For the first comparison we made up short texts in the four languages and drew them in Arial and Times. The table counts the words with one of these letters that came out exactly right, at 11 pt and 300 dpi:

| Reader | Bokmål | Nynorsk | Danish | Swedish |
|---|---:|---:|---:|---:|
| RapidOCR, which read these pages before 0.6.0 on a Mac | 23 of 62 | 15 of 54 | 25 of 60 | 41 of 72 |
| Tesseract, English model | 0 of 62 | 0 of 54 | 0 of 60 | 0 of 72 |
| Apple Vision | 56 of 62 | 48 of 54 | 55 of 60 | 69 of 72 |
| **The new packs** | **62 of 62** | **54 of 54** | **60 of 60** | **72 of 72** |

- **The winner:** Tesseract's own model for the language, `nor` or `swe`, with RapidOCR as the second reader that checks it. It doesn't need Vision, so the packs use the same readers on a Mac, on Linux and on Windows.
- **One pack for all four languages lost.** With the three Tesseract models joined, no set of readers passed: in small print too many Swedish ä and ö came out wrong. That's why Swedish has a pack of its own.
- **Danish needs no model of its own.** The Norwegian one read the Danish pages just as well.
- **Real pages:** on 105 scanned pages from eight books and court papers that the packs weren't measured on, 97.3 to 99.9 % of the words are exactly right. 0.5.9 had 90 to 95 %, and no result for the two Danish files because of the JBIG2 fault fixed in 0.6.0. The packs' own pages come from the same eight, so a scan of yours can do worse.

**The other packs keep the readers they had in 0.5.9.** For some of them the kit now ranks another set first. Mostly that's a tie. Three aren't:

- **Thai:** the other set reads the letters of small print a little better, but it dropped numbers. We also tried it on 48 real pages that stay private, so you can't repeat that part.
- **Vietnamese, on a Mac:** the other set gets more words right in small print and more numbers wrong. It gets a test on real pages first.
- **German, on Linux and Windows:** the other set is one reader alone, and it loses umlauts on clean pages.

## What is measured

- **The pages.** Every pack's bench pages, drawn by the kit (`pdfintake kit render`) from the public texts its `packs/<id>/corpus.json` pins, with the pinned fonts and seed 0, in three conditions: clean at 300 dpi, a simulated scan at 200 dpi, and small print at 110 dpi. That is 24 pages for most packs, 27 for Swedish, 42 for Norwegian and Danish, and 45 for Thai, 330 in all. The pages are drawn once and every release reads the same bytes: the run checks each page against its SHA-256 before reading it. The pages are images, so the benchmark measures the path a scan or a photo takes. A born-digital PDF, whose text pdfintake keeps or repairs rather than reads, isn't on the measured path.
- **The bilingual pages.** The Hungarian pack also has pages that hold Hungarian and German by turns, 24 of them. They are read like the others, but they count in no accuracy, seconds, KB or page count in the chart and the per-pack tables: a run file gives them figures of their own, under `bilingual`. The test conditions describe the whole run, so the energy per 100 pages covers every page read, bilingual ones included.
- **The dataset pin.** The `dataset` in `history.json` is the corpus id every pack pins (`public-v1`) and a revision made from every pack's pin (each `public-v1@<sha256 of the corpus>`). A new pack or a changed corpus changes the revision and starts a new line on the chart. 0.6.0 brought both, so it appears twice: once on its own pages, and once on the pages used until 0.5.9, so that the older line goes on and 0.6.0 can be compared with the releases before it.
- **The install.** From 0.5.1 a release carries its wheel: it is downloaded from the release and checked against the release's SHA-256 digest. An older release is installed from its tag. Either way with `uv tool install --python 3.14` into a fresh tool folder, with the dependencies as they stood the day the release was published (uv's `--exclude-newer`). Each pack is fetched the way that release fetches it, from its own pack index. A release is measured before it's published, from the wheel built for it, so its numbers are in place when it's tagged; the wheel it publishes differs only in its description, which holds the README's table.
- **The run.** One page at a time: `pdfintake run PAGE -o OUT --force-lang LANG --fetch never --no-thorough --json` (`--no-thorough` where the release has it), where `LANG` is the page's language, or both of them on a bilingual page (`hu,de`). It runs in a cache made afresh for that page, holding the installed packs and nothing an earlier page left behind. Seconds per page is the wall time of that whole command, start-up included. When several releases are measured together, they take turns page by page: every release reads a page before any reads the next, and the release that goes first moves on by one each page, so whatever else the Mac is doing falls on every release alike.
- **The scores.** The output's text layer is compared with the text the page was drawn from. Character accuracy is 1 minus the character error rate: the edit distance between the two, with runs of whitespace folded to one space, over the length of the drawn text. Digit accuracy is the same over the digits alone. A page's errors count up to its own length, and a page that fails counts as read empty.
- **The figures.** Within a pack the accuracies are pooled over its pages (all errors over all characters) and seconds and KB are means per page. A release's figure in the chart and the table above is the plain mean of its packs' figures, so each pack counts the same whatever its page count.
- **The variants.** `standard` is the default readers. `thorough` is thorough mode, which also reads every page with its model on a Mac with Apple silicon; it's its own series, measured from 0.5.6 on.
- **The Mac.** Each entry names the Mac it ran on. Runs on another Mac start their own line.
- **The conditions.** Each run file holds the conditions block, reduced for publishing: the start date without the time of day, and other busy programs as a count and their share of the Mac. The table under each release on this page is drawn from it.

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

`render` draws the pages outside the repo (they hold the corpus text, which stays out of the repo). `run` installs the release in its own folder, reads every page and writes the run file; `--variant thorough` measures thorough mode instead, and `--candidate` measures a wheel built for a release that isn't published yet. `backfill` measures several releases together, turn by turn: it installs and sets up all of them first, keeps each scored page as it goes so a second start picks up where the first stopped, and writes how far it is to `progress.json` in the scratch folder. `record` adds the run to `history.json`, and refuses one that didn't read every pack. `no-run` adds a release without a run, with the reason. The release script refuses to tag a version that has no entry, or while the chart isn't drawn from `history.json` as it stands; the tests do the same for the per-pack table.

When a release changes the pages, because it brings a pack or changes a corpus, measure it a second time on the pages the releases before it read, so the older line goes on. Keep that folder of pages: a newer checkout draws other ones. The second run needs a file name of its own, given with `--out`, and `run` refuses to write over a run on other pages:

```
python tools/bench_release.py run --version X.Y.Z --inputs ~/bench/inputs-before --scratch ~/bench/work --out docs/benchmarks/run-X.Y.Z-standard-old-pages.json
python tools/bench_release.py record --run docs/benchmarks/run-X.Y.Z-standard-old-pages.json --mac-id ID
```

`record` takes that run although it lacks the new pack, because `history.json` already has a release on those pages and the run read the same packs. It then names the packs the run lacks, and says so if the release has no run with them yet.

## Run it yourself

Each run waits until the Mac has been cool and idle for three minutes, then records the conditions it ran under with `scripts/bench_conditions.py` ([bench-conditions](https://github.com/RazorII/bench-conditions) 0.1.10; what it records and the rule it waits for are in its [METHOD.md](https://github.com/RazorII/bench-conditions/blob/v0.1.10/METHOD.md)). To get a run that counts, plug the Mac in, turn Low Power Mode off, pause backups and run from Terminal. For temperatures, fans and power, install [macmon](https://github.com/vladkens/macmon) (`brew install macmon`, no sudo) and add `--sensors "python3 scripts/bench_conditions.py macmon"` to `bench_release.py run`; without it those rows say *not recorded*. A run that doesn't start cool and idle keeps its times in its file, but they aren't published.
