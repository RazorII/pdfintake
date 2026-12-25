"""Workflow hygiene the release tests don't cover (tests/test_release.py checks each workflow's own
safety properties: triggers, tokens, secrets, checkout credentials).

* Every action is pinned to a 40-hex commit SHA, with its tag in a comment on the same line, so a
  moved tag can't change what runs. One action is pinned to one commit across the workflows, and a
  commit always carries the same tag.
* No run script holds a ``${{ ... }}`` expression: a value reaches the shell only through an
  environment variable, so nothing a workflow is handed (an input, a pack id, a ref) is ever pasted
  into a script.
* ``bench-platforms.yml`` and ``install-smoke.yml`` start by hand only (workflow_dispatch) with a
  read-only token, and no job asks for more. install-smoke runs the sandbox smoke test with its skips
  as failures, on every OS of the network job.
* The steps that need a particular setting have it: the sandbox smoke test runs with
  ``PDFINTAKE_SANDBOX_SMOKE=1``, pack-bench benches every pack when the readers or the kit change,
  writes ``kit verify``'s report to the log as well as the summary and keeps it as a file, and
  pack-publish rebuilds the wheels the way ``scripts/dev-install.sh`` does (the canary drawn first).
* pack-publish, whose job holds a write token that every action gets by default, runs first-party
  actions only, with no cache, and installs uv by a run step at one version and wheel digest.
* Every workflow runs that same uv version: each ``astral-sh/setup-uv`` step names it exactly, so the
  wheels CI tests are built by the uv that pack-publish rebuilds them with.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
FILES = sorted(WORKFLOWS.glob("*.yml"))

USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<ref>\S+)(?P<rest>.*)$")
PINNED = re.compile(r"^(?P<action>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_./-]+)?)@(?P<sha>[0-9a-f]{40})$")
TAG_COMMENT = re.compile(r"^\s+#\s*(?P<tag>v\d+(?:\.\d+){0,2})\s*$")


def _uses_lines() -> list[tuple[str, int, str, str]]:
    """(workflow, line number, ref, rest of the line) for every ``uses:`` line, read as text."""
    out = []
    for path in FILES:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = USES_LINE.match(line)
            if m:
                out.append((path.name, n, m["ref"].strip("'\""), m["rest"]))
    return out


def test_there_are_workflows():
    assert {p.name for p in FILES} >= {"test.yml", "pack-bench.yml", "pack-publish.yml", "resolve.yml",
                                      "bench-platforms.yml", "install-smoke.yml", "wheel-provenance.yml"}


def test_every_action_is_pinned_to_a_commit_with_its_tag_in_a_comment():
    lines = _uses_lines()
    assert lines
    for name, n, ref, rest in lines:
        if ref.startswith("./"):                         # an action in this repo: the checkout pins it
            continue
        assert PINNED.match(ref), f"{name}:{n}: {ref} isn't pinned to a 40-hex commit SHA"
        assert TAG_COMMENT.match(rest), f"{name}:{n}: {ref} needs its tag in a comment (# vX.Y.Z)"


def test_one_commit_per_action_and_one_tag_per_commit():
    actions: dict[str, set[str]] = {}
    tags: dict[str, set[str]] = {}
    for _name, _n, ref, rest in _uses_lines():
        m, c = PINNED.match(ref), TAG_COMMENT.match(rest)
        if m and c:
            actions.setdefault(m["action"], set()).add(m["sha"])
            tags.setdefault(m["sha"], set()).add(c["tag"])
    assert {a: s for a, s in actions.items() if len(s) > 1} == {}, "an action is pinned to two commits"
    assert {s: t for s, t in tags.items() if len(t) > 1} == {}, "a commit carries two different tags"


# --- read as YAML (each of these skips without PyYAML; the text checks above never do)

def _wf(path: Path) -> dict[str, Any]:
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["on"] = data.pop(True, data.get("on"))           # YAML 1.1 reads the key `on` as true
    return data


def _steps(wf: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for job in wf["jobs"].values() for step in job.get("steps", [])]


def test_the_text_scan_sees_every_uses_the_yaml_holds():
    for path in FILES:
        wf = _wf(path)
        parsed = [str(s["uses"]) for s in _steps(wf) if "uses" in s]
        parsed += [str(j["uses"]) for j in wf["jobs"].values() if "uses" in j]   # reusable workflows
        scanned = [ref for name, _n, ref, _rest in _uses_lines() if name == path.name]
        assert sorted(parsed) == sorted(scanned), path.name


def test_no_run_script_holds_an_expression():
    for path in FILES:
        for job_id, job in _wf(path)["jobs"].items():
            for step in job.get("steps", []):
                assert "${{" not in str(step.get("run", "")), (
                    f"{path.name} job {job_id}, step {step.get('name') or step.get('uses')}: pass the value "
                    "through env: instead of an expression inside the script")


@pytest.mark.parametrize("name", ["bench-platforms.yml", "install-smoke.yml"])
def test_hand_started_workflows_have_a_read_only_token(name: str):
    wf = _wf(WORKFLOWS / name)
    assert list(wf["on"]) == ["workflow_dispatch"]
    assert wf["permissions"] == {"contents": "read"}
    for job_id, job in wf["jobs"].items():
        perms = job.get("permissions")
        if perms is None:
            continue
        assert isinstance(perms, dict), f"{job_id}: permissions: {perms!r} is wider than contents: read"
        wider = {k: v for k, v in perms.items() if v != "none" and not (k == "contents" and v == "read")}
        assert wider == {}, f"{job_id} asks for more than contents: read: {wider}"
    # No run script of it holds ${{ }}: test_no_run_script_holds_an_expression checks every workflow.


def test_the_sandbox_smoke_test_must_run():
    (step,) = [s for s in _wf(WORKFLOWS / "test.yml")["jobs"]["sandbox"]["steps"]
               if "test_sandbox_smoke.py" in str(s.get("run", ""))]
    assert step.get("env", {}).get("PDFINTAKE_SANDBOX_SMOKE") == "1"


def test_install_smoke_installs_the_tag_and_must_run_the_smoke_test_everywhere():
    wf = _wf(WORKFLOWS / "install-smoke.yml")
    (job,) = wf["jobs"].values()
    assert job["env"].get("PDFINTAKE_SANDBOX_SMOKE") == "1"
    network = _wf(WORKFLOWS / "test.yml")["jobs"]["network"]["strategy"]["matrix"]["os"]
    assert sorted(job["strategy"]["matrix"]["os"]) == sorted(network)
    runs = "\n".join(str(s.get("run", "")) for s in job["steps"])
    local = '~/.local/bin/"$wheel"'
    assert 'wheel="pdfintake-${TAG#v}-py3-none-any.whl"' in runs
    # The SHA-256 is the one the release lists (its asset digest), never one read from the checkout.
    assert 'gh api "repos/RazorII/pdfintake/releases/tags/$TAG"' in runs and ".digest" in runs
    assert "exactly one SHA-256" in runs and "claude-plugin/" not in runs
    (install_step,) = [s for s in job["steps"] if "uv tool install" in str(s.get("run", ""))]
    assert install_step.get("env") == {"GH_TOKEN": "${{ github.token }}"}
    curl = f'curl -fsSL -o {local} "https://github.com/RazorII/pdfintake/releases/download/$TAG/$wheel"'
    shasum = ('echo "$pin  $HOME/.local/bin/$wheel" | if command -v sha256sum >/dev/null; then sha256sum -c -; '
              'else shasum -a 256 -c -; fi')
    install = f"uv tool install --force --python 3.14 {local}"
    assert curl in runs and shasum in runs and install in runs
    assert runs.index(curl) < runs.index(shasum) < runs.index(install), "the wheel is checked before uv installs it"
    assert runs.count("uv tool install") == 1 and "git+" not in runs
    steps = job["steps"]
    check = next(i for i, s in enumerate(steps) if '[[ "$TAG" =~ ^v[0-9]+\\.[0-9]+\\.[0-9]+$ ]]' in str(s.get("run", "")))
    (checkout,) = [i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert check < checkout, "the tag is checked before anything uses it"
    assert steps[checkout]["with"] == {"ref": "${{ inputs.tag }}", "persist-credentials": False}
    assert "tests/e2e/test_sandbox_smoke.py" in runs
    assert "dev-install.sh" not in runs, "install-smoke must install the release, not this checkout"


def test_pack_bench_summary_prints_the_warnings():
    (step,) = [s for s in _steps(_wf(WORKFLOWS / "pack-bench.yml")) if "kit verify" in str(s.get("run", ""))]
    run = step["run"]
    assert 'result.get("problems"' in run and 'result.get("warnings"' in run
    assert "GITHUB_STEP_SUMMARY" in run


def _inline_python(run: str) -> str:
    """The Python a run script hands to ``python - <<'PY'``."""
    m = re.search(r"<<'PY'\n(.*?)^PY$", run, re.S | re.M)
    assert m, "the run script holds no Python block"
    return m.group(1)


def _pack_bench_step(job: str, holds: str) -> dict[str, Any]:
    (step,) = [s for s in _wf(WORKFLOWS / "pack-bench.yml")["jobs"][job]["steps"] if holds in str(s.get("run", ""))]
    return step


def _run_changed_job(repo: Path, base: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the ``changed`` job answers in ``repo`` for a pull request onto the commit ``base``."""
    code = _inline_python(_pack_bench_step("changed", "GITHUB_OUTPUT")["run"])
    out = tmp_path / "github-output"
    out.write_text("", encoding="utf-8")
    with monkeypatch.context() as m:
        m.setenv("BASE_SHA", base)
        m.setenv("GITHUB_OUTPUT", str(out))
        m.chdir(repo)
        exec(compile(code, "pack-bench.yml", "exec"), {"__name__": "__main__"})
    (line,) = out.read_text(encoding="utf-8").splitlines()
    return json.loads(line.removeprefix("packs="))


