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

## Known and planned

We know about these already, so they need no new issue unless one behaves differently from what's written here. Bigger additions are in the README's [What's planned](README.md#whats-planned).

- **Norwegian, Danish and Swedish pages are read with English**, with the `no_pack_for_language` warning, so æ, ø and å can come out wrong (`pà` for `på`). Meanwhile, nothing in pdfintake fixes it; the warning tells you which files to run again. Planned: a Scandinavian pack for Bokmål, Nynorsk, Danish and Swedish.
- **A number printed with a dash other than a hyphen**, such as 08–16 with an en dash, can be added to the text layer a second time, as an extra line written with a hyphen. Meanwhile, the extra line does no harm: the number is still found by a search. Planned: every dash between digits read like a hyphen, in each language pack's next version, English first.
- **Some older journal PDFs map signs like ≈ and − to the wrong character.** pdfintake repairs the letters it can prove and maps the rest to U+FFFD, with the `font_map_partial` warning, so they read as � when searched or copied. Meanwhile, search for the words around the sign. Planned: those signs read correctly wherever each one can be proven.
- **Small Thai print reads less well on Linux and Windows than on a Mac.** Meanwhile, run Thai documents on a Mac with Apple silicon if you can. Planned: a better Thai reader off the Mac, if the digits stay as accurate as they are now.
- **Text inside photos and figures on a page that already carries text isn't read.** The page is left as it is, with the `image_text_not_read` warning. Meanwhile, nothing in pdfintake reads it. Planned: those pictures read too, once tests show no word the page already has is ever added twice.
- **Phone photos aren't straightened or cropped.** pdfintake reads them as they are. Meanwhile, crop and straighten the photo in your phone's scanner or photo app first. Planned later, when someone needs it.
