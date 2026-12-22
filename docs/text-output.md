# pdfintake text and read: the output format

Both commands give a file's text, page by page, so a search index or a script never has to pull it out itself:

| Command | What it gives | Use it when |
|---|---|---|
| `pdfintake text` | The text layer a PDF already has. It never reads a page with OCR. | The PDF is already searchable, such as one `pdfintake run` wrote. |
| `pdfintake read` | The text `run` would give a PDF or an image, without writing the PDF. It reads pages with OCR where `run` would. | You want the words of a scan or a photo and don't need a searchable PDF. |

If you want both the words and a searchable PDF, run `pdfintake run` once and use `text` on what it writes. That way the pages are read with OCR only once.

Neither command changes a file it's given, writes a PDF or saves a record. `text` reads each page's text from its CropBox the same way `verify`'s `text_retention` check does after every build, so it gives exactly what pdfintake verified. `read` builds the PDF `run` would write in a work folder, checks its text, and gives the text from there. The OCR engines that read a page are called *readers* here. `read` and its kinds of line are there from pdfintake 0.5.9 on.

This page is the format's contract: the keys, values, codes, options and exit codes below are checked against the code by `tests/test_text.py` and `tests/test_docs.py`. The code is `src/pdfintake/pdf/layertext.py` (the export), `src/pdfintake/ocrtext.py` (`read`, and many inputs in one call), and `cli._cmd_text` and `cli._cmd_read` (the commands).

The JSON lines also have a JSON Schema (Draft 2020-12), [schemas/pdfintake-text.v1.schema.json](schemas/pdfintake-text.v1.schema.json), and `tests/test_text.py` validates real output against it. It accepts keys it doesn't name, as a program that uses the lines should.

## The `text` command

```
pdfintake text INPUT... [--paths-from FILE] [-o FILE|-] [--format jsonl|txt] [--pages N|N-M] [--record RECORD-ID] [--overwrite] [--json]
```

| Flag | What it does |
|---|---|
| `INPUT` | One or more PDFs. With several, or with `--paths-from`, the output is the one for many inputs (below). An image is refused (`unsupported_input`, exit 2): `pdfintake read` gives its text. |
| `--paths-from FILE` | Read more input paths from `FILE`, one UTF-8 path per line; they come after the inputs given as arguments. Never standard input. |
| `-o FILE`, `--out FILE` | Write the export to `FILE` instead of standard output. `-o -` is standard output. |
| `--format jsonl\|txt` | `jsonl` (the default): a header line, then one JSON line per page. `txt`: plain text with a form feed after each page, of one input only. |
| `--pages N\|N-M` | Only page `N`, or pages `N` to `M`, counting from 1. One input only. A range the PDF doesn't have is `bad_pages` (exit 2). |
| `--record RECORD-ID` | The `pdfintake run` that wrote this PDF. Its languages, packs, font-map outcome and page warnings are added. One input only. |
| `--overwrite` | With `-o FILE`: replace `FILE` when it exists. |
| `--json` | An error that stops the command becomes one JSON object on standard output. With `-o FILE`, a summary is printed on success too. |

## The `read` command

```
pdfintake read INPUT... [--paths-from FILE] [-o FILE|-] [--format jsonl|txt] [--lang CODE[,CODE]|none | --force-lang CODE[,CODE]|none] [--keep-existing-layer] [--fetch auto|never] [--thorough] [--no-text-stop on|off] [--passwords-file FILE] [--workers N] [--overwrite] [--json]
```

