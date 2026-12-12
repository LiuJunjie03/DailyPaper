"""
批量将论文导入 Zotero 并自动下载 PDF。

用法：
    # 导入所有有 DOI 的论文到 Zotero
    python scripts/export_to_zotero.py

    # 只导入指定月份
    python scripts/export_to_zotero.py --month 2026-05

    # 只导入指定分类
    python scripts/export_to_zotero.py --category "流体力学 / 智能CFD / 代理模型与算子学习"

    # 指定 Zotero 集合名称（默认自动按分类创建）
    python scripts/export_to_zotero.py --collection "智能CFD"

需要环境变量（或通过 config 设置）：
    ZOTERO_API_KEY  — Zotero API key（从 https://www.zotero.org/settings/keys 获取）
    ZOTERO_LIBRARY_ID — Zotero 用户 ID（从 https://www.zotero.org/settings/keys 页面查看）
"""
import os
import sys
import json
import re
import time
import hashlib
import tempfile
import threading
import argparse
import inspect
import logging
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# 将项目根目录加入 path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from daily_paper.merge import _split_authors, is_preprint_or_repo_doi
from daily_paper.normalizer import book_publication_type, preprint_repository, publication_view
from daily_paper.outbound import safe_fetch_outbound_response
from daily_paper.storage import is_month_file
from daily_paper.text import normalize_arxiv_id, normalize_doi

try:
    from pyzotero import zotero
except ImportError:
    print("请先安装 pyzotero: pip install pyzotero")
    sys.exit(1)

try:
    import requests
except ImportError:
    print("请先安装 requests: pip install requests")
    sys.exit(1)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def load_config():
    """加载项目配置"""
    import yaml
    config_path = os.path.join(os.path.dirname(__file__), "..", "config.yaml")
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_papers(data_dir="data", month=None):
    """加载论文数据（覆盖全部合法归档分桶，含 YYYY-MM、YYYY-unk 与 unknown）"""
    papers = []
    if not os.path.isdir(data_dir):
        return papers
    for fn in sorted(os.listdir(data_dir)):
        if not is_month_file(fn):
            continue
        if month and fn != f"{month}.json":
            continue
        with open(os.path.join(data_dir, fn), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            papers.extend(data)
    return papers


def get_zotero_client():
    """创建 Zotero API 客户端"""
    api_key = os.environ.get("ZOTERO_API_KEY", "")
    library_id = os.environ.get("ZOTERO_LIBRARY_ID", "")

    if not api_key or not library_id:
        print("请设置环境变量：")
        print("  export ZOTERO_API_KEY='你的API密钥'")
        print("  export ZOTERO_LIBRARY_ID='你的用户ID'")
        print()
        print("获取方式：https://www.zotero.org/settings/keys")
        sys.exit(1)

    return zotero.Zotero(library_id, "user", api_key)


_MAX_PDF_DOWNLOAD_BYTES = 50 * 1024 * 1024


def _list_all_collections(zot_client) -> list[dict]:
    """全量拉取 Zotero 集合（优先使用 all_collections 全分页接口，兼容精简客户端回退 collections()）。"""
    all_fn = getattr(zot_client, "all_collections", None)
    if callable(all_fn):
        return list(all_fn() or [])
    return list(zot_client.collections() or [])


def _parse_created_collection_key(result) -> str:
    """从 Pyzotero create_collections 回执提取新建集合 key。"""
    if isinstance(result, dict):
        successful = result.get("successful") or {}
        if isinstance(successful, dict) and successful:
            first = next(iter(successful.values()))
            if isinstance(first, dict):
                key = str(first.get("key") or (first.get("data") or {}).get("key") or "").strip()
                if key:
                    return key
        direct_key = str(result.get("key") or (result.get("data") or {}).get("key") or "").strip()
        if direct_key:
            return direct_key
    raise RuntimeError(f"创建 Zotero 集合失败或回执缺少 key: {result!r}")


def _ensure_collection(zot_client, name, parent_key):
    """同一父集合下按名称查找，用读取列表前的文库版本约束新建请求。"""
    create = getattr(zot_client, "create_collections", None)
    conditional = _supports_last_modified_kwarg(create)
    for _ in range(5):
        version = _get_library_version(zot_client) if conditional else None
        for coll in _list_all_collections(zot_client):
            data = coll.get("data") if isinstance(coll, dict) else None
            if not isinstance(data, dict) or (data.get("parentCollection") or None) != (parent_key or None):
                continue
            if data.get("name") == name and (key := _entry_key(coll)):
                return key

        if conditional and version is None and callable(getattr(zot_client, "last_modified_version", None)):
            raise RuntimeError(f"无法读取文库版本，停止创建集合 {name}")
        payload = [{"name": name, "parentCollection": parent_key or ""}]
        try:
            result = create(payload, last_modified=version) if version is not None else create(payload)
        except Exception as exc:
            if version is not None and _is_precondition_failed(exc):
                continue
            raise
        key = _parse_created_collection_key(result)
        logger.info(f"创建集合: {name} ({key})")
        return key
    raise RuntimeError(f"创建集合 {name} 时文库持续更新，已停止重试")


def ensure_collection(zot_client, name, parent_key=None, *, lock_path=None):
    with _zotero_library_lock(zot_client, lock_path):
        return _ensure_collection(zot_client, name, parent_key)


def find_collection_by_path(zot_client, path_parts, *, lock_path=None):
    """从根开始逐级解析，避免另一个本地导出任务在查找与创建之间插入同名集合。"""
    parent_key = None
    with _zotero_library_lock(zot_client, lock_path):
        for part in path_parts:
            parent_key = _ensure_collection(zot_client, part, parent_key)
    return parent_key


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", str(text or "")))


def _parse_zotero_creators(authors_value) -> list[dict]:
    """Parse canonical/legacy author strings or lists cleanly for Zotero creators."""
    if not authors_value:
        return []

    if isinstance(authors_value, list):
        raw_items = [str(a).strip() for a in authors_value if str(a).strip()]
    else:
        text = str(authors_value).strip()
        if not text:
            return []
        if ";" in text or "；" in text:
            raw_items = [p.strip() for p in re.split(r"[;；]+", text) if p.strip()]
        elif "、" in text or "，" in text:
            raw_items = [p.strip() for p in re.split(r"[、，,;；]+", text) if p.strip()]
        elif re.search(r"\s+and\s+", text, re.I):
            raw_items = []
            for seg in re.split(r"\s+and\s+", text, flags=re.I):
                seg = seg.strip()
                if not seg:
                    continue
                if "," in seg and not _has_cjk(seg):
                    sub = [p.strip() for p in seg.split(",") if p.strip()]
                    if len(sub) == 2 and " " not in sub[0]:
                        raw_items.append(seg)
                    else:
                        raw_items.extend(sub)
                else:
                    raw_items.extend(p.strip() for p in seg.split(",") if p.strip())
        elif "," in text:
            parts = [p.strip() for p in text.split(",") if p.strip()]
            if len(parts) == 2:
                if _has_cjk(parts[0]) or _has_cjk(parts[1]):
                    raw_items = parts
                elif " " not in parts[0]:
                    raw_items = [text]  # Single Western "Last, First"
                else:
                    raw_items = parts  # Two "First Last, First2 Last2"
            elif len(parts) >= 4 and len(parts) % 2 == 0 and all(" " not in p and not _has_cjk(p) for p in parts[::2]):
                raw_items = [f"{parts[i]}, {parts[i + 1]}" for i in range(0, len(parts), 2)]
            else:
                raw_items = parts
        else:
            raw_items = [text]

    creators: list[dict] = []
    for author in raw_items:
        author = author.strip()
        if not author:
            continue
        if _has_cjk(author):
            creators.append({"creatorType": "author", "name": author})
            continue
        if "," in author:
            fam, giv = [p.strip() for p in author.split(",", 1)]
            if fam and giv:
                creators.append({"creatorType": "author", "firstName": giv, "lastName": fam})
            else:
                creators.append({"creatorType": "author", "name": author.strip(",").strip()})
            continue
        parts = author.rsplit(" ", 1)
        if len(parts) == 2:
            creators.append({"creatorType": "author", "firstName": parts[0], "lastName": parts[1]})
        else:
            creators.append({"creatorType": "author", "name": author})
    return creators


def paper_to_zotero_item(paper):
    """将论文数据转为完整 Zotero item 格式（首次提交即包含全部可编辑元数据）"""
    paper = publication_view(paper)
    title = paper.get("title", "")
    authors_raw = paper.get("authors", "")
    doi = normalize_doi(paper.get("doi") or "")
    abstract = paper.get("abstract", "")
    pub_date = paper.get("published_raw") or paper.get("published", "")
    if pub_date == "unknown":
        pub_date = ""
    venue = paper.get("venue") or paper.get("conference") or ""
    arxiv_id = normalize_arxiv_id(paper.get("arxiv_id") or "")
    url = paper.get("paper_url") or paper.get("arxiv_url") or ""

    # 判断类型
    item_type = "journalArticle"
    platform = preprint_repository(doi)
    book_type = book_publication_type(paper)
    if platform or paper.get("is_preprint") or (arxiv_id and not doi and not venue):
        item_type = "preprint"
    elif book_type:
        item_type = "bookSection" if book_type == "book-chapter" else "book"
    elif (
        paper.get("publication_type") == "conference"
        or (venue and any(kw in venue.lower() for kw in ["conference", "proceedings", "symposium", "workshop"]))
    ):
        item_type = "conferencePaper"

    creators = _parse_zotero_creators(authors_raw)
    if item_type == "book" and paper.get("creator_role") == "editor":
        for creator in creators:
            creator["creatorType"] = "editor"

    extra_lines = []
    if arxiv_id:
        extra_lines.append(f"arXiv:{arxiv_id}")

    item = {
        "itemType": item_type,
        "title": title,
        "creators": creators,
        "abstractNote": abstract,
        "date": pub_date,
        "url": url,
        "DOI": doi,
        "extra": "\n".join(extra_lines),
    }

    if item_type == "journalArticle" and venue:
        item["publicationTitle"] = venue
    elif item_type == "conferencePaper" and venue:
        item["proceedingsTitle"] = venue
    elif item_type == "bookSection" and venue:
        item["bookTitle"] = venue
    elif item_type == "preprint" and platform:
        item["repository"] = platform
        if platform == "SSRN":
            item["archiveID"] = doi.split("ssrn.", 1)[1]
    elif item_type == "preprint":
        item["repository"] = "arXiv" if arxiv_id else (venue or "Preprint")
        item["archiveID"] = f"arXiv:{arxiv_id}" if arxiv_id else ""

    # 标签
    tags = paper.get("tags", [])
    item["tags"] = [{"tag": t} for t in tags if t]

    return item


_SENSITIVE_LOG_QUERY_KEYS = frozenset({
    "fbclid", "gclid", "jsessionid", "phpsessid", "sessionid", "session",
    "x-amz-signature", "x-amz-credential", "x-amz-date",
    "x-amz-expires", "x-amz-security-token",
    "access_token", "id_token", "auth_token", "token", "ticket",
    "auth", "sig", "signature", "expires", "exp",
})


def _sanitize_url_for_log(raw_url: str) -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if not parts.scheme or not parts.netloc:
        return text
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.strip().lower() not in _SENSITIVE_LOG_QUERY_KEYS and not k.strip().lower().startswith("utm_")
    ]
    frag = str(parts.fragment or "").strip()
    if "?" in frag:
        rpath, fquery = frag.split("?", 1)
        kept_fquery = [
            (k, v)
            for k, v in parse_qsl(fquery, keep_blank_values=False)
            if k.strip().lower() not in _SENSITIVE_LOG_QUERY_KEYS and not k.strip().lower().startswith("utm_")
        ]
        frag = f"{rpath}?{urlencode(kept_fquery)}" if kept_fquery else rpath
    elif frag and not (frag.startswith(("/", "!")) or "/" in frag or "=" in frag):
        frag = ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "", urlencode(kept_query), frag))


