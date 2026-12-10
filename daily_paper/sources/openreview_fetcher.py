"""OpenReview official API v2 source for AI top-conference & workshop CFD/PDE papers.

Tracks newly public submissions, workshops (ML4PhysicalSciences / AI4Science),
accepted conference papers (ICLR / NeurIPS / ICML), and rolling TMLR papers via
the official public API (https://api2.openreview.net/notes/search) with full
abstracts and direct Open-Access PDF links.
"""

from __future__ import annotations

import ast
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from requests import RequestException

from daily_paper.classify import FRONTIER_ROOT_TAG, is_intelligent_cfd_paper, is_non_paper_artifact
from daily_paper.dates import in_date_window, validate_date
from daily_paper.http import PartialSourceError, SourceSkipped, request_json
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, finalize_paper, get_impact_factor
from daily_paper.queries import flatten_queries

logger = logging.getLogger(__name__)

_LAST_OPENREVIEW_REPORT = {
    "queries_planned": 0,
    "queries_executed": 0,
    "queries_succeeded": 0,
    "queries_failed": 0,
}


def reset_last_openreview_report() -> None:
    global _LAST_OPENREVIEW_REPORT
    _LAST_OPENREVIEW_REPORT = {
        "queries_planned": 0,
        "queries_executed": 0,
        "queries_succeeded": 0,
        "queries_failed": 0,
    }


def get_last_openreview_report() -> Dict[str, int]:
    return dict(_LAST_OPENREVIEW_REPORT)

OPENREVIEW_SEARCH_URL = "https://api2.openreview.net/notes/search"

_REJECTED_OR_WITHDRAWN_MARKERS = (
    "withdrawn",
    "rejected",
    "desk rejected",
    "desk_rejected",
    "desk-rejected",
    "retracted",
)


def _unwrap_value(raw: Any) -> Any:
    """Unwrap OpenReview API v2 ``{'value': x}`` field wrappers cleanly."""
    if isinstance(raw, dict) and "value" in raw:
        return raw["value"]
    return raw


def _extract_author_name(item: Any) -> str:
    """Extract clean display name from OpenReview author string, dict, or dict-repr string."""
    if isinstance(item, dict):
        for key in ("fullname", "name", "display_name", "fullName"):
            val = str(item.get(key) or "").strip()
            if val:
                return val
        uname = str(item.get("username") or "").strip()
        if uname and not uname.startswith(("http://", "https://", "~")):
            return uname
        return ""
    if isinstance(item, str):
        text = item.strip()
        if not text:
            return ""
        if text.startswith("{") and ("fullname" in text or "username" in text or "name" in text):
            try:
                parsed = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                parsed = None
            if isinstance(parsed, dict):
                return _extract_author_name(parsed)
        return text
    return str(item or "").strip()


def _format_openreview_authors(raw_authors: Any) -> str:
    """Format OpenReview authors (strings, dicts, or double-blind empty values) cleanly."""
    if raw_authors is None:
        return ""
    if isinstance(raw_authors, dict):
        return _extract_author_name(raw_authors)
    if isinstance(raw_authors, list):
        names = [_extract_author_name(a) for a in raw_authors]
        return "; ".join(n for n in names if n)
    if isinstance(raw_authors, str):
        text = raw_authors.strip()
        if not text:
            return ""
        if "{" in text and ("fullname" in text or "username" in text):
            parts = [p.strip() for p in text.split(";")]
            names = [_extract_author_name(p) for p in parts if p]
            cleaned = "; ".join(n for n in names if n)
            if cleaned:
                return cleaned
        return text
    return str(raw_authors).strip()


def _epoch_ms_to_ymd(value: Any, *, max_date_utc=None) -> str:
    """Convert OpenReview epoch-millisecond timestamp to UTC YYYY-MM-DD (rejecting placeholder future dates)."""
    if value is None or value == "":
        return ""
    try:
        ms = float(value)
        if ms <= 0:
            return ""
        # Handle seconds vs milliseconds defensively
        sec = ms / 1000.0 if ms > 1e11 else ms
        dt = datetime.fromtimestamp(sec, tz=timezone.utc)
        upper = max_date_utc or (datetime.now(timezone.utc) + timedelta(days=1)).date()
        if 2010 <= dt.date().year and dt.date() <= upper:
            return dt.strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""
    return ""


