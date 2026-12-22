# pdfintake text: the output format

`pdfintake text` gives back the text layer a PDF already has, one page at a time, so a search index or a script never has to pull the text out itself. It reads each page's text from its CropBox the same way `verify`'s `text_retention` check does after every build, so it gives exactly what pdfintake verified. **It never reads a page with OCR, never changes or writes a PDF, and writes no record.** A PDF without a text layer gets one from `pdfintake run` first.

This page is the format's contract: every key, value and exit code below is checked against the code by `tests/test_text.py`. The code is `src/pdfintake/pdf/layertext.py` (the export) and `cli._cmd_text` (the command).

The JSON lines also have a JSON Schema (Draft 2020-12), [schemas/pdfintake-text.v1.schema.json](schemas/pdfintake-text.v1.schema.json), and `tests/test_text.py` validates real output against it. Like a reader, it accepts keys it doesn't name.

## The command

```
pdfintake text INPUT... [--paths-from FILE] [-o FILE|-] [--format jsonl|txt] [--pages N|N-M] [--record RECORD-ID] [--overwrite] [--json]
```

| Flag | What it does |
|---|---|
| `INPUT` | One or more PDFs. With several, or with `--paths-from`, the output is the one for many inputs (below). An image is refused (`unsupported_input`, exit 2): `pdfintake run` makes a searchable PDF of it first. |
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
| `INPUT` | One or more PDFs or images. Every file is an input of its own. |
| `--paths-from FILE` | As for `text`. |
| `-o FILE`, `--out FILE` | As for `text`. |
| `--format jsonl\|txt` | As for `text`. |
| `--lang CODE[,CODE]\|none` | The language of pages detection was unsure about. |
| `--force-lang CODE[,CODE]\|none` | The language of every page that is read. |
| `--keep-existing-layer` | Take the text of pages that carry another tool's invisible text layer from that layer. |
| `--fetch auto\|never` | `auto` (the default) downloads the language packs a file needs; `never` stays offline. |
| `--thorough` | Also read every OCR page with thorough mode's reader. A saved setting for thorough mode doesn't count here. |
| `--no-text-stop on\|off` | `on`: look for any text in each image first, and don't read an image that has none. `off` is the default. |
| `--passwords-file FILE` | The saved passwords to try on a password-protected file. |
| `--workers N` | How many engine reads run at once, 1 to 16. |
| `--overwrite` | As for `text`. |
| `--json` | As for `text`. |

## JSON lines

`--format jsonl`, the default: one header line, then one line per page of the range, in page order. Every line is a JSON object in UTF-8, not ASCII-escaped, ending in `\n`.

```jsonl
{"format": "pdfintake-text", "format_version": 1, "source_sha256": "c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1", "tool_version": "0.5.1", "pages": 3, "range": [1, 3], "producer": {"tool": "pdfintake", "tool_version": "0.5.1", "route": "layer", "engines": {"pdfium": "156.0.8076.0", "pypdfium2": "5.14.0"}, "packs": []}, "layers": {"pdfintake": 2, "other": 0, "none": 1}, "font_maps": "record", "warnings": [], "record": {"id": "r-20261105-1a2b3c4d", "tool": {"version": "0.5.1", "platform": "darwin-arm64", "os": "macOS 15.4", "python": "3.12.7", "engines": {"tesseract": "5.5.4 (tesserocr 2.13.0)", "vision": "rev3 (macOS 15.4)", "rapidocr": "3.10.0"}}, "language": {"plan": "confident", "packs": [{"id": "de", "version": "1.0.0"}]}}}
{"page": 1, "text": "Rechnung Nr. 555-0123\nJane Doe", "chars": 30, "layer": "pdfintake", "flags": [], "lang": ["de"], "lang_basis": "detected", "pack": "de"}
{"page": 2, "text": "Seite 2", "chars": 7, "layer": "pdfintake", "flags": ["agreement_low"], "lang": ["de"], "lang_basis": "detected", "pack": "de"}
{"page": 3, "text": "", "chars": 0, "layer": "none", "flags": [], "lang": null, "lang_basis": null, "pack": null}
```

### Header keys

| Key | Type | Meaning |
|---|---|---|
| `format` | string | Always `pdfintake-text`. |
| `format_version` | integer | `1`. See *Compatibility* for when it changes. |
| `source_sha256` | string | The SHA-256 of the input as read, a PDF or, from `read`, an image: 64 lowercase hex digits. The file is sealed before the read and checked again after it, so the text is this file's. |
| `tool_version` | string | pdfintake's version. |
| `pages` | integer | The document's page count. |
| `range` | array | The pages exported, `[first, last]`, counting from 1, both included. |
| `producer` | object | What turned the PDF's bytes into this text (below). |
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
| `route` | string | `layer`: the text is the PDF's own layer, never OCR, as always from `text`. `ocr`: `read` had a reader, or the check for any text at all, look at a page. |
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
| `no_text_stop` | boolean | Whether images were first checked for any text at all. |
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
| `input` | integer | The number of the input that failed, as in the header. |
| `error` | object | What stopped it (below). The input has no header and no pages. |

### `error`

| Key | Type | Meaning |
|---|---|---|
| `code` | string | What went wrong, as a code (below). |
| `exit` | integer | The exit code this input alone would give. |
| `message` | string | The same for a person. Never a path or a file name. |

### Error codes

