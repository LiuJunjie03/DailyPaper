"""Zotero Web API 导出。验证远端最后留下的条目、文件和请求数。"""
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import export_to_zotero as web


PAPER = {"title": "Main study", "doi": "10.5555/study", "pdf_url": "https://example.org/main.pdf"}
BODY = b"%PDF-1.4\nMAIN ARTICLE\n%%EOF"
DIGEST = hashlib.md5(BODY).hexdigest()


def attachment(key, md5=None, filename="main.pdf"):
    return {"key": key, "data": {
        "parentItem": "P", "itemType": "attachment", "linkMode": "imported_file",
        "filename": filename, "contentType": "application/pdf", "md5": md5,
    }}


class Library:
    def __init__(self, *children):
        self.kids = list(children)
        self.files = {}
        self.deleted_keys = []
        self.fail = False
        self.concurrent = False

    def top(self, **kwargs):
        return [{"key": "P", "data": {"DOI": PAPER["doi"]}}]

    def children(self, key, **kwargs):
        return self.kids if key == "P" else []

    def upload_attachments(self, payload, parentid, basedir):
        assert parentid == "P"
        data = payload[0]
        if "key" not in data:
            data = dict(data, key="NEW", parentItem=parentid, md5=None)
            self.kids.append({"key": "NEW", "data": data})
        if self.fail:
            raise RuntimeError("503")
        key = data["key"]
        self.files[key] = (Path(basedir) / data["filename"]).read_bytes()
        next(a for a in self.kids if a["key"] == key)["data"]["md5"] = DIGEST
        if self.concurrent:
            self.kids.append(attachment("EARLIER", DIGEST))
        return {"success": [{"key": key}]}

    def delete_item(self, entry):
        self.deleted_keys.append(entry["key"])
        self.kids.remove(entry)

    def run(self):
        return web.export_papers_to_zotero(
            [PAPER], self, sleep_seconds=0, download_pdf_fn=lambda p: (BODY, "main.pdf")
        )


@pytest.mark.parametrize("filename", ["supplement.pdf", "main.pdf"])
def test_unrelated_empty_attachment_is_never_a_resume_target(filename):
    foreign = attachment("USER", filename=filename)
    lib = Library(foreign)
    assert lib.run()["attachment_succeeded"] == 1
    assert lib.files == {"NEW": BODY}
    assert foreign == attachment("USER", filename=filename)
    assert not lib.deleted_keys


def test_resumed_attachment_cannot_be_rolled_back_even_after_success():
    lib = Library()
    lib.fail = True
    assert lib.run()["attachment_failed"] == 1
    assert len(lib.kids) == 1
    lib.fail, lib.concurrent = False, True
    result = lib.run()
    assert len(lib.kids) == 2 and lib.files == {"NEW": BODY}
    assert lib.deleted_keys == []
    assert result["duplicate_conflicts"] == 1
    assert lib.run()["duplicate_conflicts"] == 1
    assert not web._extract_uploaded_attachment_keys({"unchanged": [{"key": "OLD"}]})


def test_conflict_only_for_identical_pdfs_and_never_delete_distinct_content():
    lib = Library(attachment("A", DIGEST), attachment("B", DIGEST))
    report = lib.run()
    assert report["duplicate_conflicts"] == report["attachment_failed"] == 1
    assert not report["attachment_already_present"]
    lib.kids[0]["data"]["md5"] = hashlib.md5(b"supplement").hexdigest()
    assert lib.run()["duplicate_conflicts"] == 0
    web._reconcile_post_attachment_upload(lib, "P", ["B"])
    assert not lib.deleted_keys


def test_mtime_is_not_file_evidence_and_key_digits_are_not_http_status():
    child = attachment("ABC404XY")
    del child["data"]["md5"]
    child["data"]["mtime"] = 123456
    lib = Library(child)
    lib.file = lambda key: b""
    assert not web._attachment_has_stored_file(lib, child)
    lib.file = lambda key: BODY
    assert web._attachment_has_stored_file(lib, child)
    err = RuntimeError("Code: 503 URL /items/ABC404XY/file?since=412")
    err.response = SimpleNamespace(status_code=503)
    assert not web._is_not_found_error(err)
    assert not web._is_precondition_failed(err)
    assert not web._is_not_found_error(RuntimeError("Code: 503 URL /items/ABC404XY/file"))
    assert web._is_not_found_error(RuntimeError("404 Not Found"))
    assert web._is_precondition_failed(RuntimeError("412 Precondition Failed"))


def test_formal_doi_conflict_beats_shared_arxiv_in_index_and_reconciliation():
    def row(key, doi):
        return {"key": key, "data": {"DOI": doi, "archiveID": "2601.12345v1"}}
    other, preprint = row("OTHER", "10.5555/other"), row("PRE", "10.48550/arXiv.2601.12345")
    target = dict(PAPER, arxiv_id="2601.12345")
    rows = [other]
    lib = SimpleNamespace(top=lambda **kw: rows)
    assert web.ZoteroDedupIndex(lib).find(target) is None
    assert not web._find_all_matching_items(lib, target)
    rows.append(preprint)
    assert web.ZoteroDedupIndex(lib).find(target) == preprint
    assert web._find_all_matching_items(lib, target) == [preprint]
    rows.append(row("MAIN", PAPER["doi"]))
    assert web.ZoteroDedupIndex(lib).find(target)["key"] == "MAIN"


def test_collection_created_by_other_runner_between_listing_and_create():
    class Remote:
        def __init__(self):
            self.rows = []
        def last_modified_version(self):
            return 10 + len(self.rows)
        def all_collections(self):
            return self.rows[:]
        def create_collections(self, rows, last_modified=None):
            self.rows.append({"key": "OTHER", "data": rows[0]})
            if last_modified == 10:
                raise RuntimeError("412 Precondition Failed")
            self.rows.append({"key": "EXTRA", "data": rows[0]})
            return {"key": "EXTRA"}

    lib = Remote()
    assert web.ensure_collection(lib, "Shared", "FOLDER") == "OTHER"
    assert len(lib.rows) == 1


