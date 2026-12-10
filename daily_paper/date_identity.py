"""Shared publication-date extraction and candidate identity-matching helpers."""

import re
from typing import Any, Dict, List, Optional, Tuple

from daily_paper.dates import validate_date
from daily_paper.enrich import title_matches
from daily_paper.merge import _author_signature, _split_authors
from daily_paper.text import normalize_doi


def is_complete_publication_date(value: str) -> bool:
    """Strictly validate a complete proleptic Gregorian YYYY-MM-DD date string."""
    return bool(validate_date(str(value or "").strip()))


def _extract_surnames_and_initials(raw_authors: Any) -> List[Tuple[str, str]]:
    if not raw_authors:
        return []
    parts: List[str] = []
    if isinstance(raw_authors, list):
        for item in raw_authors:
            if isinstance(item, dict):
                given = str(item.get("given") or "").strip()
                family = str(item.get("family") or "").strip()
                full = str(item.get("name") or item.get("fullname") or "").strip()
                if family and given:
                    parts.append(f"{given} {family}")
                elif full:
                    parts.append(full)
                elif family:
                    parts.append(family)
            elif item:
                parts.extend(_split_authors(str(item)))
    else:
        parts.extend(_split_authors(str(raw_authors)))

    ignored = {"anonymous", "unknown", "et", "al", "and", "the", "none"}
    sigs: List[Tuple[str, str]] = []
    for part in parts:
        sn, init = _author_signature(part)
        if len(sn) >= 2 and sn not in ignored:
            sigs.append((sn, init))
        for zh in re.findall(r"[\u3400-\u9fff]{2,}", part):
            if zh not in ignored:
                sigs.append((zh, ""))
    return sigs


def candidate_matches_paper(
    paper: Dict,
    cand_title: str,
    *,
    cand_doi: str = "",
    cand_authors: Any = None,
) -> bool:
    """Verify whether a metadata candidate belongs to the same paper (DOI, title, and authors)."""
    orig_doi = normalize_doi(paper.get("doi") or "")
    c_doi = normalize_doi(cand_doi or "")
    if orig_doi and c_doi and orig_doi != c_doi:
        return False

    orig_title = str(paper.get("title") or "").strip()
    c_title = str(cand_title or "").strip()
    if not c_title or not title_matches(orig_title, c_title):
        return False

    orig_sigs = _extract_surnames_and_initials(paper.get("authors"))
    cand_sigs = _extract_surnames_and_initials(cand_authors)
    if orig_sigs and cand_sigs:
        surnames_a = {s for s, _ in orig_sigs}
        surnames_b = {s for s, _ in cand_sigs}
        if not (surnames_a & surnames_b):
            return False
        if len(orig_sigs) == 1 and len(cand_sigs) == 1:
            (_, init_a), (_, init_b) = orig_sigs[0], cand_sigs[0]
            if init_a and init_b and init_a != init_b:
                return False

    return True


def select_consistent_candidate_result(candidates: List[Dict]) -> Optional[Dict]:
    """Adopt a matched result only when all consistent candidates agree on a valid date."""
    valid = [c for c in candidates if isinstance(c, dict) and is_complete_publication_date(c.get("published", ""))]
    if not valid:
        return None
    distinct_dates = {str(c["published"]) for c in valid}
    if len(distinct_dates) > 1:
        return None
    return valid[0]


def date_from_crossref_parts(value: Dict) -> str:
    """Extract and strictly validate YYYY-MM-DD from Crossref date-parts."""
    parts = (value or {}).get("date-parts") or []
    if not parts or not parts[0] or len(parts[0]) < 3:
        return ""
    try:
        year, month, day = int(parts[0][0]), int(parts[0][1]), int(parts[0][2])
    except (TypeError, ValueError):
        return ""
    if not (1900 <= year <= 2100):
        return ""
    return validate_date(f"{year:04d}-{month:02d}-{day:02d}")


def extract_crossref_date_with_status(item: Dict, source_prefix: str = "crossref") -> Tuple[str, str, str]:
    """Extract (date, date_status, source_label), checking publication fields before created/deposited."""
    for field in ("published-online", "published-print", "published"):
        date = date_from_crossref_parts((item or {}).get(field) or {})
        if date:
            return date, "reliable", source_prefix
    created_date = date_from_crossref_parts((item or {}).get("created") or {})
    if created_date:
        return created_date, "metadata_created", f"{source_prefix}_created"
    deposited_date = date_from_crossref_parts((item or {}).get("deposited") or {})
    if deposited_date:
        return deposited_date, "metadata_deposited", f"{source_prefix}_deposited"
    return "", "", ""