def _packs_to_bench(changed: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the ``changed`` job answers for these changed files, with only git's answer made up."""
    def fake_git(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        assert argv == ["git", "diff", "--name-only", "--no-renames", "-z", "abc123...HEAD"]
        return subprocess.CompletedProcess(argv, 0, "".join(f"{f}\0" for f in changed), "")

    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", fake_git)
        return _run_changed_job(ROOT, "abc123", tmp_path, monkeypatch)


ALL_PACKS = sorted(p.parent.name for p in (ROOT / "packs").glob("*/manifest.json"))


@pytest.mark.parametrize(("changed", "packs"), [
    (["src/pdfintake/kit/score.py"], ALL_PACKS), (["src/pdfintake/ocr/langplan.py"], ALL_PACKS),
    (["packs/de/manifest.json"], ["de"]), (["packs/fr/corpus.json", "packs/de/bench.json"], ["de", "fr"]),
    (["README.md"], []), (["src/pdfintake/cli.py"], [])])
def test_pack_bench_picks_the_packs_a_change_touches(changed: list[str], packs: list[str], tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch):
    assert _packs_to_bench(changed, tmp_path, monkeypatch) == packs


@pytest.mark.parametrize(("old", "new", "packs"), [
    ("src/pdfintake/kit/score.py", "src/pdfintake/moved.py", ["de", "fr"]),
    ("packs/de/corpus.json", "packs/fr/corpus-de.json", ["de", "fr"]),
    ("packs/de/corpus.json", "docs/corpus.json", ["de"]),
    (None, "src/pdfintake/kit/\u00e9.py", ["de", "fr"]), (None, "packs/de/\u00e9 \u0e01.txt", ["de"]),
    ("README.md", "docs/README.md", [])])
def test_pack_bench_sees_a_moved_file_and_any_file_name(old: str | None, new: str, packs: list[str], tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch):
    """With the real git, which by default names a moved file only where it is now and quotes other letters."""
    repo = tmp_path / "repo"

    def git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=Jane Doe", "-c", "user.email=jane@example.com", *args],
                              cwd=repo, check=True, capture_output=True, encoding="utf-8").stdout.strip()

    def commit(*parent: str) -> str:
        git("add", "-A")
        sha = git("commit-tree", git("write-tree"), "-m", "an example", *parent)
        git("update-ref", "HEAD", sha)
        return sha

    for name in ("packs/de/manifest.json", "packs/de/corpus.json", "packs/fr/manifest.json",
                 "src/pdfintake/kit/score.py", "README.md"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(f"an example of {name}\n" * 20, encoding="utf-8")
    git("init", "-q")
    base = commit()
    (repo / new).parent.mkdir(parents=True, exist_ok=True)
    if old is None:
        (repo / new).write_text("another example\n", encoding="utf-8")
    else:
        (repo / old).rename(repo / new)
    commit("-p", base)
    assert _run_changed_job(repo, base, tmp_path, monkeypatch) == packs


def test_pack_bench_starts_for_the_folders_that_mean_every_pack_and_only_those(tmp_path: Path,
                                                                              monkeypatch: pytest.MonkeyPatch):
    """A folder only in ``paths`` starts the workflow with no pack to bench; one only in the job never starts it."""
    paths = _wf(WORKFLOWS / "pack-bench.yml")["on"]["pull_request"]["paths"]
    code = _inline_python(_pack_bench_step("changed", "GITHUB_OUTPUT")["run"])
    folders = set(re.findall(r'"(src/[^"]*/)"', code))
    assert "src/pdfintake/kit/**" in paths
    assert {f"{f}**" for f in folders} | {"packs/**"} == set(paths)
    for folder in sorted(folders):
        assert _packs_to_bench([f"{folder}example.py"], tmp_path, monkeypatch) == ALL_PACKS


def _print_report(result: dict[str, Any], rc: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run the bench job's report block on ``result``; the summary it wrote."""
    code = _inline_python(_pack_bench_step("bench", "kit verify")["run"])
    (tmp_path / "packs" / "de").mkdir(parents=True)
    (tmp_path / "packs" / "de" / "manifest.json").write_text(json.dumps({"bench": {"platforms": {
        "linux-x86_64": {"selection": {"override_reason": "an example reason"}}}}}), encoding="utf-8")
    (tmp_path / "verify.json").write_text(json.dumps(result), encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("RUNNER_OS", "Linux")
    monkeypatch.setattr(sys, "argv", ["-", "de", "verify.json", str(rc)])
    monkeypatch.chdir(tmp_path)
    exec(compile(code, "pack-bench.yml", "exec"), {"__name__": "__main__"})
    return summary.read_text(encoding="utf-8")


def test_pack_bench_prints_the_report_into_the_log_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]):
    text = _print_report({
        "ok": False, "problems": ["rebench: words small: claimed 0.9, measured 0.8"],
        "warnings": ["an example warning"],
        "rebench": {"platform": "linux-x86_64", "allowed": {"worse": 0.01, "better": 0.01}}}, 7, tmp_path, monkeypatch)
    assert "kit verify exit 7" in text and "measured 0.8" in text and "an example warning" in text
    assert '"worse": 0.01' in text and "an example reason" in text
    log = capsys.readouterr().out
    assert log.endswith(text) and log.startswith("::warning title=needs-review::de linux-x86_64")


def test_pack_bench_says_why_kit_verify_stopped_without_a_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str]):
    text = _print_report({"ok": False, "command": "kit verify", "error": {
        "code": "kit_internal", "message": "KeyError: 'words'"}}, 1, tmp_path, monkeypatch)
    assert "- kit_internal: KeyError: 'words'" in text.splitlines()
    assert capsys.readouterr().out.endswith(text)


