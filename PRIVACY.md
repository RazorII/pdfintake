# Privacy

pdfintake and its Claude plugin collect no data.

- **Your files stay on your computer.** pdfintake reads them, runs OCR and writes the new PDF there. No page, image or piece of text ever leaves it.
- **pdfintake sends nothing anywhere.** No telemetry, no analytics, no crash reports, no account.
- **The only network traffic is downloading pdfintake and its data.** It connects to these hosts and no others:
  - `github.com`: installing the command from [github.com/RazorII/pdfintake](https://github.com/RazorII/pdfintake), and downloading the English data and the language packs, which are files attached to that repository's releases.
  - `release-assets.githubusercontent.com`: where GitHub serves those release files from.
  - `pypi.org` and `files.pythonhosted.org`: the Python libraries pdfintake needs, installed by uv.

  - `huggingface.co` and its download hosts under `hf.co`, only if you turn on thorough mode (`pdfintake thorough enable`, Apple silicon only): its model is downloaded from there once, and every file is checked against its pinned SHA-256. After that the mode runs offline.

  `pdfintake doctor --check-network` asks `github.com` whether it answers, and downloads nothing.

  GitHub, Hugging Face and the Python Package Index see what any download shows them: your IP address and the file you asked for. Their own privacy policies cover that ([GitHub](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement), [Hugging Face](https://huggingface.co/privacy), [PyPI](https://policies.python.org/pypi.org/Privacy-Notice/)).
- **A language pack is downloaded only when a document needs it**, without asking, so a batch never stops. `--fetch never` keeps pdfintake fully offline once it's installed. The request names only the pack, never anything about your document.
- **Installed fonts are read where they are, never sent or copied.** To rebuild a broken font map, pdfintake compares the glyph shapes in your PDF with the fonts in your system's font folders (read-only). Nothing from those fonts goes into the output or the record, and no font is downloaded.
- **What pdfintake keeps on your computer.** In its cache folder (`pdfintake doctor` prints where):
  - a **record** of each run, in `records/`. It holds the input and output **file paths**, their sizes and SHA-256 fingerprints, page counts, the languages and readers used, scores, warnings, the options the run used, and any offer you later acted on. **It never holds document text or a password**: OCR results are reduced to counts before the record is saved.
  - working files in `work/`. A run's own working files are deleted when the run ends. What stays is a cache for each input, so running it again, or reading its pages again with another language, doesn't redo the slow first pass:
    - pictures of its pages;
    - what detection found, **which includes the text its first reading pass read on each page**;
    - the two orientation checks' results: the turns they weighed, their scores and the name of the writing system they saw, never any text;
    - for a PDF built from images, the date it was first built, and nothing else.
  - a staged smaller copy in `staging/`.
  - **for `pdfintake text`, nothing.** The text goes only to standard output or the file you name. With `-o FILE` it is built in `staging/`, or in `work/` when there are several files, and removed as soon as it is copied to FILE. The check for fonts without a map works on copies in `work/` that are removed when the command ends. It writes no record.
  - **for `pdfintake read`, nothing from your files.** It writes no PDF, no record and no cache entry, and deletes its working files in `work/` when it ends. The text goes to standard output, or with `-o FILE` into that file, and nowhere else.
  - thorough mode's model in `thorough/`, if you turned the mode on.
  - downloaded language packs in `packs/`, with `tessdata/` (the pack files Tesseract reads) and `canary/` (each pack's self-check results, from the pack's own test image, never from your documents).

  The cache in `work/` and the staged copies in `staging/` are deleted 14 days after they were last written, the next time `pdfintake run` or `pdfintake read` starts, or `pdfintake text` with several files. If one of them is killed before it can clean up, the next one removes the working files it left. A folder killed right as it was being made or removed stays until it's ten minutes old, and on Windows the 14-day clean-up removes them all.

  **A password-protected or edit-locked file is never cached.** Its pictures, reads and votes would come from its unlocked pages, so all of its working files, the unlocked copy included, are deleted as soon as its run ends.

  Delete the cache folder to remove all of it.
- **Thorough mode's setting** is `thorough.json` in pdfintake's config folder: on, off, or that you declined it. Nothing else.
- **Passwords.** pdfintake never asks for a password. It tries the ones you saved, one per line in a private file: `passwords` in pdfintake's config folder, or the file you name with `--passwords-file`. It won't read that file unless only you can read and change it (mode 0600 on macOS and Linux; inside your user folder on Windows). A password never goes on the command line or into the environment, and pdfintake never puts one in a record, a log or an error message, or says which one opened a file. A file none of them opens is skipped and left exactly as it is.
  - **Saving a password** (`pdfintake passwords add --from-file FILE`) appends it to the saved file, creating that file as private if it isn't there yet. That file is the only place pdfintake ever writes a password. It doesn't delete the file you added from: that's yours, or Claude's, to remove.
  - **The searchable copy has no password**, so Spotlight and other search tools can read it, and so can anyone who has the file. The original is never changed and keeps its protection.
  - While it works, pdfintake keeps an unlocked working copy in its cache (in a folder only you can open), and deletes it when the run ends, whether it worked or not.
  - pdfintake never opens a keychain or password manager. If you keep your passwords in one, a script of your own can write them to a private temporary file for each batch, pass `--passwords-file`, and delete it afterwards.
  - **Through Claude**, a password you type in the chat stays in that conversation, under Anthropic's privacy policy (below). Claude writes it to a temporary file, never into a command, saves it with `pdfintake passwords add`, and deletes the temporary file straight away.
- **The language kit.** `pdfintake kit private` benchmarks a pack on a folder of your own documents. The file it writes holds numbers only (it refuses to write anything else), and nothing from that folder leaves your computer unless you choose to share those numbers.
- **Claude itself is covered by Anthropic's privacy policy.** When you use pdfintake through Claude, what Claude does with your conversation, including any file you share in it, falls under [Anthropic's privacy policy](https://www.anthropic.com/legal/privacy), not this one.

Questions go to [Discussions](https://github.com/RazorII/pdfintake/discussions/categories/q-a).
