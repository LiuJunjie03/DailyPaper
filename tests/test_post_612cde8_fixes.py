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
    assert check_step["run"] == "bash scripts/check_site_head.sh"
    script = ROOT / "scripts/check_site_head.sh"
    run_script = script.read_text(encoding="utf-8")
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
        output = tmp_path / "output"
        output.write_text("")
        subprocess.run(["git", "switch", "--detach", cur_sha], cwd=repo, check=True, capture_output=True)
        try:
            subprocess.run(["bash", str(script)], cwd=repo, check=True,
                           env=dict(os.environ, GITHUB_OUTPUT=str(output), DEPLOY_SOURCE_SHA=cur_sha))
        finally:
            subprocess.run(["git", "switch", "main"], cwd=repo, check=True, capture_output=True)
        result = output.read_text().strip()
        assert result in ("superseded=false", "superseded=true")
        return result == "superseded=true"

    assert _is_superseded(sha_a) is False, "README-only commit must NOT supersede commit A's deploy"

    # Commit C: modifies data/ (inside trigger paths) -> now A IS superseded
    (repo / "data" / "2026-12.json").write_text('[{"id":"x"}]\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "commit", "-am", "data: add paper"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "push", "origin", "main"], check=True, capture_output=True)
    assert _is_superseded(sha_a) is True

    # Re-running a commit that has fallen out of main history must not roll Pages back.
    (repo / "scripts" / "app.py").write_text("unpublished\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "unpublished branch"], cwd=repo, check=True, capture_output=True)
    detached = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    assert _is_superseded(detached) is True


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


def test_f9a2db1_head_prefetch_has_timeout_and_abort(tmp_path):
    """<head> 默认月预取内联脚本必须包含 AbortController、15000ms 超时与 abort 句柄。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "2026-12.json").write_text(
        json.dumps([
            {
                "id": "2612.00001",
                "title": "Prefetch Timeout Test",
                "abstract": "PINN flow",
                "authors": ["A"],
                "published": "2026-12-01",
                "first_seen": "2026-12-01",
                "source": "arxiv",
                "tags": ["流体力学", "流体力学 / 智能CFD"],
            }
        ]),
        encoding="utf-8",
    )
    (data_dir / "index.json").write_text(
        json.dumps([{
            "month": "2026-12", "count": 1, "published_count": 0, "preprint_count": 1, "unknown_count": 0, "early_access_count": 0,
        }]),
        encoding="utf-8",
    )
    out_dir = tmp_path / "docs"
    HTMLGenerator(data_dir=str(data_dir), output_dir=str(out_dir)).run()
    html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert "window.__INITIAL_LITE_PREFETCH__" in html
    assert "AbortController" in html
    assert "15000" in html
    assert "fromCache" in html
    assert "abort:" in html


def test_f9a2db1_web_api_remote_runners_without_shared_lock_no_duplicates(tmp_path):
    """隔离本地锁目录（模拟两个独立云端 runner）写入同一 Zotero 文库：无论 412 乐观锁还是建后 delete_item 对账，均无重复父项。"""
    import threading

    class PreconditionFailedError(Exception):
        status_code = 412

    class SharedRemoteZotero:
        def __init__(self, *, support_412: bool, support_delete: bool):
            self._guard = threading.Lock()
            self.support_412 = support_412
            self.support_delete = support_delete
            self.version = 10
            self.seq = 0
            self.att_seq = 0
            self.precondition_412_hits = 0
            self.delete_calls = 0
            self.items_list = []
            self.attachments = {}

        def last_modified_version(self):
            with self._guard:
                return self.version

        def top(self, limit=100, start=0, **kwargs):
            with self._guard:
                return [json.loads(json.dumps(x)) for x in self.items_list[start:start + limit]]

        def items(self, limit=100, start=0, **kwargs):
            return self.top(limit=limit, start=start)

        def children(self, key, limit=100, start=0):
            with self._guard:
                return [json.loads(json.dumps(x)) for x in self.attachments.get(key, [])[start:start + limit]]

        def create_items(self, payload, last_modified=None):
            with self._guard:
                if self.support_412 and last_modified is not None and int(last_modified) != self.version:
                    self.precondition_412_hits += 1
                    raise PreconditionFailedError("412 Precondition Failed")
                self.seq += 1
                self.version += 1
                key = f"REMOTE_{self.seq:03d}"
                stored = {
                    "key": key,
                    "version": self.version,
                    "data": {
                        "key": key,
                        "version": self.version,
                        "dateAdded": f"2026-12-12T00:00:{self.seq:02d}Z",
                        **payload[0],
                    },
                }
                self.items_list.append(stored)
                self.attachments.setdefault(key, [])
                return {"successful": {"0": stored}, "failed": {}, "unchanged": {}}

        def delete_item(self, item):
            self.delete_calls += 1
            if not self.support_delete:
                raise RuntimeError("delete forbidden")
            key = item.get("key") or (item.get("data") or {}).get("key")
            with self._guard:
                for idx, it in enumerate(self.items_list):
                    if it["key"] == key:
                        self.items_list.pop(idx)
                        self.attachments.pop(key, None)
                        self.version += 1
                        return {"deleted": key}
                for parent_key, children_list in self.attachments.items():
                    for idx, att in enumerate(children_list):
                        if att["key"] == key:
                            children_list.pop(idx)
                            self.version += 1
                            return {"deleted": key}
                err = RuntimeError("404 Not Found")
                err.status_code = 404
                raise err

        def attachment_simple(self, paths, parent_key):
            with self._guard:
                self.att_seq += 1
                self.version += 1
                att_key = f"ATT_{parent_key}_{self.att_seq:03d}"
                stored_att = {
                    "key": att_key,
                    "version": self.version,
                    "data": {
                        "key": att_key,
                        "itemType": "attachment",
                        "linkMode": "imported_file",
                        "contentType": "application/pdf",
                        "filename": Path(paths[0]).name,
                        "dateAdded": f"2026-12-12T00:01:{self.att_seq:02d}Z",
                        "bytes": Path(paths[0]).read_bytes().decode("latin1"),
                    },
                }
                self.attachments.setdefault(parent_key, []).append(stored_att)
                return {"success": [json.loads(json.dumps(stored_att))], "failure": []}

    pa = {"title": "Paper A", "doi": "10.1000/rem.a", "pdf_url": "https://example.org/a.pdf"}
    pb = {"title": "Paper B", "doi": "10.1000/rem.b", "pdf_url": "https://example.org/b.pdf"}
    pc = {"title": "Paper C", "doi": "10.1000/rem.c", "pdf_url": "https://example.org/c.pdf"}

    for support_412, support_delete in [(True, True), (False, True)]:
        remote = SharedRemoteZotero(support_412=support_412, support_delete=support_delete)
        # 预置两段并发竞态：1) ZoteroDedupIndex 首轮空库并发；2) Paper B 附件下载窗口并发
        orig_iter = export_to_zotero._iter_all_zotero_top_items
        barrier = threading.Barrier(2)
        att_barrier = threading.Barrier(2)

        def synced_top_iter(zot, **kwargs):
            entries = list(orig_iter(zot, **kwargs))
            if not entries:
                try:
                    barrier.wait(timeout=2.0)
                except threading.BrokenBarrierError:
                    pass
            return entries

        def raced_download(p):
            if p["doi"] == pb["doi"]:
                try:
                    att_barrier.wait(timeout=2.0)
                except threading.BrokenBarrierError:
                    pass
            return (f"%PDF-{p['doi']}".encode("utf-8"), f"{p['title']}.pdf")

        results = [None, None]
        lock1 = tmp_path / f"lock1_{support_412}"
        lock2 = tmp_path / f"lock2_{support_412}"

        old_iter = export_to_zotero._iter_all_zotero_top_items
        export_to_zotero._iter_all_zotero_top_items = synced_top_iter
        try:
            def worker(idx, batch, lock_file):
                results[idx] = export_to_zotero.export_papers_to_zotero(
                    batch,
                    remote,
                    download_pdf_fn=raced_download,
                    sleep_seconds=0.0,
                    lock_path=lock_file,
                )

            t1 = threading.Thread(target=worker, args=(0, [pb, pa], lock1))
            t2 = threading.Thread(target=worker, args=(1, [pb, pc], lock2))
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)
        finally:
            export_to_zotero._iter_all_zotero_top_items = old_iter

        assert results[0] and results[1]
        assert len(remote.items_list) == 3
        by_doi = {it["data"]["DOI"]: it["key"] for it in remote.items_list}
        assert sorted(by_doi) == ["10.1000/rem.a", "10.1000/rem.b", "10.1000/rem.c"]
        assert results[0]["created"] + results[1]["created"] == 3
        assert results[0]["failed"] == 0 and results[1]["failed"] == 0
        assert results[0]["duplicate_conflicts"] == 0 and results[1]["duplicate_conflicts"] == 0
        assert results[0]["attachment_failed"] == 0 and results[1]["attachment_failed"] == 0
        assert results[0]["attachment_succeeded"] + results[1]["attachment_succeeded"] == 3
        if support_412:
            assert remote.precondition_412_hits >= 1
        # A, B, C 每个父项必须严格只有 1 份云端 PDF 且字节逐篇匹配
        for doi_key, pkey in by_doi.items():
            atts = remote.attachments.get(pkey, [])
            assert len(atts) == 1, f"{doi_key} ({pkey}) expected 1 attachment, got {len(atts)}"
            assert atts[0]["data"]["bytes"] == f"%PDF-{doi_key}"
        assert sum(len(v) for v in remote.attachments.values()) == 3

    # 无 412 且删除失败时，不能静默报成功
    unreconciled = SharedRemoteZotero(support_412=False, support_delete=False)
    unreconciled.items_list.append({"key": "PRE_B", "data": {"key": "PRE_B", "DOI": "10.1000/rem.b", "dateAdded": "2026-12-12T00:00:00Z"}})
    # _reconcile_post_create directly detects remaining > 1
    dedup = export_to_zotero.ZoteroDedupIndex(unreconciled)
    unreconciled.create_items([export_to_zotero.paper_to_zotero_item(pb)])
    outcome, _, msg = export_to_zotero._reconcile_post_create(
        unreconciled, pb, "REMOTE_001", None, {}, None, dedup
    )
    assert outcome == "conflict"
    assert "重复父条目" in msg


def test_f9a2db1_html_snapshot_named_pdf_does_not_block_real_pdf_upload():
    """imported_url 的 HTML 网页快照即使 title 为 paper.pdf，也不得阻挡真 PDF 补传。"""
    class SnapshotZotero:
        def __init__(self):
            self.uploaded = []

        def top(self, limit=100, start=0, **kwargs):
            if start > 0:
                return []
            return [{"key": "P_SNAP", "data": {"key": "P_SNAP", "itemType": "journalArticle", "DOI": "10.1000/snap.1"}}]

        def items(self, limit=100, start=0, **kwargs):
            return self.top(limit=limit, start=start, **kwargs)

        def children(self, item_key, limit=100, start=0):
            if start > 0:
                return []
            if item_key == "P_SNAP":
                return [{
                    "key": "ATT_SNAP",
                    "data": {
                        "key": "ATT_SNAP",
                        "itemType": "attachment",
                        "linkMode": "imported_url",
                        "contentType": "text/html",
                        "filename": "snapshot.html",
                        "title": "paper.pdf",
                    },
                }]
            if item_key == "P_HTML_NO_FNAME":
                return [{
                    "key": "ATT_HTML2",
                    "data": {
                        "key": "ATT_HTML2",
                        "itemType": "attachment",
                        "linkMode": "imported_url",
                        "contentType": "text/html",
                        "filename": "",
                        "title": "paper.pdf",
                    },
                }]
            if item_key == "P_OCTET":
                return [{
                    "key": "ATT_OCT",
                    "data": {
                        "key": "ATT_OCT",
                        "itemType": "attachment",
                        "linkMode": "imported_file",
                        "contentType": "application/octet-stream",
                        "filename": "",
                        "title": "paper.pdf",
                    },
                }]
            return []

        def attachment_simple(self, paths, parent_key):
            self.uploaded.append((parent_key, [Path(p).read_bytes() for p in paths]))
            return {"success": [{"key": "REAL_PDF_ATT"}], "failure": []}

    zot = SnapshotZotero()
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_SNAP") is False
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_HTML_NO_FNAME") is False
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_OCTET") is True

    rep = export_to_zotero.export_papers_to_zotero(
        [{"title": "Snapshot Paper", "doi": "10.1000/snap.1", "pdf_url": "https://example.org/snap.pdf"}],
        zot,
        download_pdf_fn=lambda p: (b"%PDF-1.4\n%real\n", "snap.pdf"),
        sleep_seconds=0.0,
    )
    assert rep["skipped"] == 1
    assert rep["attachment_already_present"] == 0
    assert rep["attachment_succeeded"] == 1
    assert len(zot.uploaded) == 1 and zot.uploaded[0][0] == "P_SNAP"


def test_386c721_p1_reconcile_never_deletes_foreign_parent_with_notes():
    """创建后对账绝不得删除任何非本轮创建的父条目（如带用户笔记的 USEREDIT），也绝不删除已有子内容的条目。"""
    class MultiParentZot:
        def __init__(self, with_ours_child: bool = False):
            self.deleted_keys = []
            self.items_list = [
                {
                    "key": "ORIGINAL",
                    "data": {"key": "ORIGINAL", "itemType": "journalArticle", "DOI": "10.1000/notes.1", "dateAdded": "2026-12-01T00:00:00Z"},
                },
                {
                    "key": "USEREDIT",
                    "data": {"key": "USEREDIT", "itemType": "journalArticle", "DOI": "10.1000/notes.1", "dateAdded": "2026-12-05T00:00:00Z"},
                },
                {
                    "key": "OURS",
                    "data": {"key": "OURS", "itemType": "journalArticle", "DOI": "10.1000/notes.1", "dateAdded": "2026-12-12T00:00:00Z"},
                },
            ]
            self.children_map = {
                "ORIGINAL": [],
                "USEREDIT": [{"key": "NOTE_1", "data": {"key": "NOTE_1", "itemType": "note", "note": "<p>important</p>"}}],
                "OURS": (
                    [{"key": "NOTE_OURS", "data": {"key": "NOTE_OURS", "itemType": "note", "note": "<p>keep</p>"}}]
                    if with_ours_child else []
                ),
            }

        def top(self, limit=100, start=0, **kwargs):
            return [json.loads(json.dumps(x)) for x in self.items_list[start:start + limit]]

        def children(self, key, limit=100, start=0):
            return [json.loads(json.dumps(x)) for x in self.children_map.get(key, [])[start:start + limit]]

        def delete_item(self, item):
            k = item.get("key") or (item.get("data") or {}).get("key")
            self.deleted_keys.append(k)
            self.items_list = [x for x in self.items_list if x["key"] != k]
            return {"deleted": k}

    paper = {"title": "Notes Guard", "doi": "10.1000/notes.1"}

    # 场景 1：OURS 无子内容，允许撤回 OURS，但绝不允许碰 USEREDIT 与 ORIGINAL，且因 USEREDIT 留存而返回 conflict
    z1 = MultiParentZot(with_ours_child=False)
    idx1 = export_to_zotero.ZoteroDedupIndex(z1)
    outcome1, canonical1, _ = export_to_zotero._reconcile_post_create(z1, paper, "OURS", None, {}, None, idx1)
    assert outcome1 == "conflict"
    assert canonical1["key"] == "ORIGINAL"
    assert z1.deleted_keys == ["OURS"]
    assert {x["key"] for x in z1.items_list} == {"ORIGINAL", "USEREDIT"}
    assert len(z1.children_map["USEREDIT"]) == 1

    # 场景 2：OURS 自己已有笔记，连 OURS 也不删
    z2 = MultiParentZot(with_ours_child=True)
    idx2 = export_to_zotero.ZoteroDedupIndex(z2)
    outcome2, _, _ = export_to_zotero._reconcile_post_create(z2, paper, "OURS", None, {}, None, idx2)
    assert outcome2 == "conflict"
    assert z2.deleted_keys == []
    assert {x["key"] for x in z2.items_list} == {"ORIGINAL", "USEREDIT", "OURS"}


def test_386c721_p3_batch_create_skips_full_scan_with_precondition():
    """1,000 条已有文献环境下批量导入 20 篇新论文且版本前置条件按 +1 推进时，仅初始建索引遍历一次全库（11 次 top()）。"""
    class LargeZotero:
        def __init__(self):
            self.version = 100
            self.top_calls = 0
            self.items_list = [
                {
                    "key": f"OLD_{i:04d}",
                    "version": i + 1,
                    "data": {"key": f"OLD_{i:04d}", "itemType": "journalArticle", "DOI": f"10.1000/old.{i}"},
                }
                for i in range(1000)
            ]

        def last_modified_version(self):
            return self.version

        def top(self, limit=100, start=0, **kwargs):
            self.top_calls += 1
            return [json.loads(json.dumps(x)) for x in self.items_list[start:start + limit]]

        def items(self, limit=100, start=0, **kwargs):
            return self.top(limit=limit, start=start)

        def create_items(self, payload, last_modified=None):
            assert int(last_modified) == self.version
            self.version += 1
            key = f"NEW_{self.version}"
            stored = {
                "key": key,
                "version": self.version,
                "data": {"key": key, "version": self.version, **payload[0]},
            }
            self.items_list.append(stored)
            return {"successful": {"0": stored}, "failed": {}, "unchanged": {}}

    zot = LargeZotero()
    new_papers = [
        {"title": f"New Paper {i}", "doi": f"10.1000/new.{i}", "authors": ["Author"]}
        for i in range(20)
    ]
    rep = export_to_zotero.export_papers_to_zotero(new_papers, zot, no_pdf=True, sleep_seconds=0.0)
    assert rep["created"] == 20
    assert rep["failed"] == 0
    assert zot.top_calls == 11  # 1000 条记录按每页 100 条仅需 11 次初始分页，建后零全库扫描


def test_386c721_p3_extensionless_pdf_filename_recognized():
    """imported_url 携带 application/pdf 且 filename 无扩展名（如 download）时必须判为已有云端 PDF，不重复补传。"""
    class ExtlessZot:
        def __init__(self):
            self.uploaded = []

        def top(self, limit=100, start=0, **kwargs):
            if start > 0:
                return []
            return [{"key": "P_DL", "data": {"key": "P_DL", "itemType": "journalArticle", "DOI": "10.1000/extless.1"}}]

        def items(self, limit=100, start=0, **kwargs):
            return self.top(limit=limit, start=start)

        def children(self, key, limit=100, start=0):
            if start > 0:
                return []
            if key == "P_DL":
                return [{
                    "key": "ATT_DL",
                    "data": {
                        "key": "ATT_DL",
                        "itemType": "attachment",
                        "linkMode": "imported_url",
                        "contentType": "application/pdf",
                        "filename": "download",
                        "title": "Full Text",
                    },
                }]
            if key == "P_BAD_HTML":
                return [{
                    "key": "ATT_BAD",
                    "data": {
                        "key": "ATT_BAD",
                        "itemType": "attachment",
                        "linkMode": "imported_url",
                        "contentType": "application/pdf",
                        "filename": "snapshot.html",
                        "title": "paper.pdf",
                    },
                }]
            return []

        def attachment_simple(self, paths, parent_key):
            self.uploaded.append(parent_key)
            return {"success": [{"key": "DUP_SHOULD_NOT_UPLOAD"}], "failure": []}

    zot = ExtlessZot()
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_DL") is True
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_BAD_HTML") is False

    rep = export_to_zotero.export_papers_to_zotero(
        [{"title": "Extless PDF", "doi": "10.1000/extless.1", "pdf_url": "https://example.org/extless.pdf"}],
        zot,
        download_pdf_fn=lambda p: (b"%PDF-1.4\n", "dl.pdf"),
        sleep_seconds=0.0,
    )
    assert rep["skipped"] == 1
    assert rep["attachment_already_present"] == 1
    assert rep["attachment_succeeded"] == 0
    assert zot.uploaded == []


def test_9ea42c2_p2_interleaved_ab_bc_attachment_upload_no_dup_b(tmp_path):
    """[A,B] 与 [B,C] 交错并发：Runner1 上传 A 附件期间 Runner2 完成 B/C，Runner1 不得拿着新版本号+旧索引重造 B。"""
    import threading

    class PreconditionFailedError(Exception):
        status_code = 412

    class InterleavedRemoteZot:
        def __init__(self):
            self._guard = threading.Lock()
            self.version = 10
            self.seq = 0
            self.att_seq = 0
            self.items_list = []
            self.attachments = {}

        def last_modified_version(self):
            with self._guard:
                return self.version

        def top(self, limit=100, start=0, **kwargs):
            with self._guard:
                return [json.loads(json.dumps(x)) for x in self.items_list[start:start + limit]]

        def items(self, limit=100, start=0, **kwargs):
            return self.top(limit=limit, start=start)

        def children(self, key, limit=100, start=0):
            with self._guard:
                return [json.loads(json.dumps(x)) for x in self.attachments.get(key, [])[start:start + limit]]

        def create_items(self, payload, last_modified=None):
            with self._guard:
                if last_modified is not None and int(last_modified) != self.version:
                    raise PreconditionFailedError("412 Precondition Failed")
                self.seq += 1
                self.version += 1
                key = f"INT_{self.seq:03d}"
                stored = {
                    "key": key,
                    "version": self.version,
                    "data": {
                        "key": key,
                        "version": self.version,
                        "dateAdded": f"2026-12-12T01:00:{self.seq:02d}Z",
                        **payload[0],
                    },
                }
                self.items_list.append(stored)
                self.attachments.setdefault(key, [])
                return {"successful": {"0": stored}, "failed": {}, "unchanged": {}}

        def attachment_simple(self, paths, parent_key):
            with self._guard:
                self.att_seq += 1
                self.version += 1
                att_key = f"IATT_{parent_key}_{self.att_seq:03d}"
                stored = {
                    "key": att_key,
                    "version": self.version,
                    "data": {
                        "key": att_key,
                        "itemType": "attachment",
                        "linkMode": "imported_file",
                        "contentType": "application/pdf",
                        "filename": Path(paths[0]).name,
                        "md5": f"md5-{self.att_seq}",
                        "dateAdded": f"2026-12-12T01:01:{self.att_seq:02d}Z",
                        "bytes": Path(paths[0]).read_bytes().decode("latin1"),
                    },
                }
                self.attachments.setdefault(parent_key, []).append(stored)
                return {"success": [json.loads(json.dumps(stored))], "failure": []}

    pa = {"title": "Paper A", "doi": "10.1000/int.a", "pdf_url": "https://example.org/a.pdf"}
    pb = {"title": "Paper B", "doi": "10.1000/int.b", "pdf_url": "https://example.org/b.pdf"}
    pc = {"title": "Paper C", "doi": "10.1000/int.c", "pdf_url": "https://example.org/c.pdf"}

    remote = InterleavedRemoteZot()
    runner1_in_a_download = threading.Event()
    runner2_done = threading.Event()

    def dl_r1(p):
        if p["doi"] == pa["doi"]:
            runner1_in_a_download.set()
            assert runner2_done.wait(timeout=5.0)
        return (f"%PDF-{p['doi']}".encode("utf-8"), f"{p['title']}.pdf")

    def dl_r2(p):
        return (f"%PDF-{p['doi']}".encode("utf-8"), f"{p['title']}.pdf")

    results = [None, None]

    def run1():
        results[0] = export_to_zotero.export_papers_to_zotero(
            [pa, pb], remote, download_pdf_fn=dl_r1, sleep_seconds=0.0, lock_path=tmp_path / "l1"
        )

    def run2():
        assert runner1_in_a_download.wait(timeout=5.0)
        results[1] = export_to_zotero.export_papers_to_zotero(
            [pb, pc], remote, download_pdf_fn=dl_r2, sleep_seconds=0.0, lock_path=tmp_path / "l2"
        )
        runner2_done.set()

    t1 = threading.Thread(target=run1)
    t2 = threading.Thread(target=run2)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert results[0] and results[1]
    assert len(remote.items_list) == 3
    by_doi = {it["data"]["DOI"]: it["key"] for it in remote.items_list}
    assert sorted(by_doi) == ["10.1000/int.a", "10.1000/int.b", "10.1000/int.c"]
    assert results[0]["created"] + results[1]["created"] == 3
    assert results[0]["failed"] == 0 and results[1]["failed"] == 0
    assert results[0]["duplicate_conflicts"] == 0 and results[1]["duplicate_conflicts"] == 0
    assert results[0]["attachment_succeeded"] + results[1]["attachment_succeeded"] == 3
    for doi_key, pkey in by_doi.items():
        atts = remote.attachments.get(pkey, [])
        assert len(atts) == 1
        assert atts[0]["data"]["bytes"] == f"%PDF-{doi_key}"


def test_9ea42c2_p2_incomplete_attachment_503_recovers_file_bytes_on_retry(monkeypatch):
    """首次附件元数据建好但 /file 返回 503 后，二次重试必须识别缺文件并恢复上传到原附件且可取回真实字节。"""
    import hashlib
    from urllib.parse import parse_qs
    import httpx
    from pyzotero import zotero

    state = {
        "version": 1,
        "seq": 0,
        "fail_auth_503": True,
        "file_post_calls": 0,
        "parents": [],
        "children": {},
        "staged": {},
        "files": {},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/items/new":
            return httpx.Response(200, json={
                "itemType": "attachment",
                "linkMode": "imported_file",
                "title": "",
                "filename": "",
                "contentType": "",
            })
        if request.method == "GET" and path == "/users/12345/items":
            return httpx.Response(
                200,
                json=state["parents"],
                headers={"Last-Modified-Version": str(state["version"])},
            )
        if request.method == "GET" and path == "/users/12345/items/top":
            return httpx.Response(
                200,
                json=state["parents"],
                headers={"Last-Modified-Version": str(state["version"])},
            )
        if request.method == "GET" and path.startswith("/users/12345/items/") and path.endswith("/children"):
            pkey = path.split("/")[-2]
            return httpx.Response(
                200,
                json=state["children"].get(pkey, []),
                headers={"Last-Modified-Version": str(state["version"])},
            )
        if request.method == "GET" and path.startswith("/users/12345/items/") and path.endswith("/file"):
            att_key = path.split("/")[-2]
            blob = state["files"].get(att_key)
            if blob is None:
                return httpx.Response(404, text="File not found")
            return httpx.Response(200, content=blob, headers={"Content-Type": "application/pdf"})
        if request.method == "POST" and path == "/users/12345/items":
            req_lmv = request.headers.get("If-Unmodified-Since-Version")
            if req_lmv is not None and int(req_lmv) != state["version"]:
                return httpx.Response(412, text="Precondition Failed")
            payload = json.loads(request.content.decode("utf-8"))
            succ = {}
            succ_full = {}
            for idx, item in enumerate(payload):
                state["seq"] += 1
                state["version"] += 1
                k = f"ZREAL{state['seq']:03d}"
                entry = {
                    "key": k,
                    "version": state["version"],
                    "data": {"key": k, "version": state["version"], **item},
                }
                if item.get("itemType") == "attachment":
                    entry["data"].setdefault("md5", None)
                    entry["data"].setdefault("mtime", None)
                    parent_k = item["parentItem"]
                    state["children"].setdefault(parent_k, []).append(entry)
                else:
                    state["parents"].append(entry)
                    state["children"].setdefault(k, [])
                succ[str(idx)] = k
                succ_full[str(idx)] = entry
            return httpx.Response(
                200,
                json={"success": succ, "successful": succ_full, "unchanged": {}, "failed": {}},
                headers={"Last-Modified-Version": str(state["version"])},
            )
        if request.method == "POST" and path.startswith("/users/12345/items/") and path.endswith("/file"):
            att_key = path.split("/")[-2]
            state["file_post_calls"] += 1
            if state["fail_auth_503"]:
                return httpx.Response(503, text="Service Unavailable")
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            if form.get("params") == "1":
                up_key = f"UP_{att_key}"
                state["staged"][up_key] = (att_key, form.get("md5", ""), form.get("mtime", "1"))
                return httpx.Response(200, json={
                    "url": "https://s3.mock.zotero/upload",
                    "uploadKey": up_key,
                    "params": {"key": f"s3/{att_key}"},
                })
            if "upload" in form:
                up_key = form["upload"]
                target_att_key, md5_val, mtime_val = state["staged"].pop(up_key)
                state["version"] += 1
                for clist in state["children"].values():
                    for ch in clist:
                        if ch["key"] == target_att_key:
                            ch["version"] = state["version"]
                            ch["data"]["md5"] = md5_val
                            ch["data"]["mtime"] = int(mtime_val)
                            ch["links"] = {"enclosure": {"href": f"https://api.zotero.org/users/12345/items/{target_att_key}/file"}}
                return httpx.Response(204, headers={"Last-Modified-Version": str(state["version"])})
        raise AssertionError(f"Unexpected mock HTTP call: {request.method} {request.url}")

    real_httpx_post = httpx.post

    def fake_s3_post(url, *args, **kwargs):
        if str(url) == "https://s3.mock.zotero/upload":
            files_arg = dict(kwargs.get("files") or [])
            s3_key = files_arg["key"]
            att_key = s3_key.split("/", 1)[1]
            state["files"][att_key] = files_arg["file"]
            return httpx.Response(201, text="", request=httpx.Request("POST", str(url)))
        return real_httpx_post(url, *args, **kwargs)

    monkeypatch.setattr(httpx, "post", fake_s3_post)

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://api.zotero.org", trust_env=False
    )
    zot = zotero.Zotero("12345", "user", "test-api-key", client=client)

    expected_pdf = b"%PDF-1.4\n%recovered-real-pdf-bytes\n%%EOF\n"
    paper = {"title": "Incomplete Upload Paper", "doi": "10.1000/inc.503", "pdf_url": "https://example.org/inc.pdf"}

    # 第 1 次：父项与空附件元数据建好，但 /file 授权 503
    rep1 = export_to_zotero.export_papers_to_zotero(
        [paper], zot, download_pdf_fn=lambda p: (expected_pdf, "inc.pdf"), sleep_seconds=0.0
    )
    assert rep1["created"] == 1
    assert rep1["attachment_failed"] == 1
    assert rep1["attachment_upload_failed"] == 1
    parent_key = state["parents"][0]["key"]
    assert len(state["children"][parent_key]) == 1
    att_key = state["children"][parent_key][0]["key"]
    assert hashlib.md5(expected_pdf).hexdigest() != ""
    assert state["children"][parent_key][0]["data"]["md5"] is None

    # 第 2 次：恢复 200，不得判成已有附件，必须向原附件补传文件体
    state["fail_auth_503"] = False
    rep2 = export_to_zotero.export_papers_to_zotero(
        [paper], zot, download_pdf_fn=lambda p: (expected_pdf, "inc.pdf"), sleep_seconds=0.0
    )
    assert rep2["skipped"] == 1
    assert rep2["attachment_already_present"] == 0
    assert rep2["attachment_succeeded"] == 1
    assert rep2["attachment_failed"] == 0
    assert len(state["children"][parent_key]) == 1
    assert zot.file(att_key) == expected_pdf

    # 第 3 次：已有完整文件，跳过且不重复调用 /file POST
    calls_after_recovery = state["file_post_calls"]
    rep3 = export_to_zotero.export_papers_to_zotero(
        [paper], zot, download_pdf_fn=lambda p: (expected_pdf, "inc.pdf"), sleep_seconds=0.0
    )
    assert rep3["attachment_already_present"] == 1
    assert rep3["attachment_succeeded"] == 0
    assert state["file_post_calls"] == calls_after_recovery


def test_9ea42c2_p2_attachment_reconcile_preserves_pdf_with_annotation():
    """重复 PDF 附件自身带有批注等子条目时，附件对账必须保留它并报 conflict，绝不误删批注。"""
    class AnnotatedAttZot:
        def __init__(self):
            self.deleted_keys = []
            self.children_map = {
                "P1": [
                    {
                        "key": "ATT_FIRST",
                        "data": {
                            "key": "ATT_FIRST",
                            "itemType": "attachment",
                            "linkMode": "imported_file",
                            "contentType": "application/pdf",
                            "filename": "p.pdf",
                            "md5": "abc",
                            "dateAdded": "2026-12-12T00:00:01Z",
                        },
                    },
                    {
                        "key": "ATT_OURS",
                        "data": {
                            "key": "ATT_OURS",
                            "itemType": "attachment",
                            "linkMode": "imported_file",
                            "contentType": "application/pdf",
                            "filename": "p.pdf",
                            "md5": "abc",
                            "dateAdded": "2026-12-12T00:00:02Z",
                        },
                    },
                ],
                "ATT_FIRST": [],
                "ATT_OURS": [
                    {
                        "key": "ANNO_1",
                        "data": {
                            "key": "ANNO_1",
                            "itemType": "annotation",
                            "annotationType": "highlight",
                            "annotationText": "key equation",
                        },
                    }
                ],
            }

        def children(self, key, limit=100, start=0):
            return [json.loads(json.dumps(x)) for x in self.children_map.get(key, [])[start:start + limit]]

        def delete_item(self, item):
            k = item.get("key") or (item.get("data") or {}).get("key")
            self.deleted_keys.append(k)
            return {"deleted": k}

    zot = AnnotatedAttZot()
    outcome, msg = export_to_zotero._reconcile_post_attachment_upload(zot, "P1", ["ATT_OURS"])
    assert outcome == "conflict"
    assert "多份云端 PDF 附件" in msg
    assert zot.deleted_keys == []
    assert len(zot.children_map["ATT_OURS"]) == 1
