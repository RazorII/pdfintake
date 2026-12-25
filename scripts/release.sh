#!/usr/bin/env bash
# Tag a pdfintake release, push it, publish it as an immutable GitHub release, and prove it.
#
# pdfintake is installed from the wheel attached to this version's GitHub release: the release
# attaches the wheel built from the tagged commit, and the release page lists its SHA-256. The build
# backend is pinned exactly, so one commit builds the same wheel byte for byte, and immutable
# releases lock the wheel once it's published. `git push --follow-tags` skips lightweight tags, so a
# tag can stay local without anyone noticing; this script pushes the tag itself.
#
# pdfintake also hosts its data wheels (English and the language packs) as release assets, and the
# core pins them by SHA-256. So before anything is tagged this script refuses unless:
#   - PYTHON imports pdfintake from this checkout's src, at this version: an editable install may
#     point at another checkout, and then every gate below would test that one;
#   - the repo-level tests pass with nothing skipped (missing docs or index fail, not skip);
#   - the Apple Vision tests pass on this Mac with nothing skipped (scripts/vision-local.sh);
#   - thorough mode's real-model tests pass on this Mac with nothing skipped (scripts/thorough-local.sh);
#   - GitHub's immutable releases are on for the repo, so a published asset and its tag can
#     never change, even for someone holding the account;
#   - the pack-publish environment exists with RazorII as a required reviewer (GitHub creates a
#     missing environment with no protection the first time a job names it, so an unchecked
#     environment would upload without anyone approving);
#   - every data wheel the index and the pyproject pin name exists with the pinned hash: the
#     wheels this release hosts are rebuilt here with the command and Python version pack-publish.yml
#     rebuilds them with (scripts/dev-install.sh --wheels-only --python 3.12, which draws each
#     pack's canary before the build; the computer and its uv are this one's), and must match byte
#     for byte, and the ones an earlier release hosts must already be published there, immutable,
#     with the same digest;
#   - the pdfintake wheel builds from HEAD (tools/build_wheel.py, which builds it from a clean
#     export with uv build --wheel) under this version's name; that build is the wheel the release
#     attaches, at the SHA-256 the release page lists;
#   - the release scan (RELEASE_SCAN, below) finds nothing in the wheels this release hosts,
#     the pdfintake wheel among them;
#   - GitHub's tests are green on the commit this run began on: test.yml has run on it, no run is
#     still going, and its newest ci-ok passed. So push that commit and wait for ci-ok before you
#     start this script;
#   - HEAD, the branch and the files are still what they were when this run began, apart from the
#     script's own record commit (next paragraph), which holds exactly what the script writes.
# Then it records every pack version the index pins as published by this release, in
# tools/published-packs.json (tools/build_index.py --record-release), and commits that file, so the
# tag points at a commit that knows offline which pack versions are out: from then on
# build_index.py refuses a manifest change under a recorded version. A rerun finds the release
# already recorded and commits nothing.
# Then, in GitHub's documented order for immutable releases: create the release as a draft, let
# pack-publish.yml (approved in GitHub) attach the data wheels this release hosts, upload the
# pdfintake wheel, check every asset's digest, publish. The pdfintake wheel goes on last, because
# pack-publish.yml refuses a draft that holds anything but its own wheels.
# A published release never changes: a mistake is fixed by releasing the next patch version.
# A rerun resumes: a draft holding some of the pinned wheels, each at its pinned digest, gets the
# upload job again when a data wheel is missing (that job attaches only the wheels still missing),
# and the pdfintake wheel when it is.
#
# usage: RELEASE_SCAN='<command> [args...]' scripts/release.sh X.Y.Z
# Environment: PYTHON (default python3) has pdfintake[test] installed; uv is on PATH (or UV names
# it) for scripts/dev-install.sh's canary environment and tools/build_wheel.py's build. RELEASE_SCAN is required:
# the maintainer's release scan, a command (split on whitespace, never globbed; one line) that is
# run with the wheels this release hosts as its arguments (a relative command path is taken from
# where you start the script). A non-zero exit stops the release before anything is tagged.
# Without RELEASE_SCAN, or when its command isn't found, the script refuses to run at all.
set -euo pipefail
v="${1:?usage: scripts/release.sh X.Y.Z}"
[[ "$v" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || { echo "not a version: $v" >&2; exit 1; }
no_scan="RELEASE_SCAN must hold the release scan command, which gets the built wheels as arguments; refusing to release"
[ -n "${RELEASE_SCAN:-}" ] || { echo "RELEASE_SCAN is unset or empty. $no_scan" >&2; exit 1; }
case "$RELEASE_SCAN" in *$'\n'*) echo "RELEASE_SCAN holds more than one line. $no_scan" >&2; exit 1 ;; esac
read -ra scan <<< "$RELEASE_SCAN"
[ ${#scan[@]} -gt 0 ] || { echo "RELEASE_SCAN holds no command. $no_scan" >&2; exit 1; }
case "${scan[0]}" in /*) ;; */*) scan[0]="$PWD/${scan[0]}" ;; esac   # the script cds to the repo top below
command -v -- "${scan[0]}" >/dev/null || { echo "RELEASE_SCAN's command isn't found: ${scan[0]}. $no_scan" >&2; exit 1; }
cd "$(git rev-parse --show-toplevel)"
grep -qx "__version__ = \"$v\"" src/pdfintake/__init__.py || { echo "src/pdfintake/__init__.py is not at $v" >&2; exit 1; }
slug="RazorII/pdfintake"
py="${PYTHON:-python3}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
# What the gates import: asked the way they start Python (this folder, this environment, a program
# that isn't a file, so the current folder comes first on the path as it does for python -m pytest).
# vision-local.sh and thorough-local.sh change neither the folder nor what Python imports, so this
# holds for them too. samefile, because one folder can have two spellings (a link, é in two forms).
PYTHONDONTWRITEBYTECODE=1 "$py" - "$PWD/src" "$v" <<'PY'
import os
import sys

src, version = sys.argv[1:]
here = os.path.join(os.path.realpath(src), "pdfintake")
fix = 'Run this again with PYTHONPATH="$PWD/src" from the top folder of this checkout.'
try:
    import pdfintake
except ImportError as exc:
    sys.exit(f"PYTHON ({sys.executable}) can't import pdfintake: {exc}. The gates must test {here}. {fix}")
where = getattr(pdfintake, "__file__", None)
found = os.path.dirname(os.path.realpath(where)) if where else str(list(pdfintake.__path__))
if not (where and os.path.samefile(found, here)):
    sys.exit(f"PYTHON ({sys.executable}) imports pdfintake from {found}, not from {here}, "
             f"so the gates would test another copy. {fix}")
got = getattr(pdfintake, "__version__", None)
if got != version:
    sys.exit(f"PYTHON ({sys.executable}) imports pdfintake {got} from {found}, but this release is {version}. {fix}")
PY
[ -z "$(git status --porcelain)" ] || { echo "commit everything first" >&2; exit 1; }
# The commit and the branch this run is about. The gates run for many minutes, and the tag must not
# land on something they never saw. The branch is empty on a detached HEAD.
head_sha="$(git rev-parse --verify 'HEAD^{commit}')"
branch="$(git symbolic-ref --short -q HEAD || true)"
unmoved() {   # call it on a line of its own: after || or in an if, set -e doesn't stop at a failing git
  local now now_branch changes
  now="$(git rev-parse --verify 'HEAD^{commit}')"
  now_branch="$(git symbolic-ref --short -q HEAD || true)"
  changes="$(git status --porcelain --untracked-files=all)"
  if [ "$now" != "$head_sha" ] || [ "$now_branch" != "$branch" ] || [ -n "$changes" ]; then
    echo "this checkout changed while the release ran (seen $1), so nothing is tagged." >&2
    echo "expected ${branch:-a detached HEAD} at $head_sha with no changes;" \
      "found ${now_branch:-a detached HEAD} at $now${changes:+ with these changes:}" >&2
    [ -z "$changes" ] || printf '%s\n' "$changes" >&2
    echo "Go back to the commit you want to release, then run this again." >&2
    exit 1
  fi
}
# The commit this script makes itself: one parent, only the record changed, the script's own subject,
# and the record exactly as it is built again here from the parent's. GitHub never tests this commit.
record="tools/published-packs.json"
record_subject="Record the packs pdfintake $v publishes"
record_parent() {   # prints the parent when $1 is such a commit, and nothing when it isn't
  local parents subject files said
  parents="$(git show -s --format=%P "$1")" || return 1
  subject="$(git show -s --format=%s "$1")" || return 1
  case "$parents" in ''|*' '*) return 0 ;; esac
  [ "$subject" = "$record_subject" ] || return 0
  files="$(git diff-tree -r --name-only "$parents" "$1")" || return 1
  [ "$files" = "$record" ] || return 0
  # A parent without a record is this repo's first release: the tool starts an empty one. A commit
  # without one took the record away.
  git cat-file blob "$parents:$record" > "$work/rebuilt.json" 2>/dev/null || rm -f "$work/rebuilt.json"
  git cat-file blob "$1:$record" > "$work/committed.json" 2>/dev/null || rm -f "$work/committed.json"
  if ! said="$("$py" tools/build_index.py --record-release "$v" --published "$work/rebuilt.json" </dev/null 2>&1)"; then
    printf '%s\n' "$said" >&2
  elif cmp -s "$work/rebuilt.json" "$work/committed.json"; then
    printf '%s\n' "$parents"
    return 0
  fi
  echo "$record in $1 isn't what this script records on top of $parents, so that commit isn't the script's own." >&2
  echo "To release $parents, go back to it, then run this again." >&2
}
# pdfintake is published as RazorII. A fresh clone takes the global git name, so
# check every commit this release pushes (those no origin branch holds yet) and the name the tag
# will carry before anything is pushed. Commits already on GitHub are public as they are: an
# outside contributor's merged pull request keeps its author's own name.
publisher="RazorII"
names="$( { git log --format='%an%n%cn' HEAD --not --remotes=origin; git config user.name; } | sort -u)"
[ "$names" = "$publisher" ] || { echo "commits and the tag must be by $publisher (git config user.name $publisher); found: $(echo $names)" >&2; exit 1; }

# The benchmark history: this version has an entry (a run, or no_run with the reason) and the chart
# and table in docs/benchmarks.md are drawn from history.json as it stands.
"$py" scripts/bench_history.py check --version "$v" || exit 1
"$py" scripts/bench_history.py render --check || exit 1

cat > "$work/helper.py" <<'PY'
"""release.sh's helper: what the index pins, and whether GitHub holds exactly that."""
import hashlib
import json
import re
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

SLUG = "RazorII/pdfintake"
ASSET_URL = re.compile(r"^https://github\.com/" + re.escape(SLUG) +
                       r"/releases/download/(v(\d+)\.(\d+)\.(\d+))/([A-Za-z0-9_.+-]+\.whl)$")
PUSH_IT = ("push it, wait for ci-ok, then run this again (test.yml starts by itself on main and on pull "
           "requests; on another branch, start it with gh workflow run test.yml --ref BRANCH)")
PIN = re.compile(r"^pdfintake-data-en\s*@\s*(\S+?)#sha256=([0-9a-f]{64})\s*$")


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def wheel_name(distribution, version):
    return f"{distribution.replace('-', '_')}-{version}-py3-none-any.whl"


def code_wheel(folder, name):
    """The folder holds exactly this release's pdfintake wheel; prints its SHA-256."""
    built = sorted(p.name for p in Path(folder).glob("*.whl"))
    if built != [name]:
        die(f"tools/build_wheel.py built {built}, expected [{name!r}]")
    print(hashlib.sha256((Path(folder) / name).read_bytes()).hexdigest())


def missing(release_json, expect, tag):
    """The pinned files for ``tag`` that the release doesn't hold yet, one per line. ``release_json``
    is one release, or the releases listing (the release for ``tag`` is taken from it)."""
    rel = json.loads(Path(release_json).read_text(encoding="utf-8"))
    if isinstance(rel, list):
        rel = next((r for r in rel if r.get("tag_name") == tag), {})
    have = {a.get("name") for a in rel.get("assets", [])}
    for file in sorted(rows_for(expect, tag)):
        if file not in have:
            print(file)


def plan(version):
    """One row per pinned data wheel: id, hosting tag, file, sha256, bytes."""
    want = tuple(int(x) for x in version.split("."))
    index_path = Path("src/pdfintake/langpacks/index.json")
    if not index_path.is_file():
        die("src/pdfintake/langpacks/index.json is missing: the release pins the packs through it")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    deps = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    pins = [m for m in (PIN.match(d) for d in deps) if m]
    if len(pins) != 1:
        die("pyproject.toml needs exactly one 'pdfintake-data-en @ URL#sha256=HASH' dependency")
    pin_url, pin_sha = pins[0].groups()
    rows, problems = [], []
    for entry in index.get("packs", []):
        pid, dist = entry.get("id"), entry.get("dist") or {}
        manifest = Path("packs") / str(pid) / "manifest.json"
        if not manifest.is_file():
            problems.append(f"{pid}: packs/{pid}/manifest.json is missing")
        elif not json.loads(manifest.read_text(encoding="utf-8")).get("canary"):
            problems.append(f"{pid}: a published pack needs a canary")
        if entry.get("base"):
            if dist.get("kind") != "installed":
                problems.append(f"{pid}: the base pack ships with the install (dist.kind 'installed')")
            url, sha = pin_url, pin_sha
            if sha != dist.get("sha256"):
                problems.append(f"{pid}: the pyproject pin's sha256 {sha} isn't the index's {dist.get('sha256')}")
        else:
            if dist.get("kind") != "fetch":
                problems.append(f"{pid}: only the base pack is installed; others are fetched")
            url, sha = dist.get("url") or "", dist.get("sha256") or ""
        m = ASSET_URL.match(url)
        if not m:
            problems.append(f"{pid}: {url!r} isn't a {SLUG} release asset")
            continue
        tag, file = m.group(1), m.group(5)
        expected = wheel_name(dist.get("distribution", ""), entry.get("version", ""))
        if file != expected:
            problems.append(f"{pid}: the URL names {file}, the index entry is {expected}")
        if tuple(int(x) for x in m.group(2, 3, 4)) > want:
            problems.append(f"{pid}: its URL points at {tag}, a release after v{version}")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            problems.append(f"{pid}: no sha256 pinned")
        rows.append((pid, tag, file, sha, str(dist.get("bytes", 0))))
    if not any(r for r in index.get("packs", []) if r.get("base")):
        problems.append("the index has no base pack")
    if problems:
        die("the data wheel pins don't hold:\n  " + "\n  ".join(problems))
    for row in rows:
        print("\t".join(row))


def check_built(folder, expect, tag):
    """The folder holds exactly the wheels ``tag`` hosts, each at its pinned hash and size; prints their paths."""
    rows = [line.split("\t") for line in Path(expect).read_text(encoding="utf-8").splitlines()]
    want = {file: (sha, size) for _pid, t, file, sha, size in rows if t == tag}
    built = sorted(p.name for p in Path(folder).glob("*.whl"))
    if built != sorted(want):
        die(f"scripts/dev-install.sh built {built}, expected {sorted(want)}")
    for file, (sha, size) in sorted(want.items()):
        data = (Path(folder) / file).read_bytes()
        got = hashlib.sha256(data).hexdigest()
        if got != sha or len(data) != int(size):
            die(f"{file} rebuilt as sha256 {got} ({len(data)} bytes); the index pins {sha} ({size} bytes)")
    for file in sorted(want):
        print(Path(folder) / file)


def rows_for(expect, tag):
    out = {}
    for line in Path(expect).read_text(encoding="utf-8").splitlines():
        pid, t, file, sha, size = line.split("\t")
        if t == tag:
            out[file] = sha
    return out


def asset_problems(release, want, exact):
    have = {a.get("name"): a.get("digest") for a in release.get("assets", [])}
    problems = []
    for file, sha in sorted(want.items()):
        if file not in have:
            problems.append(f"{file} isn't attached")
        elif have[file] != f"sha256:{sha}":
            problems.append(f"{file} has digest {have[file]}, the index pins sha256:{sha}")
    if exact:
        problems += [f"{name} is attached but not pinned" for name in sorted(set(have) - set(want))]
    return problems


def state(listing, tag, expect):
    """missing | published | draft-empty | draft-partial | draft-complete, and the release id.

    draft-partial: every attached asset is a pinned wheel at its pinned digest, but some are
    still missing (an upload job that stopped part way). The upload job runs again for the rest.
    """
    found = [r for r in json.loads(Path(listing).read_text(encoding="utf-8")) if r.get("tag_name") == tag]
    if not found:
        print("missing 0")
        return
    if len(found) > 1:
        die(f"GitHub has {len(found)} releases for {tag}; delete the extra drafts")
    rel = found[0]
    want = rows_for(expect, tag)
    if not rel.get("draft"):
        print(f"published {rel['id']}")
        return
    if not rel.get("assets"):
        print(f"draft-empty {rel['id']}")
        return
    problems = asset_problems(rel, want, exact=True)
    if not problems:
        print(f"draft-complete {rel['id']}")
        return
    # Only missing wheels, nothing attached that's unpinned or at another digest: resumable.
    have = {a.get("name") for a in rel.get("assets", [])}
    if problems == [f"{file} isn't attached" for file in sorted(set(want) - have)]:
        print(f"draft-partial {rel['id']}")
        return
    die(f"the {tag} draft has assets that don't match the pins: " + "; ".join(problems)
        + ". A draft is still editable: remove those assets on GitHub, then run this again")


def check(release_json, expect, tag, mode):
    """mode draft: exactly the pinned assets; published or older: also published and immutable."""
    rel = json.loads(Path(release_json).read_text(encoding="utf-8"))
    problems = asset_problems(rel, rows_for(expect, tag), exact=(mode != "older"))
    if mode == "draft" and not rel.get("draft"):
        problems.append("it's no longer a draft")
    if mode in ("published", "older"):
        if rel.get("draft"):
            problems.append("it's still a draft")
        if rel.get("immutable") is not True:
            problems.append("it isn't immutable")
    if problems:
        die(f"release {tag}: " + "; ".join(problems))


def gh_answer(path, err, rc, what):
    """What gh api answered: the JSON body, or None for a 404.

    Any other failure (auth, network, rate limit) stops here with gh's own words, so a setting that
    is already on is never reported as off (decided 2026-11-05).
    """
    try:
        body = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        body = None
    try:
        said = [ln.strip() for ln in Path(err).read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        said = []
    if int(rc) == 0:
        if body is None:
            die(f"couldn't read {what} for {SLUG}: GitHub's answer isn't JSON")
        return body
    if any("HTTP 404" in ln for ln in said) or (
            isinstance(body, dict) and (str(body.get("status")) == "404" or body.get("message") == "Not Found")):
        return None
    die(f"couldn't read {what} for {SLUG}: " + (said[0] if said else f"gh api exited {rc}"))


def environment(path, err, rc):
    """pack-publish must hold the upload until RazorII approves it."""
    env = gh_answer(path, err, rc, "the pack-publish environment")
    if not isinstance(env, dict) or env.get("name") != "pack-publish":
        die(f"{SLUG} has no pack-publish environment: create it (Settings, Environments) with "
            "RazorII as a required reviewer before tagging")
    rules = [r for r in env.get("protection_rules") or [] if r.get("type") == "required_reviewers"]
    logins = {(rv.get("reviewer") or {}).get("login") for r in rules for rv in r.get("reviewers") or []
              if rv.get("type") == "User"}
    if "RazorII" not in logins:
        die(f"the pack-publish environment of {SLUG} doesn't require RazorII's approval: add RazorII as a "
            "required reviewer (Settings, Environments, pack-publish) before tagging")
    if any(r.get("prevent_self_review") for r in rules):
        die("the pack-publish environment prevents self-review, so RazorII, who starts the upload, could "
            "never approve it: turn 'Prevent self-review' off before tagging")


def immutable(path, err, rc):
    """The endpoint answers 404 while immutable releases are off, and 200 {enabled: false} too."""
    answer = gh_answer(path, err, rc, "the immutable-releases setting")
    if not (isinstance(answer, dict) and answer.get("enabled") is True):
        die(f"immutable releases are off for {SLUG}: turn them on in the repo's settings "
            "(Settings, General, Releases) before tagging")


def ci_done(path, err, rc, head):
    """test.yml has run on the commit, and no run of it is still going."""
    answer = gh_answer(path, err, rc, f"test.yml's runs on {head}")
    runs = answer.get("workflow_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        die(f"couldn't read test.yml's runs on {head}: GitHub's answer has no workflow_runs list")
    mine = [r for r in runs if isinstance(r, dict) and r.get("head_sha") == head]
    if not mine:
        die(f"test.yml hasn't run on {head}: {PUSH_IT}")
    going = [str(r.get("status")) for r in mine if r.get("status") != "completed"]
    if going:
        die(f"test.yml is still running on {head} ({', '.join(going)}): wait for it, then run this again")


def ci_ok(path, err, rc, head):
    """GitHub Actions' newest check run named ci-ok on the commit passed. Any app may put a check run
    of any name on a commit, so another app's doesn't count."""
    answer = gh_answer(path, err, rc, f"the check runs of {head}")
    if answer is None:
        die(f"GitHub has no commit {head}: {PUSH_IT}")
    runs = answer.get("check_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        die(f"couldn't read the check runs of {head}: GitHub's answer has no check_runs list")
    mine = [r for r in runs if isinstance(r, dict) and r.get("name") == "ci-ok" and r.get("head_sha") == head
            and isinstance(r.get("app"), dict) and r["app"].get("slug") == "github-actions"]
    if not mine:
        die(f"no ci-ok check run by GitHub Actions on {head} yet: {PUSH_IT}")
    latest = max(mine, key=lambda r: r.get("id") if isinstance(r.get("id"), int) else -1)
    if latest.get("status") != "completed":
        die(f"ci-ok on {head} hasn't finished ({latest.get('status')}): wait for it, then run this again")
    if latest.get("conclusion") != "success":
        die(f"ci-ok on {head} concluded {latest.get('conclusion')}: fix it, push, wait for ci-ok, then run this again")


def new_run(before, after, tag):
    seen = {r["id"] for r in json.loads(Path(before).read_text(encoding="utf-8")).get("workflow_runs", [])}
    runs = [r for r in json.loads(Path(after).read_text(encoding="utf-8")).get("workflow_runs", [])
            if r["id"] not in seen and r.get("head_branch") == tag]
    print(max(r["id"] for r in runs) if runs else "")


def no_skips(report, rc):
    root = ET.parse(report).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    count = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "skipped", "failures", "errors")}
    if int(rc) != 0 or count["skipped"] or count["failures"] or count["errors"] or not count["tests"]:
        die(f"the repo-level tests must all run and pass: {count['tests']} tests, {count['skipped']} skipped, "
            f"{count['failures']} failed, {count['errors']} errors (pytest exit {rc})")


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    {"plan": plan, "check-built": check_built, "state": state, "check": check, "code-wheel": code_wheel,
     "missing": missing, "ci-done": ci_done, "ci-ok": ci_ok,
     "new-run": new_run, "no-skips": no_skips, "immutable": immutable, "environment": environment}[cmd](*args)
PY
helper() { "$py" "$work/helper.py" "$@"; }

# Gate 1: the repo-level tests, strict. Missing docs, plugin files or index fail instead of skipping.
rc=0
PDFINTAKE_RELEASE_STRICT=1 PYTHONDONTWRITEBYTECODE=1 "$py" -m pytest -q -p no:cacheprovider -rs \
  --junitxml "$work/repo.xml" tests/test_release.py tests/test_docs.py tests/test_plugin_folder.py \
  tests/test_platform_table.py || rc=$?
[ -f "$work/repo.xml" ] || { echo "the repo-level tests didn't run (pytest exit $rc)" >&2; exit 1; }
helper no-skips "$work/repo.xml" "$rc"

# Gate 2: Apple Vision on this Mac, nothing skipped.
PYTHON="$py" scripts/vision-local.sh

# Gate 2b: thorough mode's real model on this Mac, nothing skipped (PDFINTAKE_THOROUGH_CACHE or
# PDFINTAKE_CACHE names a cache that holds it).
PYTHON="$py" scripts/thorough-local.sh

# Gate 3: immutable releases on. The endpoint answers 404 while they're off; any other gh failure
# is reported as itself.
rc=0
gh api "repos/$slug/immutable-releases" > "$work/immutable.json" 2> "$work/immutable.err" || rc=$?
helper immutable "$work/immutable.json" "$work/immutable.err" "$rc"

# Gate 3b: the upload waits for RazorII's approval. The endpoint answers 404 for a missing environment.
rc=0
gh api "repos/$slug/environments/pack-publish" > "$work/environment.json" 2> "$work/environment.err" || rc=$?
helper environment "$work/environment.json" "$work/environment.err" "$rc"

# Gate 4: every pinned data wheel exists with its pinned hash. The wheels this release hosts are
# rebuilt with pack-publish.yml's command and Python version: scripts/dev-install.sh --wheels-only
# draws each pack's canary (datawheel.py alone can't: a canary has no upstream source), then builds
# the wheel.
helper plan "$v" > "$work/expect.tsv"
tag="v$v"
hosted=""
older=""
while IFS=$'\t' read -r id host _rest <&3; do
  if [ "$host" = "$tag" ]; then
    hosted="${hosted:+$hosted,}$id"
  else
    case " $older " in *" $host "*) ;; *) older="$older $host" ;; esac
  fi
