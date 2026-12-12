"""Apply the same archive history gate before either Pages publication path."""
import os
import re
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from archive_guard import is_zero_git_ref, verify_non_regression


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def deployed_source():
    # ls-remote exits successfully with no matching ref for the first publication.
    # Authentication, transport and fetch failures must NOT weaken the baseline.
    if not git("ls-remote", "--refs", "origin", "refs/heads/gh-pages"):
        return os.environ["BEFORE_SHA"]
    ref = "refs/remotes/origin/gh-pages"
    git("fetch", "--no-tags", "origin", f"+refs/heads/gh-pages:{ref}")
    subject = git("log", "-1", "--format=%s", ref)
    match = re.match(r"^deploy: ([0-9a-f]{40})\b", subject)
    if not match:
        raise RuntimeError("Cannot identify the deployed source SHA from gh-pages")
    return match.group(1)


@contextmanager
def snapshot(sha, head):
    if sha == head:
        yield Path("data")
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data = root / "data"
        data.mkdir()
        if git("ls-tree", "--name-only", sha, "data/"):
            archive = root / "snapshot.tar"
            git("archive", "--format=tar", "-o", str(archive), sha, "--", "data")
            with tarfile.open(archive) as files:
                files.extractall(root, filter="data")
        yield data


def verify_history(head, baseline):
    print(f"Checking archive from {baseline} to {head}")
    if not is_zero_git_ref(baseline):
        # rev-list must fail on an unavailable deployment commit, not silently reset history.
        commits = git("rev-list", "--first-parent", "--reverse", f"{baseline}..{head}").splitlines()
    else:
        commits = []
    # After a history rewrite or a merge from a side branch there may be no first-parent
    # path from the deployed SHA. Never extend a single prune approval across that gap.
    if not commits or git("rev-list", "--parents", "-n", "1", commits[0]).split()[1:2] != [baseline]:
        return verify_non_regression(Path.cwd(), Path("data"), baseline)[3]

    unresolved = {}
    for sha in commits:
        parent = git("rev-parse", f"{sha}^1")
        if not git("diff", "--name-only", parent, sha, "--", "data"):
            continue
        message = git("log", "-1", "--format=%B", sha)
        with snapshot(sha, head) as data:
            # A reverted regression must not block all future releases. Each failing
            # parent stays protected until its contents pass again WITHOUT an override.
            for original in list(unresolved):
                ok, _, _, losses = verify_non_regression(Path.cwd(), data, original)
                if ok:
                    del unresolved[original]
                else:
                    unresolved[original] = losses
            ok, _, _, losses = verify_non_regression(
                Path.cwd(), data, parent,
                allow_prune="[allow-archive-prune]" in message, prune_reason=message,
            )
            if not ok:
                unresolved[parent] = losses
    return [f"{base}: {loss}" for base, losses in unresolved.items() for loss in losses]


def main():
    head = git("rev-parse", "HEAD")
    if os.environ.get("DEPLOY_SOURCE_SHA") != head:
        raise RuntimeError("DEPLOY_SOURCE_SHA must match the audited checkout")
    losses = verify_history(head, deployed_source())
    if losses:
        raise SystemExit("\n".join(losses))


if __name__ == "__main__":
    main()
