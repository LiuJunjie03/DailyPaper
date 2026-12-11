"""文本归一化与清洗工具"""


import re
from html import unescape


def normalize_title(title: str) -> str:
    """折叠空白、转小写、去首尾空白"""
    return re.sub(r"\s+", " ", (title or "").lower().strip())


def normalize_doi(doi: str) -> str:
    """去除 DOI URL 前缀与尾随标点（保留合法成对括号），转小写"""
    if not doi:
        return ""
    val = str(doi).strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if val.startswith(prefix):
            val = val[len(prefix):].strip()
    while val and val[-1] in ".,; \t":
        val = val[:-1]
    while val.endswith(")") and val.count(")") > val.count("("):
        val = val[:-1].rstrip(".,; \t")
    while val.endswith("]") and val.count("]") > val.count("["):
        val = val[:-1].rstrip(".,; \t")
    return val


_OLD_ARXIV_ID_RE = re.compile(r"^([a-z-]+(?:\.[a-z-]+)?/\d{7})$", re.I)
_NEW_ARXIV_ID_RE = re.compile(r"(\d{4}\.\d{4,5})$")


def normalize_arxiv_id(arxiv_id: str) -> str:
    """去除 ArXiv URL/前缀、.pdf 与版本后缀，同时完整保留旧式学科分类前缀（如 physics/0601001）。"""
    if not arxiv_id:
        return ""
    val = str(arxiv_id).strip()
    val = re.sub(r"[?#].*$", "", val).strip()
    val = re.sub(r"^arxiv:\s*", "", val, flags=re.I)
    val = re.sub(
        r"^https?://(?:[^/]+\.)?arxiv\.org/(?:abs|pdf|html|e-print)/",
        "",
        val,
        flags=re.I,
    )
    val = re.sub(r"\.pdf$", "", val, flags=re.I)
    val = re.sub(r"v\d+$", "", val, flags=re.I).strip("/")
    m_old = _OLD_ARXIV_ID_RE.match(val)
    if m_old:
        return m_old.group(1).lower()
    if "/" in val:
        # Preserve embedded old-style archive/id paths like /abs/math.NA/0601001 or host/hep-th/9901001
        m_emb = re.search(r"(?:^|/)([a-z-]+(?:\.[a-z-]+)?/\d{7})$", val, re.I)
        if m_emb:
            return m_emb.group(1).lower()
        val = val.rsplit("/", 1)[-1]
    val = re.sub(r"^arxiv\.", "", val, flags=re.I)
    return val


def term_in_text(text: str, term: str) -> bool:
    """在文本中搜索术语（带词边界，大小写不敏感）"""
    if not term or not text:
        return False
    pattern = r"\b" + re.escape(term) + r"\b"
    return bool(re.search(pattern, text, re.IGNORECASE))


def clean_text(text: str) -> str:
    """清理文本：移除 HTML 标签、折叠空白、解码 HTML 实体"""
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", unescape(text)).strip()


_SUBSCRIPT_MAP = str.maketrans("0123456789+-=()aeoxhklmnpst", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜ")
_SUPERSCRIPT_MAP = str.maketrans("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ")
_SCHOLARLY_TAG_RE = re.compile(
    r"</?(?:i|em|b|strong|scp|u|small|font|span|p|br|title|subtitle|jats:[a-zA-Z0-9_-]+|mml:[a-zA-Z0-9_-]+)(?:\s[^>]*)?>",
    re.IGNORECASE,
)


def _convert_sub(match: re.Match) -> str:
    inner = re.sub(r"<[^>]+>", "", match.group(1) or "").strip()
    if not inner:
        return ""
    if all(ch in "0123456789+-=()aeoxhklmnpst/" for ch in inner):
        return inner.translate(_SUBSCRIPT_MAP)
    return f"_{inner}"


def _convert_sup(match: re.Match) -> str:
    inner = re.sub(r"<[^>]+>", "", match.group(1) or "").strip()
    if not inner:
        return ""
    if all(ch in "0123456789+-=()ni" for ch in inner):
        return inner.translate(_SUPERSCRIPT_MAP)
    return f"^{inner}"


def clean_scientific_text(text: str) -> str:
    """Normalize Crossref/JATS/HTML inline tags (e.g. CO <sub>2</sub> -> CO₂, <scp>, <i>, &amp;eacute;) cleanly."""
    if not text:
        return ""
    raw = str(text)
    # Unescape up to twice so '&amp;eacute;' -> 'é' and '&lt;b&gt;' -> '<b>' (for scholarly tags only)
    for _ in range(2):
        if "&" in raw:
            raw = unescape(raw)
    raw = re.sub(r"<(?:jats:)?sub(?:\s[^>]*)?>(.*?)</(?:jats:)?sub>", _convert_sub, raw, flags=re.IGNORECASE | re.DOTALL)
    raw = re.sub(r"<(?:jats:)?sup(?:\s[^>]*)?>(.*?)</(?:jats:)?sup>", _convert_sup, raw, flags=re.IGNORECASE | re.DOTALL)
    raw = _SCHOLARLY_TAG_RE.sub(" ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    # Remove spurious spaces introduced around chemical/math subscripts & superscripts (e.g. 'CO ₂' -> 'CO₂', 'N ₂ -O ₂' -> 'N₂-O₂')
    raw = re.sub(r"([A-Za-z0-9)\]])\s+([₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜ⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ]+)", r"\1\2", raw)
    raw = re.sub(r"([₀₁₂₃₄₅₆₇₈₉]+)\s+((?:O|H|N|C|F|S|P|Cl|Br)(?![a-z]))", r"\1\2", raw)
    raw = re.sub(r"([₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹])\s*-\s*([A-Z])", r"\1-\2", raw)
    return raw
