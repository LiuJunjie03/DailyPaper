"""
论文数据的文件 I/O 操作。

从 PaperFetcher.save_papers() 中提取的纯 I/O 函数：
- load_monthly_data: 加载所有 YYYY-MM.json 文件
- split_papers_by_month: 按发表月份拆分论文
- save_monthly_data: 写入月度 JSON 文件
- build_month_index: 生成月份索引文件 index.json
"""

from contextlib import contextmanager
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_ARCHIVE_THREAD_LOCK = threading.RLock()
_ARCHIVE_HELD_TLS = threading.local()


@contextmanager
def archive_write_lock(data_dir: str | os.PathLike, timeout: float = 120.0):
    """跨进程/跨线程可重入排他文件锁，保护“读取最新归档 -> 合并 -> 写入月文件 -> 重建索引”临界区。"""
    root = os.path.abspath(os.fspath(data_dir))
    os.makedirs(root, exist_ok=True)

    held: Dict[str, int] = getattr(_ARCHIVE_HELD_TLS, "counts", None)
    if held is None:
        held = {}
        _ARCHIVE_HELD_TLS.counts = held

    with _ARCHIVE_THREAD_LOCK:
        if held.get(root, 0) > 0:
            held[root] += 1
            reentrant = True
        else:
            reentrant = False

    if reentrant:
        try:
            yield
        finally:
            with _ARCHIVE_THREAD_LOCK:
                held[root] = max(0, held.get(root, 1) - 1)
                if held[root] == 0:
                    held.pop(root, None)
        return

    lock_path = os.path.join(root, ".archive.lock")
    fh = open(lock_path, "a+b")
    locked = False
    deadline = time.monotonic() + float(timeout)
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"等待归档排他锁超时 ({timeout}s): {lock_path}")
                time.sleep(0.05)

        with _ARCHIVE_THREAD_LOCK:
            held[root] = held.get(root, 0) + 1
        try:
            yield
        finally:
            with _ARCHIVE_THREAD_LOCK:
                held[root] = max(0, held.get(root, 1) - 1)
                if held[root] == 0:
                    held.pop(root, None)
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def is_month_file(filename: str) -> bool:
    return bool(re.fullmatch(r"(?:\d{4}-(?:0[1-9]|1[0-2]|unk)|unknown)\.json", filename))


def month_for_paper(paper: Dict) -> str:
    """根据 published 字段计算合法月份桶名称（仅返回 YYYY-MM / YYYY-unk / unknown，与 is_month_file 严格一致）。"""
    pub = str(paper.get("published") or "").strip()
    parts = pub.split("-")
    if len(parts) >= 2 and re.fullmatch(r"\d{4}", parts[0]) and re.fullmatch(r"0[1-9]|1[0-2]", parts[1]):
        return f"{parts[0]}-{parts[1]}"
    if len(parts) >= 1 and re.fullmatch(r"\d{4}", parts[0]):
        paper["_date_precision"] = "year"
        return f"{parts[0]}-unk"
    return "unknown"


def sort_month_papers(rows: List[Dict]) -> List[Dict]:
    """统一月度论文排序规则：published 倒序，同日按 id 升序（稳定排序保留同键原序）。"""
    by_id = sorted(rows, key=lambda p: str(p.get("id") or ""))
    by_id.sort(key=lambda p: str(p.get("published") or ""), reverse=True)
    return by_id


def write_json_if_changed(path: os.PathLike | str, payload_obj: Any) -> bool:
    """统一 JSON 落盘格式（indent=2 + 末尾换行 + 同目录临时文件原子替换），内容未变化时不写盘以零污染 git。"""
    import tempfile

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload_obj, ensure_ascii=False, indent=2) + "\n"
    if target.exists():
        try:
            if target.read_text(encoding="utf-8") == rendered:
                return False
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(rendered)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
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
    """按论文的 published 字段拆分到合法月份桶中（统一委托 month_for_paper，杜绝产生非标准分桶名）。"""
    month_papers: Dict[str, List[Dict]] = {}
    for paper in papers:
        month = month_for_paper(paper)
        month_papers.setdefault(month, []).append(paper)
    return month_papers


