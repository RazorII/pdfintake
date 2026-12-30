"""pdfintake: turn scans, photos and PDFs into small, searchable PDFs."""

import os as _os
import warnings as _warnings

# The only version source: hatchling reads it, and scripts/release.sh greps this exact line.
__version__ = "0.6.1"

# onnxruntime's official builds (macOS, Linux and Windows) send usage telemetry to Microsoft by
# default, and keep a device id and an event queue under the user's home, from the moment
# onnxruntime is imported (measured with 1.31.1 on 2026-11-07). pdfintake reads documents on this
# machine and sends nothing anywhere, so it turns that off for its whole process before anything
# can import onnxruntime: onnxruntime reads the variable once, when it is imported, and setting it
# later changes nothing. The value is forced, not defaulted, so a "0" left in the environment
# can't turn it back on.
_os.environ["ORT_DISABLE_TELEMETRY"] = "1"

# pikepdf 10.18 warns (PageCopyWarning) on every save of a document whose form widgets aren't
# reachable from /AcroForm, telling the reader they may not display in Acrobat. pdfintake never
# copies pages between documents, so such a widget is the input's own and is kept as it was; the
# warning on stderr would read as if pdfintake had broken the form (seen 2026-12-09 on a paper with
# 26 of them). Only a warning blamed on a pdfintake module is ignored, matched by its text so that
# pikepdf needn't be imported here; code of anyone else's that saves with pikepdf still sees it.
# pikepdf 10.18.4 blames the caller. 10.17, which pyproject still allows because the canaries are
# drawn with it (tools/canary-env.txt), blames its own _methods.py, so there the warning still shows.
_warnings.filterwarnings("ignore", message=r"This document has [0-9]+ form widget annotation",
                         module=r"pdfintake(\.|$)")

# With no JBIG2 decoder (integrity.no_subprocess, pikepdf before 10.20), it warns on every syntax check of a file with
# JBIG2 pictures that it can't test all streams. pdfintake keeps those pictures as they are and says so
# in the record (contains_jbig2), so the line on stderr would only worry the reader.
_warnings.filterwarnings("ignore", message=r"pikepdf is missing some specialized decoders")