done 3< "$work/expect.tsv"
built=()
if [ -n "$hosted" ]; then
  PDFINTAKE_DIST="$work/wheels" scripts/dev-install.sh --wheels-only --python 3.12 --packs "$hosted" </dev/null
  helper check-built "$work/wheels" "$work/expect.tsv" "$tag" > "$work/built.txt"
  while IFS= read -r w; do built+=("$w"); done < "$work/built.txt"
fi
for host in $older; do
  gh api "repos/$slug/releases/tags/$host" > "$work/release-$host.json" </dev/null \
    || { echo "release $host, which hosts pinned wheels, isn't on GitHub" >&2; exit 1; }
  helper check "$work/release-$host.json" "$work/expect.tsv" "$host" older
done

# Gate 4c: the pdfintake wheel. build_wheel.py builds it from a clean export of HEAD, and that build
# is the wheel the release attaches; the helper checks its name and hashes it. It joins the expected
# assets of this release, after the data wheels have been planned.
name="pdfintake-$v-py3-none-any.whl"
"$py" tools/build_wheel.py --out "$work/code" > "$work/build.txt" </dev/null
code_sha="$(helper code-wheel "$work/code" "$name")"
code_wheel="$work/code/$name"
printf 'pdfintake\t%s\t%s\t%s\t%s\n' "$tag" "$name" "$code_sha" "$(wc -c < "$code_wheel" | tr -d ' ')" >> "$work/expect.tsv"
echo "$name is the wheel this release attaches, sha256:$code_sha"

