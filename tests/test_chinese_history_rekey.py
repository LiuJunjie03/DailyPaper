"""Verified Chinese first discoveries must follow a unique surviving identity."""
import json
from pathlib import Path

import pytest

from daily_paper import chinese_pipeline as cp, storage


DAY = "2026-09-13"
ORIGINAL = "10.5555/original"
ALIAS = "journal-legacy"


def mixed(pid, *previous):
    return {
        "id": pid, "previous_ids": list(previous), "title": "流体力学",
        "source": "openalex", "sources": ["openalex", "official_journal"],
        "first_seen": DAY, "published": DAY,
    }


def receipt(path, *, raw=False):
    data = {"run_date": DAY, "new_ids": [ALIAS if raw else ORIGINAL]}
    if not raw:
        data.update(verified_legacy_aliases_version=2, verified_legacy_aliases={ORIGINAL: ALIAS})
    path.write_text(json.dumps(data), encoding="utf-8")


def replay(tmp_path, records, new=None, day=DAY):
    directory = tmp_path / "data"
    directory.mkdir(exist_ok=True)
    (directory / "2026-09.json").write_text(json.dumps(records), encoding="utf-8")
    path = tmp_path / "run.json"
    report = tmp_path / "day.md"
    daily, actual = cp.finalize_daily_outputs_with_stats(
        data_dir=directory, day=day, timestamp=day + "T12:00:00+08:00",
        run_new_papers=new or [], all_candidates=[], source_counts={},
        report_path=report, run_json_path=path,
    )
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["new_ids"] == [p["id"] for p in daily]
    assert result["new_count"] == len(daily) == report.read_text(encoding="utf-8").count("\n### ")
    assert result["run_new_count"] == len(actual)
    return result


def test_verified_alias_survives_successive_primary_id_changes(tmp_path):
    receipt(tmp_path / "run.json")
    previous = [ALIAS]
    for current in (ORIGINAL, "10.5555/revised", "10.5555/final"):
        row = mixed(current, *previous)
        result = replay(tmp_path, [row])
        assert result["new_ids"] == [current]
        assert result["verified_legacy_aliases"] == {current: ALIAS}
        assert result["run_new_count"] == 0
        previous.append(current)


@pytest.mark.parametrize("rows", [
    [mixed("X", ALIAS)],
    [mixed("X", ORIGINAL)],
    [mixed("X", ORIGINAL), mixed("Y", ALIAS)],
    [mixed("X", ORIGINAL, ALIAS), mixed("Y", ORIGINAL)],
    [mixed("X", ORIGINAL, ALIAS), mixed("Y", ALIAS.upper())],
    [mixed("X", ORIGINAL, ALIAS), mixed(ORIGINAL)],
    [mixed("X", ORIGINAL, ALIAS), mixed("Y", "X")],
    [mixed(ORIGINAL, ALIAS), mixed("Y", ALIAS)],
])
def test_both_verified_ids_and_new_id_require_same_unique_owner(tmp_path, rows):
    receipt(tmp_path / "run.json")
    result = replay(tmp_path, rows)
    assert result["new_ids"] == []
    assert "verified_legacy_aliases" not in result


def test_shared_legacy_raw_chinese_id_is_not_proof(tmp_path):
    receipt(tmp_path / "run.json", raw=True)
    assert replay(tmp_path, [mixed("X", ALIAS), mixed("Y", ALIAS)])["new_count"] == 0


def test_empty_archive_does_not_resurrect_removed_run_items(tmp_path):
    receipt(tmp_path / "run.json")
    deleted = dict(mixed(ORIGINAL, ALIAS), chinese_first_seen=DAY)
    result = replay(tmp_path, [], new=[deleted])
    assert result["new_count"] == result["run_new_count"] == 0
    assert "verified_legacy_aliases" not in result


def test_real_july17_rekey_from_bad_receipt_and_repeat(tmp_path):
    day = "2026-07-17"
    data = Path(storage.__file__).resolve().parents[1] / "data" / "2026-06.json"
    ids = {"10.7638/kqdlxxb-2025.0049", "10.7638/kqdlxxb-2026.0057"}
    rows = [row for row in json.loads(data.read_text(encoding="utf-8")) if row["id"] in ids]
    (tmp_path / "run.json").write_text(json.dumps({"run_date": day, "new_ids": [], "new_count": 0}))
    assert set(replay(tmp_path, rows, day=day)["new_ids"]) == ids
    rows[0]["previous_ids"].append(rows[0]["id"])
    rows[0]["id"] = "10.5555/corrected"
    for _ in range(2):
        result = replay(tmp_path, rows, day=day)
        assert result["new_count"] == 2
        assert set(result["verified_legacy_aliases"]) == {row["id"] for row in rows}