def _resolve_note_published_date(
    note: Dict[str, Any],
    venue: str,
    venueid: str = "",
    arxiv_id: str = "",
) -> Tuple[str, str, str, str, str]:
    """Resolve publication/public release date without confusing OpenReview import timestamps for publication dates.

    Returns:
        (published, date_status, date_precision, published_raw, openreview_created_date)
    """
    venue_low = (venue or "").strip().lower()
    venueid_low = (venueid or "").strip().lower()
    is_public_import = (
        "public_article" in venueid_low
        or "archive" in venueid_low
        or bool(re.match(r"^corr\b", venue_low))
    )

    pdate_ymd = _epoch_ms_to_ymd(note.get("pdate"))
    odate_ymd = _epoch_ms_to_ymd(note.get("odate"))
    cdate_ymd = _epoch_ms_to_ymd(note.get("cdate"))
    tcdate_ymd = _epoch_ms_to_ymd(note.get("tcdate"))
    import_date = cdate_ymd or tcdate_ymd

    # For Public_Article / Archive / CoRR imports, Dec-31 pdate is treated as valid ONLY if independently corroborated (e.g. odate == pdate).
    pdate_valid = bool(pdate_ymd) and not (
        is_public_import and pdate_ymd.endswith("-12-31") and odate_ymd != pdate_ymd
    )

    chosen = ""
    chosen_field = ""
    for field, ymd in (
        ("pdate", pdate_ymd if pdate_valid else ""),
        ("odate", odate_ymd),
        ("cdate", cdate_ymd),
        ("tcdate", tcdate_ymd),
    ):
        if ymd:
            chosen = ymd
            chosen_field = field
            break

    # Guard against old conference/journal papers imported into OpenReview years later
    year_matches = [int(y) for y in re.findall(r"\b(20[12]\d)\b", venue or "")]
    if year_matches:
        venue_year = max(year_matches)
        if not chosen:
            return f"{venue_year:04d}-01-01", "approximate", "year", f"{venue_year:04d}", import_date
        chosen_year = int(chosen[:4])
        if chosen_field != "pdate" and chosen_year > venue_year:
            return f"{venue_year:04d}-01-01", "approximate", "year", f"{venue_year:04d}", import_date

    if not chosen:
        return "", "approximate", "unknown", "", import_date

    # Explicit publication / online release timestamps retain verified day-level precision
    if chosen_field in ("pdate", "odate"):
        return chosen, "reliable", "day", "", import_date

    # Public_Article / CoRR / Archive fallback to creation timestamp must NEVER be marked reliable/day
    if is_public_import:
        if chosen.endswith("-01") or chosen.endswith("-12-31"):
            m_ax = re.match(r"^(\d{2})(\d{2})\.\d{4,5}", (arxiv_id or "").strip())
            if m_ax and f"20{m_ax.group(1)}-{m_ax.group(2)}" == chosen[:7]:
                return chosen, "approximate", "month", chosen[:7], import_date
        return chosen, "approximate", "unknown", "", import_date

    return chosen, "reliable", "day", "", import_date


def _passes_intelligent_cfd_or_frontier_gate(paper: Dict[str, Any]) -> bool:
    """Keep strictly genuine Intelligent-CFD / Frontier-Solver papers from ML conferences."""
    if is_intelligent_cfd_paper(paper):
        return True
    tags = paper.get("tags") or []
    return any(
        t == "流体力学 / 智能CFD"
        or str(t).startswith("流体力学 / 智能CFD /")
        or t == FRONTIER_ROOT_TAG
        or str(t).startswith(f"{FRONTIER_ROOT_TAG} /")
        for t in tags
    )


