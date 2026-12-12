"""Exercise cloud collection and the actual workflow commands with local data only."""
import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts import fetch_papers


ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))


def test_no_successful_queries_does_not_advance_daily_receipt(tmp_path):
    fetcher = fetch_papers.PaperFetcher.__new__(fetch_papers.PaperFetcher)
    fetcher.config = {"sources": {"crossref": {"enabled": True}}}
    fetcher._source_health = [
        {"source": "Crossref", "status": "partial", "count": 0, "queries_planned": 5, "queries_succeeded": 0},
    ]
    latest = tmp_path / "latest_run.json"
    latest.write_text('{"last_daily_date":"2026-12-11"}', encoding="utf-8")
    fetcher._update_latest_run_file(str(tmp_path), "2026-12-12", "test", has_incoming=True)
    assert json.loads(latest.read_text())["last_daily_date"] == "2026-12-11"
    fetcher._source_health[0].update(status="empty", queries_succeeded=1)
    fetcher._update_latest_run_file(str(tmp_path), "2026-12-12", "test", has_incoming=False)
    assert json.loads(latest.read_text())["last_daily_date"] == "2026-12-12"


@pytest.mark.parametrize("text", [",", " , , ", "\t "])
def test_explicit_empty_source_subset_is_rejected(text):
    fetcher = fetch_papers.PaperFetcher.__new__(fetch_papers.PaperFetcher)
    fetcher.config = {"sources": {"arxiv": {"enabled": True}}}
    with pytest.raises(ValueError, match="only-sources"):
        fetcher.set_only_sources(text)
    assert fetcher.config["sources"]["arxiv"]["enabled"]


def test_dispatch_month_rollover_and_source_validation(tmp_path):
    plan = workflow("update-papers.yml")["jobs"]["plan-backfill"]["steps"][0]
    # Jan 1 00:15 in Shanghai, still December in UTC. Keep calendar arithmetic real.
    fake_date = """date() {
      if [[ "$*" == *-d* ]]; then command date "$@"
      else command date -d '2026-12-31 16:15 UTC' "$@"; fi
    }
    """
    output = tmp_path / "output"
    env = dict(os.environ, TZ="UTC", START_MONTH="2027-01", END_MONTH="",
               ONLY_SOURCES="", GITHUB_OUTPUT=str(output), ALLOW_PRUNE="false")
    script = ["bash", "-ec", fake_date + plan["run"]]
    subprocess.run(script, env=env, check=True)
    assert output.read_text().strip() == 'months=["2027-01"]'
    assert plan["env"]["ONLY_SOURCES"] == "${{ inputs.only_sources }}"
    env.update(START_MONTH="", ONLY_SOURCES=" , , ")
    assert subprocess.run(script, env=env).returncode != 0


def test_both_publish_jobs_check_source_again_immediately_before_publish():
    for filename, job in [("deploy.yml", "build-verify-deploy"), ("update-papers.yml", "update-papers")]:
        steps = workflow(filename)["jobs"][job]["steps"]
        publish_idx = next(i for i, step in enumerate(steps)
                           if "actions-gh-pages@" in step.get("uses", "") or step.get("with", {}).get("deploy") == "true")
        check = steps[publish_idx - 1]
        assert check.get("id") == "publish_head"
        assert "check_site_head.sh" in check["run"]
        assert "steps.publish_head.outputs.superseded == 'false'" in steps[publish_idx]["if"]
