"""
论文数据的文件 I/O 操作。

从 PaperFetcher.save_papers() 中提取的纯 I/O 函数：
- load_monthly_data: 加载所有 YYYY-MM.json 文件
- split_papers_by_month: 按发表月份拆分论文
- save_monthly_data: 写入月度 JSON 文件
- build_month_index: 生成月份索引文件 index.json
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def is_month_file(filename: str) -> bool:
    return bool(re.fullmatch(r"(?:\d{4}-(?:0[1-9]|1[0-2]|unk)|unknown)\.json", filename))


def month_for_paper(paper: Dict) -> str:
    """根据 published 字段计算月份桶名称（YYYY-MM / YYYY-unk / unknown）。"""
    pub = str(paper.get("published") or "")
    parts = pub.split("-")
    if len(parts) >= 2 and parts[0].isdigit() and re.fullmatch(r"0[1-9]|1[0-2]", parts[1]):
        return f"{parts[0]}-{parts[1]}"
    if len(parts) >= 2 and parts[0]:
        return f"{parts[0]}-{parts[1]}"
    if len(parts) == 1 and parts[0].isdigit():
        paper["_date_precision"] = "year"
        return f"{parts[0]}-unk"
    return "unknown"


def sort_month_papers(rows: List[Dict]) -> List[Dict]:
    """统一月度论文排序规则：published 倒序，同日按 id 升序（稳定排序保留同键原序）。"""
    by_id = sorted(rows, key=lambda p: str(p.get("id") or ""))
    by_id.sort(key=lambda p: str(p.get("published") or ""), reverse=True)
    return by_id


def write_json_if_changed(path: os.PathLike | str, payload_obj: Any) -> bool:
    """统一 JSON 落盘格式（indent=2 + 末尾换行），内容未变化时不写盘以零污染 git。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload_obj, ensure_ascii=False, indent=2) + "\n"
    if target.exists():
        try:
            if target.read_text(encoding="utf-8") == rendered:
                return False
        except OSError:
            pass
    target.write_text(rendered, encoding="utf-8", newline="\n")
    return True


def write_month_json(path: os.PathLike | str, rows: List[Dict]) -> bool:
    """统一排序并按需写入单个月度 JSON 文件，仅当内容实际变化时返回 True。"""
    sorted_rows = sort_month_papers(list(rows or []))
    return write_json_if_changed(path, sorted_rows)


def load_monthly_data(data_dir: str, months: Optional[set] = None) -> Dict[str, List[Dict]]:
    """加载目录下 YYYY-MM.json 文件，返回 {月份: [论文列表]}

    Args:
        data_dir: 数据目录路径（如 data/）
        months: 可选，只加载指定的月份集合（None 表示加载全部）

    Returns:
        按月份分组的论文字典
    """
    month_data: Dict[str, List[Dict]] = {}
    for filename in os.listdir(data_dir):
        if not is_month_file(filename):
            continue
        month = filename.replace(".json", "")
        if months is not None and month not in months:
            continue
        path = os.path.join(data_dir, filename)
        try:
            with open(path, "r", encoding="utf-8") as f:
                month_data[month] = json.load(f)
        except Exception as e:
            raise ValueError(f"Failed to read monthly data: {path}") from e
    return month_data


def split_papers_by_month(papers: List[Dict]) -> Dict[str, List[Dict]]:
    """按论文的 published 字段拆分到月份桶中

    Args:
        papers: 论文列表

    Returns:
        {月份字符串: [论文列表]} 字典，月份格式为 YYYY-MM
    """
    month_papers: Dict[str, List[Dict]] = {}
    for paper in papers:
        pub = paper.get("published", "")
        parts = pub.split("-")
        if len(parts) >= 2:
            month = f"{parts[0]}-{parts[1]}"
        elif len(parts) == 1 and parts[0].isdigit():
            month = f"{parts[0]}-unk"  # 只有年份时标记为未知月份
            paper["_date_precision"] = "year"
        else:
            month = "unknown"
        if month not in month_papers:
            month_papers[month] = []
        month_papers[month].append(paper)
    return month_papers


def save_monthly_data(
    month_papers: Dict[str, List[Dict]], data_dir: str, docs_dir: str = "", only_months: set = None
) -> None:
    """写入月度 JSON 文件到 data_dir（统一格式与排序，仅写入实际发生变化的月份文件）。

    注：docs_dir 参数仅为向后兼容保留签名，不再向 docs/data/ 写入旧版冗余整月 JSON。
    """
    os.makedirs(data_dir, exist_ok=True)
    months_to_write = set(month_papers) if only_months is None else only_months
    for month in sorted(months_to_write):
        papers = month_papers.get(month, [])
        month_path = os.path.join(data_dir, f"{month}.json")
        if write_month_json(month_path, papers):
            logger.info(f"月份数据已保存到：{month_path}")


def read_stored_classifier_version(data_dir: str) -> str:
    """Read the last recorded classifier_version from index.json (or latest_run.json fallback)."""
    index_path = os.path.join(data_dir, "index.json")
    if os.path.isfile(index_path):
        try:
            with open(index_path, "r", encoding="utf-8") as f:
                idx = json.load(f)
            if isinstance(idx, list) and idx and isinstance(idx[0], dict):
                ver = str(idx[0].get("classifier_version") or "").strip()
                if ver:
                    return ver
        except (OSError, ValueError):
            pass
    latest_path = os.path.join(data_dir, "latest_run.json")
    if os.path.isfile(latest_path):
        try:
            with open(latest_path, "r", encoding="utf-8") as f:
                lr = json.load(f)
            if isinstance(lr, dict):
                return str(lr.get("classifier_version") or "").strip()
        except (OSError, ValueError):
            pass
    return ""


def build_month_index(data_dir: str, classifier_version: Optional[str] = None) -> None:
    """生成月份索引文件 data_dir/index.json（仅当内容变化时写盘，并在首项附带 classifier_version）。"""
    effective_ver = (
        str(classifier_version).strip()
        if classifier_version is not None
        else read_stored_classifier_version(data_dir)
    )
    month_papers = load_monthly_data(data_dir)
    index_data = []
    for pos, month in enumerate(sorted(month_papers.keys(), reverse=True)):
        month_items = month_papers[month]
        entry: Dict[str, Any] = {
            "month": month,
            "count": len(month_items),
            "published_count": sum(1 for p in month_items if not p.get("is_preprint")),
            "preprint_count": sum(1 for p in month_items if p.get("is_preprint")),
            "early_access_count": sum(1 for p in month_items if p.get("is_early_access")),
        }
        if pos == 0 and effective_ver:
            entry["classifier_version"] = effective_ver
        index_data.append(entry)
    index_path = os.path.join(data_dir, "index.json")
    if write_json_if_changed(index_path, index_data):
        logger.info(f"月份索引已保存到：{index_path}")
