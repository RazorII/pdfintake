"""Build the release wheel from HEAD, and write or check its SHA-256 in the skill and the plugin README.

The plugin's skill installs pdfintake from the wheel attached to its GitHub release, and checks the download
against a SHA-256 written into the skill before uv installs it. With the build backend pinned exactly
(pyproject.toml), one commit builds the same wheel byte for byte, so the pin can be written before the release
exists. This builds the wheel with ``uv build --wheel`` from a clean export of HEAD (``git archive``, so an
uncommitted edit never reaches it) and prints its SHA-256 and file name.

The pin is every line of the skill and the plugin README that names an pdfintake wheel
(``pdfintake-X.Y.Z-py3-none-any.whl``): such a line names this version's wheel, its release URL, and its
SHA-256. The root README goes into the wheel's metadata, so it names the URL but never the hash, and this tool
never touches it.

    python3 tools/pin_wheel.py                     # build, print "<sha256>  <file name>"
    python3 tools/pin_wheel.py --write             # and write that pin into the skill and the plugin README
    python3 tools/pin_wheel.py --check             # exit 1 when their pin isn't the built wheel's
    python3 tools/pin_wheel.py --check --out DIR   # and keep the built wheel in DIR (scripts/release.sh)

Run --write after the last commit that changes anything the wheel holds (the code, pyproject.toml, the root README),
then commit the pin on its own. The pin is in claude-plugin/, which the wheel doesn't hold, so the pin commit builds
the same wheel. Needs git and uv (UV names another uv); standard library otherwise.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINNED = (Path("claude-plugin/skills/pdfintake/SKILL.md"), Path("claude-plugin/README.md"))
RELEASES = "https://github.com/RazorII/pdfintake/releases/download/"
NAME = re.compile(r"pdfintake-(\d+\.\d+\.\d+)-py3-none-any\.whl")
URL = re.compile(re.escape(RELEASES) + r"v(\d+\.\d+\.\d+)/")
SHA = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
VERSION = re.compile(r'^__version__ = "(\d+\.\d+\.\d+)"', re.M)


def wheel_name(version: str) -> str:
    return f"pdfintake-{version}-py3-none-any.whl"


def wheel_url(version: str) -> str:
    return f"{RELEASES}v{version}/{wheel_name(version)}"


def _run(cmd: list[str], **kw) -> None:
    try:
        subprocess.run(cmd, check=True, **kw)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"pin_wheel: {cmd[0]} failed: {exc}") from None


def build(root: Path = ROOT, out: Path | None = None) -> tuple[str, str]:
    """Build HEAD's wheel and return (sha256, file name). ``out``: a folder to keep a copy of the wheel in."""
    uv = os.environ.get("UV") or "uv"
    if not shutil.which(uv):
        raise SystemExit(f"pin_wheel: needs uv (https://docs.astral.sh/uv/), and {uv} isn't found")
    # hatchling stamps every file with its own fixed date only while SOURCE_DATE_EPOCH is unset.
    env = {k: v for k, v in os.environ.items() if k != "SOURCE_DATE_EPOCH"}
    with tempfile.TemporaryDirectory(prefix="pdfintake-wheel-") as tmp:
        src, dist, tar = Path(tmp) / "src", Path(tmp) / "dist", Path(tmp) / "head.tar"
        src.mkdir()
        _run(["git", "-C", str(root), "archive", "--format=tar", "-o", str(tar), "HEAD"])
        _run(["tar", "-x", "-f", str(tar), "-C", str(src)])
        m = VERSION.search((src / "src" / "pdfintake" / "__init__.py").read_text(encoding="utf-8"))
        if not m:
            raise SystemExit("pin_wheel: HEAD's src/pdfintake/__init__.py has no __version__ line")
        name = wheel_name(m.group(1))
        _run([uv, "build", "--wheel", "--out-dir", str(dist), str(src)], env=env, stdout=sys.stderr)
        built = sorted(p.name for p in dist.glob("*.whl"))      # uv also leaves a .gitignore there
        if built != [name]:
            raise SystemExit(f"pin_wheel: expected uv to build {name}, it built {built}")
        sha = hashlib.sha256((dist / name).read_bytes()).hexdigest()
        if out is not None:
            out.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist / name, out / name)
    return sha, name


def rewrite(text: str, version: str, sha: str) -> str:
    """``text`` with every line that names an pdfintake wheel pinned to this one."""
    lines = []
    for line in text.splitlines(keepends=True):
        if NAME.search(line):
            line = SHA.sub(sha, URL.sub(f"{RELEASES}v{version}/", NAME.sub(wheel_name(version), line)))
        lines.append(line)
    return "".join(lines)


def problems(text: str, version: str, sha: str) -> list[str]:
    """What keeps ``text`` from pinning this wheel; empty when it does."""
    lines = [ln for ln in text.splitlines() if NAME.search(ln)]
    if not lines:
        return ["names no pdfintake wheel"]
    found = []
    versions = {v for ln in lines for v in NAME.findall(ln) + URL.findall(ln)}
    if versions != {version}:
        found.append(f"names version {', '.join(sorted(versions))}, the wheel is {version}")
    if not any(wheel_url(version) in ln for ln in lines):
        found.append(f"never gives the release URL {wheel_url(version)}")
    shas = {s for ln in lines for s in SHA.findall(ln)}
    if not shas:
        found.append("gives no SHA-256")
    elif shas != {sha}:
        found.append(f"pins {', '.join(sorted(shas))}, the built wheel is {sha}")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pin_wheel.py", description="Build the release wheel from HEAD and print, "
                                 "write or check its SHA-256 in the skill and the plugin README.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="write the pin into the skill and the plugin README")
    mode.add_argument("--check", action="store_true", help="exit 1 when their pin isn't the built wheel's")
    ap.add_argument("--out", type=Path, metavar="DIR", help="keep a copy of the built wheel in DIR")
    args = ap.parse_args(argv)
    sha, name = build(ROOT, args.out)
    version = NAME.fullmatch(name).group(1)
    print(f"{sha}  {name}")
    if not (args.write or args.check):
        return 0
    bad = False
    for rel in PINNED:
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        if args.write:
            new = rewrite(text, version, sha)
            if new != text:
                path.write_text(new, encoding="utf-8")
                print(f"pin_wheel: wrote the pin into {rel.as_posix()}", file=sys.stderr)
            text = new
        for p in problems(text, version, sha):
            print(f"pin_wheel: {rel.as_posix()} {p}", file=sys.stderr)
            bad = True
    if not bad:
        print(f"pin_wheel: the skill and the plugin README pin {name}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