unmoved "after the wheels were built"

# Gate 5: the release scan (RELEASE_SCAN) on the wheels this release will host: the pdfintake
# wheel, and the data wheels it hosts, if any.
"${scan[@]}" ${built[@]+"${built[@]}"} "$code_wheel" || { echo "the release scan stopped the release: see its findings above" >&2; exit 1; }

# Gate 6: GitHub's tests are green on the commit this run began on. When that is this script's own
# record commit (a rerun after a failed push), GitHub never tested it, so its parent is asked about.
# Once this very tag is on GitHub (a rerun of a release that got that far), nothing is asked: GitHub
# deletes old runs, and a missing one must not stop the rerun.
remote_tag="$(git ls-remote --tags origin "refs/tags/$tag" | cut -f1)"
if [ -z "$remote_tag" ] || [ "$remote_tag" != "$(git rev-parse -q --verify "refs/tags/$tag" || true)" ]; then
  parent="$(record_parent "$head_sha")"
  ci_sha="${parent:-$head_sha}"
  rc=0
  gh api "repos/$slug/actions/workflows/test.yml/runs?head_sha=$ci_sha&per_page=100" \
    > "$work/test-runs.json" 2> "$work/test-runs.err" || rc=$?
  helper ci-done "$work/test-runs.json" "$work/test-runs.err" "$rc" "$ci_sha"
  rc=0
  gh api "repos/$slug/commits/$ci_sha/check-runs?check_name=ci-ok&per_page=100" \
    > "$work/checks.json" 2> "$work/checks.err" || rc=$?
  helper ci-ok "$work/checks.json" "$work/checks.err" "$rc" "$ci_sha"