def _parse_openreview_note(
    note: Dict[str, Any],
    from_date: str,
    until_date: str,
    config: Dict[str, Any],
    seen_ids: set,
) -> Optional[Dict[str, Any]]:
    if not isinstance(note, dict):
        return None
    forum_id = str(note.get("forum") or note.get("id") or "").strip()
    if not forum_id or forum_id in seen_ids:
        return None

    content = note.get("content") or {}
    if not isinstance(content, dict):
        return None

    title = str(_unwrap_value(content.get("title")) or "").strip()
    if not title:
        return None

    venue = str(_unwrap_value(content.get("venue")) or "").strip()
    venueid = str(_unwrap_value(content.get("venueid")) or "").strip()
    venue_low = f"{venue} {venueid}".lower()
    if any(marker in venue_low for marker in _REJECTED_OR_WITHDRAWN_MARKERS):
        return None

    raw_pdf = str(_unwrap_value(content.get("pdf")) or "").strip()
    raw_html = str(_unwrap_value(content.get("html")) or "").strip()
    raw_bib = str(_unwrap_value(content.get("_bibtex")) or "").strip()

    arxiv_id = ""
    for candidate_blob in (raw_pdf, raw_html, raw_bib):
        m_ax = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", candidate_blob, re.IGNORECASE)
        if m_ax:
            arxiv_id = m_ax.group(1)
            break

    published, date_status, date_precision, published_raw, openreview_created_date = _resolve_note_published_date(
        note,
        venue,
        venueid=venueid,
        arxiv_id=arxiv_id,
    )
    if not published or not in_date_window(published, from_date, until_date):
        return None

    authors = _format_openreview_authors(_unwrap_value(content.get("authors")))

    abstract = str(_unwrap_value(content.get("abstract")) or "").strip()
    raw_keywords = _unwrap_value(content.get("keywords")) or []
    if isinstance(raw_keywords, list):
        keywords = [str(k).strip() for k in raw_keywords if str(k).strip()]
    elif isinstance(raw_keywords, str):
        keywords = [k.strip() for k in re.split(r"[;,]", raw_keywords) if k.strip()]
    else:
        keywords = []

    code_link = str(_unwrap_value(content.get("code")) or "").strip()

    if raw_pdf.startswith(("http://", "https://")):
        pdf_url = raw_pdf
    elif raw_pdf.startswith("/"):
        pdf_url = f"https://openreview.net{raw_pdf}"
    else:
        pdf_url = f"https://openreview.net/pdf?id={forum_id}"

    paper_url = f"https://openreview.net/forum?id={forum_id}"

    is_under_review = (
        not venue
        or "submitted to" in venue_low
        or "submission" in venue_low
        or "under review" in venue_low
        or "corr" in venue_low
    )
    is_tmlr = "transactions on machine learning research" in venue_low or venue.upper() == "TMLR"
    pub_type = "preprint" if is_under_review else ("journal" if is_tmlr else "conference")

    if is_non_paper_artifact({"title": title, "publication_types": [pub_type]}):
        return None

    seen_ids.add(forum_id)
    display_venue = venue or "OpenReview"

    paper: Dict[str, Any] = {
        "id": arxiv_id or f"or-{forum_id}",
        "title": title,
        "authors": authors,
        "abstract": abstract,
        "published": published,
        "paper_url": paper_url,
        "arxiv_id": arxiv_id,
        "arxiv_url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "",
        "pdf_url": pdf_url,
        "preprint_pdf_url": f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else (pdf_url if is_under_review else ""),
        "categories": [],
        "venue": display_venue,
        "conference": display_venue,
        "publication_types": [pub_type],
        "publication_type": pub_type,
        "is_preprint": bool(is_under_review),
        "doi": "",
        "external_ids": {"OpenReview": forum_id},
        "semantic_scholar_id": "",
        "code_link": code_link if code_link.startswith(("http://", "https://")) else "",
        "tags": [],
        "official_keywords": keywords,
        "keywords": list(keywords),
        "citation_count": None,
        "impact_factor": get_impact_factor({"conference": display_venue}, IMPACT_FACTOR_TABLE),
        "source": "openreview",
        "date_source": "openreview",
        "date_status": date_status,
        "date_precision": date_precision,
    }
    if published_raw:
        paper["published_raw"] = published_raw
    if openreview_created_date and (openreview_created_date != published or date_status != "reliable"):
        paper["openreview_created_date"] = openreview_created_date
    finalized = finalize_paper(paper, config)
    if not _passes_intelligent_cfd_or_frontier_gate(finalized):
        return None
    return finalized