| Flag | What it does |
|---|---|
| `INPUT` | One or more PDFs or images, mixed as you like. Every file is an input of its own. Unlike `run`, `read` never puts several images together. |
| `--paths-from FILE` | As for `text`. |
| `-o FILE`, `--out FILE` | As for `text`. |
| `--format jsonl\|txt` | As for `text`. |
| `--lang CODE[,CODE]\|none` | The language of pages detection was unsure about. With `none`, those pages get no text. A code no language pack answers to is exit 2 before any input is opened (`unknown_language`), where `run` finds it at the first page it has to read. |
| `--force-lang CODE[,CODE]\|none` | The language of every page that is read. With `none`, no page is. |
| `--keep-existing-layer` | Take the text of pages that carry another tool's invisible text layer from that layer. |
| `--fetch auto\|never` | `auto` (the default) downloads the language packs a file needs. `never` stays offline, and a page whose pack isn't installed is read with English. |
| `--thorough` | Also read every OCR page with thorough mode's reader, dots.mocr. That needs a Mac with Apple silicon and has to be set up first ([README](../README.md#thorough-mode-apple-silicon-opt-in)). A saved setting for thorough mode doesn't count here: `read` uses it only with this flag. |
| `--no-text-stop on\|off` | `on`: check each image for any text first, and don't read an image where none is found. The check can miss very pale or very small print, or a single word, and then the image's text is lost. `off` (the default) reads every image. PDFs are always read. |
| `--passwords-file FILE` | The file with the passwords to try on a password-protected PDF, instead of the saved ones. |
| `--workers N` | How many engine reads run at once, 1 to 16. |
| `--overwrite` | As for `text`. |
| `--json` | As for `text`. |

### What `read` gives

The rule: `read` gives the text of the PDF that `pdfintake run --no-thorough` would write for the same file. With `--thorough`, it's the text of the PDF that `run --thorough` would write.

In four cases the words come from somewhere else:

1. **`run` would add no text.** It would write nothing, or a file with the same words, as for a letter that was never scanned. `read` gives the words the file already has.
2. **The new read of an old text layer is worse.** `run` replaces another tool's invisible layer. `read` keeps a page's old words when the new read found nothing. It also keeps them when the new read has under 80% of the old text's characters and the page's language couldn't be told, or its language pack wasn't there. Old text of which 5% or more is unreadable characters never wins over a read that found something.
3. **`run` can't rewrite the PDF,** such as an XFA form, or the new text didn't pass its check. `read` gives the words the file already has, and the header's `warnings` say why. If the check failed and the file has no words of its own, it's an error line (`verify_failed`), never empty pages.
4. **The check for text found none in an image** (only with `--no-text-stop on`). Its page is empty, with `no_text_found`.

A PDF that needs a password is opened with a saved one, as in `run`. If none opens it, `read` gives an error line with exit 4, where `run` skips the file with exit 0.

### What `read` leaves behind

It keeps no PDF, no record and no text. It works in a folder of its own in the cache and removes that folder when it ends, or when it's stopped. If it's killed before it can do that, the next `run` or `read`, or `text` with a list of inputs, removes what's left. A folder killed right at its start, or while it was being removed, stays until it's ten minutes old. On Windows a killed call's folder can stay for up to 14 days.

Using a language pack leaves the same things as in `run`, with nothing from your file in them: the downloaded pack, links to its models and the result of its self-check. `read` also starts with the clean-up `run` starts with. That can remove other files than its own: anything in the cache's `work/` and `staging/` folders that nothing has touched for 14 days, and the half-written output of a `run` that was killed. `staging/` holds the smaller copies `run` keeps ready, so a later `apply --choice smaller` has to build its copy again.

## JSON lines

`--format jsonl`, the default. Every line is a JSON object in UTF-8, not ASCII-escaped, ending in `\n` on every system. There are four kinds of line, and each has a key no other kind has:

| Kind | Its key | When |
|---|---|---|
| Header | `format` | One for each input that could be read, before its pages. |
| Page | `page` | One for each page of the range, in page order. A page belongs to the header before it. |
| Error | `error` | In place of the header and pages of an input that couldn't be read. |
| Last | `done` | Once, at the end. **Without it, the output isn't complete.** |

`text` with one input, given as an argument, prints only a header and its pages. An error then stops the command, and there is no last line. `read` always gives the last line, even for one input.

