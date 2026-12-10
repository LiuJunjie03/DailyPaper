#!/usr/bin/env python3
"""One-time / idempotent backfill of `first_seen` from Git history of `data/YYYY-*.json`.

Rules enforced:
1. Commit #1 touching `data/` is treated as the pre-tracking initial archive seed: records
   already present in Commit #1 keep `first_seen` unset (never given a fake single-day spike).
2. Commits #2..N are scanned chronologically via a single `git cat-file --batch` pipe.
   `Auto update papers - YYYY-MM-DD` commit dates take precedence over raw committer timestamps
   (which may lag behind scheduled run dates when GitHub Actions queues are busy); other commits
   use `Asia/Shanghai` (`UTC+8`) `YYYY-MM-DD`.
3. Identity matching spans `id`, `previous_ids`, normalized `doi`, and normalized `arxiv_id` so
   preprint -> formal upgrades inherit the earliest discovery date.
4. Existing valid `YYYY-MM-DD` `first_seen` values in `data/*.json` are NEVER overwritten.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Dict, Iterable, List, Set

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    read_stored_classifier_version,
    recover_pending_migration,
)
from daily_paper.text import normalize_arxiv_id, normalize_doi

BEIJING_TZ = timezone(timedelta(hours=8))
ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AUTO_UPDATE_RE = re.compile(r"Auto update papers\s*-\s*(\d{4}-\d{2}-\d{2})")
ARXIV_ID_HEAD_RE = re.compile(r"^(\d{4}\.\d{4,5})(?:v\d+)?$", re.I)


def is_valid_iso_day(val: object) -> bool:
    if not isinstance(val, str) or not ISO_DAY_RE.fullmatch(val):
        return False
    try:
        datetime.strptime(val, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def record_identity_keys(rec: dict) -> Set[str]:
    keys: Set[str] = set()
    rid = str(rec.get("id") or "").strip()
    if rid:
        keys.add(f"id:{rid.lower()}")
        m = ARXIV_ID_HEAD_RE.match(rid)
        if m:
            keys.add(f"ax:{m.group(1).lower()}")
    for old_id in rec.get("previous_ids") or ():
        oid = str(old_id or "").strip()
        if oid:
            keys.add(f"id:{oid.lower()}")
            m = ARXIV_ID_HEAD_RE.match(oid)
            if m:
                keys.add(f"ax:{m.group(1).lower()}")

    doi = normalize_doi(rec.get("doi") or "")
    if doi:
        keys.add(f"doi:{doi}")
        if doi.startswith("10.48550/arxiv."):
            ax_from_doi = normalize_arxiv_id(doi.split("10.48550/arxiv.", 1)[1])
            if ax_from_doi:
                keys.add(f"ax:{ax_from_doi}")

    ax = normalize_arxiv_id(rec.get("arxiv_id") or "")
    if ax:
        keys.add(f"ax:{ax}")
    return keys


import time


def batch_read_json_blobs(repo_root: Path, blob_shas: Iterable[str], chunk_size: int = 120) -> Dict[str, List[dict]]:
    """Read many git JSON blobs in batched `git cat-file --batch` invocations.

    Passing a full chunk of SHAs on stdin lets Git batch promisor-remote packfile fetches into
    a single HTTP request per chunk instead of one request per blob, with retry on transient TLS resets.
    """
    unique_shas = list(dict.fromkeys(s for s in blob_shas if s))
    results: Dict[str, List[dict]] = {}
    for start in range(0, len(unique_shas), chunk_size):
        chunk = unique_shas[start : start + chunk_size]
        stdin_bytes = ("\n".join(chunk) + "\n").encode("ascii")
        raw_out = b""
        for attempt in range(4):
            proc = subprocess.run(
                ["git", "-C", str(repo_root), "cat-file", "--batch"],
                input=stdin_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if proc.returncode == 0:
                raw_out = proc.stdout
                break
            if attempt == 3:
                err_txt = proc.stderr.decode("utf-8", errors="replace")
                raise RuntimeError(f"git cat-file --batch failed after 4 attempts: {err_txt}")
            time.sleep(1.5 * (attempt + 1))

        pos = 0
        n = len(raw_out)
        while pos < n:
            nl = raw_out.find(b"\n", pos)
            if nl < 0:
                break
            header = raw_out[pos:nl].decode("ascii", errors="replace").strip()
            pos = nl + 1
            parts = header.split()
            if len(parts) < 3 or parts[1] == "missing":
                continue
            sha = parts[0]
            size = int(parts[2])
            payload = raw_out[pos : pos + size]
            pos += size + 1  # skip trailing LF
            try:
                parsed = json.loads(payload.decode("utf-8"))
                results[sha] = parsed if isinstance(parsed, list) else []
            except Exception:
                results[sha] = []
    return results


def parse_git_data_commits(repo_root: Path) -> List[dict]:
    out = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo_root),
            "log",
            "--reverse",
            "--raw",
            "--no-abbrev",
            "--format=COMMIT|%H|%ct|%s",
            "--",
            "data/",
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    commits: List[dict] = []
    cur: dict | None = None
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("COMMIT|"):
            _, sha, ct_str, subject = line.split("|", 3)
            m = AUTO_UPDATE_RE.search(subject)
            if m and is_valid_iso_day(m.group(1)):
                day = m.group(1)
            else:
                day = datetime.fromtimestamp(int(ct_str), tz=BEIJING_TZ).strftime("%Y-%m-%d")
            cur = {"sha": sha, "date": day, "subject": subject, "blobs": []}
            commits.append(cur)
        elif line.startswith(":") and cur is not None and "\t" in line:
            meta, rel_path = line.split("\t", 1)
            fname = Path(rel_path).name
            if not is_month_file(fname):
                continue
            meta_parts = meta.split()
            if len(meta_parts) >= 5:
                new_blob = meta_parts[3]
                status = meta_parts[4]
                if not status.startswith("D") and set(new_blob) != {"0"}:
                    cur["blobs"].append((fname, new_blob))
    return commits


def backfill_from_git(repo_root: Path, data_dir: Path, dry_run: bool = False) -> dict:
    commits = parse_git_data_commits(repo_root)
    if not commits:
        return {"commits": 0, "backfilled": 0, "files_written": 0}

    pre_seed_keys: Set[str] = set()
    earliest_seen: Dict[str, str] = {}

    # Commit #1: pre-tracking initial archive seed
    seed_commit = commits[0]
    seed_tree = subprocess.check_output(
        ["git", "-C", str(repo_root), "ls-tree", "-r", seed_commit["sha"], "--", "data/"],
        text=True,
        encoding="utf-8",
    )
    seed_blobs: List[str] = []
    for line in seed_tree.splitlines():
        if "\t" not in line:
            continue
        meta, rel_path = line.split("\t", 1)
        fname = Path(rel_path).name
        if not is_month_file(fname):
            continue
        seed_blobs.append(meta.split()[2])

    all_needed_blobs = list(seed_blobs)
    for commit in commits[1:]:
        for _fname, blob_sha in commit["blobs"]:
            all_needed_blobs.append(blob_sha)

    blob_map = batch_read_json_blobs(repo_root, all_needed_blobs)

    seed_records = 0
    for blob_sha in seed_blobs:
        for rec in blob_map.get(blob_sha, ()):
            if isinstance(rec, dict):
                pre_seed_keys.update(record_identity_keys(rec))
                seed_records += 1

    # Commits #2..N: daily updates & subsequent additions
    for commit in commits[1:]:
        c_date = commit["date"]
        for _fname, blob_sha in commit["blobs"]:
            for rec in blob_map.get(blob_sha, ()):
                if not isinstance(rec, dict):
                    continue
                ks = record_identity_keys(rec)
                if not ks:
                    continue
                if ks & pre_seed_keys:
                    pre_seed_keys.update(ks)
                    continue
                rec_fs = rec.get("first_seen")
                candidates = [c_date]
                if is_valid_iso_day(rec_fs):
                    candidates.append(str(rec_fs))
                for k in ks:
                    if k in earliest_seen:
                        candidates.append(earliest_seen[k])
                best = min(candidates)
                for k in ks:
                    earliest_seen[k] = best

    backfilled = 0
    kept_existing = 0
    pre_seed_skipped = 0
    unmatched = 0
    files_written = 0

    if dry_run:
        month_files = sorted(p for p in data_dir.glob("*.json") if is_month_file(p.name))
        for mf in month_files:
            rows = json.loads(mf.read_text(encoding="utf-8"))
            for rec in rows:
                if is_valid_iso_day(rec.get("first_seen")):
                    kept_existing += 1
                    continue
                ks = record_identity_keys(rec)
                if ks & pre_seed_keys:
                    pre_seed_skipped += 1
                    continue
                dates = [earliest_seen[k] for k in ks if k in earliest_seen]
                if dates:
                    backfilled += 1
                else:
                    unmatched += 1
    else:
        with archive_write_lock(data_dir):
            recover_pending_migration(data_dir)
            disk_buckets = load_monthly_data(str(data_dir))
            dirty_buckets: Dict[str, List[dict]] = {}
            for month in sorted(disk_buckets.keys()):
                rows = disk_buckets[month]
                changed = False
                for rec in rows:
                    if is_valid_iso_day(rec.get("first_seen")):
                        kept_existing += 1
                        continue
                    ks = record_identity_keys(rec)
                    if ks & pre_seed_keys:
                        pre_seed_skipped += 1
                        continue
                    dates = [earliest_seen[k] for k in ks if k in earliest_seen]
                    if dates:
                        rec["first_seen"] = min(dates)
                        backfilled += 1
                        changed = True
                    else:
                        unmatched += 1
                if changed:
                    dirty_buckets[month] = rows
            if dirty_buckets:
                stored_ver = read_stored_classifier_version(str(data_dir))
                files_written = commit_monthly_buckets_transactional(
                    data_dir,
                    dirty_buckets,
                    remove_empty=False,
                    classifier_version=stored_ver or None,
                    rebuild_index=True,
                )

    return {
        "commits_scanned": len(commits),
        "seed_commit": commits[0]["sha"][:10],
        "first_daily_commit_date": commits[1]["date"] if len(commits) > 1 else "",
        "seed_records": seed_records,
        "backfilled": backfilled,
        "kept_existing": kept_existing,
        "pre_seed_skipped": pre_seed_skipped,
        "unmatched": unmatched,
        "files_written": files_written,
    }


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--data-dir", default=str(ROOT / "data"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    summary = backfill_from_git(Path(args.repo_root), Path(args.data_dir), dry_run=args.dry_run)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