These codes have a message of their own (`ocrtext.ERROR_MESSAGES`). Any other code comes with one general sentence.

| Code | Exit | What it means |
|---|---|---|
| `input_missing` | 2 or 5 | The input doesn't exist or can't be read; 5 when it went missing during the read. |
| `input_not_file` | 2 | The input is a folder, a pipe or a device. |
| `unsupported_input` | 2 | The input isn't a kind of file this command reads. |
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
| `done` | object | The call's counts (below). Without this line, the output isn't complete. |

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
| `no_text_layer` | the PDF | The page holds pictures and no text: run `pdfintake run` on the PDF first. |
| `garbled_text` | the PDF | Letters whose font has no map to text, so they read as something else. |
| `font_map_partial` | `read`, or `--record` | The font-map repair of this call, or of that run, mapped only some of the page's letters. |
| `image_text_not_read` | the PDF | Printed text over pictures; the pictures weren't read. |
| `layer_dropped_chars` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `number_with_letter` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `agreement_low` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `fallback_used` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `no_layer_readers_failed` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `language_uncertain` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `no_pack_for_language` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `pack_not_installed` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `pack_broken` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `mixed_language_page` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `mixed_script_no_pack` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `orientation_disagree` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `not_turned_annotations` | `read`, or `--record` | This call, or that run, reported this warning on the page. |
| `render_capped` | `read`, or `--record` | This call, or that run, reported this warning on the page. |

### Flags only `read` gives

`read` can give every flag above, then these, in this order (`record.READ_FLAGS`):

| Code | What it means |
|---|---|
| `reader_failed` | One of the readers failed on this page, so the text comes from the others. |
| `reader_timeout` | One of the readers took too long on this page and was stopped, so the text comes from the others. |
| `thorough_failed` | Thorough mode's own read failed on this page, so the regular readers read it alone. |
| `layer_shrank` | The new text on this page is shorter than the old text layer it replaced. |
| `no_text_found` | `read` looked for text on this page and found none. |

The warnings a record carries are explained in [decision-record.md](decision-record.md#warning-codes).

### `font_maps`

- `record`: the record's `fontmap` step decided.
- `checked`: without a record, `text` runs the check `run` starts its font-map repair from, and flags every page it finds `garbled_text`. A partial repair can't be told apart in the file, so `font_map_partial` needs the record.
- `failed`: the check couldn't run on this file, and `garbled_text` then comes from the share of unreadable characters alone.

### `warnings`

`no_text_layer` (as `{"code": "no_text_layer", "message": "…", "page": null}`) when no exported page has text and at least one holds pictures: the PDF needs `pdfintake run` first. A PDF of blank pages gets no warning. Without `--json`, warnings also go to standard error when the text goes to standard output.

`text` gives only the first of these codes; the others come from `read`, in this order:

| Code | What it means |
|---|---|
| `no_text_layer` | No page given has text, and at least one holds pictures. |
| `xfa` | An XFA form, which pdfintake doesn't change or read with OCR, so this is the text the file already has. |
| `xmp_unreadable` | The PDF's metadata can't be read, so no page was read with OCR and this is the text the file already has. |
| `detectors_disagree` | Two checks of the PDF's signatures and restrictions disagree, so no page was read with OCR and this is the text the file already has. |
| `verify_failed` | The text `read` made didn't pass its check, so this is the text the file already has. |
| `old_layer_not_removed` | An old text layer can't be taken out safely, so this is the text the file already has. |
| `thorough_unavailable` | `--thorough` was given but can't run here, so the regular readers read every page alone. |
| `layer_dropped_chars` | Some characters a reader found couldn't be written. They are missing from the text this call read. Where it gives the text the file already has instead, nothing is missing. |

## Plain text

`--format txt`: each page's `text`, ending in a line break when it has any, then a form feed (`\f`), as pdftotext writes it. So page N of the range is the Nth piece of a split on `\f`.

## Where the text goes

Standard output by default (`-o -` too), written only after every check has passed, so a failure never leaves half an export. `-o FILE` writes the export to a file the caller names. It's built in the cache and copied there by the same writer `run` uses: never over an existing file without `--overwrite`, never onto the input, never into the cache.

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
| 0 | Done, including a PDF without a text layer. | |
| 1 | An unexpected error. Its message names only the kind of error, never a page's text. | `internal_error` |
| 2 | Usage: the input is missing, isn't a regular file, or is an image or not a PDF at all; no input at all, or several with an option that takes one; a page range the PDF doesn't have; an output that exists or would be the input; a bad or unknown record id. | `input_missing`, `input_not_file`, `unsupported_input`, `no_inputs`, `one_input_only`, `bad_pages`, `output_exists`, `output_is_input`, `bad_record_id`, `unknown_record` |
| 4 | Refused: the PDF needs a password to open (`run` writes a searchable copy without one when a saved password opens it), or can't be read as a PDF. | `encrypted`, `damaged` |
| 5 | Stale: the PDF isn't the record's output, or it changed while it was read. | `record_mismatch`, `input_changed` |

`text` never exits 3: it needs no language pack and no engine.

## Compatibility

`format_version` 1's keys are never removed or renamed, and what they mean never changes. A new key can be added without changing the version, so a reader ignores keys it doesn't know. Removing a key, or changing what one means, is format version 2. A new flag code can be added to the list; a reader that meets one it doesn't know treats the page's text as doubtful.