def save_monthly_data(
    month_papers: Dict[str, List[Dict]],
    data_dir: str,
    docs_dir: str = "",
    only_months: set = None,
    *,
    remove_empty: bool = False,
    classifier_version: Optional[str] = None,
    rebuild_index: bool = False,
) -> None:
    """将月度 JSON 事务性写入 data_dir（统一通过预写事务日志提交，崩溃可恢复、绝不丢键）。

    注：docs_dir 参数仅为向后兼容保留签名，不再向 docs/data/ 写入旧版冗余整月 JSON。
    """
    os.makedirs(data_dir, exist_ok=True)
    months_to_write = set(month_papers) if only_months is None else set(only_months)
    if not months_to_write and not rebuild_index:
        return
    commit_monthly_buckets_transactional(
        data_dir,
        {m: month_papers.get(m, []) for m in months_to_write},
        remove_empty=remove_empty,
        classifier_version=classifier_version,
        rebuild_index=rebuild_index,
    )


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


def paper_publication_status(paper: Dict[str, Any]) -> str:
    """Return mutually exclusive publication status: 'preprint' | 'unknown' | 'published'."""
    if paper.get("is_preprint"):
        return "preprint"
    if str(paper.get("publication_type") or "").strip().lower() == "unknown":
        return "unknown"
    return "published"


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
        statuses = [paper_publication_status(p) for p in month_items]
        entry: Dict[str, Any] = {
            "month": month,
            "count": len(month_items),
            "published_count": sum(1 for s in statuses if s == "published"),
            "preprint_count": sum(1 for s in statuses if s == "preprint"),
            "unknown_count": sum(1 for s in statuses if s == "unknown"),
            "early_access_count": sum(1 for p in month_items if p.get("is_early_access")),
        }
        if pos == 0 and effective_ver:
            entry["classifier_version"] = effective_ver
        index_data.append(entry)
    index_path = os.path.join(data_dir, "index.json")
    if write_json_if_changed(index_path, index_data):
        logger.info(f"月份索引已保存到：{index_path}")


MIGRATION_JOURNAL_NAME = ".migration.journal.json"
_ALLOWED_JOURNAL_EXTRA_FILES = ("pipeline_health.json", "latest_run.json")


def _validate_journal_payload(payload: Any, journal_path: Path) -> Dict[str, Any]:
    """在触碰任何磁盘文件前整体验证事务日志结构、版本、合法月份桶名、记录列表与附带文件白名单。"""
    if not isinstance(payload, dict):
        raise ValueError(f"Invalid migration journal format (root must be dict): {journal_path}")
    version = payload.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        raise ValueError(f"Unsupported migration journal version {version!r}: {journal_path}")
    if not isinstance(payload.get("remove_empty", True), bool):
        raise ValueError(f"Invalid migration journal remove_empty flag: {journal_path}")
    if not isinstance(payload.get("rebuild_index", True), bool):
        raise ValueError(f"Invalid migration journal rebuild_index flag: {journal_path}")
    if not isinstance(payload.get("classifier_version", ""), str):
        raise ValueError(f"Invalid migration journal classifier_version: {journal_path}")

    buckets = payload.get("buckets")
    if not isinstance(buckets, dict):
        raise ValueError(f"Invalid migration journal buckets (must be dict): {journal_path}")
    for month, rows in buckets.items():
        if not isinstance(month, str) or not is_month_file(f"{month}.json"):
            raise ValueError(f"Invalid bucket month key {month!r} in migration journal: {journal_path}")
        if not isinstance(rows, list) or not all(isinstance(rec, dict) for rec in rows):
            raise ValueError(f"Invalid records list for bucket {month!r} in migration journal: {journal_path}")

    extra_files = payload.get("extra_files")
    if extra_files is not None:
        if not isinstance(extra_files, dict):
            raise ValueError(f"Invalid migration journal extra_files (must be dict): {journal_path}")
        for fname, fobj in extra_files.items():
            if not isinstance(fname, str) or fname not in _ALLOWED_JOURNAL_EXTRA_FILES:
                raise ValueError(f"Disallowed extra file {fname!r} in migration journal: {journal_path}")
            if not isinstance(fobj, dict):
                raise ValueError(f"Extra file {fname!r} payload must be dict in migration journal: {journal_path}")
    return payload