def fetch_openreview_papers(config: Dict[str, Any], ss_api_key: str = "", arxiv_client=None) -> List[Dict[str, Any]]:
    """Fetch recent Intelligent-CFD & Neural-PDE papers from OpenReview official API v2."""
    global _LAST_OPENREVIEW_REPORT
    reset_last_openreview_report()

    or_config = (config.get("sources") or {}).get("openreview") or {}
    if not or_config.get("enabled", False):
        logger.info("OpenReview source disabled")
        return []

    queries = flatten_queries(or_config)
    if not queries:
        logger.warning("OpenReview enabled with 0 planned queries (skipping)")
        return SourceSkipped()

    max_per_query = min(100, max(1, int(or_config.get("max_results_per_query", 50))))
    max_pages = max(1, int(or_config.get("max_pages_per_query", 1)))
    days_back = int(or_config.get("days_back", 45))
    delay_s = max(0.3, float(or_config.get("delay", 0.8)))
    wall_clock_limit = max(15.0, float(or_config.get("wall_clock_limit_seconds", 90.0)))
    deadline = time.monotonic() + wall_clock_limit

    from_date = validate_date(or_config.get("start_date", "")) or (
        datetime.now(timezone.utc) - timedelta(days=days_back)
    ).strftime("%Y-%m-%d")
    until_date = validate_date(or_config.get("end_date", ""))

    all_papers: List[Dict[str, Any]] = []
    seen_ids: set = set()
    executed = 0
    succeeded = 0
    failed = 0
    first_error = ""

    for idx, query in enumerate(queries):
        if time.monotonic() > deadline:
            failed += len(queries) - idx
            first_error = first_error or "OpenReview wall-clock deadline exceeded"
            logger.warning("OpenReview 达到墙钟上限，跳过剩余 %d/%d 条查询", len(queries) - idx, len(queries))
            break

        executed += 1
        query_ok = False
        query_added = 0
        for page in range(max_pages):
            if page > 0 and time.monotonic() > deadline:
                break
            params = {
                "term": query,
                "limit": max_per_query,
                "offset": page * max_per_query,
                "source": "forum",
            }
            try:
                data = request_json(OPENREVIEW_SEARCH_URL, params=params, timeout=20)
                if not isinstance(data, dict) or not isinstance(data.get("notes"), list):
                    raise ValueError("Invalid OpenReview search response")
            except (RequestException, ValueError, RuntimeError) as exc:
                first_error = first_error or f"{exc} (query={query!r})"
                logger.warning("OpenReview query failed (continuing): %r -> %s", query, exc)
                if not query_ok:
                    failed += 1
                break

            query_ok = True
            notes = data.get("notes") or []
            if not notes:
                break
            for note in notes:
                parsed = _parse_openreview_note(note, from_date, until_date, config, seen_ids)
                if parsed is not None:
                    all_papers.append(parsed)
                    query_added += 1
            if len(notes) < max_per_query:
                break
            if page + 1 < max_pages:
                time.sleep(delay_s)

        if query_ok:
            succeeded += 1
            logger.info("OpenReview query (%d/%d) %r: kept %d intelligent-CFD papers (total %d)", idx + 1, len(queries), query, query_added, len(all_papers))
        if idx + 1 < len(queries):
            time.sleep(delay_s)

    _LAST_OPENREVIEW_REPORT = {
        "queries_planned": len(queries),
        "queries_executed": executed,
        "queries_succeeded": succeeded,
        "queries_failed": failed,
    }

    if failed > 0 and succeeded == 0 and not all_papers:
        raise RuntimeError(f"OpenReview failed across all queries: {first_error}")
    if failed > 0:
        raise PartialSourceError(f"OpenReview partial ({succeeded}/{len(queries)} succeeded): {first_error}", all_papers)
    return all_papers