def _sanitize_error_for_log(err_text: str, raw_url: str = "") -> str:
    msg = str(err_text or "")
    if raw_url:
        msg = msg.replace(raw_url, _sanitize_url_for_log(raw_url))
    return re.sub(r"https?://[^\s'\"<>)\]]+", lambda m: _sanitize_url_for_log(m.group(0)), msg)


def _resolve_pdf_download_url(paper: dict) -> str:
    paper = publication_view(paper)
    pdf_url = (paper.get("pdf_url") or paper.get("preprint_pdf_url") or "").strip()
    arxiv_id = normalize_arxiv_id(paper.get("arxiv_id") or "")
    if arxiv_id and not pdf_url:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
    return pdf_url


def try_download_pdf_for_paper(
    paper: dict,
    *,
    max_bytes: int = _MAX_PDF_DOWNLOAD_BYTES,
    http_get=None,
) -> tuple[str, tuple[bytes, str] | None, str]:
    """通过统一受控出站传输层下载开放获取 PDF，返回 (status, (bytes, filename)|None, reason)。

    status: 'no_url' | 'ok' | 'download_failed'
    """
    pdf_url = _resolve_pdf_download_url(paper)
    if not pdf_url:
        return "no_url", None, ""

    try:
        fetched = safe_fetch_outbound_response(
            pdf_url,
            max_bytes=max_bytes,
            timeout=30.0,
            max_redirects=5,
            require_pdf_magic=True,
            headers={"User-Agent": "DailyPaper/1.0 (mailto:research@example.com)"},
            http_get=http_get or requests.get,
        )
        if fetched is None:
            return "download_failed", None, "HTTP non-200, size limit, or non-PDF payload"
        raw_bytes, _, _ = fetched
        filename = re.sub(r'[\\/:*?"<>|]', "_", (paper.get("title") or "paper")[:80]) + ".pdf"
        return "ok", (raw_bytes, filename), ""
    except Exception as e:
        safe_err = _sanitize_error_for_log(str(e), pdf_url)
        logger.warning(f"PDF 下载失败: {safe_err}")
        return "download_failed", None, safe_err


