"""批量引用计数查询 — 通过 Semantic Scholar /paper/batch 接口批量获取 ArXiv 论文引用数。

被 arxiv_fetcher 和 semantic_scholar 共用，默认单批 500 篇（S2 官方上限），复用 http.py 统一 S2 客户端与熔断器。
"""

import logging
import re
import time
from typing import Dict, List, Optional

import requests

from daily_paper.text import normalize_arxiv_id
from daily_paper.http import (
    SemanticScholarRateLimitError,
    is_s2_rate_limited,
    record_s2_skipped_call,
    s2_request,
)

logger = logging.getLogger(__name__)


def _citation_counts_by_arxiv(rows):
    """A missing or reordered S2 response must never move another paper's count."""
    counts = {}
    for item in rows if isinstance(rows, list) else ():
        if not isinstance(item, dict):
            continue
        ids = item.get("externalIds")
        aid = ids.get("ArXiv") if isinstance(ids, dict) else None
        count = item.get("citationCount")
        if not isinstance(aid, str) or type(count) is not int or count < 0:
            continue
        aid = normalize_arxiv_id(aid)
        if aid:
            # Keep an ambiguous response unresolved, including on a third occurrence.
            counts[aid] = count if counts.get(aid, count) == count else None
    return counts


def batch_get_citation_counts(
    papers: List[Dict],
    ss_api_key: str = "",
    batch_size: int = 500,
) -> Dict[str, Optional[int]]:
    """批量获取引用数：使用 Semantic Scholar /paper/batch 接口（默认 500 篇/批）。

    返回 {paper['id']: citation_count} 字典。
    """
    result_map: Dict[str, Optional[int]] = {}

    id_pairs: list = []  # [(paper_id, arxiv_id), ...]
    for p in papers:
        aid = p.get("arxiv_id", "") or ""
        if not aid and re.match(r"^\d{4}\.\d{4,5}", str(p.get("id", ""))):
            aid = p.get("id", "")
        if aid:
            normalized = normalize_arxiv_id(aid)
            id_pairs.append((p["id"], normalized))

    if not id_pairs:
        return result_map

    batch_size = max(1, min(500, int(batch_size or 500)))
    total_batches = (len(id_pairs) + batch_size - 1) // batch_size
    consecutive_failures = 0
    max_consecutive_failures = 3

    if is_s2_rate_limited():
        record_s2_skipped_call(total_batches)
        logger.warning("Semantic Scholar 熔断器已开启，跳过 %d 批 ArXiv 引用查询", total_batches)
        for paper_id, _ in id_pairs:
            result_map[paper_id] = None
        return result_map

    logger.info("等待 API 冷却...")
    time.sleep(1)

    for i in range(0, len(id_pairs), batch_size):
        batch = id_pairs[i : i + batch_size]
        if is_s2_rate_limited():
            remaining_batches = (len(id_pairs) - i + batch_size - 1) // batch_size
            record_s2_skipped_call(remaining_batches)
            logger.warning("Semantic Scholar 熔断器已触发，跳过剩余 %d 批引用查询", remaining_batches)
            for paper_id, _ in id_pairs[i:]:
                result_map[paper_id] = None
            break

        ss_ids = [f"ArXiv:{arxiv_id}" for _, arxiv_id in batch]
        batch_num = i // batch_size + 1
        url = "https://api.semanticscholar.org/graph/v1/paper/batch"
        params = {"fields": "externalIds,citationCount"}

        try:
            resp = s2_request(
                "POST",
                url,
                params=params,
                json_body={"ids": ss_ids},
                api_key=ss_api_key,
                timeout=30,
                max_retries=2,
                retry_base_wait=30.0,
                max_retries_5xx=0,
                pace=False,
                post_fn=requests.post,
                sleep_fn=time.sleep,
            )

            if resp is not None and resp.status_code == 200:
                consecutive_failures = 0
                counts = _citation_counts_by_arxiv(resp.json())
                matched = 0
                for paper_id, arxiv_id in batch:
                    result_map[paper_id] = counts.get(arxiv_id)
                    matched += result_map[paper_id] is not None
                logger.info(
                    f"批量引用: 批次 {batch_num}/{total_batches} 完成 "
                    f"({matched}/{len(batch)} 篇命中)"
                )
            else:
                consecutive_failures += 1
                code = resp.status_code if resp is not None else "error"
                logger.warning(
                    f"批量 API 返回 {code} (批次 {batch_num}/{total_batches})"
                )
                for paper_id, _ in batch:
                    result_map[paper_id] = None

                if consecutive_failures >= max_consecutive_failures:
                    logger.warning(
                        f"连续 {max_consecutive_failures} 批次失败，跳过剩余引用查询"
                    )
                    for paper_id, _ in id_pairs[i + batch_size :]:
                        result_map[paper_id] = None
                    break

        except SemanticScholarRateLimitError as exc:
            logger.warning(f"Semantic Scholar 熔断停止批量引用查询: {exc}")
            for paper_id, _ in id_pairs[i:]:
                result_map[paper_id] = None
            break
        except Exception as e:
            consecutive_failures += 1
            logger.warning(f"批量 API 请求失败: {e}")
            for paper_id, _ in batch:
                result_map[paper_id] = None

            if consecutive_failures >= max_consecutive_failures:
                logger.warning(
                    f"连续 {max_consecutive_failures} 批次失败，跳过剩余引用查询"
                )
                for paper_id, _ in id_pairs[i + batch_size :]:
                    result_map[paper_id] = None
                break

        if i + batch_size < len(id_pairs):
            time.sleep(1.1)

    success_count = sum(1 for v in result_map.values() if v is not None)
    logger.info(
        f"批量引用查询完成: {len(result_map)} 篇，"
        f"其中 {success_count} 篇有引用数据 "
        f"({success_count * 100 // max(len(result_map), 1)}%)"
    )
    return result_map
