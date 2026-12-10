"""查询词解析工具"""

from typing import Any, List

_SOURCE_CONFIG_KEYS = frozenset({
    "enabled",
    "days_back",
    "max_results",
    "max_results_per_query",
    "max_pages_per_query",
    "stop_after_empty_pages",
    "start_date",
    "end_date",
    "mailto",
    "mode",
    "delay",
    "wall_clock_limit_seconds",
    "categories",
    "chinese_journal_issns",
    "chinese_journal_queries",
    "chinese_max_results_per_query",
    "chinese_max_pages_per_query",
    "journal_issns",
    "issn_queries",
    "bulk_queries",
    "query_delay",
    "timeout",
    "retries",
    "api_key",
    "per_page",
    "limit",
    "journals",
    "use_api_key",
})


def _collect_query_strings(value: Any) -> List[str]:
    """Extract only valid non-empty string queries; never stringify bools/numbers/dicts/None."""
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, (list, tuple)):
        out: List[str] = []
        for item in value:
            if isinstance(item, str):
                stripped = item.strip()
                if stripped:
                    out.append(stripped)
        return out
    return []


def flatten_queries(config_or_raw: Any) -> list[str]:
    """将配置中的 queries 展开为字符串列表

    支持格式：
    - list: ["query1", "query2"]
    - 源配置 dict: {"enabled": True, "queries": {"group1": ["q1", "q2"], "group2": "q3"}}
    - 裸分组 dict: {"group1": ["q1", "q2"], "group2": "q3"}

    注意：若传入含源配置键（如 enabled/days_back 等）却缺少 queries 键的字典，
    直接返回空列表，绝不把布尔值/数字展开成检索词。
    """
    if isinstance(config_or_raw, dict):
        if "queries" in config_or_raw:
            raw_queries = config_or_raw.get("queries")
        elif any(key in _SOURCE_CONFIG_KEYS for key in config_or_raw):
            return []
        else:
            raw_queries = config_or_raw
    else:
        raw_queries = config_or_raw

    if isinstance(raw_queries, dict):
        queries: List[str] = []
        for values in raw_queries.values():
            queries.extend(_collect_query_strings(values))
        return queries

    return _collect_query_strings(raw_queries)