One PDF, with the record of the `run` that wrote it:

```
pdfintake text 'scan (searchable).pdf' --record r-20261222-1c47bcfa
```

```jsonl
{"format": "pdfintake-text", "format_version": 1, "source_sha256": "225109b4c1ec9ec55c8d769985771601caf81e817ad1b78f5ee0ceb66f228be8", "tool_version": "0.5.9", "pages": 2, "range": [1, 2], "producer": {"tool": "pdfintake", "tool_version": "0.5.9", "route": "layer", "engines": {"pdfium": "156.0.8076.0", "pypdfium2": "5.14.0"}, "packs": []}, "layers": {"pdfintake": 1, "other": 0, "none": 1}, "font_maps": "record", "warnings": [], "record": {"id": "r-20261222-1c47bcfa", "tool": {"version": "0.5.9", "platform": "darwin-arm64", "os": "macOS 27.3", "python": "3.12.15", "engines": {"tesseract": "5.5.4 (tesserocr 2.13.0)", "vision": "rev3 (macOS 27.3)", "rapidocr": "3.10.1"}}, "language": {"plan": "confident", "packs": [{"id": "en", "version": "1.0.1"}]}}}
{"page": 1, "text": "Receipt 4711\nTwo lamps and one table, delivered on the third of May\nTotal amount 1290 units, paid in cash\nExample Furniture Company, Sample Street 12", "chars": 149, "layer": "pdfintake", "flags": [], "lang": ["en"], "lang_basis": "detected", "pack": "en"}
{"page": 2, "text": "", "chars": 0, "layer": "none", "flags": [], "lang": null, "lang_basis": null, "pack": null}
```

Three inputs, of which the last doesn't exist:

```
pdfintake read letter.pdf receipt.png nowhere.pdf
```

```jsonl
{"format": "pdfintake-text", "format_version": 1, "source_sha256": "a6ac02340d22e802f6caf204398295251c36057f8084502266dc77809938087f", "tool_version": "0.5.9", "pages": 1, "range": [1, 1], "producer": {"tool": "pdfintake", "tool_version": "0.5.9", "route": "layer", "engines": {"pdfium": "156.0.8076.0", "pypdfium2": "5.14.0"}, "packs": [], "options": {"font_maps_repaired": false, "lang": [], "force_lang": [], "keep_existing_layer": false, "no_text_stop": false, "thorough": false}}, "layers": {"pdfintake": 0, "other": 1, "none": 0}, "font_maps": "checked", "warnings": [], "record": null, "input": 1}
{"page": 1, "text": "Dear Jane Doe,\nyour order 555-0123 has arrived.", "chars": 47, "layer": "other", "flags": [], "lang": null, "lang_basis": null, "pack": null}
{"format": "pdfintake-text", "format_version": 1, "source_sha256": "cc3ebcad9b5c24857b383deb045fc52d8811527a1a7354a517d433162c89af21", "tool_version": "0.5.9", "pages": 1, "range": [1, 1], "producer": {"tool": "pdfintake", "tool_version": "0.5.9", "route": "ocr", "engines": {"pdfium": "156.0.8076.0", "pypdfium2": "5.14.0", "rapidocr": "3.10.1", "tesseract": "5.5.4 (tesserocr 2.13.0)"}, "packs": [{"id": "en", "version": "1.0.1"}], "options": {"font_maps_repaired": false, "lang": [], "force_lang": [], "keep_existing_layer": false, "no_text_stop": false, "thorough": false}}, "layers": {"pdfintake": 1, "other": 0, "none": 0}, "font_maps": "checked", "warnings": [], "record": null, "input": 2}
{"page": 1, "text": "Receipt 4711\nTwo lamps and one table, delivered on the third of May\nTotal amount 1290 units, paid in cash\nExample Furniture Company, Sample Street 12", "chars": 149, "layer": "pdfintake", "flags": [], "lang": ["en"], "lang_basis": "detected", "pack": "en"}
{"input": 3, "error": {"code": "input_missing", "exit": 2, "message": "This input doesn't exist or can't be read."}}
{"done": {"inputs": 3, "read": 2, "failed": 1}}
```

