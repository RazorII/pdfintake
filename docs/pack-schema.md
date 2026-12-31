# The pack manifest (schema 1)

A language pack is data only: a `manifest.json`, plus the model, font and canary files it pins, shipped in a data-only wheel. pdfintake never imports or runs anything from a pack. This page describes what a manifest may contain and what the loader checks. To make a pack, follow [add-a-language.md](add-a-language.md): the kit writes the manifest's numbers, so you rarely edit one by hand.

The shape is fixed by [`src/pdfintake/langpacks/manifest.schema.json`](../src/pdfintake/langpacks/manifest.schema.json) (JSON Schema draft 2020-12). The loader is `pdfintake.langpacks.manifest`: `parse(data, base=...)` returns a frozen `Manifest`, and `check(data, base=...)` returns every problem at once, each starting with its JSON path:

```
$.readers.default.engines[0].params.psm: 7 isn't one of 3, 4, 6
$.fills[2].name: fill 'words' serves only Latin; this pack's scripts include Thai
$.models[0].source: has a query string
```

## Compatibility policy

- Schema 1 fields are never removed or renamed, and their meaning never changes.
- A new optional field keeps schema 1. An older core refuses it as an unknown field, so a pack that uses one names the version that added it in `requires_core`. Each core version lists the schemas it reads (`manifest.SCHEMA_VERSIONS`; this core reads 1).
- Registry names are vocabulary, not schema. The loader checks them against the running core, and `requires_core` gates them: a pack that uses a rule, fill or engine added in core 0.3.0 says `"requires_core": ">=0.3.0"`.
- A rule, fill or repair whose behaviour changes gets a new `version`. The old version stays registered while any published pack uses it, and a CI test enforces that.

## Top-level fields

| Field | Required | What it holds |
|---|---|---|
| `schema` | yes | Always `1`. |
| `id` | yes | The pack id: an ISO 639 code, optionally with a variant (`th`, `hu`, `sr-latn`). |
| `version` | yes | The pack's own version, `MAJOR.MINOR.PATCH`. |
| `requires_core` | yes | `>=MAJOR.MINOR.PATCH`: the oldest pdfintake that understands every field and every name the pack uses. |
| `base` | no | `true` only on the base pack, `en`, which ships with the install. |
| `title` | yes | The language's English name (`Portuguese`), or every language of a pack for several (`Norwegian and Danish`), at most 40 letters, spaces, brackets and hyphens. |
| `languages` | yes | 1 to 4 `{tag, iso639_3, role}`; at least one has role `primary`. Tags are unique. |
| `scripts` | yes | 1 to 4 script names this core knows, the primary script first. |
| `detect` | yes | How a page is recognised as this pack's: see below. |
| `readers` | yes | Reader sets by platform key; `default` is required. See below. |
| `normalize` | yes | Normaliser names, applied in order to every engine's read. |
| `repairs` | yes | Repair steps `{name, version, params}` run on the picked lines. |
| `fills` | yes | Fill steps `{name, version, params}`; they always run in core's fixed order. |
| `models` | yes | Every model file: `{key, file, engine, kind, bytes, sha256, source, licence, notice?}`. |
| `fonts` | yes | Layer fonts: `{key, file, covers, bytes, sha256, source, licence}` (`OFL-1.1`). |
| `canary` | no | `{file, bytes, sha256, dpi, must_find}`: a rendered line every engine use of every reader set must find, checkers included (`kit wheel` reads it with each). Each `must_find` string holds a character other than whitespace. Every published pack needs one. |
| `must_survive` | yes | Characters the bench and the pipeline count: `{name, chars, unit, floor}`. |
| `bench` | yes | The numbers the kit measured (`kit`, `corpus`, `platforms`, optional `engine_versions`, `private`). |

### `detect`