def _apply_journal_payload(root: Path, payload: Dict[str, Any]) -> int:
    """将已持久化的事务日志分桶目标快照、索引及附带运行标记依次落盘（必须在持有 archive_write_lock 下调用）。"""
    validated = _validate_journal_payload(payload, root / MIGRATION_JOURNAL_NAME)
    buckets = validated["buckets"]
    remove_empty = bool(validated.get("remove_empty", True))
    rebuild_index = bool(validated.get("rebuild_index", True))
    cls_ver = str(validated.get("classifier_version") or "").strip() or None
    written = 0
    for month in sorted(buckets.keys()):
        rows = buckets[month]
        m_path = root / f"{month}.json"
        if rows:
            if write_month_json(m_path, rows):
                written += 1
        elif remove_empty:
            if m_path.exists():
                m_path.unlink()
                written += 1
        else:
            if write_month_json(m_path, []):
                written += 1
    if rebuild_index:
        build_month_index(str(root), classifier_version=cls_ver)
    extra_files = validated.get("extra_files") or {}
    # Strictly write pipeline_health.json first, and latest_run.json ONLY LAST after buckets + index succeed.
    for fname in _ALLOWED_JOURNAL_EXTRA_FILES:
        if fname in extra_files:
            write_json_if_changed(root / fname, extra_files[fname])
    return written


def recover_pending_migration(data_dir: str | os.PathLike) -> bool:
    """检查、整体验证并恢复尚未提交完成的跨桶迁移事务日志；无残留返回 False，已恢复返回 True。"""
    root = Path(data_dir)
    journal_path = root / MIGRATION_JOURNAL_NAME
    if not journal_path.is_file():
        return False
    with archive_write_lock(root):
        if not journal_path.is_file():
            return False
        try:
            payload = json.loads(journal_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Corrupted migration journal JSON at {journal_path}: {exc}") from exc
        _validate_journal_payload(payload, journal_path)
        _apply_journal_payload(root, payload)
        journal_path.unlink(missing_ok=True)
        logger.warning("Recovered pending archive migration journal: %s", journal_path)
        return True


def commit_monthly_buckets_transactional(
    data_dir: str | os.PathLike,
    updated_buckets: Dict[str, List[Dict]],
    *,
    remove_empty: bool = True,
    classifier_version: Optional[str] = None,
    extra_files: Optional[Dict[str, Dict[str, Any]]] = None,
    rebuild_index: bool = True,
) -> int:
    """在排他锁与预写日志保护下原子提交受影响分桶、索引与附带运行标记（任一步骤中断均可完整恢复，绝不丢键或超前写标记）。"""
    if not updated_buckets and not extra_files and not rebuild_index:
        return 0
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    journal_path = root / MIGRATION_JOURNAL_NAME
    with archive_write_lock(root):
        recover_pending_migration(root)
        stored_ver = str(classifier_version).strip() if classifier_version is not None else read_stored_classifier_version(str(root))
        payload: Dict[str, Any] = {
            "version": 1,
            "remove_empty": bool(remove_empty),
            "rebuild_index": bool(rebuild_index),
            "classifier_version": stored_ver or "",
            "buckets": {
                str(month): sort_month_papers(list(rows or []))
                for month, rows in sorted((updated_buckets or {}).items())
            },
        }
        if extra_files:
            payload["extra_files"] = {str(k): v for k, v in extra_files.items()}
        _validate_journal_payload(payload, journal_path)
        write_json_if_changed(journal_path, payload)
        written = _apply_journal_payload(root, payload)
        journal_path.unlink(missing_ok=True)
        return written