def download_pdf_for_paper(paper, *, max_bytes: int = _MAX_PDF_DOWNLOAD_BYTES, http_get=None):
    """兼容接口：下载开放获取 PDF，返回 (bytes, filename) 或 None。"""
    _status, payload, _reason = try_download_pdf_for_paper(paper, max_bytes=max_bytes, http_get=http_get)
    return payload


def _extract_arxiv_tokens_from_zotero_data(data: dict) -> set[str]:
    tokens: set[str] = set()
    for raw in (data.get("archiveID"), data.get("url"), data.get("extra")):
        text = str(raw or "")
        if not text:
            continue
        direct = normalize_arxiv_id(text)
        if re.fullmatch(r"\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7}", direct):
            tokens.add(direct)
        for m in re.finditer(r"(?:arxiv[:/\s]+|abs/|pdf/)(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7})(?:v\d+)?", text, re.I):
            norm = normalize_arxiv_id(m.group(1))
            if norm:
                tokens.add(norm)
    return tokens


def _clean_zotero_doi(raw: str) -> str:
    nd = normalize_doi(raw)
    if nd.startswith("10.") and "/" in nd:
        return nd
    return ""


def _extract_doi_tokens_from_zotero_data(data: dict) -> set[str]:
    tokens: set[str] = set()
    for raw in (data.get("DOI"), data.get("url")):
        nd = _clean_zotero_doi(str(raw or ""))
        if nd:
            tokens.add(nd)
    for line in str(data.get("extra") or "").splitlines():
        m = re.match(r"^\s*doi\s*:\s*(\S+)", line, re.I)
        if m:
            nd = _clean_zotero_doi(m.group(1))
            if nd:
                tokens.add(nd)
    return tokens


def _entry_matches_paper(entry: dict, norm_doi: str, norm_arxiv: str) -> bool:
    if not isinstance(entry, dict):
        return False
    data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
    if data.get("deleted") or data.get("itemType") in ("attachment", "note"):
        return False
    dois = _extract_doi_tokens_from_zotero_data(data)
    if norm_doi and norm_doi in dois:
        return True
    if not norm_arxiv or norm_arxiv not in _extract_arxiv_tokens_from_zotero_data(data):
        return False
    # 与归档合并规则一致：共享 arXiv 只允许跨预印本/正式版匹配，不能覆盖两个正式 DOI 的冲突。
    return not norm_doi or all(
        is_preprint_or_repo_doi(nd) != is_preprint_or_repo_doi(norm_doi) for nd in dois
    )


def _page_fingerprint(batch: list) -> tuple:
    fps = []
    for entry in batch:
        if not isinstance(entry, dict):
            fps.append(repr(entry))
            continue
        data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
        key = str(entry.get("key") or data.get("key") or "").strip()
        if key:
            fps.append(f"k:{key}")
        else:
            fps.append(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str))
    return tuple(fps)


def _iter_all_zotero_top_items(
    zot, *, page_size: int = 100, max_pages: int | None = None, since: int | None = None,
):
    """分页遍历 Zotero 文库顶层文献条目（绕开服务端 ?q 无法检索 DOI/archiveID 的限制；遇重复页周期立即中止）。"""
    seen_keys: set[str] = set()
    seen_page_fps: set[tuple] = set()
    top_fn = getattr(zot, "top", None)
    use_top = callable(top_fn)
    page = 0
    while True:
        if max_pages is not None and page >= max_pages:
            raise RuntimeError(f"Zotero library pagination exceeded max_pages={max_pages}; aborting to prevent duplicate creation")
        start = page * page_size
        if use_top:
            params = {"since": since, "includeTrashed": 1} if since is not None else {}
            batch = top_fn(limit=page_size, start=start, **params)
        else:
            batch = zot.items(itemType="-attachment || -note", limit=page_size, start=start)
        if not isinstance(batch, list):
            raise RuntimeError("Invalid Zotero top-level item page")
        if not batch:
            break
        page_fp = _page_fingerprint(batch)
        if page_fp in seen_page_fps:
            raise RuntimeError(f"Zotero pagination repeated an identical full page at start={start}; aborting to prevent silent duplicates")
        seen_page_fps.add(page_fp)
        for entry in batch:
            if not isinstance(entry, dict):
                continue
            data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
            if (since is None and data.get("deleted")) or data.get("itemType") in ("attachment", "note"):
                continue
            key = str(entry.get("key") or data.get("key") or "")
            if key and key in seen_keys:
                continue
            if key:
                seen_keys.add(key)
            yield entry
        if len(batch) < page_size:
            break
        page += 1


class ZoteroDedupIndex:
    """一次拉取顶层文献并建立 DOI / arXiv 精确索引，同时跟踪同批次新建条目防重。"""

    def __init__(self, zot):
        self.library_version: int | None = None
        self.pending_writes = False
        self.refresh(zot)

    def add(self, entry: dict) -> None:
        self._index_entry(entry, overwrite=False)

    def replace(self, entry: dict) -> None:
        self._index_entry(entry, overwrite=True)

    def _rebuild(self, rows: list[dict], version: int | None) -> None:
        self.by_doi: dict[str, dict] = {}
        self.by_arxiv: dict[str, list[dict]] = {}
        self.entries: dict[str, dict] = {}
        for entry in rows:
            self.add(entry)
        self.library_version = version
        self.pending_writes = False

    def refresh(self, zot) -> None:
        # 在完整读完分页之前保留上一份索引及其版本，网络失败不能发布半份快照。
        version = _get_library_version(zot)
        rows = list(_iter_all_zotero_top_items(zot))
        self._rebuild(rows, version)

    def sync_writes(self, zot) -> None:
        """附件/集合写入也会增加文库版本。先合入同期其他 runner 的增删改，再推进版本。"""
        since = self.library_version
        if not self.pending_writes or since is None:
            return
        if not callable(getattr(zot, "deleted", None)) or not callable(getattr(zot, "top", None)):
            # 精简客户端继续使用旧版本条件写，遇到 412 时执行全量刷新。
            return
        version = _get_library_version(zot)
        if version is None or version <= since:
            return
        changes = list(_iter_all_zotero_top_items(zot, since=since))
        deleted = zot.deleted(since=since)
        if not isinstance(deleted, dict) or not isinstance(deleted.get("items"), list):
            raise RuntimeError("Invalid Zotero deletion log")
        if changes or deleted["items"]:
            rows = self.entries.copy()
            for entry in changes:
                key = _entry_key(entry)
                if not key:
                    raise RuntimeError("Missing Zotero key in changes")
                if entry.get("data", entry).get("deleted"):
                    rows.pop(key, None)
                else:
                    rows[key] = entry
            for key in deleted["items"]:
                rows.pop(key, None)
            self._rebuild(list(rows.values()), version)
        else:
            self.library_version = version
            self.pending_writes = False

    def _index_entry(self, entry: dict, *, overwrite: bool) -> None:
        if not isinstance(entry, dict):
            return
        data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
        if data.get("deleted") or data.get("itemType") in ("attachment", "note"):
            return
        key = _entry_key(entry)
        if key:
            self.entries[key] = entry
        for nd in _extract_doi_tokens_from_zotero_data(data):
            if nd and (overwrite or nd not in self.by_doi):
                self.by_doi[nd] = entry
        for na in _extract_arxiv_tokens_from_zotero_data(data):
            candidates = self.by_arxiv.setdefault(na, [])
            if overwrite:
                candidates.insert(0, entry)
            else:
                candidates.append(entry)

    def find(self, paper: dict) -> dict | None:
        norm_doi = normalize_doi(paper.get("doi") or "")
        if norm_doi and norm_doi in self.by_doi:
            return self.by_doi[norm_doi]
        norm_arxiv = normalize_arxiv_id(paper.get("arxiv_id") or "")
        for entry in self.by_arxiv.get(norm_arxiv, []):
            if _entry_matches_paper(entry, norm_doi, norm_arxiv):
                return entry
        return None