The engines depend on the computer and the language: on a Mac, `vision` is there too.

### Header keys

| Key | Type | Meaning |
|---|---|---|
| `format` | string | Always `pdfintake-text`. |
| `format_version` | integer | `1`. See *Compatibility* for when it changes. |
| `source_sha256` | string | The SHA-256 of the input as read, a PDF or, from `read`, an image: 64 lowercase hex digits. Its hash is taken before the read and checked again after it, so the text is this file's. |
| `tool_version` | string | pdfintake's version. |
| `pages` | integer | The document's page count. |
| `range` | array | The pages exported, `[first, last]`, counting from 1, both included. |
| `producer` | object | What turned the input's bytes into this text (below). |
| `layers` | object | How many exported pages have each `layer` value: `{"pdfintake": n, "other": n, "none": n}`. |
| `font_maps` | string | What decided which pages' fonts can't be mapped to text: `record`, `checked` or `failed` (below). |
| `warnings` | array | Document-level warnings, each `{code, message, page}` (below). |
| `record` | object or null | What `--record` added (below); `null` without it. |
| `input` | integer | Optional: only from `read`, or from `text` with several inputs or `--paths-from`. The input's number in the call, counting from 1: the arguments first, then the paths of `--paths-from`. Page lines carry no such number; a page belongs to the header before it. |

### `producer`

| Key | Type | Meaning |
|---|---|---|
| `tool` | string | Always `pdfintake`. |
| `tool_version` | string | pdfintake's version, as in the header. |
| `route` | string | `layer`: no page was looked at with OCR, as always from `text`. `ocr`: at least one page was, by a reader or by the check for text (`--no-text-stop on`). Up to pdfintake 0.5.8 it could only be `layer`. |
| `engines` | object | The pdfium build that read the layer: `{"pdfium": "…", "pypdfium2": "…"}`. `read` adds each OCR engine that looked at a page, with the name and version `pdfintake doctor --json` gives. |
| `packs` | array | The language packs OCR used, each `{"id": "…", "version": "…"}` as in `pdfintake packs list --json`; the English base pack is one whenever OCR ran, because detection reads with it. Always `[]` from `text`. |
| `options` | object | Optional: only from `read`. What changed the text (below). |

A caller that keys its stored text by producer can hash this object as it is: a new pdfintake version or pdfium build gives a new producer.

### `options`

| Key | Type | Meaning |
|---|---|---|
| `font_maps_repaired` | boolean | Whether some of the text comes from fonts whose broken map to letters `read` rebuilt. |
| `lang` | array | The codes given with `--lang`; `[]` without it. |
| `force_lang` | array | The codes given with `--force-lang`; `[]` without it. |
| `keep_existing_layer` | boolean | Whether `--keep-existing-layer` was given. |
| `no_text_stop` | boolean | Whether `--no-text-stop` was `on`. |
| `thorough` | boolean | Whether `--thorough` was given. |

### Page keys

| Key | Type | Meaning |
|---|---|---|
| `page` | integer | The page number, counting from 1. |
| `text` | string | The page's text (below). `""` for a page with no non-space character. |
| `chars` | integer | The length of `text`, in Unicode code points. |
| `layer` | string | `pdfintake` for a layer pdfintake wrote, `other` for any other text (the document's own, or another tool's invisible layer), `none` for a page with no text. |
| `flags` | array | Codes saying the page's text may be missing or wrong (below), in a fixed order. |
| `lang` | array or null | The page's languages, when it was read with OCR: by this call for `read`, by the run `--record` names for `text`. `null` otherwise, and where `read` kept the words the file already had. A page read with OCR whose language couldn't be told, such as one with too little text, has `null` here as well; its `pack` is still given. |
| `lang_basis` | string or null | How `lang` was decided: `forced`, `hinted` or `detected`; `null` when `lang` is. |
| `pack` | string or null | The language pack that same call or run read the page with; `null` otherwise. |

