import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import export_to_zotero
from generate_html import HTMLGenerator


def test_612cde8_p2_deploy_superseded_check_matches_trigger_paths(tmp_path):
    """提交 A 改了站点/代码，紧随其后的提交 B 只改 README.md 时，deploy.yml 不得把 A 判定为 superseded 而漏发。"""
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8"))
    trigger_paths = wf[True]["push"]["paths"]
    # 提取 check_head 步的 bash 脚本
    check_step = next(
        s for s in wf["jobs"]["build-verify-deploy"]["steps"]
        if s.get("id") == "check_head"
    )
    run_script = check_step["run"]
    for p in trigger_paths:
        clean_dir = p.rstrip("/*")
        assert clean_dir in run_script, f"Trigger path {p!r} missing from deploy.yml check_head diff filter"

    # 在真实临时 git 仓库里模拟 A(改 scripts) -> B(改 README) 与 A -> C(改 data)
    repo = tmp_path / "repo"
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "app.py").write_text("v1\n", encoding="utf-8")
    (repo / "data").mkdir()
    (repo / "data" / "2026-12.json").write_text("[]\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "branch", "-M", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(remote)], check=True)

    # Commit A: modifies scripts/
    (repo / "scripts" / "app.py").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "commit", "-am", "feat: site update"], check=True, capture_output=True)
    sha_a = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    # Commit B: modifies only README.md (outside trigger paths)
    (repo / "README.md").write_text("docs update\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "commit", "-am", "docs: readme"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "push", "origin", "main"], check=True, capture_output=True)

    def _is_superseded(cur_sha: str) -> bool:
        subprocess.run(["git", "-C", str(repo), "fetch", "origin", "main:refs/remotes/origin/main"], check=True, capture_output=True)
        latest = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "refs/remotes/origin/main"], text=True).strip()
        if cur_sha == latest:
            return False
        is_anc = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", cur_sha, latest]).returncode == 0
        if not is_anc:
            return False
        diff_res = subprocess.run([
            "git", "-C", str(repo), "diff", "--quiet", cur_sha, latest, "--",
            "scripts", "daily_paper", "data", "tests", "pyproject.toml",
            "requirements.lock", "config.yaml", ".github/workflows", ".github/actions",
        ])
        return diff_res.returncode != 0

    assert _is_superseded(sha_a) is False, "README-only commit must NOT supersede commit A's deploy"

    # Commit C: modifies data/ (inside trigger paths) -> now A IS superseded
    (repo / "data" / "2026-12.json").write_text('[{"id":"x"}]\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "commit", "-am", "data: add paper"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "push", "origin", "main"], check=True, capture_output=True)
    assert _is_superseded(sha_a) is True


def test_option_a_first_paint_bundle_and_on_demand_aliases(tmp_path):
    """方案 A 构建校验：app.bundle.js 单包、katex 非阻塞、ID_ALIASES 外置、并行预取首月。"""
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "docs"
    data_dir.mkdir()
    rows = [{
        "id": "2612.00001",
        "previous_ids": ["old-alias-1", "old-alias-2"],
        "title": "PINN flow",
        "authors": ["Alice"],
        "published": "2026-12-01",
        "source": "arxiv",
        "publication_type": "preprint",
        "is_preprint": True,
        "arxiv_id": "2612.00001",
        "abstract": "Turbulent PINN.",
        "tags": ["流体力学", "流体力学 / 智能CFD"],
    }]
    (data_dir / "2026-12.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    (data_dir / "index.json").write_text(json.dumps([{
        "month": "2026-12", "count": 1, "published_count": 0, "preprint_count": 1, "unknown_count": 0, "early_access_count": 0,
    }]), encoding="utf-8")

    HTMLGenerator(data_dir=str(data_dir), output_dir=str(out_dir)).run()

    html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert "old-alias-1" not in html and "old-alias-2" not in html
    assert "window.ID_ALIASES = {};" in html
    assert "window.ID_ALIASES_VERSION =" in html
    assert "js/app.bundle.js?v=" in html
    assert 'media="print" onload="this.media=\'all\'"' in html
    assert "window.__INITIAL_LITE_PREFETCH__" in html

    aliases_json = json.loads((out_dir / "data" / "id-aliases.json").read_text(encoding="utf-8"))
    assert aliases_json == {"old-alias-1": "2612.00001", "old-alias-2": "2612.00001"}

    bundle = out_dir / "js" / "app.bundle.js"
    assert bundle.exists()
    subprocess.run(["node", "--check", str(bundle)], check=True)
    proc = subprocess.run(
        ["node", str(ROOT / "scripts" / "audit_site_data.cjs"), str(out_dir), str(data_dir)],
        cwd=str(ROOT), capture_output=True, text=True, check=True,
    )
    audit = json.loads(proc.stdout.strip())
    assert audit["indexMismatch"] == 0 and audit["shown"] == 1


