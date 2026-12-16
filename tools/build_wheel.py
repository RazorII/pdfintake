"""Build the release wheel from HEAD and print its SHA-256 and file name.

Each release attaches the pdfintake wheel built from the tagged commit, and the release page lists its SHA-256.
With the build backend pinned exactly (pyproject.toml), one commit builds the same wheel byte for byte. This
builds the wheel with ``uv build --wheel`` from a clean export of HEAD (``git archive``, so an uncommitted edit
never reaches it) and prints ``<sha256>  <file name>``.

    python3 tools/build_wheel.py             # build, print "<sha256>  <file name>"
    python3 tools/build_wheel.py --out DIR   # and keep the built wheel in DIR (scripts/release.sh)

Needs git and uv (UV names another uv); standard library otherwise.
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
VERSION = re.compile(r'^__version__ = "(\d+\.\d+\.\d+)"', re.M)


def wheel_name(version: str) -> str:
    return f"pdfintake-{version}-py3-none-any.whl"


def _run(cmd: list[str], **kw) -> None:
    try:
        subprocess.run(cmd, check=True, **kw)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"build_wheel: {cmd[0]} failed: {exc}") from None


def build(root: Path = ROOT, out: Path | None = None) -> tuple[str, str]:
    """Build HEAD's wheel and return (sha256, file name). ``out``: a folder to keep a copy of the wheel in."""
    uv = os.environ.get("UV") or "uv"
    if not shutil.which(uv):
        raise SystemExit(f"build_wheel: needs uv (https://docs.astral.sh/uv/), and {uv} isn't found")
    # hatchling stamps every file with its own fixed date only while SOURCE_DATE_EPOCH is unset.
    env = {k: v for k, v in os.environ.items() if k != "SOURCE_DATE_EPOCH"}
    with tempfile.TemporaryDirectory(prefix="pdfintake-wheel-") as tmp:
        src, dist, tar = Path(tmp) / "src", Path(tmp) / "dist", Path(tmp) / "head.tar"
        src.mkdir()
        _run(["git", "-C", str(root), "archive", "--format=tar", "-o", str(tar), "HEAD"])
        _run(["tar", "-x", "-f", str(tar), "-C", str(src)])
        m = VERSION.search((src / "src" / "pdfintake" / "__init__.py").read_text(encoding="utf-8"))
        if not m:
            raise SystemExit("build_wheel: HEAD's src/pdfintake/__init__.py has no __version__ line")
        name = wheel_name(m.group(1))
        _run([uv, "build", "--wheel", "--out-dir", str(dist), str(src)], env=env, stdout=sys.stderr)
        built = sorted(p.name for p in dist.glob("*.whl"))      # uv also leaves a .gitignore there
        if built != [name]:
            raise SystemExit(f"build_wheel: expected uv to build {name}, it built {built}")
        sha = hashlib.sha256((dist / name).read_bytes()).hexdigest()
        if out is not None:
            out.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist / name, out / name)
    return sha, name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="build_wheel.py",
                                 description="Build the release wheel from HEAD and print its SHA-256 and file name.")
    ap.add_argument("--out", type=Path, metavar="DIR", help="keep a copy of the built wheel in DIR")
    args = ap.parse_args(argv)
    sha, name = build(ROOT, args.out)
    print(f"{sha}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
