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
import tempfile
import argparse
import logging
from pathlib import Path

# 将项目根目录加入 path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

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


def ensure_collection(zot_client, name, parent_key=None):
    """确保 Zotero 中存在指定集合，不存在则创建。返回集合 key。"""
    collections = zot_client.collections()
    for coll in collections:
        if coll["data"]["name"] == name:
            if parent_key is None or coll["data"].get("parentCollection") == parent_key:
                return coll["key"]

    # 不存在则创建
    template = zot_client.collection_template()
    template["name"] = name
    if parent_key:
        template["parentCollection"] = parent_key
    result = zot_client.create_collection(template)
    logger.info(f"创建集合: {name}")
    return result["key"] if isinstance(result, dict) else result


def find_collection_by_path(zot_client, path_parts):
    """按路径查找/创建嵌套集合。如 ['流体力学', '智能CFD', '代理模型'] """
    if not path_parts:
        return None

    collections = zot_client.collections()
    name_to_key = {}
    parent_map = {}
    for coll in collections:
        d = coll["data"]
        name_to_key[(d["name"], d.get("parentCollection") or None)] = d["key"]
        parent_map[d["key"]] = d.get("parentCollection") or None

    # 逐级查找/创建
    parent_key = None
    for part in path_parts:
        key = name_to_key.get((part, parent_key))
        if key:
            parent_key = key
        else:
            parent_key = ensure_collection(zot_client, part, parent_key)
            # 刷新缓存
            name_to_key[(part, parent_key)] = parent_key
    return parent_key


def paper_to_zotero_item(paper):
    """将论文数据转为完整 Zotero item 格式（首次提交即包含全部可编辑元数据）"""
    title = paper.get("title", "")
    authors_str = paper.get("authors", "")
    if isinstance(authors_str, list):
        authors_str = ", ".join(str(a) for a in authors_str if str(a).strip())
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
    if paper.get("is_preprint") or (arxiv_id and not doi and not venue):
        item_type = "preprint"
    elif (
        paper.get("publication_type") == "conference"
        or (venue and any(kw in venue.lower() for kw in ["conference", "proceedings", "symposium", "workshop"]))
    ):
        item_type = "conferencePaper"

    # 作者列表
    creators = []
    if authors_str:
        for author in authors_str.split(","):
            author = author.strip()
            if not author:
                continue
            parts = author.rsplit(" ", 1)
            if len(parts) == 2:
                creators.append({"creatorType": "author", "firstName": parts[0], "lastName": parts[1]})
            else:
                creators.append({"creatorType": "author", "name": author})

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
    elif item_type == "preprint":
        item["repository"] = "arXiv" if arxiv_id else (venue or "Preprint")
        item["archiveID"] = f"arXiv:{arxiv_id}" if arxiv_id else ""

    # 标签
    tags = paper.get("tags", [])
    item["tags"] = [{"tag": t} for t in tags if t]

    return item


def download_pdf_for_paper(paper):
    """尝试下载论文的开放获取 PDF，返回 (bytes, filename) 或 None"""
    arxiv_id = paper.get("arxiv_id", "")
    pdf_url = paper.get("pdf_url") or paper.get("preprint_pdf_url") or ""

    # ArXiv PDF
    if arxiv_id and not pdf_url:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"

    if not pdf_url:
        return None

    try:
        resp = requests.get(pdf_url, timeout=30, headers={
            "User-Agent": "DailyPaper/1.0 (mailto:research@example.com)"
        })
        if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("application/pdf"):
            filename = re.sub(r'[\\/:*?"<>|]', '_', paper.get("title", "paper")[:80]) + ".pdf"
            return (resp.content, filename)
    except Exception as e:
        logger.warning(f"PDF 下载失败: {e}")

    return None


def _extract_arxiv_tokens_from_zotero_data(data: dict) -> set[str]:
    tokens: set[str] = set()
    for raw in (data.get("archiveID"), data.get("url"), data.get("extra")):
        text = str(raw or "")
        if not text:
            continue
        direct = normalize_arxiv_id(text)
        if re.fullmatch(r"\d{4}\.\d{4,5}|[a-z-]+/\d{7}", direct):
            tokens.add(direct)
        for m in re.finditer(r"(?:arxiv[:/\s]+|abs/|pdf/)(\d{4}\.\d{4,5}|[a-z-]+/\d{7})(?:v\d+)?", text, re.I):
            norm = normalize_arxiv_id(m.group(1))
            if norm:
                tokens.add(norm)
    return tokens


