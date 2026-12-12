"""回归测试：2026-12-10 审查报告第二批修复（问题 #4、#5、#8、#9、#10、#22）。"""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from requests.exceptions import RequestException

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import fetch_papers
import generate_html
from daily_paper.http import PartialSourceError
from daily_paper.sources import arxiv_fetcher, crossref_fetcher
from daily_paper.storage import build_month_index, write_month_json


def test_html_script_tojson_escapes_angle_brackets_and_auditor_passes(tmp_path):
    data_dir = tmp_path / "data"
    docs_dir = tmp_path / "docs"
    data_dir.mkdir()

    tricky_prev_id = "legacy-</script><script>alert('xss')</script>&测试"
    sample_paper = {
        "id": "2612.99999v1",
        "previous_ids": [tricky_prev_id],
        "arxiv_id": "2612.99999",
        "doi": "",
        "title": "Neural operator turbulence closure in compressible flow",
        "authors": "J. Liu",
        "abstract": "We propose a neural operator turbulence closure for compressible Navier-Stokes flow simulations.",
        "published": "2026-12-08",
        "first_seen": "2026-12-08",
        "source": "arxiv",
        "publication_type": "preprint",
        "is_preprint": True,
        "is_early_access": False,
        "pdf_url": "https://arxiv.org/pdf/2612.99999v1",
        "paper_url": "https://arxiv.org/abs/2612.99999v1",
        "tags": ["机器学习", "流体力学", "流体力学 / 智能CFD"],
        "primary_domain": "流体力学 / 智能CFD",
    }
    write_month_json(data_dir / "2026-12.json", [sample_paper])
    build_month_index(str(data_dir), classifier_version="testver123")

    gen = generate_html.HTMLGenerator(data_dir=str(data_dir), output_dir=str(docs_dir))
    gen.run()

    html = (docs_dir / "index.html").read_text(encoding="utf-8")
    assert "</script><script>alert" not in html

    # 验证按需 data/id-aliases.json 往返反序列化无损
    aliases_file = docs_dir / "data" / "id-aliases.json"
    assert aliases_file.exists()
    parsed_aliases = json.loads(aliases_file.read_text(encoding="utf-8"))
    assert parsed_aliases == {tricky_prev_id: "2612.99999v1"}

    # 运行翻新后的 audit_site_data.cjs：正常产物必须返回 0
    audit_ok = subprocess.run(
        ["node", str(ROOT / "scripts" / "audit_site_data.cjs"), str(docs_dir), str(data_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert audit_ok.returncode == 0, audit_ok.stdout + audit_ok.stderr
    summary_ok = json.loads(audit_ok.stdout.strip())
    assert summary_ok["shown"] == 1
    assert summary_ok["boilerplateAbstracts"] == 0
    frontier = docs_dir / "data" / "frontier.json"
    original = frontier.read_bytes()
    assert f'window.FRONTIER_COUNT = {len(json.loads(original))};' in html
    assert 'window.ID_ALIASES_COUNT = 1;' in html
    frontier.write_text('[{"id":"extra","month":"2026-12"}]', encoding="utf-8")
    bad_frontier = subprocess.run(
        ["node", str(ROOT / "scripts" / "audit_site_data.cjs"), str(docs_dir), str(data_dir)],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert bad_frontier.returncode != 0
    assert json.loads(bad_frontier.stdout)["frontierMismatch"] > 0
    frontier.write_bytes(original)

    # An otherwise valid site must fail if an old deep link disappears or changes target.
    for bad_aliases in [None, {}, {tricky_prev_id: "unrelated"}]:
        if bad_aliases is None:
            aliases_file.unlink()
        else:
            aliases_file.write_text(json.dumps(bad_aliases), encoding="utf-8")
        audit = subprocess.run(
            ["node", str(ROOT / "scripts" / "audit_site_data.cjs"), str(docs_dir), str(data_dir)],
            capture_output=True, text=True, encoding="utf-8",
        )
        assert audit.returncode != 0
        assert json.loads(audit.stdout)["aliasMismatch"] > 0
    aliases_file.write_text(json.dumps(parsed_aliases), encoding="utf-8")

    # 故意注入平台简介假摘要：审计器必须非零退出以阻断发布
    abs_file = docs_dir / "data" / "abs" / "2026-12.json"
    abs_file.write_text(
        json.dumps({"2612.99999v1": "中国科技期刊国际传播和知识服务平台是一个国际化数字出版平台。"}, ensure_ascii=False),
        encoding="utf-8",
    )
    audit_bad = subprocess.run(
        ["node", str(ROOT / "scripts" / "audit_site_data.cjs"), str(docs_dir), str(data_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert audit_bad.returncode != 0
    assert json.loads(audit_bad.stdout.strip())["boilerplateAbstracts"] == 1


def test_only_sources_rejects_typos_and_protects_latest_run_date(monkeypatch, tmp_path):
    fetcher = fetch_papers.PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["pdf_enrich"] = {"enabled": False}

    # 1) 拼写错误的来源名称必须直接报错，不能把所有源关掉静默空跑
    with pytest.raises(ValueError, match="未知的 --only-sources"):
        fetcher.set_only_sources("openalx_typo")

    # 2) 所有来源全部禁用且无任何历史文件时，空跑不得凭空创建今日 latest_run.json
    for v in fetcher.config.get("sources", {}).values():
        if isinstance(v, dict):
            v["enabled"] = False
    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", lambda *_a, **_kw: {})
    fetcher.save_papers()
    assert not (tmp_path / "latest_run.json").exists()

    # 3) 已有日常运行日期时，执行历史月份回填不得篡改 latest_run.json 的主 date 字段
    (tmp_path / "latest_run.json").write_text(
        json.dumps({"date": "2026-12-09", "updated_at": "2026-12-09 01:30:00 UTC", "classifier_version": "old"}),
        encoding="utf-8",
    )
    bf_fetcher = fetch_papers.PaperFetcher()
    bf_fetcher.config["output"]["data_dir"] = str(tmp_path)
    bf_fetcher.config["pdf_enrich"] = {"enabled": False}
    bf_fetcher.set_date_window("2025-10-01", "2025-10-31")
    bf_fetcher.set_only_sources("arxiv")
    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", lambda *_a, **_kw: {})
    bf_fetcher.save_collected_papers([
        {
            "id": "2510.12345v1",
            "arxiv_id": "2510.12345",
            "title": "Turbulent boundary layer simulation with neural operators",
            "authors": "A. Author",
            "abstract": "Turbulent boundary layer simulation with neural operators in CFD.",
            "published": "2025-10-15",
            "source": "arxiv",
            "tags": ["流体力学"],
        }
    ])
    lr_after = json.loads((tmp_path / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_after["date"] == "2026-12-09"
    assert lr_after["last_aux_mode"] == "backfill"


def test_partial_pagination_failure_marks_source_health_partial(monkeypatch, tmp_path):
    now_utc = datetime.now(timezone.utc)

    class _FakeArxivItem:
        entry_id = "http://arxiv.org/abs/2612.88888v1"
        title = "Neural operator turbulence simulation in compressible CFD"
        authors = []
        summary = "Fluid dynamics CFD neural operator turbulence simulation."
        published = now_utc
        pdf_url = "http://arxiv.org/pdf/2612.88888v1"
        categories = ["physics.flu-dyn"]
        comment = ""

    class _MidwayFailArxivClient:
        def results(self, _search):
            yield _FakeArxivItem()
            raise RuntimeError("HTTP 429 on page 2")

    fetcher = fetch_papers.PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.set_only_sources("arxiv,crossref")
    fetcher.config["sources"]["arxiv"]["frontier_max_results"] = 0
    fetcher.arxiv_client = _MidwayFailArxivClient()
    monkeypatch.setattr(arxiv_fetcher, "batch_get_citation_counts", lambda *_a, **_kw: {})

    # Crossref: 配置 2 页，第 1 页成功返回 1 篇，第 2 页抛网络异常
    fetcher.config["sources"]["crossref"] = {
        "enabled": True,
        "queries": ["neural operator CFD"],
        "max_results_per_query": 1,
        "max_pages_per_query": 2,
        "days_back": 3,
    }
    monkeypatch.setattr(crossref_fetcher.time, "sleep", lambda _s: None)

    def _fake_cr_req(_url, params=None, timeout=20, headers=None):
        if (params or {}).get("offset", 0) == 0:
            return {
                "message": {
                    "items": [
                        {
                            "DOI": "10.1016/j.jcp.2026.99999",
                            "title": ["Physics-informed neural network for turbulent flow"],
                            "published-online": {"date-parts": [[now_utc.year, now_utc.month, now_utc.day]]},
                            "container-title": ["Journal of Computational Physics"],
                            "author": [{"given": "Ada", "family": "Lovelace"}],
                            "type": "journal-article",
                        }
                    ]
                }
            }
        raise RequestException("Crossref 503 on page 2")

    monkeypatch.setattr(crossref_fetcher, "request_json", _fake_cr_req)

    collected = fetcher._dispatch_sources()
    assert len(collected) == 2
    by_src = {row["source"]: row for row in fetcher._source_health}
    assert by_src["ArXiv"]["status"] == "partial"
    assert by_src["ArXiv"]["count"] == 1
    assert by_src["Crossref"]["status"] == "partial"
    assert by_src["Crossref"]["count"] == 1