def _entry_key(entry: dict) -> str:
    if not isinstance(entry, dict):
        return ""
    data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
    return str(entry.get("key") or data.get("key") or "").strip()


def _item_canonical_sort_key(entry: dict) -> tuple[int, str, str]:
    data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
    date_added = str(data.get("dateAdded") or "").strip()
    return (0 if date_added else 1, date_added, _entry_key(entry))


def _find_all_matching_items(zot, paper: dict) -> list[dict]:
    """全库扫描与论文匹配的未删除顶层条目，并按稳定确定性顺序排序（最早 dateAdded 优先，键名兜底）。"""
    norm_doi = normalize_doi(paper.get("doi") or "")
    norm_arxiv = normalize_arxiv_id(paper.get("arxiv_id") or "")
    if not norm_doi and not norm_arxiv:
        return []
    matches = [
        entry for entry in _iter_all_zotero_top_items(zot)
        if _entry_matches_paper(entry, norm_doi, norm_arxiv)
    ]
    matches.sort(key=_item_canonical_sort_key)
    return matches


def _supports_last_modified_kwarg(fn) -> bool:
    if not callable(fn):
        return False
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.name == "last_modified" or p.kind == inspect.Parameter.VAR_KEYWORD
        for p in params
    )


def _get_library_version(zot) -> int | None:
    lmv_fn = getattr(zot, "last_modified_version", None)
    if callable(lmv_fn):
        try:
            ver = lmv_fn()
            if ver is not None:
                return int(ver)
        except Exception:
            return None
    raw_ver = getattr(zot, "last_modified", None)
    if raw_ver is not None:
        try:
            return int(raw_ver)
        except (TypeError, ValueError):
            return None
    return None


def _http_status_from_exc(exc: Exception) -> int | None:
    for obj in (exc, getattr(exc, "response", None)):
        code = getattr(obj, "status_code", None)
        if isinstance(code, int):
            return code
    # 部分 Pyzotero 版本仅在异常首行保留 HTTP 状态。URL 或附件 key 中的数字不是状态码。
    match = re.match(r"^\s*(?:(?:HTTP(?:/\d(?:\.\d)?)?|Code)[: ]+)?(\d{3})(?:\s|$)", str(exc), re.I)
    return int(match.group(1)) if match else None


def _is_precondition_failed(exc: Exception) -> bool:
    status = _http_status_from_exc(exc)
    if status is not None:
        return status == 412
    return type(exc).__name__.lower() == "preconditionfailederror"


def _is_not_found_error(exc: Exception) -> bool:
    status = _http_status_from_exc(exc)
    if status is not None:
        return status == 404
    return type(exc).__name__.lower() == "resourcenotfounderror"


def find_existing_zotero_item(zot, paper: dict) -> dict | None:
    """按规范化 DOI 与 arXiv 标识查重（先按标题快筛，未命中再分页扫描全库顶层条目）。"""
    norm_doi = normalize_doi(paper.get("doi") or "")
    norm_arxiv = normalize_arxiv_id(paper.get("arxiv_id") or "")
    if not norm_doi and not norm_arxiv:
        return None

    title = str(paper.get("title") or "").strip()
    if title:
        for entry in zot.items(q=title, itemType="-attachment || -note", limit=25) or []:
            if _entry_matches_paper(entry, norm_doi, norm_arxiv):
                return entry

    for entry in _iter_all_zotero_top_items(zot):
        if _entry_matches_paper(entry, norm_doi, norm_arxiv):
            return entry

    return None


def item_exists_in_zotero(zot, paper: dict) -> bool:
    """兼容接口：返回论文是否已存在于 Zotero 文库。"""
    return find_existing_zotero_item(zot, paper) is not None


_EXPLICIT_NON_PDF_EXTS = {
    ".html", ".htm", ".xhtml", ".mhtml", ".txt", ".xml", ".json",
    ".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
}


def _iter_zotero_children(zot, item_key: str, *, page_size: int = 100):
    """分页遍历父条目下的未删除子条目，防止分页循环并返回去重后的字典。"""
    children_fn = getattr(zot, "children", None)
    if not callable(children_fn) or not item_key:
        return
    start = 0
    seen_child_keys: set[str] = set()
    seen_page_fps: set[tuple] = set()
    while True:
        try:
            batch = children_fn(item_key, limit=page_size, start=start) or []
            paginated = True
        except TypeError:
            batch = children_fn(item_key) or []
            paginated = False
        if not isinstance(batch, list) or not batch:
            break
        page_fp = _page_fingerprint(batch)
        if page_fp in seen_page_fps:
            raise RuntimeError(f"Zotero children pagination repeated an identical full page for {item_key} at start={start}")
        seen_page_fps.add(page_fp)
        for child in batch:
            if not isinstance(child, dict):
                continue
            data = child.get("data") if isinstance(child.get("data"), dict) else child
            ckey = str(child.get("key") or data.get("key") or "")
            if ckey and ckey in seen_child_keys:
                continue
            if ckey:
                seen_child_keys.add(ckey)
            if data.get("deleted"):
                continue
            yield child
        if not paginated or len(batch) < page_size:
            break
        start += len(batch)


def _has_any_children(zot, item_key: str) -> bool:
    """判断父条目下是否存在任何未删除子条目（如笔记、网页快照或附件）。"""
    return any(True for _ in _iter_zotero_children(zot, item_key))


def _is_pdf_attachment_meta(data: dict) -> bool:
    """结合 contentType、filename 扩展名与 title 识别真实 PDF 附件（允许无扩展名 PDF，拒绝 HTML 快照）。"""
    ctype = str(data.get("contentType") or "").strip().lower()
    fname = str(data.get("filename") or "").strip().lower()
    title = str(data.get("title") or "").strip().lower()
    has_pdf_ctype = "pdf" in ctype
    fname_ext = Path(fname).suffix.lower() if fname else ""
    has_pdf_fname = fname_ext == ".pdf"
    has_non_pdf_ctype = bool(ctype) and not has_pdf_ctype and ctype != "application/octet-stream"
    if has_pdf_ctype:
        if fname_ext in _EXPLICIT_NON_PDF_EXTS:
            return False
    else:
        if has_non_pdf_ctype:
            return False
        if bool(re.fullmatch(r"\.[a-z][a-z0-9]{0,7}", fname_ext)) and not has_pdf_fname:
            return False
    return has_pdf_ctype or has_pdf_fname or title.endswith(".pdf")


