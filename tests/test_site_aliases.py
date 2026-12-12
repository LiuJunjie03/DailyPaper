"""The alias file and inline deep-link fallbacks must agree across month boundaries."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_html import HTMLGenerator, _site_id_aliases


@pytest.mark.parametrize("reverse_months", [False, True])
def test_site_aliases_preserve_primary_ids_and_drop_ambiguous_targets(tmp_path, reverse_months):
    months = {
        "2026-09": [{
            "id": "A", "tags": ["前沿算法"],
            "previous_ids": ["B", "c", "shared", "Mixed", " legacy-A ", "legacy-A", "A"],
        }],
        "2026-10": [{"id": "B", "previous_ids": ["shared", "mixed", "Legacy-B"]}],
        "2026-11": [{"id": "C", "tags": ["前沿算法"], "previous_ids": ["shared", "a"]}],
        "2026-12": [{"id": "D", "previous_ids": ["old-D"]}],
    }
    if reverse_months:
        months = dict(reversed(list(months.items())))
    source = copy.deepcopy(months)
    site = HTMLGenerator(data_dir=tmp_path / "archive", output_dir=tmp_path / "site")
    site.papers_by_month = months
    site.generate_monthly_data_files()

    def read(filename):
        return json.loads((site.output_dir / "data" / filename).read_text(encoding="utf-8"))

    assert read("id-aliases.json") == {"legacy-A": "A", "Legacy-B": "B", "old-D": "D"}
    expected = {"A": ["legacy-A"], "B": ["Legacy-B"], "C": None, "D": ["old-D"]}
    bundle = read("lite-bundle.json")
    for month in months:
        rows = read(f"lite/{month}.json")
        assert rows == bundle[month]
        assert rows[0].get("previous_ids") == expected[rows[0]["id"]]
    assert {p["id"]: p.get("previous_ids") for p in read("frontier.json")} == {"A": ["legacy-A"], "C": None}
    assert months == source


def test_case_only_doi_alias_keeps_exact_local_storage_key_in_all_site_files(tmp_path):
    current = "10.1109/TBME.2022.3207057"
    old = current.lower()
    site = HTMLGenerator(data_dir=tmp_path / "archive", output_dir=tmp_path / "site")
    site.papers_by_month = {"2022-09": [{
        "id": current, "tags": ["前沿算法"], "previous_ids": [current, old, old],
    }]}
    site.generate_monthly_data_files()
    data = site.output_dir / "data"
    aliases = json.loads((data / "id-aliases.json").read_text(encoding="utf-8"))
    assert aliases == {old: current}
    assert {aliases.get(key, key) for key in [current, old]} == {current}
    for name in ("lite/2022-09.json", "frontier.json"):
        row, = json.loads((data / name).read_text(encoding="utf-8"))
        assert row["id"] == current and row["previous_ids"] == [old]


@pytest.mark.parametrize("other", [
    {"id": "doi-a"},
    {"id": "DOI-A"},
    {"id": "different", "previous_ids": ["Doi-A"]},
])
@pytest.mark.parametrize("reverse", [False, True])
def test_case_variant_never_redirects_a_shared_or_ambiguous_id(other, reverse):
    months = {"2025-01": [{"id": "DOI-A", "previous_ids": ["doi-a"]}], "2026-01": [other]}
    if reverse:
        months = dict(reversed(list(months.items())))
    assert _site_id_aliases(months) == {}