fi

# The published record: every pack version the index pins counts as published from this release
# on. It goes into the commit the tag points at, so it's checked before anything is committed: a tag
# that exists already must be this release's own annotated tag at HEAD (a rerun), and a rerun finds
# the release recorded. The record is written to the work folder first and copied in only if it
# changed.
tag_type="$(git cat-file -t "refs/tags/$tag" 2>/dev/null || true)"
if [ -n "$tag_type" ] && { [ "$tag_type" != tag ] || [ "$(git rev-parse "refs/tags/$tag^{commit}")" != "$(git rev-parse HEAD)" ]; }; then
  echo "fatal: tag '$tag' already exists and isn't this release's annotated tag at HEAD; it is never replaced" >&2
  exit 1
fi
[ ! -f "$record" ] || cp "$record" "$work/record.json"
"$py" tools/build_index.py --record-release "$v" --published "$work/record.json" </dev/null
unmoved "before the record commit"
if ! cmp -s "$work/record.json" "$record"; then
  [ -z "$tag_type" ] || { echo "$tag is already tagged at HEAD, but $record doesn't record it, and a tag never moves: stopping" >&2; exit 1; }
  cp "$work/record.json" "$record"
  git add -- "$record"
  git commit -q -m "$record_subject" -- "$record"
fi

