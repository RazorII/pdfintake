"""tools/build_wheel.py: it builds the wheel from HEAD's export without SOURCE_DATE_EPOCH, refuses a wheel of
another version, and prints "<sha256>  <file name>". Offline: the build is faked here, and a real build is
scripts/release.sh's gate, not a unit test's."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("build_wheel", ROOT / "tools" / "build_wheel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_main_prints_the_hash_and_the_name_and_keeps_the_wheel_where_asked(tmp_path: Path, monkeypatch, capsys):
    t = _tool()
    seen = []
    monkeypatch.setattr(t, "build", lambda root, out: seen.append(out) or ("b" * 64, "pdfintake-0.1.2-py3-none-any.whl"))
    assert t.main([]) == 0
    assert capsys.readouterr().out == f"{'b' * 64}  pdfintake-0.1.2-py3-none-any.whl\n"
    assert t.main(["--out", str(tmp_path / "keep")]) == 0
    assert seen == [None, tmp_path / "keep"]


@pytest.mark.parametrize("flag", ["--write", "--check"])
def test_the_pin_flags_are_gone(flag: str):
    with pytest.raises(SystemExit):
        _tool().main([flag])


def _fake_build(tmp_path: Path, monkeypatch, version: str, built: str):
    t = _tool()
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        if cmd[0] == "tar":
            pkg = Path(cmd[cmd.index("-C") + 1]) / "src" / "pdfintake"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text(f'__version__ = "{version}"          # the only version source\n',
                                             encoding="utf-8")
        elif cmd[1] == "build":
            out = Path(cmd[cmd.index("--out-dir") + 1])
            out.mkdir()
            (out / ".gitignore").write_text("*\n", encoding="utf-8")
            (out / built).write_bytes(b"a wheel")

    monkeypatch.setattr(t, "_run", run)
    monkeypatch.setenv("UV", sys.executable)              # any command on PATH: the run itself is faked
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    return t, calls


def test_build_exports_head_and_builds_without_source_date_epoch(tmp_path: Path, monkeypatch):
    t, calls = _fake_build(tmp_path, monkeypatch, "1.2.3", "pdfintake-1.2.3-py3-none-any.whl")
    sha, name = t.build(tmp_path / "repo", tmp_path / "keep")
    assert (sha, name) == (hashlib.sha256(b"a wheel").hexdigest(), "pdfintake-1.2.3-py3-none-any.whl")
    assert (tmp_path / "keep" / name).read_bytes() == b"a wheel"
    (git, _), (tar, _), (uv, uv_kw) = calls
    assert git[:4] == ["git", "-C", str(tmp_path / "repo"), "archive"] and git[-1] == "HEAD"
    assert tar[:2] == ["tar", "-x"] and uv[1:3] == ["build", "--wheel"]
    assert "SOURCE_DATE_EPOCH" not in uv_kw["env"], "SOURCE_DATE_EPOCH changes the wheel's bytes"


def test_build_refuses_a_wheel_of_another_version(tmp_path: Path, monkeypatch):
    t, _ = _fake_build(tmp_path, monkeypatch, "1.2.3", "pdfintake-1.2.4-py3-none-any.whl")
    with pytest.raises(SystemExit, match="expected uv to build pdfintake-1.2.3-py3-none-any.whl"):
        t.build(tmp_path / "repo", None)


def test_build_needs_uv(monkeypatch):
    t = _tool()
    monkeypatch.setenv("UV", "no-such-uv-command")
    with pytest.raises(SystemExit, match="needs uv"):
        t.build()