def _attachment_has_stored_file(zot, child: dict) -> bool:
    """判断云端 PDF 附件是否已真正完成文件内容上传，而非仅有未上传文件体的空元数据。"""
    data = child.get("data") if isinstance(child.get("data"), dict) else child
    links = child.get("links") if isinstance(child.get("links"), dict) else {}
    enclosure = links.get("enclosure")
    if isinstance(enclosure, dict) and enclosure.get("href"):
        return True
    if str(data.get("md5") or "").strip():
        return True
    # mtime 只描述时间，不能证明远端已有文件。缺少强证据时核查实际文件。
    file_fn = getattr(zot, "file", None)
    att_key = _entry_key(child)
    if callable(file_fn) and att_key:
        try:
            blob = file_fn(att_key)
            return bool(blob)
        except Exception as exc:
            if _is_not_found_error(exc):
                return False
            raise
    # 兼容只提供附件列表、不提供文件内容接口的精简客户端。
    return "md5" not in data and "mtime" not in data


def _classify_pdf_attachments(zot, item_key: str) -> tuple[list[dict], list[dict], bool]:
    """区分已完成文件上传的云端 PDF、仅有元数据尚缺文件体的残缺云端 PDF、以及仅本地 linked_file PDF。"""
    complete_cloud_pdfs: list[dict] = []
    incomplete_cloud_pdfs: list[dict] = []
    has_linked_local_only = False
    for child in _iter_zotero_children(zot, item_key):
        data = child.get("data") if isinstance(child.get("data"), dict) else child
        if data.get("itemType") != "attachment":
            continue
        link_mode = str(data.get("linkMode") or "").strip().lower()
        is_pdf_meta = _is_pdf_attachment_meta(data)
        if link_mode == "linked_url":
            continue
        if link_mode == "linked_file":
            if is_pdf_meta:
                has_linked_local_only = True
            continue
        if link_mode and link_mode not in ("imported_file", "imported_url"):
            continue
        if is_pdf_meta:
            if _attachment_has_stored_file(zot, child):
                complete_cloud_pdfs.append(child)
            else:
                incomplete_cloud_pdfs.append(child)
    complete_cloud_pdfs.sort(key=_item_canonical_sort_key)
    incomplete_cloud_pdfs.sort(key=_item_canonical_sort_key)
    return complete_cloud_pdfs, incomplete_cloud_pdfs, has_linked_local_only


def _pdf_conflicts(zot, attachments: list[dict]) -> dict[str, list[dict]]:
    """按实际内容分组。空键表示无法核实的多附件情形，只报告冲突，禁止删除。"""
    if len(attachments) < 2:
        return {}
    groups: dict[str, list[dict]] = {}
    for entry in attachments:
        data = entry.get("data", entry)
        digest = str(data.get("md5") or "").strip().lower()
        if not digest:
            blob = data.get("bytes")
            if blob is None and callable(getattr(zot, "file", None)):
                blob = zot.file(_entry_key(entry))
            if isinstance(blob, str):
                blob = blob.encode("utf-8")
            if isinstance(blob, bytes) and blob:
                digest = hashlib.md5(blob).hexdigest()
        groups.setdefault(digest, []).append(entry)
    return {md5: rows for md5, rows in groups.items() if not md5 or len(rows) > 1}


def _upload_pdf(zot, target_key: str, path: Path, content: bytes, incomplete: list[dict]):
    """返回上传回执及允许撤回的本轮新建 key。历史空记录即便续传成功也不属于本轮。"""
    upload = getattr(zot, "upload_attachments", None)
    if not callable(upload):
        receipt = zot.attachment_simple([str(path)], target_key)
        return receipt, _extract_uploaded_attachment_keys(receipt)

    # 自动标签随附件元数据一同提交，/file 失败或换 runner 后仍能核验父项及文件内容。
    identity = hashlib.sha256(target_key.encode("utf-8") + b"\0")
    identity.update(content)
    marker = f"DailyPaper:pdf:{identity.hexdigest()}"
    for entry in incomplete:
        data = entry.get("data", entry)
        key = _entry_key(entry)
        if (key and data.get("parentItem") == target_key and data.get("linkMode") == "imported_file"
                and data.get("filename") == path.name
                and any(isinstance(t, dict) and t.get("tag") == marker for t in data.get("tags") or [])):
            logger.info(f"  恢复本项目此前未完成的附件上传 ({key})")
            try:
                receipt = upload([{"key": key, "filename": path.name}], parentid=target_key, basedir=str(path.parent))
            except Exception as exc:
                if not _is_precondition_failed(exc):
                    raise
                # 另一 runner 可能已对同一个空记录完成了 If-None-Match 上传。
                latest = next((a for a in _iter_zotero_children(zot, target_key) if _entry_key(a) == key), None)
                if not latest or latest.get("data", latest).get("md5") != hashlib.md5(content).hexdigest():
                    raise
                receipt = {"unchanged": [latest]}
            return receipt, []

    item = {
        "itemType": "attachment", "linkMode": "imported_file", "contentType": "application/pdf",
        "title": path.name, "filename": path.name, "tags": [{"tag": marker, "type": 1}],
    }
    receipt = upload([item], parentid=target_key, basedir=str(path.parent))
    old_keys = {_entry_key(entry) for entry in incomplete}
    return receipt, [key for key in _extract_uploaded_attachment_keys(receipt) if key not in old_keys]


def _list_cloud_pdf_attachments(zot, item_key: str) -> tuple[list[dict], bool]:
    """返回排序后的完整云端 PDF 附件列表以及是否存在仅限本地的 linked_file PDF。"""
    complete_cloud_pdfs, _, has_linked_local_only = _classify_pdf_attachments(zot, item_key)
    return complete_cloud_pdfs, has_linked_local_only


def _inspect_pdf_attachments(zot, item_key: str) -> tuple[bool, bool]:
    """分页检查已有 Zotero 父条目下的全部子条目，返回 (has_cloud_pdf, has_linked_local_only)。"""
    cloud_pdfs, has_linked_local_only = _list_cloud_pdf_attachments(zot, item_key)
    return bool(cloud_pdfs), has_linked_local_only


def _item_has_pdf_attachment(zot, item_key: str) -> bool:
    """检查已有父条目下是否已挂载未删除的云端可同步 PDF 实体附件（排除 linked_url 与仅限本地的 linked_file）。"""
    has_cloud_pdf, _ = _inspect_pdf_attachments(zot, item_key)
    return has_cloud_pdf


_ZOTERO_THREAD_LOCKS: dict[str, threading.Lock] = {}
_ZOTERO_THREAD_LOCKS_GUARD = threading.Lock()