# The commit that gets the tag: the one this run began on, or the script's own record commit on top
# of it. From here on this run is about that commit: the tag and the push name it, not HEAD.
now="$(git rev-parse --verify 'HEAD^{commit}')"
if [ "$now" != "$head_sha" ]; then
  parent="$(record_parent "$now")"
  if [ "$parent" = "$head_sha" ]; then head_sha="$now"; fi   # anything else is stopped on the next line
fi
unmoved "before the tag"

# A rerun after a failed push finds its own annotated tag already at HEAD and pushes it again. A tag anywhere
# else, or a lightweight one, still stops here: git tag -a refuses to replace it.
if [ "$(git cat-file -t "refs/tags/$tag" 2>/dev/null)" != tag ] || [ "$(git rev-parse "refs/tags/$tag^{commit}")" != "$head_sha" ]; then
  git tag -a "$tag" -m "pdfintake $v" "$head_sha"
fi
# --atomic: main and the tag land together or not at all, so a refused tag can't leave main published
# without its release (installs pin to the tag). On a detached HEAD there is no branch to name, and git
# refuses the push.
git push --atomic origin "$head_sha${branch:+:refs/heads/$branch}" "refs/tags/$tag"
git ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null || { echo "$tag did not reach GitHub" >&2; exit 1; }
echo "$tag is on GitHub"