def test_pack_bench_keeps_the_report_as_a_file():
    steps = _wf(WORKFLOWS / "pack-bench.yml")["jobs"]["bench"]["steps"]
    (at,) = [i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    (verify,) = [i for i, s in enumerate(steps) if "kit verify" in str(s.get("run", ""))]
    step = steps[at]
    run = steps[verify]["run"]
    assert at > verify and run.rstrip().endswith('exit "$rc"')
    assert re.search(r"> verify\.json \|\| rc=\$\?$", run, re.M), "bash -e would stop at a red bench, before its report"
    assert step.get("if") == "always()", "a red bench is the one whose report is wanted"
    assert step["with"]["path"] == "verify.json" and step["with"]["retention-days"] == 30
    assert "${{ matrix.pack }}" in step["with"]["name"] and "${{ matrix.os }}" in step["with"]["name"]


UV_PIN = re.compile(r"^uv==\d+\.\d+\.\d+ --hash=sha256:[0-9a-f]{64}$")


def test_pack_publish_rebuilds_the_way_dev_install_does():
    """datawheel.py alone can't rebuild a pack with a canary (the canary has no upstream source):
    the rebuild goes through dev-install.sh --wheels-only, which draws it first, after uv is installed
    at one pinned version and wheel digest."""
    steps = _wf(WORKFLOWS / "pack-publish.yml")["jobs"]["publish"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    rebuild = [i for i, r in enumerate(runs) if "scripts/dev-install.sh --wheels-only" in r]
    assert len(rebuild) == 1
    uv = [i for i, r in enumerate(runs) if "--require-hashes" in r and "uv==" in r]
    assert len(uv) == 1 and uv[0] < rebuild[0]
    pins = re.findall(r"'(uv==[^']*)'", runs[uv[0]])
    assert len(pins) == 1 and UV_PIN.match(pins[0]), pins
    assert not any(re.search(r"datawheel\.py\"?,?\s*\"?build", r) for r in runs), "a bare datawheel.py build"


def test_pack_publish_runs_no_third_party_action():
    """GitHub hands the job's token (contents: write here) to every action as its default
    github-token input, whatever the step's env says, so the publish job runs first-party actions
    only, and none of them caches."""
    for job_id, job in _wf(WORKFLOWS / "pack-publish.yml")["jobs"].items():
        for step in job.get("steps", []):
            if "uses" not in step:
                continue
            action = str(step["uses"]).split("@", 1)[0]
            assert action.startswith("actions/"), f"{job_id}: {action} would receive the job's write token"
            assert not action.startswith("actions/cache"), f"{job_id}: a release job doesn't cache"
            assert "cache" not in (step.get("with") or {}), f"{job_id}: {action} restores a cache"


UV_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def test_every_workflow_runs_one_uv_version():
    """A setup-uv step without a version takes whatever uv is newest that day; the release rebuild
    installs one exact uv by digest. Every way a workflow gets uv must name the same version."""
    found: dict[str, set[str]] = {}
    setup_steps = pinned_runs = 0
    for path in FILES:
        for job_id, job in _wf(path)["jobs"].items():
            for step in job.get("steps", []):
                where = f"{path.name} job {job_id}, step {step.get('name') or step.get('uses')}"
                if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
                    setup_steps += 1
                    version = str((step.get("with") or {}).get("version", ""))
                    assert UV_VERSION.match(version), f"{where}: setup-uv needs an exact version: (got {version!r})"
                    found.setdefault(version, set()).add(where)
                for version in re.findall(r"\buv==([^\s'\"]+)", str(step.get("run", ""))):
                    pinned_runs += 1
                    assert UV_VERSION.match(version), f"{where}: uv=={version} isn't an exact version"
                    found.setdefault(version, set()).add(where)
    assert setup_steps and pinned_runs, "found no setup-uv step or no uv==X.Y.Z install to compare"
    assert len(found) == 1, f"workflows run more than one uv version: {found}"


def test_every_file_checks_out_byte_for_byte():
    """Windows runners check text out with CRLF unless told not to, and a pinned file then hashes
    differently: the first Windows CI runs failed `doctor` with pdfintake_data_en/manifest.json's
    SHA-256 not matching the index. `.gitattributes` turns the conversion off for every file."""
    rules = [ln.split("#", 1)[0].split() for ln in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()]
    assert ["*", "-text"] in rules