def _resolve_zotero_lock_path(zot, lock_path: str | Path | None = None) -> Path:
    explicit = lock_path or os.environ.get("ZOTERO_EXPORT_LOCK_PATH")
    if explicit:
        return Path(explicit)
    lib_type = str(getattr(zot, "library_type", "") or os.environ.get("ZOTERO_LIBRARY_TYPE") or "user").strip().lower()
    lib_id = str(
        getattr(zot, "library_id", "")
        or os.environ.get("ZOTERO_LIBRARY_ID")
        or os.environ.get("ZOTERO_USER_ID")
        or ""
    ).strip()
    endpoint = str(getattr(zot, "endpoint", "") or "").strip()
    store_hint = str(getattr(zot, "state_path", "") or getattr(zot, "db_path", "") or "").strip()
    identity = f"{lib_type}|{lib_id}|{endpoint}|{store_hint}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "dailypaper_zotero_locks" / f"zotero_{digest}.lock"


@contextmanager
def _zotero_library_lock(zot, lock_path: str | Path | None = None):
    """按目标 Zotero 文库加跨进程 + 进程内互斥锁，防止并发导出重复建父项。"""
    resolved = _resolve_zotero_lock_path(zot, lock_path=lock_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    key = str(resolved.resolve())
    with _ZOTERO_THREAD_LOCKS_GUARD:
        tlock = _ZOTERO_THREAD_LOCKS.setdefault(key, threading.Lock())
    with tlock:
        fh = open(resolved, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"0")
                    fh.flush()
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.02)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield resolved
            finally:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _ensure_item_in_collection(zot, existing_item: dict, collection_key: str | None) -> bool:
    """若已有父条目尚未归入目标集合，则调用 addto_collection 补归集合，返回是否触发写操作。"""
    if not collection_key:
        return False
    data = existing_item.get("data") if isinstance(existing_item.get("data"), dict) else existing_item
    current_colls = list(data.get("collections") or [])
    if collection_key in current_colls:
        return False
    add_fn = getattr(zot, "addto_collection", None)
    if callable(add_fn):
        add_fn(collection_key, existing_item)
        return True
    return False


def _extract_created_key(result) -> tuple[str, str]:
    """从 Zotero create_items 回执提取 (created_key, error_reason)。"""
    if not isinstance(result, dict):
        return "", f"unexpected create_items response: {type(result).__name__}"
    successful = result.get("successful") or {}
    failed_map = result.get("failed") or {}
    if isinstance(successful, dict) and successful:
        first = next(iter(successful.values()))
        if isinstance(first, dict):
            key = str(first.get("key") or (first.get("data") or {}).get("key") or "").strip()
            if key:
                return key, ""
    if isinstance(failed_map, dict) and failed_map:
        first_err = next(iter(failed_map.values()))
        if isinstance(first_err, dict):
            msg = first_err.get("message") or first_err.get("code") or str(first_err)
        else:
            msg = str(first_err)
        return "", f"Zotero rejected item: {msg}"
    return "", "Zotero returned empty successful set"


def _attachment_upload_succeeded(att_result) -> tuple[bool, str]:
    """严格校验 Pyzotero attachment_simple 返回回执（空字典/未知回执均判为失败）。"""
    if not isinstance(att_result, dict) or not att_result:
        return False, f"unverified or empty attachment receipt: {att_result!r}"
    failures = att_result.get("failure") or att_result.get("failed") or []
    if failures:
        return False, f"attachment failure: {failures}"
    ok_items = (
        list(att_result.get("success") or [])
        + list((att_result.get("successful") or {}).values() if isinstance(att_result.get("successful"), dict) else (att_result.get("successful") or []))
        + list(att_result.get("unchanged") or [])
    )
    if not ok_items:
        return False, f"attachment receipt lacks uploaded/unchanged confirmation: {att_result!r}"
    return True, ""


def _extract_entry_version(entry: dict | None) -> int | None:
    if not isinstance(entry, dict):
        return None
    data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
    raw = entry.get("version")
    if raw is None:
        raw = data.get("version")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _extract_uploaded_attachment_keys(att_result) -> list[str]:
    if not isinstance(att_result, dict):
        return []
    keys: list[str] = []
    buckets = (
        list(att_result.get("success") or [])
        + list((att_result.get("successful") or {}).values() if isinstance(att_result.get("successful"), dict) else (att_result.get("successful") or []))
    )
    for item in buckets:
        if isinstance(item, dict):
            k = _entry_key(item)
            if k and k not in keys:
                keys.append(k)
    return keys


def _delete_own_item_safely(zot, entry: dict) -> bool:
    """仅删除本轮创建且确认无子内容的条目；返回是否确认已删除（或本就 404 不存在）。"""
    delete_fn = getattr(zot, "delete_item", None)
    if not callable(delete_fn):
        return False
    key = _entry_key(entry)
    if not key:
        return False
    try:
        delete_fn(entry)
        return True
    except Exception as del_exc:
        if _is_not_found_error(del_exc):
            return True
        logger.warning(f"  ⚠ 清理本轮并发重复条目 {key} 失败: {del_exc}")
        return False


def _reconcile_post_create(
    zot,
    paper: dict,
    created_key: str,
    created_entry: dict | None,
    item_data: dict,
    collection_key: str | None,
    dedup_index: ZoteroDedupIndex,
) -> tuple[str, dict | None, str]:
    """创建后全库对账：若跨进程并发生成重复父条目，仅允许撤回本轮新建且无子内容的副本，绝不删除任何已有外部父条目。"""
    matches = _find_all_matching_items(zot, paper)
    if len(matches) <= 1:
        canonical = matches[0] if matches else (
            created_entry if isinstance(created_entry, dict) else {"key": created_key, "data": item_data}
        )
        dedup_index.add(canonical)
        return "created", canonical, ""

    canonical = matches[0]
    canonical_key = _entry_key(canonical)
    dedup_index.replace(canonical)
    _ensure_item_in_collection(zot, canonical, collection_key)

    if created_key != canonical_key:
        own_dup = next((m for m in matches[1:] if _entry_key(m) == created_key), None)
        if own_dup is not None and not _has_any_children(zot, created_key):
            _delete_own_item_safely(zot, own_dup)
        remaining = _find_all_matching_items(zot, paper)
        if len(remaining) > 1:
            dup_keys = [_entry_key(m) for m in remaining]
            return "conflict", canonical, f"并发写入检测到未自动删除的重复父条目（已保留非本轮条目）: {dup_keys}"
        if remaining:
            canonical = remaining[0]
            dedup_index.replace(canonical)
        return "reconciled", canonical, ""

    remaining = matches
    for delay in (0.05, 0.15):
        time.sleep(delay)
        remaining = _find_all_matching_items(zot, paper)
        if len(remaining) <= 1:
            break
    if len(remaining) > 1:
        dup_keys = [_entry_key(m) for m in remaining]
        return "conflict", canonical, f"并发写入检测到未自动删除的重复父条目（已保留非本轮条目）: {dup_keys}"
    if remaining:
        canonical = remaining[0]
        dedup_index.replace(canonical)
    return "created", canonical, ""


