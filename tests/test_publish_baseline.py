"""Run the release gate against local Git history, including a failed deployment."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts/verify_site_archive.py"


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def commit(repo, ids, message):
    papers = [
        {"id": pid, "title": f"Turbulence simulation {pid}", "authors": "Author", "published": "2026-01-01"}
        for pid in ids
    ]
    (repo / "data/2026-01.json").write_text(json.dumps(papers))
    git(repo, "add", "data")
    git(repo, "commit", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Example")
    git(repo, "config", "user.email", "test@example.org")
    git(repo, "init", "--bare", str(tmp_path / "remote.git"))
    git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    (repo / "data").mkdir()
    baseline = commit(repo, "ab", "initial")
    git(repo, "switch", "-c", "gh-pages")
    git(repo, "commit", "--allow-empty", "-m", f"deploy: {baseline}")
    git(repo, "push", "origin", "gh-pages")
    git(repo, "switch", "main")
    return repo


def verify(repo, expected=0, sha=None, before=None):
    head = git(repo, "rev-parse", "HEAD")
    result = subprocess.run(
        [sys.executable, str(GATE)], cwd=repo, capture_output=True, text=True,
        env=dict(os.environ, DEPLOY_SOURCE_SHA=sha or head, BEFORE_SHA=before or head),
    )
    assert result.returncode == expected, result.stdout + result.stderr
    return result.stdout + result.stderr


def test_prior_loss_blocks_even_a_later_additive_daily_commit_until_restored(repo):
    old = commit(repo, "a", "lost b")
    git(repo, "push", "origin", "main")
    commit(repo, "ac", "daily update makes totals equal")
    assert "Removed 1 existing paper" in verify(repo, 1, before=old)
    commit(repo, "abc", "restore b")
    verify(repo)


def test_unrelated_prune_cannot_excuse_previous_loss_or_block_a_later_recovery(repo):
    commit(repo, "a", "lost b")
    commit(repo, "a", "[allow-archive-prune] separate change")
    verify(repo, 1)
    commit(repo, "ab", "restore b")
    commit(repo, "b", "[allow-archive-prune] approved removal of a")
    verify(repo)
    commit(repo, "c", "unapproved removal of b")
    verify(repo, 1)


def test_intermediate_new_record_is_protected_even_if_deployed_baseline_would_pass(repo):
    commit(repo, "abc", "add c")
    commit(repo, "ab", "drop c")
    verify(repo, 1)


def test_no_fallback_on_transport_error_or_wrong_checkout(repo):
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "abc", "add c")
    assert "DEPLOY_SOURCE_SHA" in verify(repo, 1, sha=base)
    git(repo, "remote", "set-url", "origin", str(repo / "missing.git"))
    assert "ls-remote" in verify(repo, 1)


def test_first_deployment_uses_push_baseline_when_no_pages_branch_exists(repo):
    git(repo, "push", "origin", ":gh-pages")
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "a", "lost b")
    verify(repo, 1, before=base)
    verify(repo, before="0" * 40)


def test_daily_gate_runs_on_the_locally_committed_tree_before_push(repo, tmp_path):
    workflow = yaml.safe_load((ROOT / ".github/workflows/update-papers.yml").read_text())
    steps = workflow["jobs"]["update-papers"]["steps"]
    step = next(s for s in steps if s["name"].startswith("Merge delta"))
    (repo / "scripts").mkdir()
    # Keep the real release gate and Git operations, stubbing out expensive collection/build work.
    for name in ["verify_site_archive.py", "archive_guard.py"]:
        shutil.copyfile(ROOT / "scripts" / name, repo / "scripts" / name)
    script = step["run"]
    script = script[:script.index("apply_and_verify() {")] + """
apply_and_verify() {
    echo '{"revision":"new"}' > data/latest_run.json
}
""" + script[script.index("git fetch origin main"):]
    old = commit(repo, "a", "lost b")
    git(repo, "push", "origin", "main")
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), GITHUB_ENV=str(tmp_path / "env"), GITHUB_SHA=old,
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
               PYTHONPATH=str(ROOT), ALLOW_PRUNE="false", PRUNE_REASON="")
    proc = subprocess.run(["bash", "-ec", script], cwd=repo, env=env, capture_output=True, text=True)
    assert proc.returncode != 0 and "Removed 1 existing paper" in proc.stdout + proc.stderr
    assert git(repo, "rev-parse", "origin/main") == old
    commit(repo, "ab", "restore b")
    git(repo, "push", "origin", "main")
    subprocess.run(["bash", "-ec", script], cwd=repo, env=env, check=True)
    assert (tmp_path / "env").read_text().strip() == f"DEPLOY_SOURCE_SHA={git(repo, 'rev-parse', 'origin/main')}"


@pytest.mark.parametrize("reason", [" ", "\t", "\r\n", " \t "])
def test_dispatch_rejects_whitespace_prune_reason_before_collect(tmp_path, reason):
    workflow = yaml.safe_load((ROOT / ".github/workflows/update-papers.yml").read_text())
    script = workflow["jobs"]["plan-backfill"]["steps"][0]["run"]
    env = dict(os.environ, GITHUB_OUTPUT=str(tmp_path / "out"), ONLY_SOURCES="",
               START_MONTH="", END_MONTH="", ALLOW_PRUNE="true", PRUNE_REASON=reason)
    assert subprocess.run(["bash", "-ec", script], env=env).returncode != 0
