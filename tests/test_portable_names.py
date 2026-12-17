"""No test names a file after a Windows device.

Windows opens the device CON, PRN, AUX, NUL, COM1 to COM9 or LPT1 to LPT9 instead of a file of that
name, with or without an extension and in any case. So a test that writes its fixture to a path part
called nul passes on macOS and Linux and fails only in the Windows jobs: 0.5.7's first branch run
(2026-12-17) failed win-311 and win-314 that way. This reads every test's source for a path part
written as a string literal after the `/` operator.
"""
from __future__ import annotations

import re
from pathlib import Path

_DEVICE = re.compile(r"""/\s*["'](?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.[^"']*)?["']""")


def test_no_test_names_a_file_after_a_windows_device():
    hits = []
    for f in sorted(Path(__file__).parent.rglob("*.py")):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if _DEVICE.search(line):
                hits.append(f"{f.relative_to(Path(__file__).parent)}:{n}: {line.strip()}")
    assert not hits, "a path part Windows opens as a device:\n" + "\n".join(hits)


def test_the_check_sees_a_device_name():
    # Built here rather than written out, so the scan above doesn't flag this file.
    for left, sep, part in (("tmp_path", " / ", '"nul"'), ("p", " / ", "'CON.txt'"), ("d", " / ", '"com1"'),
                            ("x", " /", '"Lpt9.log"')):
        bad = left + sep + part
        assert _DEVICE.search(bad), bad
    for good in ('tmp_path / "with-nul"', 'd / "console"', 'p / "com0"', '"a/nul"', 'tmp_path / "nul-line"'):
        assert not _DEVICE.search(good), good