**`text`** is pdfium's text with every line break as `\n`, pdfium's mark for a hyphen that ends a line written back as `-` and a line break, any lone surrogate as U+FFFD, and the whole in NFC.

### Error lines

| Key | Type | Meaning |
|---|---|---|
| `input` | integer | The number of the input that failed, counted as in the header. |
| `error` | object | What stopped it (below). The input has no header and no pages. |

### `error`

| Key | Type | Meaning |
|---|---|---|
| `code` | string | What went wrong, as a code (below). |
| `exit` | integer | The exit code this input alone would give. |
| `message` | string | The same for a person. It never holds a path, a file name or the file's text; `input` says which file it was. |

### Error codes

These codes have a message of their own (`ocrtext.ERROR_MESSAGES`). Any other code, such as `base_pack_missing` when the English data isn't installed (exit 3), comes with one general sentence that points to `pdfintake doctor`. A code can be added without a new format version.

| Code | Exit | What it means |
|---|---|---|
| `input_missing` | 2 or 5 | The input doesn't exist or can't be read; 5 when it went missing during the read. |
| `input_not_file` | 2 | The input is a folder, a pipe or a device. |
| `unsupported_input` | 2 | The input isn't a kind of file this command reads: `text` reads PDFs, `read` PDFs and images. |
| `input_changed` | 5 | The input changed while it was being read. |
| `encrypted` | 4 | The PDF needs a password to open, and `read` found no saved password that opens it. `text` never tries one. |
| `damaged` | 4 | The PDF is damaged and can't be read. |
| `verify_failed` | 1 | The text `read` made didn't pass its check, and the file has no text of its own. |
| `unreadable_image` | 1 | The image can't be decoded. |
| `assemble_check` | 1 | The image couldn't be put on a page unchanged. |
| `too_many_pixels` | 1 | The image has more than 200 megapixels. |
| `jpeg_precision` | 1 | A JPEG that doesn't have 8 bits per color. |
| `jpeg_process` | 1 | A lossless or hierarchical JPEG. |
| `multi_frame` | 1 | The file holds several images, such as a TIFF with several pages or an animated GIF. |
| `image_mode` | 1 | The image stores its colors in a way pdfintake can't read. |
| `bit_depth` | 1 | The image has more bits per color than pdfintake can read without losing some. |
| `sub_images` | 1 | The TIFF holds a preview or more than one version of its picture. |
| `associated_alpha` | 1 | The TIFF stores its transparency in a way pdfintake can't read exactly. |
| `passwords_file_unsafe` | 2 | The saved passwords file can't be used as it is. |
| `bad_pages` | 2 | The PDF doesn't have the pages `--pages` asks for. |
| `bad_record_id` | 2 | What `--record` was given isn't a record id. |
| `unknown_record` | 2 | There is no saved record with that id. |
| `record_mismatch` | 5 | The PDF isn't the one the record describes. |
| `internal_error` | 1 | An unexpected error. |

### The last line

| Key | Type | Meaning |
|---|---|---|
| `done` | object | The call's counts (below). |

### `done`

| Key | Type | Meaning |
|---|---|---|
| `inputs` | integer | How many inputs the call was given. |
| `read` | integer | How many of them have a header and pages. |
| `failed` | integer | How many of them have an error line. |

### `record`

With `--record RECORD-ID`, the record's `output.sha256` must be this PDF's, or `text` stops with exit 5 (`record_mismatch`). The header's `record` then holds:

| Key | Type | Meaning |
|---|---|---|
| `id` | string | The record id. |
| `tool` | object | The record's `tool`: the version, platform, OS, Python and engine versions of that run ([decision-record.md](decision-record.md)). |
| `language` | object | `{"plan": …, "packs": [{"id": …, "version": …}]}`: that run's language plan and the packs it used. |