class VersionedLibrary:
    def __init__(self):
        self.version = 100
        self.rows = [{"key": str(i), "version": 1, "data": {"DOI": f"10.5555/old{i}"}} for i in range(1000)]
        self.full_pages = self.delta_pages = self.conflicts = 0
        self.remote_insert = False

    def last_modified_version(self):
        return self.version

    def top(self, limit, start, since=None, **kwargs):
        if since is None:
            self.full_pages += 1
        else:
            self.delta_pages += 1
        return [r for r in self.rows if r["version"] > (since or 0)][start:start + limit]

    def deleted(self, since):
        return {"items": []}

    def create_items(self, items, last_modified=None):
        if self.version != last_modified:
            self.conflicts += 1
            raise RuntimeError("412")
        self.version += 1
        self.rows.append({"key": str(len(self.rows)), "data": items[0], "version": self.version})
        return {"successful": {"0": self.rows[-1]}}

    def attachment_simple(self, files, key):
        self.version += 1
        if self.remote_insert:
            self.remote_insert = False
            self.create_items([{"DOI": "10.5555/new1"}], self.version)
        return {"success": [{"key": f"ATT{key}"}]}


@pytest.mark.parametrize("concurrent", [False, True])
def test_pdf_batch_refreshes_changes_only_and_keeps_concurrent_parent(concurrent):
    lib = VersionedLibrary()
    lib.remote_insert = concurrent
    papers = [dict(PAPER, doi=f"10.5555/new{i}") for i in range(20)]
    report = web.export_papers_to_zotero(
        papers, lib, sleep_seconds=0, download_pdf_fn=lambda p: (BODY, "main.pdf")
    )
    assert report["created"] == 20 - int(concurrent)
    assert report["attachment_succeeded"] == 20
    assert len(lib.rows) == 1020
    assert (lib.full_pages, lib.delta_pages, lib.conflicts) == (11, 19, 0)


def test_failed_refresh_does_not_leave_a_partial_index():
    lib = VersionedLibrary()
    index = web.ZoteroDedupIndex(lib)
    lib.version += 1
    def broken(**kwargs):
        raise RuntimeError("503")
    lib.top = broken
    with pytest.raises(RuntimeError):
        index.refresh(lib)
    assert index.library_version == 100
    assert index.find({"doi": "10.5555/old999"})["key"] == "999"


def test_missing_digest_requires_byte_evidence_or_a_visible_conflict():
    a, b = attachment("A"), attachment("B")
    for entry in (a, b):
        entry["links"] = {"enclosure": {"href": "https://example.org/file"}}
    lib = Library(a, b)
    assert lib.run()["duplicate_conflicts"] == 1
    assert web._reconcile_post_attachment_upload(lib, "P", ["B"])[0] == "conflict"
    assert lib.deleted_keys == []
    lib.file = lambda key: BODY
    assert web._reconcile_post_attachment_upload(lib, "P", ["B"])[0] == "deduplicated"
    assert lib.deleted_keys == ["B"]


def test_delta_updates_changed_and_deleted_dois():
    lib = VersionedLibrary()
    index = web.ZoteroDedupIndex(lib)
    lib.version += 1
    lib.rows[0] = {"key": "0", "version": lib.version, "data": {"DOI": "10.5555/revised"}}
    lib.rows[1] = {"key": "1", "version": lib.version, "data": {"deleted": 1}}
    lib.deleted = lambda since: {"items": ["2"]}
    index.pending_writes = True
    index.sync_writes(lib)
    assert index.find({"doi": "10.5555/revised"})["key"] == "0"
    assert all(index.find({"doi": f"10.5555/old{i}"}) is None for i in range(3))
    assert index.library_version == lib.version


def test_collection_version_failure_must_not_disable_conditional_creation():
    calls = []
    def fail_version():
        raise RuntimeError("503")
    def create(rows, last_modified=None):
        calls.append(last_modified)
        return {"key": "UNSAFE"}

    lib = SimpleNamespace(last_modified_version=fail_version, all_collections=lambda: [], create_collections=create)
    with pytest.raises(RuntimeError):
        web.ensure_collection(lib, "Shared")
    assert not calls


def test_concurrent_resume_conflict_is_success_only_if_same_body_won():
    for stored, success in [(DIGEST, 1), ("different", 0)]:
        lib = Library()
        lib.fail = True
        assert lib.run()["attachment_failed"] == 1
        def raced_upload(payload, parentid, basedir):
            assert payload[0]["key"] == "NEW"
            lib.kids[0]["data"]["md5"] = stored
            raise RuntimeError("412 Precondition Failed")
        lib.upload_attachments = raced_upload
        report = lib.run()
        assert report["attachment_succeeded"] + report["attachment_already_present"] == success
        assert report["attachment_failed"] == 1 - success
        assert len(lib.kids) == 1 and not lib.deleted_keys


def test_changed_body_does_not_resume_old_intent():
    lib = Library()
    lib.fail = True
    assert lib.run()["attachment_failed"] == 1
    lib.kids[0]["key"] = lib.kids[0]["data"]["key"] = "OLD"
    lib.kids[0]["data"]["tags"] = [{"type": 1, "tag": "DailyPaper:pdf:" + "0" * 64}]
    lib.fail = False
    assert lib.run()["attachment_succeeded"] == 1
    assert lib.files == {"NEW": BODY}
    assert lib.kids[0]["data"]["md5"] is None