# The release: draft, assets, digests, publish. A rerun picks up wherever the last run stopped.
gh api "repos/$slug/releases?per_page=100" > "$work/releases.json"
st="$(helper state "$work/releases.json" "$tag" "$work/expect.tsv")"
state="${st%% *}"; id="${st##* }"
if [ "$state" = missing ]; then
  gh release create "$tag" --repo "$slug" --draft --verify-tag --title "pdfintake $v" \
    --notes "pdfintake $v. Install the attached $name as the README says."
  # GitHub's release listing can lag the create by a few seconds (the v0.1.0 draft was missing from
  # the first look), so look again before giving up.
  for _ in $(seq 1 10); do
    gh api "repos/$slug/releases?per_page=100" > "$work/releases.json"
    st="$(helper state "$work/releases.json" "$tag" "$work/expect.tsv")"
    state="${st%% *}"; id="${st##* }"
    [ "$state" = missing ] || break
    sleep 3
  done
  [ "$state" = draft-empty ] || { echo "the $tag draft didn't appear on GitHub (state: $state)" >&2; exit 1; }
fi
if [ "$state" = draft-empty ] || [ "$state" = draft-partial ]; then
  data_missing="$(helper missing "$work/releases.json" "$work/expect.tsv" "$tag" | grep -vxF "$name" || true)"
