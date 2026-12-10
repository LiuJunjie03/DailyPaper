"""Reconcile the monthly archives. Dry-run by default; --apply writes changes."""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

from daily_paper.merge import identity_keys, merge_two_papers
from daily_paper.normalizer import (
    IMPACT_FACTOR_TABLE, ensure_early_access, get_impact_factor, normalize_publication_status, normalize_urls,
)
from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    read_stored_classifier_version,
    recover_pending_migration,
)


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def measures(months):
    papers = [r for rows in months.values() for r in rows]
    ids = Counter(r["id"] for r in papers)
    return dict(files=len(months), papers=len(papers), empty=sum(not rows for rows in months.values()),
                repeated_ids=sum(n > 1 for n in ids.values()),
                wrong_science_nature=sum(r.get("impact_factor") in (63.8, 64.8)
                    and get_impact_factor(r, IMPACT_FACTOR_TABLE) != r["impact_factor"] for r in papers))


def compatible(a, b):
    keys_a, keys_b = set(identity_keys(a)), set(identity_keys(b))
    if a.get("doi") and b.get("doi") and not any(k.startswith("doi:") for k in keys_a & keys_b):
        return False
    strong = any(k.startswith(("doi:", "arxiv:")) for k in keys_a & keys_b)
    similarity = SequenceMatcher(None, a["title"].casefold(), b["title"].casefold()).ratio()
    return strong and similarity >= 0.9


def reconcile(months):
    groups = defaultdict(list)
    for month, rows in months.items():
        for row in rows:
            groups[row["id"]].append((month, row))
    output = defaultdict(list)
    mapping = []
    metadata = Counter()
    used = set(groups)
    for old_id, entries in groups.items():
        clusters = []
        for entry in entries:
            cluster = next((c for c in clusters if all(compatible(entry[1], other) for _, other in c)), None)
            if cluster is None:
                clusters.append([entry])
            else:
                cluster.append(entry)
        for i, cluster in enumerate(clusters):
            month, first = cluster[0]
            row = dict(first)
            for other_month, other in cluster[1:]:
                row = merge_two_papers(row, other)
                if row.get("published") == other.get("published"):
                    month = other_month
            if i:
                digest = hashlib.sha256(dump([month, first]).encode()).hexdigest()[:16]
                row["id"] = f"{old_id}-{digest}"
                if row["id"] in used:
                    raise ValueError(f"ID collision: {row['id']}")
                used.add(row["id"])
            if len(entries) > 1:
                mapping.append(dict(old_id=old_id, new_id=row["id"], destination=month,
                    action="preserve_conflict" if len(clusters) > 1 else "merge",
                    inputs=[dict(month=m, title=r["title"], doi=r.get("doi"), published=r.get("published"))
                            for m, r in cluster]))
            original = dict(row)
            normalize_urls(row)
            normalize_publication_status(row)
            ensure_early_access([row])
            row["impact_factor"] = get_impact_factor(row, IMPACT_FACTOR_TABLE)
            for key in row:
                if row.get(key) != original.get(key):
                    metadata[key] += 1
            output[month].append(row)
    return dict(output), mapping, metadata


def apply_reconciliation(data_dir: Path, mapping_path: Optional[Path] = None, *, apply: bool = False):
    def _run_once():
        months = {
            p.stem: json.loads(p.read_text("utf8"))
            for p in sorted(data_dir.glob("*.json"))
            if is_month_file(p.name)
        }
        before = measures(months)
        output, mapping, metadata = reconcile(months)
        after = measures(output)
        removed = sum(len(group["inputs"]) - 1 for group in mapping)
        if before["papers"] - removed != after["papers"] or after["repeated_ids"]:
            raise ValueError("Reconciliation did not balance")
        changed = [m for m in months if months[m] != output.get(m)]
        return months, before, output, mapping, metadata, after, removed, changed

    if not apply:
        months, before, output, mapping, metadata, after, removed, changed = _run_once()
        print(dump(dict(before=before, after=after, removed=removed, changed_files=len(changed),
                        metadata=metadata, empty_months=sorted(months.keys() - output.keys()))))
        return len(changed)

    with archive_write_lock(data_dir):
        recover_pending_migration(data_dir)
        months, before, output, mapping, metadata, after, removed, changed = _run_once()
        print(dump(dict(before=before, after=after, removed=removed, changed_files=len(changed),
                        metadata=metadata, empty_months=sorted(months.keys() - output.keys()))))
        if changed:
            if mapping and mapping_path is not None:
                mapping_path.parent.mkdir(exist_ok=True, parents=True)
                mapping_path.write_text(dump(mapping) + "\n", encoding="utf8")
            stored_ver = read_stored_classifier_version(str(data_dir))
            commit_monthly_buckets_transactional(
                data_dir,
                {m: output.get(m, []) for m in changed},
                remove_empty=True,
                classifier_version=stored_ver or None,
                rebuild_index=True,
            )
    return len(changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--mapping", type=Path, default=Path("reports/historical-id-reconciliation.json"))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    apply_reconciliation(args.data_dir, args.mapping, apply=args.apply)


if __name__ == "__main__":
    main()
