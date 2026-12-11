"""日期解析与校验工具"""

import re
from datetime import date, datetime


def validate_date(value: str) -> str:
    """检查字符串是否为完整的 YYYY-MM-DD 格式，不是则返回空字符串"""
    value = str(value or "")
    try:
        return date.fromisoformat(value).isoformat() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else ""
    except ValueError:
        return ""


def parse_date(value: str) -> str:
    """将宽松日期格式（含中文、斜杠、点号）解析为 YYYY-MM-DD / YYYY-MM / YYYY，保留年月精度。"""
    from daily_paper.text import clean_text
    value = clean_text(value)
    # 完整日期或年月：2024年3月15日 / 2024/3/15 / 2024-03 / 2024年3月
    match = re.search(r"((?:19|20)\d{2})[-/.年](\d{1,2})(?:[-/.月](\d{1,2}))?", value)
    if match:
        year = int(match.group(1))
        month = int(match.group(2))
        day_group = match.group(3)
        if day_group is not None:
            return validate_date(f"{year:04d}-{month:02d}-{int(day_group):02d}") or str(year)
        if validate_date(f"{year:04d}-{month:02d}-01"):
            return f"{year:04d}-{month:02d}"
        return str(year)
    # 仅年份
    match = re.search(r"(19|20)\d{2}", value)
    return match.group(0) if match else ""


def parse_english_or_iso_date(value: str) -> tuple[str, str]:
    """解析中英文/ISO 日期并严格保留精度，返回 (normalized_date, 'day'|'month'|'year'|'unknown')。"""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return "", "unknown"
    iso_day = validate_date(text)
    if iso_day:
        return iso_day, "day"
    # Handle CJK/slash/dot year-first formats such as 2026年6月15日, 2026年6月, 2026/06, 2026-06
    m_cjk = re.search(r"((?:19|20)\d{2})[-/.年](\d{1,2})(?:[-/.月](\d{1,2})日?)?", text)
    if m_cjk:
        yr = int(m_cjk.group(1))
        mo = int(m_cjk.group(2))
        day_g = m_cjk.group(3)
        if day_g is not None:
            v_day = validate_date(f"{yr:04d}-{mo:02d}-{int(day_g):02d}")
            if v_day:
                return v_day, "day"
            return f"{yr:04d}", "year"
        if validate_date(f"{yr:04d}-{mo:02d}-01"):
            return f"{yr:04d}-{mo:02d}", "month"
        return f"{yr:04d}", "year"
    if re.fullmatch(r"(19|20)\d{2}", text):
        return text, "year"
    try:
        from dateutil import parser as date_parser

        # Use two distinct default years, months, and days so omitted components are never fabricated.
        d1 = date_parser.parse(text, fuzzy=True, default=datetime(1900, 1, 1))
        d2 = date_parser.parse(text, fuzzy=True, default=datetime(1904, 2, 2))
        if d1.year >= 1900 and d1.year == d2.year:
            if d1.month != d2.month:
                return f"{d1.year:04d}", "year"
            if d1.day != d2.day:
                return f"{d1.year:04d}-{d1.month:02d}", "month"
            return d1.strftime("%Y-%m-%d"), "day"
    except (ValueError, OverflowError, ImportError):
        pass
    ym = re.search(r"(19|20)\d{2}", text)
    return (ym.group(0), "year") if ym else ("", "unknown")


def in_date_window(published: str, from_date: str, until_date: str) -> bool:
    """按日期已知精度判断是否落在窗口内：已知日/月/年明确超窗则拒绝，未知日期默认通过。"""
    pub = str(published or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub):
        if from_date and pub < from_date:
            return False
        if until_date and pub > until_date:
            return False
        return True
    if re.fullmatch(r"\d{4}-\d{2}", pub):
        if from_date and pub < from_date[:7]:
            return False
        if until_date and pub > until_date[:7]:
            return False
        return True
    if re.fullmatch(r"\d{4}", pub):
        if from_date and pub < from_date[:4]:
            return False
        if until_date and pub > until_date[:4]:
            return False
        return True
    return True