The record also gives each page it read with OCR its `lang`, `lang_basis` and `pack`, decides which pages' fonts were only partly repaired, and adds its page warnings to `flags`.

### Flags

`flags` lists codes from `record.TEXT_FLAGS`, in this order:

| Code | Where it comes from | What it means |
|---|---|---|
| `no_text_layer` | the PDF | The page holds pictures and no text. What to do is below the table. |
| `garbled_text` | the PDF | Letters whose font has no map to text, so they read as something else. |
| `font_map_partial` | `read`, or `--record` | The font's map to text was rebuilt only in part. The letters that couldn't be identified read as �. |
| `image_text_not_read` | the PDF | The page has printed text and pictures, and the pictures weren't read. Words inside them are missing. |
| `layer_dropped_chars` | no page | No page has this code, because it's said about a whole file: from `read` in the header's `warnings`, from `run` in the record's. `text --record` doesn't pass it on. |
| `number_with_letter` | `read`, or `--record` | A number was read with a letter where a digit belongs, so check it against the page. |
| `agreement_low` | `read`, or `--record` | The readers agreed less than usual, so some words may be wrong. |
| `fallback_used` | `read`, or `--record` | The readers couldn't settle the page, so the text comes from the fallback reader alone. |
| `no_layer_readers_failed` | `read`, or `--record` | Every reader failed, so nothing was read on this page. |
| `language_uncertain` | `read`, or `--record` | The language wasn't certain, and the page was read as the likeliest one. If that's wrong, name the right one with `--lang`. |
| `no_pack_for_language` | `read`, or `--record` | pdfintake has no pack for the page's language yet and read it with English. Letters English doesn't use may be wrong or missing. |
| `pack_not_installed` | `read`, or `--record` | The page's language pack wasn't on this computer and wasn't downloaded (`--fetch never`), so the page was read with English. |
| `pack_broken` | `read`, or `--record` | A language pack couldn't be used, because its download or its self-check failed, so the page was read with English. |
| `mixed_language_page` | `read`, or `--record` | The page holds two languages and was read as the main one. Letters only the other one uses may be wrong. |
| `mixed_script_no_pack` | `read`, or `--record` | Part of the page is in a writing system pdfintake has no pack for, and that part may be missing. |
| `orientation_disagree` | `read`, or `--record` | The two checks of which way is up disagreed, so the page was read as it lies. |
| `not_turned_annotations` | `read`, or `--record` | The page looks sideways, but it has annotations, so it wasn't turned and may have been read badly. |
| `render_capped` | `read`, or `--record` | The page is very large and was read at a lower resolution, so small print may be wrong. |

What to do about `no_text_layer`:

- **From `text`:** use `pdfintake read` for the page's words, or `pdfintake run` for a searchable PDF.
- **From `read`:** there are three possible reasons, and `run` with the same options doesn't help with any of them.
  - You passed `--lang none` or `--force-lang none`. Leave that option out.
  - The header's `warnings` give a reason, such as `xfa`. Give `read` a picture of the page, such as a screenshot.
  - Neither is the case. Then words were found that couldn't be written, so look at the page yourself.

### Flags only `read` gives

`read` can give every flag above, then these, in this order (`record.READ_FLAGS`):

| Code | What it means |
|---|---|
| `reader_failed` | One of the readers failed on this page, so the text comes from the others. |
| `reader_timeout` | One of the readers took too long on this page and was stopped, so the text comes from the others. |
| `thorough_failed` | Thorough mode's own read failed on this page, so the regular readers read it alone. |
| `layer_shrank` | The new text on this page is shorter than the old text layer it replaced. |
| `no_text_found` | `read` looked for text on this page and found none to give, so `text` is empty. `run` would write none there either. A second reader may still have seen a few letters that weren't sure enough to use. |