def test_612cde8_p2_web_api_concurrent_exports_no_duplicate_parent(tmp_path):
    """两个并发 Web API 导出进程分别导出 [A, B] 与 [B, C]，互斥锁+锁内刷新索引必须杜绝重复创建 B。"""
    db_path = tmp_path / "shared_zotero.json"
    db_path.write_text(json.dumps({"items": [], "children": {}, "seq": 0}), encoding="utf-8")
    lock_path = tmp_path / "zot.lock"

    paper_a = {"title": "Paper A", "doi": "10.1000/conc.a", "authors": ["Alice"], "published": "2026-12-01"}
    paper_b = {"title": "Paper B", "doi": "10.1000/conc.b", "authors": ["Bob"], "published": "2026-12-02"}
    paper_c = {"title": "Paper C", "doi": "10.1000/conc.c", "authors": ["Carol"], "published": "2026-12-03"}

    worker_code = r"""
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, os.path.join(sys.argv[1], "scripts"))
import export_to_zotero

db_path = Path(sys.argv[2])
lock_path = Path(sys.argv[3])
papers = json.loads(sys.argv[4])
out_path = Path(sys.argv[5])

class FileZotero:
    library_type = "user"
    library_id = "shared_test_lib"
    state_path = str(db_path)

    def _read(self):
        return json.loads(db_path.read_text(encoding="utf-8"))

    def _write(self, state):
        db_path.write_text(json.dumps(state), encoding="utf-8")

    def top(self, limit=100, start=0, **kwargs):
        all_items = self._read()["items"]
        return all_items[start:start + limit]

    def items(self, limit=100, start=0, **kwargs):
        return self.top(limit=limit, start=start, **kwargs)

    def create_items(self, payload):
        time.sleep(0.15)
        st = self._read()
        st["seq"] += 1
        key = f"ITEM_{st['seq']}"
        data = dict(payload[0])
        data["key"] = key
        entry = {"key": key, "data": data}
        st["items"].append(entry)
        self._write(st)
        return {"successful": {"0": entry}, "failed": {}}

    def children(self, key, limit=100, start=0):
        return []

rep = export_to_zotero.export_papers_to_zotero(
    papers, FileZotero(), no_pdf=True, sleep_seconds=0.0, lock_path=lock_path
)
out_path.write_text(json.dumps(rep), encoding="utf-8")
"""

    out1 = tmp_path / "rep1.json"
    out2 = tmp_path / "rep2.json"
    p1 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(ROOT), str(db_path), str(lock_path), json.dumps([paper_a, paper_b]), str(out1)]
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(ROOT), str(db_path), str(lock_path), json.dumps([paper_b, paper_c]), str(out2)]
    )
    assert p1.wait(timeout=30) == 0
    assert p2.wait(timeout=30) == 0

    r1 = json.loads(out1.read_text(encoding="utf-8"))
    r2 = json.loads(out2.read_text(encoding="utf-8"))
    final_items = json.loads(db_path.read_text(encoding="utf-8"))["items"]
    dois = [it["data"]["DOI"] for it in final_items]
    assert len(final_items) == 3
    assert sorted(dois) == ["10.1000/conc.a", "10.1000/conc.b", "10.1000/conc.c"]
    assert r1["created"] + r2["created"] == 3
    assert r1["skipped"] + r2["skipped"] == 1


def test_612cde8_p3_web_api_linked_file_does_not_block_cloud_pdf_upload():
    """仅有本地 linked_file PDF 链接的父条目必须不被当成已有云端附件，仍能补传云端 PDF。"""
    class LinkedFileZotero:
        def __init__(self):
            self.uploaded = []

        def top(self, limit=100, start=0, **kwargs):
            if start > 0:
                return []
            return [{"key": "P_LOCAL", "data": {"key": "P_LOCAL", "itemType": "journalArticle", "DOI": "10.1000/local.1"}}]

        def items(self, limit=100, start=0, **kwargs):
            return self.top(limit=limit, start=start, **kwargs)

        def children(self, item_key, limit=100, start=0):
            if start > 0:
                return []
            if item_key == "P_LOCAL":
                return [{
                    "key": "ATT_LOCAL",
                    "data": {
                        "key": "ATT_LOCAL",
                        "itemType": "attachment",
                        "linkMode": "linked_file",
                        "contentType": "application/pdf",
                        "filename": "local.pdf",
                        "title": "local.pdf",
                    },
                }]
            if item_key == "P_URL":
                return [{
                    "key": "ATT_URL",
                    "data": {"key": "ATT_URL", "itemType": "attachment", "linkMode": "linked_url", "contentType": "application/pdf", "filename": "u.pdf"},
                }]
            if item_key == "P_CLOUD":
                return [{
                    "key": "ATT_CLOUD",
                    "data": {"key": "ATT_CLOUD", "itemType": "attachment", "linkMode": "imported_file", "contentType": "application/pdf", "filename": "c.pdf"},
                }]
            return []

        def attachment_simple(self, paths, parent_key):
            self.uploaded.append((parent_key, [Path(p).read_bytes() for p in paths]))
            return {"success": [{"key": "NEW_CLOUD_ATT"}], "failure": []}

    zot = LinkedFileZotero()
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_URL") is False
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_LOCAL") is False
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_CLOUD") is True

    rep = export_to_zotero.export_papers_to_zotero(
        [{"title": "Local Linked Paper", "doi": "10.1000/local.1", "pdf_url": "https://example.org/p.pdf"}],
        zot,
        download_pdf_fn=lambda p: (b"%PDF-1.4\n%fake\n", "cloud.pdf"),
        sleep_seconds=0.0,
    )
    assert rep["skipped"] == 1
    assert rep["created"] == 0
    assert rep["attachment_linked_local_only"] == 1
    assert rep["attachment_succeeded"] == 1
    assert len(zot.uploaded) == 1 and zot.uploaded[0][0] == "P_LOCAL"