def _reconcile_post_attachment_upload(zot, target_key: str, uploaded_keys: list[str]) -> tuple[str, str]:
    """附件上传后对账：仅自动撤回本轮上传的非主副本，若多份云端附件仍未收敛则显式报错。"""
    if not callable(getattr(zot, "children", None)):
        return "uploaded", ""
    cloud_pdfs, _ = _list_cloud_pdf_attachments(zot, target_key)
    groups = _pdf_conflicts(zot, cloud_pdfs)
    if not groups:
        return "uploaded", ""

    # 每组保持按 dateAdded、key 排序。仅能撤回本次明确新建、同内容且没有子条目的附件。
    removed = False
    for digest, group in groups.items():
        if not digest:
            continue
        for entry in group[1:]:
            key = _entry_key(entry)
            if key in uploaded_keys and not _has_any_children(zot, key):
                removed |= _delete_own_item_safely(zot, entry)

    if removed:
        remaining, _ = _list_cloud_pdf_attachments(zot, target_key)
        groups = _pdf_conflicts(zot, remaining)
    if any(_entry_key(group[0]) in uploaded_keys for group in groups.values()):
        # 本轮持有主副本，给另一 runner 留出撤回自己副本的时间。
        for delay in (0.05, 0.15, 0.25):
            time.sleep(delay)
            remaining, _ = _list_cloud_pdf_attachments(zot, target_key)
            groups = _pdf_conflicts(zot, remaining)
            if not groups:
                break
    if groups:
        keys = [_entry_key(a) for group in groups.values() for a in group]
        return "conflict", f"父条目 {target_key} 仍有重复或无法核实的多份云端 PDF 附件，已保留: {keys}"
    return ("deduplicated" if removed else "uploaded"), ""


def _create_item_with_concurrency(
    zot,
    item_data: dict,
    paper: dict,
    collection_key: str | None,
    dedup_index: ZoteroDedupIndex,
) -> tuple[str, dict | None, str]:
    """结合乐观版本锁（412 重试刷新）与条件性建后对账创建 Zotero 父条目。"""
    create_fn = getattr(zot, "create_items", None)
    use_lmv = _supports_last_modified_kwarg(create_fn)
    result = None
    used_precondition = False
    sent_version: int | None = None

    for attempt in range(5):
        lib_version = dedup_index.library_version if use_lmv else None
        try:
            if use_lmv and lib_version is not None:
                used_precondition = True
                sent_version = lib_version
                result = create_fn([item_data], last_modified=lib_version)
            else:
                used_precondition = False
                sent_version = None
                result = create_fn([item_data])
            break
        except Exception as exc:
            if not _is_precondition_failed(exc):
                raise
            logger.info(f"  检测到 Zotero 文库版本并发更新 (412)，刷新索引后重试 (attempt={attempt + 1}/5)...")
            dedup_index.refresh(zot)
            existing = dedup_index.find(paper)
            if existing is not None:
                return "existing", existing, ""
    else:
        return "conflict", None, "Zotero 文库版本持续冲突 (412)，已放弃写入以避免重复建项"

    created_key, err_msg = _extract_created_key(result)
    if not created_key:
        return "failed", None, err_msg

    successful = (result or {}).get("successful") or {}
    created_entry = next(iter(successful.values()), None) if isinstance(successful, dict) else None
    created_dict = created_entry if isinstance(created_entry, dict) else None

    if used_precondition and sent_version is not None:
        new_ver = _extract_entry_version(created_dict)
        if new_ver is None:
            new_ver = _get_library_version(zot)
        if new_ver is not None and new_ver == sent_version + 1:
            dedup_index.library_version = new_ver
            canonical = created_dict if created_dict is not None else {"key": created_key, "data": item_data}
            dedup_index.add(canonical)
            return "created", canonical, ""

    return _reconcile_post_create(
        zot,
        paper,
        created_key,
        created_dict,
        item_data,
        collection_key,
        dedup_index,
    )


def _eligible_papers(papers):
    eligible = []
    for paper in papers:
        paper = publication_view(paper)
        if paper.get("identity_status") == "conflict":
            logger.warning("跳过身份待核实的归档记录 %s", paper.get("id"))
        elif normalize_doi(paper.get("doi") or "") or normalize_arxiv_id(paper.get("arxiv_id") or ""):
            eligible.append(paper)
    return eligible