else
  data_missing=""
fi
if [ -n "$data_missing" ]; then
  gh api "repos/$slug/actions/workflows/pack-publish.yml/runs?event=workflow_dispatch&per_page=20" > "$work/runs-before.json"
  gh workflow run pack-publish.yml --repo "$slug" --ref "$tag" -f tag="$tag"
  run=""
  for _ in $(seq 1 30); do
    gh api "repos/$slug/actions/workflows/pack-publish.yml/runs?event=workflow_dispatch&per_page=20" > "$work/runs-after.json"
    run="$(helper new-run "$work/runs-before.json" "$work/runs-after.json" "$tag")"
    [ -n "$run" ] && break
    sleep 2
  done
  [ -n "$run" ] || { echo "pack-publish.yml didn't start for $tag" >&2; exit 1; }
  echo "pack-publish.yml is uploading the wheels: approve its pack-publish environment in GitHub"
  gh run watch "$run" --repo "$slug" --exit-status
fi
if [ "$state" != published ]; then
  # The pdfintake wheel goes on after the data wheels: pack-publish.yml refuses a draft that holds
  # anything but its own wheels.
  gh api "repos/$slug/releases/$id" > "$work/draft.json"
  # Only once every data wheel is on: a draft still missing one fails the check below instead.
  if [ "$(helper missing "$work/draft.json" "$work/expect.tsv" "$tag")" = "$name" ]; then
    gh release upload "$tag" "$code_wheel" --repo "$slug"
    gh api "repos/$slug/releases/$id" > "$work/draft.json"
  fi
  helper check "$work/draft.json" "$work/expect.tsv" "$tag" draft
  gh release edit "$tag" --repo "$slug" --draft=false
fi
gh api "repos/$slug/releases/$id" > "$work/published.json"
helper check "$work/published.json" "$work/expect.tsv" "$tag" published
echo "$tag is published as an immutable release, every asset at its pinned digest"