The warnings a record carries are explained in [decision-record.md](decision-record.md#warning-codes).

### `font_maps`

- `record`: the record's `fontmap` step decided.
- `checked`: without a record, the text is checked the way `run` starts its font-map repair, and every page with a font that has no usable map is flagged `garbled_text`. `read` checks what's left after its own repair. A partial repair can't be told apart in a file, so `text` needs the record for `font_map_partial`.
- `failed`: the check couldn't run on this file, and `garbled_text` then comes from the share of unreadable characters alone.

### `warnings`

Each warning is about the whole file: `{"code": "no_text_layer", "message": "…", "page": null}`. Without `--json` they're also printed for a person: on standard error, or on standard output when `-o FILE` takes the text.

`text` gives only the first of these codes; the others come from `read`, in this order:

| Code | What it means |
|---|---|
| `no_text_layer` | No page given has text, and at least one has the flag `no_text_layer`. What to do is under *Flags*. A PDF of blank pages doesn't get this warning. Nor does a photo or a scan `read` found no words in: only its pages say so, with `no_text_found`. |
| `xfa` | An XFA form, which pdfintake doesn't change or read with OCR, so this is the text the file already has. |
| `xmp_unreadable` | The PDF's metadata can't be read, so no page was read with OCR and this is the text the file already has. |
| `detectors_disagree` | Two checks of the PDF's signatures and restrictions disagree, so no page was read with OCR and this is the text the file already has. |
| `verify_failed` | The text `read` made didn't pass its check, so this is the text the file already has. |
| `old_layer_not_removed` | An old text layer can't be taken out safely, so this is the text the file already has. |
| `thorough_unavailable` | `--thorough` was given but can't run here, because this isn't a Mac with Apple silicon or thorough mode isn't set up. The regular readers read every page alone. |
| `layer_dropped_chars` | Some characters a reader found couldn't be written. They are missing from the text this call read. Where it gives the text the file already has instead, nothing is missing. |

## Plain text

`--format txt`, for one input: each page's `text`, ending in a line break when it has any, then a form feed (`\f`), as pdftotext writes it. So page N of the range is the Nth piece of a split on `\f`. Plain text has no place for anything else. An error stops the command, and the header's warnings are printed as described under *`warnings`*. **Page flags are left out, and nothing prints them,** so a page with missing or doubtful words looks like any other. If that matters, use JSON lines, or `-o FILE --json`, whose summary lists the flags.

## Where the text goes

**Standard output** is the default (`-o -` too). An input's lines are written together, once that input is done and its checks have passed, so a failure never leaves half an input. With several inputs, the lines of the finished ones are already out when a later one fails or the command is stopped; only the last line says that all of them are there. Without `--json`, warnings and errors also go to standard error, as `input 3: …` when the lines are the ones for many inputs.

**`-o FILE`** writes the export to a file you name, and only when every input is done, so a failure never leaves half an export. An input that fails doesn't stop the file: it has its error line in it. If the command is stopped, or a file it had already read changes meanwhile, nothing is written. The file is built in the cache and copied into place by the same writer `run` uses: never over an existing file without `--overwrite`, never onto an input, never into the cache. Without `--json`, a short summary goes to standard output, with the warnings and each input's error.

Wrong arguments, a list that can't be read and an output that's in the way are found before the first input is opened. They stop the command with exit 2 and give no lines.

### The `--json` summary

With `-o FILE --json`, success prints one JSON object on standard output. It never holds text.

| Key | Meaning |
|---|---|
| `exit` | `0`. |
| `input` | `{path, sha256, pages}` of the PDF. |
| `range` | The pages exported, `[first, last]`. |
| `format` | `jsonl` or `txt`. |
| `output` | `{path, sha256, bytes}` of the file written. |
| `layers` | As in the header. |
| `font_maps` | As in the header. |
| `flags` | Each flag code with the page numbers that carry it, `{"garbled_text": [2, 5]}`. |
| `warnings` | As in the header. |
| `record` | The record id given with `--record`, or `null`. |
| `notes` | `[{"code": "input_unchanged", "message": "…"}]`. |

### The `--json` summary for many inputs

From `read`, and from `text` with several inputs or `--paths-from`:

| Key | Meaning |
|---|---|
| `exit` | The exit code of the whole call. |
| `inputs` | One object for each input, in order: `{input, path, sha256, pages, range, layers, font_maps, flags, warnings}`, or `{input, path, error}` for one that failed. |
| `done` | As in the last line. |
| `format` | `jsonl` or `txt`. |
| `output` | `{path, sha256, bytes}` of the file written. |
| `notes` | `[{"code": "input_unchanged", "message": "…"}]`. |

An error under `--json` is `{"exit": N, "error": {"code": …, "message": …}}`, with `refusal` (`{code, message}`) added for exit 4.

## Exit codes

| Exit | Meaning | Codes |
|---|---|---|
| 0 | Done, including a PDF without a text layer and a page where no text was found. | |
| 1 | An unexpected error, whose message names only the kind of error, never a page's text. From `read` also an image it can't take in without losing something, or new text that didn't pass its check. | `internal_error`, `verify_failed`, `unreadable_image`, `assemble_check`, `too_many_pixels`, `jpeg_precision`, `jpeg_process`, `multi_frame`, `image_mode`, `bit_depth`, `sub_images`, `associated_alpha` |
| 2 | Usage: an option the command doesn't know, or a value it can't take; an input that is missing, isn't a regular file or isn't a kind this command reads; no input at all, or several with an option that takes one; a list of paths that can't be read; a page range the PDF doesn't have; an output that exists, would be an input or can't be written there; a bad or unknown record id, or a record that can't be read; a language no pack answers to; a passwords file pdfintake won't use. | `bad_arguments`, `bad_workers`, `input_missing`, `input_not_file`, `unsupported_input`, `no_inputs`, `one_input_only`, `paths_from_missing`, `paths_from_not_a_file`, `paths_from_too_large`, `paths_from_not_utf8`, `bad_pages`, `output_exists`, `output_is_input`, `output_is_folder`, `output_in_cache`, `output_folder_missing`, `output_folder_not_writable`, `output_name_too_long`, `output_in_use`, `write_conflict`, `bad_record_id`, `unknown_record`, `record_invalid`, `bad_language_code`, `lang_none_with_codes`, `unknown_language`, `passwords_file_unsafe` |
| 3 | Setup, from `read` only: something it needs isn't there or doesn't work, such as the English data. `pdfintake doctor` says what. | `base_pack_missing` |
| 4 | Refused: the PDF needs a password to open and `read` has none that opens it (`text` never tries one), or it can't be read as a PDF. | `encrypted`, `damaged` |
| 5 | Stale: the PDF isn't the record's output, or an input changed while it was read. | `record_mismatch`, `input_changed` |

The list for exit 2 is complete. For the other exits it gives the usual codes.

With several inputs, the call exits with the most important code among them: 2, then 3, 1, 4, 5, 0. Each error line's `exit` is that input's own.

`text` never exits 3: it needs no language pack and no OCR engine.

If the program reading standard output stops early, as `head` does, the command ends with exit 1 and no message. A command stopped with Ctrl-C exits 130; one stopped by a signal exits with 128 plus the signal's number, 143 for SIGTERM and 129 for SIGHUP.

## Compatibility

`format_version` 1's keys are never removed or renamed, and what they mean never changes. A new key, code or kind of line can be added without changing the version, so a program that uses the lines skips keys and kinds of line it doesn't know. Removing a key, or changing what one means, is format version 2. A new flag code can be added to the list; a program that meets one it doesn't know treats the page's text as doubtful.

That's why `read` and many inputs in one call are still version 1. `text` with one input gives the same keys it always gave. The new keys, codes and kinds of line are only in output that didn't exist before 0.5.9. The one key with a new value is `producer.route`: it was documented as `layer`, the only value it could have, and `read` can now give `ocr`.
