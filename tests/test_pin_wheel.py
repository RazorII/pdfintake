"""tools/pin_wheel.py: it builds the wheel from HEAD's export without SOURCE_DATE_EPOCH, and writes and checks the
pin on every line of the skill and the plugin README that names the wheel. Offline: the build is faked here, and
whether a real build matches the pin is scripts/release.sh's gate, not a unit test's."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD, NEW = "a" * 64, "b" * 64
UV_SHA = "c" * 64


def _tool():
    spec = importlib.util.spec_from_file_location("pin_wheel", ROOT / "tools" / "pin_wheel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install(version: str, sha: str) -> str:
    w = f"pdfintake-{version}-py3-none-any.whl"
    return (f"mkdir -p ~/.local/bin && curl -fsSL -o ~/.local/bin/{w} "
            f"https://github.com/RazorII/pdfintake/releases/download/v{version}/{w} && "
            f'echo "{sha}  $HOME/.local/bin/{w}" | shasum -a 256 -c - && '
            f"uv tool install --force --python 3.14 ~/.local/bin/{w} && rm ~/.local/bin/{w}\n")


UV_LINE = f'echo "{UV_SHA}  $HOME/.local/bin/uv-aarch64-apple-darwin.tar.gz" | shasum -a 256 -c -\n'


def _doc(version: str, sha: str) -> str:
    return "# Install\n\nThis needs pdfintake.\n\n" + _install(version, sha) + "\nIf uv is missing:\n\n" + UV_LINE


def test_rewrite_pins_each_line_that_names_the_wheel_and_nothing_else():
    t = _tool()
    new = t.rewrite(_doc("0.1.1", OLD), "0.1.2", NEW)
    assert new == _doc("0.1.2", NEW)
    assert UV_SHA in new, "uv's own fingerprint is on a line that doesn't name the wheel"
    assert t.problems(new, "0.1.2", NEW) == []


@pytest.mark.parametrize("text, says", [
    ("# Install\n\nNo wheel here.\n", "names no pdfintake wheel"),
    (_doc("0.1.1", NEW), "names version 0.1.1, the wheel is 0.1.2"),
    (_doc("0.1.2", OLD), f"pins {OLD}, the built wheel is {NEW}"),
    (_doc("0.1.2", NEW).replace(NEW, "not a hash"), "gives no SHA-256"),
    (_doc("0.1.2", NEW).replace("releases/download/v0.1.2/", "releases/latest/"), "never gives the release URL"),
    (_doc("0.1.2", NEW) + f"or `{OLD}`, for pdfintake-0.1.2-py3-none-any.whl\n", "pins "),
])
def test_problems_names_what_is_off(text: str, says: str):
    found = _tool().problems(text, "0.1.2", NEW)
    assert any(says in p for p in found), found


@pytest.fixture
def repo(tmp_path: Path, monkeypatch):
    t = _tool()
    for rel in t.PINNED:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(_doc("0.1.1", OLD), encoding="utf-8")
    (tmp_path / "README.md").write_text("uv tool install --python 3.14 https://github.com/RazorII/pdfintake/"
                                        "releases/download/v0.1.1/pdfintake-0.1.1-py3-none-any.whl\n",
                                        encoding="utf-8")
    monkeypatch.setattr(t, "ROOT", tmp_path)
    monkeypatch.setattr(t, "build", lambda root, out: (NEW, "pdfintake-0.1.2-py3-none-any.whl"))
    return t, tmp_path


def test_check_fails_on_a_stale_pin_and_write_fixes_it(repo, capsys):
    t, root = repo
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert t.main(["--check"]) == 1
    out, err = capsys.readouterr()
    assert out == f"{NEW}  pdfintake-0.1.2-py3-none-any.whl\n"
    assert "claude-plugin/skills/pdfintake/SKILL.md names version 0.1.1" in err
    assert "claude-plugin/README.md pins" in err
    assert t.main(["--write"]) == 0
    for rel in t.PINNED:
        assert (root / rel).read_text(encoding="utf-8") == _doc("0.1.2", NEW)
    assert (root / "README.md").read_text(encoding="utf-8") == readme, "the root README never carries the hash"
    assert t.main(["--check"]) == 0
    assert "the skill and the plugin README pin pdfintake-0.1.2-py3-none-any.whl" in capsys.readouterr().err


def test_write_fails_when_a_file_has_no_line_to_pin(repo):
    t, root = repo
    (root / t.PINNED[1]).write_text("# The plugin\n", encoding="utf-8")
    assert t.main(["--write"]) == 1


def test_print_only_touches_nothing(repo, capsys):
    t, root = repo
    assert t.main([]) == 0
    assert capsys.readouterr().out == f"{NEW}  pdfintake-0.1.2-py3-none-any.whl\n"
    assert (root / t.PINNED[0]).read_text(encoding="utf-8") == _doc("0.1.1", OLD)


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