def item_exists_in_zotero(zot, paper: dict) -> bool:
    """按规范化 DOI 与规范化 arXiv 标识精确查重，避免字符串包含误判与纯 arXiv 重复创建。"""
    norm_doi = normalize_doi(paper.get("doi") or "")
    norm_arxiv = normalize_arxiv_id(paper.get("arxiv_id") or "")

    if norm_doi:
        for entry in zot.items(q=norm_doi, limit=10) or []:
            if not isinstance(entry, dict):
                continue
            data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
            entry_doi = normalize_doi(data.get("DOI") or "")
            if entry_doi and entry_doi == norm_doi:
                return True
            url_doi = normalize_doi(data.get("url") or "")
            if url_doi and url_doi == norm_doi:
                return True

    if norm_arxiv:
        for entry in zot.items(q=norm_arxiv, limit=10) or []:
            if not isinstance(entry, dict):
                continue
            data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
            if norm_arxiv in _extract_arxiv_tokens_from_zotero_data(data):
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
    """校验 Pyzotero attachment_simple 返回回执。"""
    if att_result is None:
        return False, "attachment_simple returned None"
    if isinstance(att_result, dict):
        failures = att_result.get("failure") or att_result.get("failed") or []
        if failures:
            return False, f"attachment failure: {failures}"
        has_status_buckets = any(k in att_result for k in ("success", "successful", "unchanged", "failure", "failed"))
        if has_status_buckets:
            ok_items = (
                list(att_result.get("success") or [])
                + list((att_result.get("successful") or {}).values() if isinstance(att_result.get("successful"), dict) else (att_result.get("successful") or []))
                + list(att_result.get("unchanged") or [])
            )
            if not ok_items:
                return False, "attachment_simple reported 0 uploaded/unchanged files"
        return True, ""
    return True, ""


def export_papers_to_zotero(
    papers: list,
    zot,
    *,
    collection_key: str | None = None,
    no_pdf: bool = False,
    download_pdf_fn=download_pdf_for_paper,
    sleep_seconds: float = 1.0,
) -> dict:
    """将合格论文批量写入 Zotero，返回父条目与附件独立记账明细。"""
    eligible = [
        p for p in papers
        if normalize_doi(p.get("doi") or "") or normalize_arxiv_id(p.get("arxiv_id") or "")
    ]
    created = 0
    skipped = 0
    failed = 0
    attachment_succeeded = 0
    attachment_failed = 0

    for i, paper in enumerate(eligible):
        title = (paper.get("title") or "")[:60]
        logger.info(f"[{i + 1}/{len(eligible)}] {title}...")

        try:
            if item_exists_in_zotero(zot, paper):
                logger.info("  已存在，跳过")
                skipped += 1
                continue

            item_data = paper_to_zotero_item(paper)
            if collection_key:
                item_data["collections"] = [collection_key]

            result = zot.create_items([item_data])
            created_key, err_msg = _extract_created_key(result)
            if not created_key:
                logger.warning(f"  ✗ 条目创建未成功: {err_msg}")
                failed += 1
                continue

            created += 1

            if not no_pdf:
                pdf_data = download_pdf_fn(paper)
                if pdf_data:
                    content, filename = pdf_data
                    safe_name = re.sub(r'[\\/:*?"<>|]+', "_", Path(filename).name) or "paper.pdf"
                    if not safe_name.lower().endswith(".pdf"):
                        safe_name += ".pdf"
                    try:
                        with tempfile.TemporaryDirectory(prefix="dailypaper_zot_") as tmp_dir:
                            tmp_pdf = Path(tmp_dir) / safe_name
                            tmp_pdf.write_bytes(content)
                            att_res = zot.attachment_simple([str(tmp_pdf)], created_key)
                        att_ok, att_err = _attachment_upload_succeeded(att_res)
                        if att_ok:
                            attachment_succeeded += 1
                            logger.info("  ✓ 已附加 PDF")
                        else:
                            attachment_failed += 1
                            logger.warning(f"  ⚠ 父条目已创建 ({created_key})，但 PDF 附件上传失败: {att_err}")
                    except Exception as att_exc:
                        attachment_failed += 1
                        logger.warning(f"  ⚠ 父条目已创建 ({created_key})，但 PDF 附件异常: {att_exc}")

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
        "attachment_succeeded": attachment_succeeded,
        "attachment_failed": attachment_failed,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="批量导入论文到 Zotero")
    parser.add_argument("--month", help="只导入指定月份 (如 2026-05、2026-unk 或 unknown)")
    parser.add_argument("--category", help="只导入指定分类的论文")
    parser.add_argument("--collection", help="指定 Zotero 集合名称")
    parser.add_argument("--no-pdf", action="store_true", help="不下载 PDF")
    parser.add_argument("--limit", type=int, default=0, help="限制导入数量")
    args = parser.parse_args(argv)

    config = load_config()
    data_dir = config.get("output", {}).get("data_dir", "data")
    papers = load_papers(data_dir, args.month)

    # 按分类筛选
    if args.category:
        papers = [p for p in papers if args.category in p.get("tags", [])]

    # 只保留有 DOI 或 arXiv ID 的论文
    eligible = [
        p for p in papers
        if normalize_doi(p.get("doi") or "") or normalize_arxiv_id(p.get("arxiv_id") or "")
    ]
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
        collection_key = ensure_collection(zot, args.collection)
    elif args.category:
        # 按分类路径创建嵌套集合
        path_parts = [p.strip() for p in args.category.split("/") if p.strip()]
        collection_key = find_collection_by_path(zot, path_parts)

    report = export_papers_to_zotero(
        eligible,
        zot,
        collection_key=collection_key,
        no_pdf=args.no_pdf,
    )

    print(
        f"\n完成：成功创建 {report['created']} 篇，已存在跳过 {report['skipped']} 篇，"
        f"创建失败 {report['failed']} 篇；附件成功 {report['attachment_succeeded']} 份，"
        f"附件失败 {report['attachment_failed']} 份"
    )
    return 1 if (report["failed"] > 0 or report["attachment_failed"] > 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
