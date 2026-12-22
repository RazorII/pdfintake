# Support

Questions go to [Discussions](https://github.com/RazorII/pdfintake/discussions/categories/q-a), bugs to [Issues](https://github.com/RazorII/pdfintake/issues/new/choose), security problems to [SECURITY.md](SECURITY.md).

## What never goes in an issue

An issue is public, and an edit doesn't take anything back. So never post:

- **A document or a page of one**, not even a screenshot or a crop. Describe it by its kind instead: "a phone photo of a two-page letter", "a scanned bank statement, 12 pages".
- **A run record as it is.** Records hold your file paths and file names. Copy only the parts the bug form asks for. With jq installed, this prints just those parts:

  ```
  pdfintake record show <record id> --json | jq '(.record // .records[]) | {version: .tool.version, platform: .tool.platform, os: .tool.os, status, exit, refusal: .refusal.code, warnings: ([.warnings[]?.code, .pages[]?.warnings[]?] | unique)}'
  ```

  The same filter works on the output of `pdfintake run --json`.
- **Your passwords file**, or any password.

When the problem is in the text pdfintake read, make a page that shows it: type a few lines in the same language, font and size, print or render it, and run that. A made-up page that shows the problem is the best report there is.

## Files `pdfintake read` can't read

`read` gives an error line for each of these and carries on with the other files. `run` can't take the images either.

- **A TIFF with several pages, or an animated GIF** (`multi_frame`). pdfintake reads one image per file, so save each page or frame as its own file, for example as a PNG.
- **A 12-bit JPEG** (`jpeg_precision`). Save it as a PNG or a normal 8-bit JPEG in another program first.
- **A PDF with a password you haven't saved** (`encrypted`). Put the password in a text file, run `pdfintake passwords add --from-file FILE`, delete the text file and read the PDF again.

Every other error code is in [docs/text-output.md](docs/text-output.md#error-codes).

## Known and planned

We know about these already, so they need no new issue unless one behaves differently from what's written here. Bigger additions are in the README's [What's planned](README.md#whats-planned).

- **Norwegian, Danish and Swedish pages are usually read with English**, with the `no_pack_for_language` warning, so æ, ø and å can come out wrong (`pà` for `på`). Meanwhile, nothing in pdfintake fixes it. The warning tells you which files to run again, except for letters taken for Hungarian, which get no warning (next entry). Planned: a Scandinavian pack for Bokmål, Nynorsk, Danish and Swedish.
- **A Norwegian or Danish letter can be taken for Hungarian, with no warning.** ø and å then come out as other letters (`nár` for `når`, `Mat` for `Møt`), and a word can appear twice. It happens in `run` and `read` alike. You can see it in the page's language, `hu`, in the record or in `read`'s output. Meanwhile, add `--force-lang en` and the page is read with English. On a Mac, ø and æ then come out right in our tests, and some å still as à. On Linux and Windows these letters can still lose their marks (`nar` for `når`). `--lang en` doesn't help, because it only counts on pages pdfintake is unsure about. Planned: this goes away with the Scandinavian pack.
- **A number printed with a dash other than a hyphen**, such as 08–16 with an en dash, can be added to the text layer a second time, as an extra line written with a hyphen. English reads it right since 0.5.7; the other languages don't yet. Meanwhile, the extra line does no harm: the number is still found by a search. Planned: the same fix in each other language pack's next version.
- **A sign or a Greek letter in an older journal PDF can still come out as �.** pdfintake repairs every sign it can prove, the minus and the tilde among them since 0.5.7, and since 0.5.8 the Greek letters some fonts give Latin names to, and maps the rest to U+FFFD, with the `font_map_partial` warning, so they read as � when searched or copied. Meanwhile, search for the words around the sign. Planned: each remaining sign read correctly once two sources agree on it. If a PDF's µ or α comes out as a Latin letter, tell us the font's name (`pdffonts` lists it); fonts are added to the list one by one.
- **Small Thai print reads less well on Linux and Windows than on a Mac.** Meanwhile, run Thai documents on a Mac with Apple silicon if you can. Planned: a better Thai reader off the Mac, if the digits stay as accurate as they are now.
- **Text inside photos and figures on a page that already carries text isn't read.** The page is left as it is, with the `image_text_not_read` warning. Meanwhile, nothing in pdfintake reads it. Planned: those pictures read too, once tests show no word the page already has is ever added twice.
- **Phone photos aren't straightened or cropped.** pdfintake reads them as they are. Meanwhile, crop and straighten the photo in your phone's scanner or photo app first. Planned later, when someone needs it.