- `osd_scripts`: the Tesseract OSD scripts that point to this pack.
- `langid`: `{codes, close_group?}`: language identifier codes for this pack, and the close group: languages the identifier mixes up with one of `codes`. When one pack holds the whole group, the page goes to it. When no single pack does, the page counts as unsure.
- `function_words`: `{words, rivals?, min_hits?, ratio?, shared?}` for a function-word page score (defaults: `min_hits` 3, `ratio` 1/3, the exact third: the pack's words must reach a third of the rival words; a manifest that writes it out gives `0.3333333333333333`). `shared` marks the words of `words` that other languages have too (at most 40): when they are a page's only hits, the language identifier decides the page if it has enough text, and on a shorter page `--lang` wins over the words, also on pages that took their language from it.
- `probe`: `{use, min_chars, min_conf, min_line_chars?}`: a cheap engine read that trips on this pack's script. The `use` has role `probe`. `min_line_chars` defaults to 2. A line counts only when the pack's script is at least `detect.PROBE_LINE_MIN_SHARE` (0.5) of the line's letters, so the stray characters a probe reads into Latin text don't add up.

### Reader sets

`readers` maps `default`, or a platform key such as `darwin-arm64`, to a reader set. A platform without its own entry uses `default`.

```json
{"engines": [{"id": "tesseract", "engine": "tesseract", "role": "reader",
              "params": {"lang": "hun", "psm": 3}, "models": ["hun"]},
             {"id": "rapidocr", "engine": "rapidocr", "role": "checker",
              "params": {"rec": "en:rapid-rec-latin"},
              "models": ["en:rapid-det", "en:rapid-cls", "en:rapid-rec-latin"]}],
 "pick": {"rule": "primary_with_floor", "version": 1, "params": {"primary": "tesseract", "checker": "rapidocr"}},
 "fallback": "none"}
```

- Each engine use has a unique `id` and a role: `reader` competes for the page; `checker` doesn't compete but feeds fills and repairs (a set without one can name a reader as a fill's `source`). A set has at least one reader and at most one checker.
- `models` lists asset references: a key of this pack's `models`, or `en:<key>` for a model of the base pack.
- `pick` names a registered pick rule and version. `fallback` is `checker` (keep the checker's read, named, when every reader fails) or `none` (no layer for that page).

### `bench.platforms.<key>`

The claims `kit choose` writes, and `kit verify --rebench` measures again: at most 12 figures per platform.

- `metrics` holds each figure as `[clean, scan, small]`: `words`, `trigrams`, `digits` and one `must-<group>` per must-survive group. Where they apply there are also `words-<language>` (the words of one language, in a pack with several), `words-second` (the second script's words on the mixed-script pages) and `words-bilingual` (words that hold a letter of the second language, on bilingual pages).
- `scans`, optional: the figures of the scanned book pages, all of them together. `pages` and `books` count them, `words` and `digits` are shares from 0 to 1 (null when there was nothing to measure), and `must` says for each group how many of the `of` characters inside read words were `kept`. A manifest with it needs `requires_core` `>=0.6.0`.

## The files beside the manifest

`corpus.json` and `bench.json` stay in the repo and never go into the wheel. The kit writes both.

**`corpus.json`** says what the bench reads: `corpus_id`, `texts`, `fonts` and `pages`. Three keys are there only when a pack uses them:

- `bilingual`: pages that hold the pack's language and a second one in the same script: `lang`, `pages`, `letters` and `floor`.
- `scans`: one entry per page of a scanned book: `lang`, `url`, `sha256`, `bytes`, `file_licence`, `page`, `wiki`, `title`, `revid`, `text_sha256`, `licence` and `quality`. `sha256` is the PDF's, `text_sha256` that of the page's raw wikitext.
- `sweep_mixed`: pages with lines in another script, used only by the mixed-script sweep: `script` (Greek, Cyrillic or Thai), `pages` (1 to 50) and `font`.

**`bench.json`** holds every benched set's numbers per platform. `steps` beside them says what they were made with: the names of the pack's `normalize`, `repairs` and `fills`, a `sha256` over all three with their settings, one hash per must-survive group's characters (`letters`), and the second script, if there is one (`second_script`). When any of these has changed since, `kit choose` refuses the numbers until the pack is benched again. `kit verify` fails such a pack too, and only warns when `steps` is missing, as in packs benched before 0.6.0.

## What the loader checks beyond the schema

- **Names exist.** Engines, pick rules and their versions, fills, repairs and their versions, normalisers, script names and platform keys must be registered in this core.
- **Parameters.** Every `params` object passes that member's parameter table (below). `use_ref` and `use_list` parameters name uses in the same reader set; a repair's `source` must name a use in every reader set. An `asset_ref` names a model of the kind the parameter needs, and that model must be among the use's `models`.
- **Models.** Every model a use references belongs to that use's engine, and every model's `kind` is one its engine takes. Model keys and files are unique within the pack. Tesseract model files share one directory, so a pack's `.traineddata` file names never repeat one of the base pack's, and are unique across the whole index.
- **File names.** File names are compared ignoring case (`Tha.traineddata` repeats `tha.traineddata`), because the store may sit on a case-insensitive file system. A model file is data, so its name never ends in a code suffix: `.py`, `.pyc`, `.pyo`, `.pyd`, `.pyw`, `.pyz`, `.pth`, `.so` (or a versioned `.so.1`), `.dylib`, `.dll`, `.exe`, `.com`, `.bat`, `.cmd`, `.ps1`, `.sh`, `.msi` or `.jar` (`manifest.CODE_SUFFIXES`, the same list the data wheel builder refuses). The schema's `noCodeSuffix` pattern names only six of these (`.py`, `.pyd`, `.pth`, `.so`, `.dylib`, `.dll`), so a file such as `tha.sh` or `libtha.so.1` passes a plain JSON Schema validator and is still refused by the loader. The loader is the gate every pack goes through, so it may be stricter than the schema but never looser.
- **Sources.** Every `source` matches the allowlist (below), and has no `..`, no query string and no fragment.
- **Fills.** A fill step must serve every script of the pack: `words` works on spaced Latin only, so a Thai pack can't list it.
- **Pick parameters.** A pick's `corroborators` are never uses with role `reader`.
- **Versions and the base pack.** `requires_core` is not newer than this core. Only `en` may set `base: true`, and `en` must. The base pack refers to its own models without `en:`; any other pack's `en:` references are checked against the base manifest.
- **Platform coverage.** The `default` reader set uses no engine that is missing on a supported platform. A platform's own reader set uses only engines that run there. The `detect.probe` use is held to the same rule as the `default` set: a probe runs during detection on every platform and has no per-platform alternative, so a Mac-only engine such as `vision` can't be the probe.
- **Canary.** Each `canary.must_find` string holds a character other than whitespace. The canary removes whitespace before it compares, so a blank string would find nothing.
- **Strict JSON.** UTF-8 without a byte-order mark, at most 1 MiB, no repeated keys, no `NaN` or `Infinity`. A pattern anchored with `^...$` must match the whole string, so a trailing newline never passes.

## The source allowlist

Models come only from these upstreams, pinned to a commit or a release:

- `https://github.com/tesseract-ocr/tessdata`, `tessdata_best` or `tessdata_fast`, at `raw/<40-hex commit>/<file>`;
- `https://github.com/RapidAI/<repo>/raw/<40-hex commit>/...` or `.../releases/download/<tag>/...`;
- `https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v<x.y.z>/...`.

Fonts come only from `https://github.com/notofonts/<repo>/raw/<40-hex commit>/...` or `.../releases/download/<tag>/...`.

The patterns are `manifest.SOURCE_PATTERNS`, identical to the schema's (a test keeps them equal).

## The pack index

`src/pdfintake/langpacks/index.json` is generated by `tools/build_index.py`, never edited by hand, and ships inside the core wheel. `pdfintake.langpacks.index.load()` reads it strictly:

```json
{"index_version": 1, "core_min": "0.1.0",
 "packs": [{"id": "pt", "version": "1.0.0", "base": false, "title": "Portuguese", "scripts": ["Latin"],
            "langid_codes": ["pt"], "detect": {"osd_scripts": ["Latin"], "langid": {"codes": ["pt"]}, "probe": false},
            "manifest_sha256": "<sha256 of packs/pt/manifest.json>",
            "dist": {"kind": "fetch", "distribution": "pdfintake-lang-pt",
                     "url": "https://github.com/RazorII/pdfintake/releases/download/<tag>/pdfintake_lang_pt-1.0.0-py3-none-any.whl",
                     "sha256": "<sha256 of the wheel>", "bytes": 27572},
            "installed_bytes": 26149}]}
```

- `detect` is the manifest's `detect` block with `probe` reduced to `true` or `false` (`index.detect_copy`), so detection can use a pack's OSD scripts and function words before the pack is fetched. `langid_codes` equals `detect.langid.codes`.
- Exactly one entry is the base pack: `en`, `kind: "installed"`, distribution `pdfintake-data-en`, `url: null`.
- Every other entry is `kind: "fetch"`, distribution `pdfintake-lang-<id>`. Its `url` is the GitHub release download: HTTPS on `github.com`, a release asset under `/RazorII/pdfintake/releases/download/`, with no user name, port, query, fragment, `..` or `%`, only RFC 3986 unreserved characters plus `:` and `/`, ending in the wheel's own file name (`index.url_problems`).
- pdfintake downloads only from the hosts in `index.ALLOWED_HOSTS`: `github.com`, and `release-assets.githubusercontent.com`, where GitHub serves release files. github.com answers a release download with a `302` to a signed address there, which returns the file (checked on public release assets on 2026-11-05). An entry never names that signed address: it carries a query string and expires.
- Those rules are for the entry's `url` only. A redirect met during a fetch is followed when it stays on HTTPS on a host in `ALLOWED_HOSTS` with no user name or port (`index.redirect_problems`); its query string is allowed, because that is how GitHub signs the address.
- `core_min` is not newer than this core, and pack ids are unique.

## Parameters of the registered members

The authoritative tables are each member's `PARAMS` in the code (`ParamTable.describe()` prints them); this is the list for this core.

### Engines

**`tesseract`**. Model kinds: traineddata. Platforms: darwin-arm64, linux-aarch64, linux-x86_64, win-amd64.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `lang` | str | yes |  | pattern `[A-Za-z][A-Za-z0-9]{1,15}(?:_[A-Za-z0-9]{1,8}){0,2}(?:\+[A-Za-z][A-Za-z0-9]{1,15}(?:_[A-Za-z0-9]{1,8}){0,2}){0,3}`; ≤ 80 chars |
| `psm` | int | no | `3` | one of `3`, `4`, `6` |
| `timeout_s` | float | no | `300.0` | ≥ 10.0; ≤ 600.0 |

**`vision`**. Model kinds: none. Platforms: darwin-arm64.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `languages` | str_list | yes |  | ≥ 1; ≤ 8; pattern `[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-(?:[A-Z]{2}\|[0-9]{3}))?`; ≤ 16 chars |
| `revision` | int | no | `3` | one of `1`, `2`, `3` |
| `level` | str | no | `accurate` | one of `accurate`, `fast` |
| `language_correction` | bool | no | `True` |  |
| `timeout_s` | float | no | `120.0` | ≥ 10.0; ≤ 600.0 |

**`rapidocr`**. Model kinds: onnx_cls, onnx_det, onnx_rec. Platforms: darwin-arm64, linux-aarch64, linux-x86_64, win-amd64.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `rec` | asset_ref | yes |  | one of `onnx_rec` |
| `marks` | asset_ref | no |  | one of `onnx_rec`; since 0.6.1 |
| `use_cls` | bool | no | `False` |  |
| `min_score` | float | no | `0.5` | ≥ 0.0; ≤ 1.0 |

`marks` names a second recogniser for the characters `rec` has no letter for: PP-OCRv6 has no `„`, `‚`, `¡` or `ẞ`. The lines are found once, both recognisers read the same crops, and only those marks, and a standalone `•` the first wrote as `·`, are taken from the second. What a recogniser of a later generation (`-v6`) writes as the increment sign (U+2206) or in wide ASCII (U+FF01 to U+FF5E) becomes `Δ` and plain ASCII, which the text layer's fonts have.

**`dots`**. Model kinds: none. Platforms: darwin-arm64. Thorough mode's reader (dots.mocr), which a pack can't name: thorough mode adds it to every OCR page itself, with its own pinned model, when the user turns the mode on. No parameters.

### Pick rules

**`corroborated_trigrams` v`1`**.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `script` | script | yes |  |  |
| `tie_order` | use_list | no |  |  |
| `corroborators` | use_list | no | `[]` |  |

**`primary_with_floor` v`1`**.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `primary` | use_ref | yes |  |  |
| `checker` | use_ref | yes |  |  |
| `floor` | float | no | `0.5` | ≥ 0.0; ≤ 1.0 |
| `min_words` | int | no | `20` | ≥ 0; ≤ 100000 |
| `word_conf` | float | no | `0.8` | ≥ 0.0; ≤ 1.0 |
| `min_len` | int | no | `4` | ≥ 1; ≤ 40 |

**`single` v`1`**.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `reader` | use_ref | yes |  |  |

### Fills

Every step adds from the checker's read, or since 0.6.1 from the read of the use `source` names: for a set whose readers compete and that has no checker (hu and pl add from RapidOCR where Tesseract's text was picked). Where that use was picked itself, the step adds nothing.

**`lines` v`1`**.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `min_score` | float | no | `0.9` | ≥ 0.0; ≤ 1.0 |
| `min_alnum` | int | no | `8` | ≥ 1; ≤ 200 |
| `ratio` | float | no | `0.45` | ≥ 0.0; ≤ 1.0 |
| `source` | use_ref | no |  |  |

**`words` v`1`**. Scripts: Latin only.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `min_score` | float | no | `0.8` | ≥ 0.0; ≤ 1.0 |
| `min_letters` | int | no | `4` | ≥ 2; ≤ 24 |
| `source` | use_ref | no |  |  |

**`numbers` v`1`**.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `min_digits` | int | no | `3` | ≥ 1; ≤ 32 |
| `min_score` | float | no | `0.5` | ≥ 0.0; ≤ 1.0 |
| `source` | use_ref | no |  |  |

**`numbers` v`2`**. v1, with every dash between digits joining a number's groups like the hyphen: the figure dash (U+2012), en dash (U+2013), em dash (U+2014) and minus sign (U+2212), in the picked lines and the checker's read alike. A picked `kl. 08` en dash `16` then holds 0816, so the checker's `kl. 08-16` isn't added again, which v1 does.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `min_digits` | int | no | `3` | ≥ 1; ≤ 32 |
| `min_score` | float | no | `0.5` | ≥ 0.0; ≤ 1.0 |
| `source` | use_ref | no |  |  |

**`numbers` v`3`** (since 0.6.1). v2, with a number that has a space between its thousands compared whole first. When the picked lines hold `15119,48` and the checker reads `15 119,48`, v2 adds `119,48` as a number of its own; v3 doesn't. When the picked lines lack the whole number, its parts are checked one by one, as in v2. Two numbers that look like one (`10 250`) are compared as one too.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `min_digits` | int | no | `3` | ≥ 1; ≤ 32 |
| `min_score` | float | no | `0.5` | ≥ 0.0; ≤ 1.0 |
| `source` | use_ref | no |  |  |

**`ids` v`1`**.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `min_len` | int | no | `6` | ≥ 2; ≤ 64 |
| `max_len` | int | no | `16` | ≥ 2; ≤ 64 |
| `min_score` | float | no | `0.9` | ≥ 0.0; ≤ 1.0 |
| `near_edits` | int | no | `3` | ≥ 0; ≤ 8 |
| `source` | use_ref | no |  |  |

**`links` v`1`**.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `min_score` | float | no | `0.5` | ≥ 0.0; ≤ 1.0 |
| `source` | use_ref | no |  |  |

### Repairs

**`diacritic_word` v`1`**. Each checker word holding a `table` letter replaces its partner on the picked line: the word on the same text row that differs from it only in those letters.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `source` | use_ref | yes |  |  |
| `table` | char_table | yes |  |  |

**`diacritic_word` v`2`**. v1, limited to where the other language really is: it runs only on a page whose detected languages include one of `languages`, takes words only from a checker line holding one of the `context` words, and never takes a checker word holding a `never` letter. The hu pack sets `languages` to `de`, `context` to the German function words its detection lists as rivals, and `never` to the letters Hungarian writes and German doesn't. Counts in the record: `fixed`, `unpartnered`, `refused` (held out by `never`) and `no_context`.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `source` | use_ref | yes |  |  |
| `table` | char_table | yes |  |  |
| `languages` | str_list | yes |  | 1 to 4 language codes, `[a-z]{2,3}` |
| `never` | str | no | `""` | up to 40 letters |
| `context` | str_list | no |  | 1 to 64 words of letters, up to 20 each, matched ignoring case |

**`dropped_accents` v`1`** (since 0.6.1). `diacritic_word` v1 the other way round: for a main reader that drops accents of the pack's own language, as PP-OCRv6 writes `ł` as `l` and `ő` as `ö` or `õ`. A word comes back from the `source` read where it stands in the same text row and differs only in the `table` letters. Counts in the record: `fixed` and `unpartnered`.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `source` | use_ref | yes |  |  |
| `table` | char_table | yes |  |  |

**`foreign_letters` v`1`** (since 0.6.1). For a reader with one alphabet for many languages, which now and then writes a letter the page's languages don't have: PP-OCRv6 writes the Hungarian `ő` as `õ` or `ô`. Each form in the `table` becomes the letter it stands for, with no second read needed. It runs only on a page whose detected languages are all in `languages`, and leaves a word alone that holds an accented letter in neither `own` nor the `table`. A capitalised word changes only if all its forms are in `names`, so a name like `Rhône` can stay; a word all in capitals changes like any other. A foreign word whose accents are all such forms or in `own` (`août`, `côté`) is changed too. Count in the record: `fixed`.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `table` | char_table | yes |  |  |
| `languages` | str_list | yes |  | 1 to 4 language codes, `[a-z]{2,3}`; name only languages that don't have the forms |
| `own` | str | no | `""` | the languages' other accented letters, up to 40 |
| `names` | str | no | `""` | the forms also changed in a capitalised word, up to 40 letters |

**`section_sign` v`1`** (since 0.6.0). For a reader whose model doesn't have `§`, as Tesseract's `deu`, `nor`, `swe` and `pol` (tessdata_best) don't: they write `§ 28` as `8 28` or `$ 28`. The sign comes back where the `source` read has it at the same place of the line, the number beside it is the same in both reads, and the line holds one of the forms those models write for it (`8`, `$`, `&`, `S`, `5` or `9`). Counts in the record: `fixed` and `unpartnered`.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `source` | use_ref | yes |  |  |

**`lost_marks` v`1`** (since 0.6.1). For a reader that drops `„`, `‚` and `¡` at the start of a word or `ẞ` inside one, or writes something else there. A mark comes back from the `source` read where the same word stands in the same text row, within three line heights. Counts in the record: `fixed` and `unpartnered`.

| Parameter | Kind | Required | Default | Allowed |
|---|---|---|---|---|
| `source` | use_ref | yes |  |  |

### Normalisers

`nfc` (Unicode NFC) and `thai_sara_am` (Thai sara am put back together). Normalisers take no parameters.