def export_papers_to_zotero(
    papers: list,
    zot,
    *,
    collection_key: str | None = None,
    no_pdf: bool = False,
    download_pdf_fn=download_pdf_for_paper,
    sleep_seconds: float = 1.0,
    lock_path: str | Path | None = None,
) -> dict:
    """将合格论文批量写入 Zotero；按目标文库互斥串行化，支持已有父条目缺云端附件补传、下载失败记账与回执核验。"""
    eligible = _eligible_papers(papers)
    created = 0
    skipped = 0
    failed = 0
    duplicate_reconciled = 0
    duplicate_conflicts = 0
    attachment_succeeded = 0
    attachment_failed = 0
    attachment_download_failed = 0
    attachment_upload_failed = 0
    attachment_unavailable = 0
    attachment_already_present = 0
    attachment_linked_local_only = 0

    with _zotero_library_lock(zot, lock_path=lock_path):
        dedup_index = ZoteroDedupIndex(zot)

        for i, paper in enumerate(eligible):
            title = (paper.get("title") or "")[:60]
            logger.info(f"[{i + 1}/{len(eligible)}] {title}...")

            try:
                dedup_index.sync_writes(zot)
                existing_item = dedup_index.find(paper)
                need_pdf_check = False
                target_entry = None
                if existing_item is not None:
                    skipped += 1
                    need_pdf_check = True
                    target_entry = existing_item
                else:
                    item_data = paper_to_zotero_item(paper)
                    if collection_key:
                        item_data["collections"] = [collection_key]
                    outcome, item_obj, err_msg = _create_item_with_concurrency(
                        zot, item_data, paper, collection_key, dedup_index
                    )
                    if outcome == "failed":
                        logger.warning(f"  ✗ 条目创建未成功: {err_msg}")
                        failed += 1
                        continue
                    if outcome == "conflict":
                        logger.error(f"  ✗ {err_msg}")
                        duplicate_conflicts += 1
                        failed += 1
                        continue
                    if outcome in ("existing", "reconciled"):
                        skipped += 1
                        if outcome == "reconciled":
                            duplicate_reconciled += 1
                            logger.info(f"  检测到并发写入并已自动合并至主条目 ({_entry_key(item_obj)})")
                        need_pdf_check = True
                        target_entry = item_obj
                    else:
                        created += 1
                        target_entry = item_obj

                target_key = _entry_key(target_entry or {})
                if need_pdf_check and target_entry is not None:
                    if _ensure_item_in_collection(zot, target_entry, collection_key):
                        dedup_index.pending_writes = True
                    if no_pdf or not target_key:
                        logger.info("  已存在，跳过")
                        continue
                    existing_pdfs, has_local_link = _list_cloud_pdf_attachments(zot, target_key)
                    if _pdf_conflicts(zot, existing_pdfs):
                        duplicate_conflicts += 1
                        attachment_failed += 1
                        logger.error(f"  父条目 {target_key} 存在重复或无法核实的 PDF，请人工确认，未修改任何附件")
                        continue
                    if existing_pdfs:
                        attachment_already_present += 1
                        logger.info("  已存在且已含云端 PDF 附件，跳过")
                        continue
                    if has_local_link:
                        attachment_linked_local_only += 1
                        logger.info("  检测到仅有本地 linked_file PDF（Zotero 不会同步至云端），准备补传云端附件...")
                    if not _resolve_pdf_download_url(paper):
                        attachment_unavailable += 1
                        logger.info("  已存在（无公开 PDF 链接），跳过")
                        continue
                    logger.info(f"  父条目已存在 ({target_key}) 但缺少云端 PDF 附件，尝试补传...")

                if not no_pdf and target_key:
                    expected_url = _resolve_pdf_download_url(paper)
                    if not expected_url:
                        attachment_unavailable += 1
                    else:
                        pdf_data = download_pdf_fn(paper)
                        if not pdf_data:
                            attachment_download_failed += 1
                            attachment_failed += 1
                            logger.warning(f"  ⚠ 父条目已就绪 ({target_key})，但 PDF 下载失败或校验未通过: {_sanitize_url_for_log(expected_url)[:80]}")
                        else:
                            complete_pdfs: list[dict] = []
                            incomplete_pdfs: list[dict] = []
                            if callable(getattr(zot, "children", None)):
                                complete_pdfs, incomplete_pdfs, _ = _classify_pdf_attachments(zot, target_key)
                            if _pdf_conflicts(zot, complete_pdfs):
                                duplicate_conflicts += 1
                                attachment_failed += 1
                                logger.error(f"  上传前复核发现父条目 {target_key} 存在重复或无法核实的 PDF，未修改任何附件")
                                continue
                            if complete_pdfs:
                                attachment_already_present += 1
                                logger.info(f"  上传前复核发现父条目 ({target_key}) 已有云端 PDF 附件，跳过重复上传")
                                continue
                            content, filename = pdf_data
                            safe_name = re.sub(r'[\\/:*?"<>|]+', "_", Path(filename).name) or "paper.pdf"
                            if not safe_name.lower().endswith(".pdf"):
                                safe_name += ".pdf"
                            try:
                                dedup_index.pending_writes = True
                                with tempfile.TemporaryDirectory(prefix="dailypaper_zot_") as tmp_dir:
                                    tmp_pdf = Path(tmp_dir) / safe_name
                                    tmp_pdf.write_bytes(content)
                                    att_res, new_keys = _upload_pdf(zot, target_key, tmp_pdf, content, incomplete_pdfs)
                                att_ok, att_err = _attachment_upload_succeeded(att_res)
                                if att_ok:
                                    att_outcome, att_conflict_msg = _reconcile_post_attachment_upload(
                                        zot, target_key, new_keys
                                    )
                                    if att_outcome == "conflict":
                                        duplicate_conflicts += 1
                                        attachment_failed += 1
                                        logger.error(f"  ✗ {att_conflict_msg}")
                                    elif att_outcome == "deduplicated":
                                        attachment_already_present += 1
                                        logger.info(f"  检测到并发 PDF 附件已存在，已自动撤回本轮重复上传 ({target_key})")
                                    else:
                                        attachment_succeeded += 1
                                        logger.info("  ✓ 已附加 PDF")
                                else:
                                    attachment_upload_failed += 1
                                    attachment_failed += 1
                                    logger.warning(f"  ⚠ 父条目已就绪 ({target_key})，但 PDF 附件上传失败: {att_err}")
                            except Exception as att_exc:
                                attachment_upload_failed += 1
                                attachment_failed += 1
                                logger.warning(f"  ⚠ 父条目已就绪 ({target_key})，但 PDF 附件异常: {att_exc}")

                if sleep_seconds > 0 and i + 1 < len(eligible):
                    time.sleep(sleep_seconds)

            except Exception as e:
                logger.warning(f"  ✗ 导入失败: {e}")
                failed += 1

    return {
        "eligible": len(eligible),
        "created": created,
        "skipped": skipped,
        "failed": failed,
        "duplicate_reconciled": duplicate_reconciled,
        "duplicate_conflicts": duplicate_conflicts,
        "attachment_succeeded": attachment_succeeded,
        "attachment_failed": attachment_failed,
        "attachment_download_failed": attachment_download_failed,
        "attachment_upload_failed": attachment_upload_failed,
        "attachment_unavailable": attachment_unavailable,
        "attachment_already_present": attachment_already_present,
        "attachment_linked_local_only": attachment_linked_local_only,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="批量导入论文到 Zotero",
        epilog="云端 PDF 使用 DailyPaper:pdf: 自动标签识别可续传的附件。旧版未标记的空附件会保留，正文另建附件。",
    )
    parser.add_argument("--month", help="只导入指定月份 (如 2026-05、2026-unk 或 unknown)")
    parser.add_argument("--category", help="只导入指定分类的论文")
    parser.add_argument("--collection", help="指定 Zotero 集合名称")
    parser.add_argument("--no-pdf", action="store_true", help="不下载 PDF")
    parser.add_argument("--limit", type=int, default=0, help="限制导入数量")
    parser.add_argument("--lock-path", help="显式指定文库互斥锁文件路径（也可通过 ZOTERO_EXPORT_LOCK_PATH 设置）")
    args = parser.parse_args(argv)

    config = load_config()
    data_dir = config.get("output", {}).get("data_dir", "data")
    papers = load_papers(data_dir, args.month)

    # 按分类筛选
    if args.category:
        papers = [p for p in papers if args.category in p.get("tags", [])]

    # 只保留有 DOI 或 arXiv ID 的论文
    eligible = _eligible_papers(papers)
    if args.limit > 0:
        eligible = eligible[:args.limit]

    if not eligible:
        print("没有可导入的论文（需要有 DOI 或 arXiv ID）")
        return 0

    print(f"共 {len(eligible)} 篇论文待导入")

    # 连接 Zotero
    zot = get_zotero_client()
    logger.info("已连接 Zotero")

    # 确定 Zotero 集合
    collection_key = None
    if args.collection:
        collection_key = ensure_collection(zot, args.collection, lock_path=args.lock_path)
    elif args.category:
        # 按分类路径创建嵌套集合
        path_parts = [p.strip() for p in args.category.split("/") if p.strip()]
        collection_key = find_collection_by_path(zot, path_parts, lock_path=args.lock_path)

    report = export_papers_to_zotero(
        eligible,
        zot,
        collection_key=collection_key,
        no_pdf=args.no_pdf,
        lock_path=args.lock_path,
    )

    print(
        f"\n完成：成功创建 {report['created']} 篇，已存在跳过 {report['skipped']} 篇，"
        f"创建失败 {report['failed']} 篇；附件成功 {report['attachment_succeeded']} 份，"
        f"附件失败 {report['attachment_failed']} 份，待核对冲突 {report.get('duplicate_conflicts', 0)} 项"
    )
    return 1 if (report["failed"] > 0 or report["attachment_failed"] > 0 or report.get("duplicate_conflicts", 0) > 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
