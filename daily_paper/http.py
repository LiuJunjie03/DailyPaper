"""HTTP 请求工具：统一重试、超时、User-Agent"""

import os
import time
from typing import Dict, Optional

import requests

# 统一 User-Agent（Crossref/OpenAlex polite pool 可通过 CROSSREF_MAILTO 环境变量设置邮箱）
_MAILTO = os.environ.get("CROSSREF_MAILTO", "")
USER_AGENT = f"DailyPaperBot/1.0 (mailto:{_MAILTO})" if _MAILTO else "DailyPaperBot/1.0"


class SourceSkipped(list):
    """Source intentionally unavailable in this environment."""


class PartialSourceError(RuntimeError):
    """A source failed after collecting usable records."""

    def __init__(self, message, papers):
        super().__init__(message)
        self.papers = papers


def request_json(url: str, params: Optional[Dict] = None, timeout: int = 20) -> Optional[Dict]:
    """通用 JSON GET 请求，429 自动重试（最多 3 次）"""
    for attempt in range(3):
        try:
            resp = requests.get(url, params=params, timeout=timeout,
                                headers={"User-Agent": USER_AGENT})
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 429:
                if attempt == 2:
                    resp.raise_for_status()
                time.sleep(5 * (attempt + 1))
                continue
            resp.raise_for_status()
            raise ValueError(f"Unexpected HTTP status {resp.status_code}")
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2)
    raise RuntimeError("HTTP retries exhausted")
