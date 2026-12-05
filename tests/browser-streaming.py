"""Browser checks for default month, canceled requests, and dashboard controls."""
import argparse
import json
import re
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, expect, sync_playwright


DOCS = Path(__file__).resolve().parents[1] / "docs"
INDEX = json.loads((DOCS / "data/index.json").read_text(encoding="utf-8"))
COUNTS = {row["month"]: row["count"] for row in INDEX}
TOTAL = sum(COUNTS.values())
CURRENT = "2026-12"
TODAY = "2026-12-03"
FIXED_NOW = datetime(2026, 12, 3, 3, tzinfo=timezone.utc)
MONTH_FILE = re.compile(r"/data/\d{4}-[\w-]+\.json(?:\?|$)")
BADGE = "再次点击恢复默认"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def card(page, action):
    return page.locator(f'[data-summary-action="{action}"]')


def click_card(page, action):
    card(page, action).evaluate("element => element.click()")


def select_month(page, month):
    page.locator(f'[data-month="{month}"]').evaluate("element => element.click()")


def query(page):
    return {key: values[0] for key, values in parse_qs(urlsplit(page.url).fragment).items()}


def result_count(page, count):
    expect(page.locator("#resultsCount")).to_have_text(f"显示 {count} 篇论文")


def badge(page, action):
    return card(page, action).evaluate("element => getComputedStyle(element, '::after').content")


def get_page(browser):
    page = browser.new_page(timezone_id="Asia/Shanghai")
    page.clock.set_fixed_time(FIXED_NOW)
    return page


def open_page(page, url):
    for attempt in range(3):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=40000)
            return
        except Error:
            if attempt == 2:
                raise


def check_defaults_and_cards(page, requests):
    picker = page.locator("#dailyDatePicker")
    expect(page.locator(".month-btn.active")).to_have_attribute("data-month", CURRENT)
    expect(page.locator(".summary-action.active")).to_have_count(0)
    expect(picker).to_have_value(TODAY)
    result_count(page, COUNTS[CURRENT])
    assert not query(page)
    assert len(requests) == 1 and CURRENT in requests[0].url
    assert page.evaluate("!performance.getEntriesByType('resource').some(e => e.name.includes('data/index.json'))")

    for action in ("today", "month", "pdf", "published", "smart-cfd", "early-access"):
        current = card(page, action)
        current.hover()
        assert badge(page, action) == "none", action
        page.mouse.move(0, 0)
        click_card(page, action)
        expect(current).to_have_class(re.compile(r"\bactive\b"))
        assert badge(page, action) == "none", action
        if action == "month":
            assert query(page)["month"] == CURRENT
        if action == "today":
            assert query(page)["date"] == TODAY
        current.hover()
        assert BADGE in badge(page, action), action
        assert current.evaluate("""el => {
            const badge = getComputedStyle(el, '::after');
            return getComputedStyle(el).position === 'relative' && badge.position === 'absolute'
                && parseFloat(badge.right) >= 0 && badge.zIndex === '2';
        }""")
        click_card(page, action)
        expect(current).not_to_have_class(re.compile(r"\bactive\b"))
        assert not query(page), page.url
        result_count(page, COUNTS[CURRENT])
    assert len(requests) == 1, [request.url for request in requests]
    print("Default: one month request, six inactive cards; all six toggles and hover badges passed. "
          "Today/month reset added zero requests.", flush=True)

    picker.fill(TODAY)
    # Filling the already displayed date is a no-op in a native date input.
    picker.dispatch_event("change")
    expect(page.locator(".no-results")).to_contain_text(
        f"该日期（{TODAY}）暂无发表记录，所属月份 {CURRENT} 共收录 {COUNTS[CURRENT]} 篇"
    )
    expect(page.locator("#show-month-results")).to_have_text(f"查看该月全部 ({COUNTS[CURRENT]} 篇)")
    page.locator("#show-month-results").click()
    result_count(page, COUNTS[CURRENT])
    assert query(page) == {}
    assert len(requests) == 1
    page.locator("#searchInput").fill("no-match-zx751bcc")
    expect(page.locator(".no-results")).to_contain_text("没有匹配的论文")
    expect(page.locator("#loading-indicator")).to_have_count(0)
    page.locator("#searchInput").fill("")
    result_count(page, COUNTS[CURRENT])
    print("Empty date: explanatory message and cached month shortcut passed; "
          "empty search leaves no lazy-loading indicator.", flush=True)


def check_cancellation(page):
    held = []
    failed = []
    page.on("requestfailed", lambda request: failed.append(request))

    def hold(route):
        held.append(route)

    page.route(MONTH_FILE, hold)
    select_month(page, "all")
    expect(page.locator("#resultsCount")).to_contain_text(f"加载全部月份中 (1/{len(INDEX)})")
    wait_for_events(page, lambda: len(held) >= 4)
    assert query(page) == {"month": "all"}
    assert len(held) == 4
    old_batch = list(held)

    click_card(page, "pdf")
    expect(card(page, "pdf")).to_have_class(re.compile(r"\bactive\b"))
    assert query(page) == {"month": "all", "pdf": "available"}
    click_card(page, "published")
    assert query(page)["status"] == "published"
    search = page.locator("#searchInput")
    search.fill("flow")
    page.wait_for_function("location.hash.includes('q=flow')")
    search.fill("")
    page.wait_for_function("!location.hash.includes('q=')")
    assert len(held) == 4
    assert all(route.request not in failed for route in old_batch)
    assert page.locator("#loadStatus").inner_text() == ""

    start = monotonic()
    select_month(page, CURRENT)
    assert query(page) == {"month": CURRENT, "pdf": "available", "status": "published"}
    expect(card(page, "pdf")).to_have_class(re.compile(r"\bactive\b"))
    wait_for_events(page, lambda: all(route.request in failed for route in old_batch))
    assert all("ABORTED" in (route.request.failure or "") for route in old_batch)
    assert len(held) == 4
    cached_ms = (monotonic() - start) * 1000
    assert page.locator("#loadStatus").inner_text() == ""
    page.unroute(MONTH_FILE)
    click_card(page, "pdf")
    click_card(page, "published")
    result_count(page, COUNTS[CURRENT])
    print(f"All: four simultaneous requests, (1/{len(INDEX)}) progress; PDF, published and search "
          f"kept all four requests. The cached month switch canceled four requests ({cached_ms:.0f} ms).",
          flush=True)


def wait_for_events(page, predicate):
    deadline = monotonic() + 8
    while not predicate() and monotonic() < deadline:
        page.wait_for_timeout(20)
    assert predicate(), "Timed out waiting for observed network events"


def check_history(page):
    select_month(page, "2026-07")
    result_count(page, COUNTS["2026-07"])
    expect(page.locator("#dailyDatePicker")).to_have_value("2026-07-01")
    assert query(page) == {"month": "2026-07"}
    page.locator("#dateNextBtn").click()
    expect(page.locator("#dailyDatePicker")).to_have_value("2026-07-02")
    assert query(page) == {"date": "2026-07-02"}
    page.locator("#dailyDatePicker").fill("2026-07-23")
    expect(card(page, "today").locator(".summary-value")).to_have_text("24")
    page.locator("#dailyDatePicker").fill("")
    result_count(page, COUNTS[CURRENT])
    assert not query(page)
    print("History: July calendar opened on July 1; next day stayed in July; July 23 = 24; "
          "clearing date restored December.", flush=True)


def check_month_card(page, requests):
    month = card(page, "month")
    picker = page.locator("#monthlyPicker")
    day = page.locator("#dailyDatePicker")
    previous = page.locator("#monthPrevBtn")
    following = page.locator("#monthNextBtn")
    expect(page.locator("button button")).to_have_count(0)
    assert picker.get_attribute("max") is None

    def verify_month(ym):
        count = COUNTS.get(ym, 0)
        expect(picker).to_have_value(ym)
        expect(month.locator(".summary-value")).to_have_text(str(count))
        expect(month.locator(".summary-label")).to_have_text("本月新增" if ym == CURRENT else "当月新增")
        expect(month.locator(".summary-detail")).to_contain_text(ym)
        expect(month.locator("button.month-filter")).to_have_attribute("aria-pressed", "true")
        expect(day).to_have_value(TODAY if ym == CURRENT else f"{ym}-01")
        result_count(page, count)
        assert query(page) == {"month": ym}

    expect(picker).to_have_value(CURRENT)
    previous.click()
    verify_month("2026-11")
    for ym in ("2026-12", "2027-01", "2027-02", "2027-03", "2027-04"):
        following.click()
        verify_month(ym)
    request_total = len(requests)
    following.click()
    verify_month("2027-05")
    expect(page.locator(".no-results")).to_have_text("该月暂无收录论文")
    assert len(requests) == request_total
    assert not any("2027-05" in request.url for request in requests)
    click_card(page, "month")
    result_count(page, COUNTS[CURRENT])
    assert not query(page)

    def choose_october_day():
        day.fill("2026-10-16")
        expect(card(page, "today").locator(".summary-value")).to_have_text(str(
            sum(1 for p in json.loads((DOCS / "data/2026-10.json").read_text(encoding="utf-8")) if p.get("published") == "2026-10-16")
        ))
        expect(picker).to_have_value("2026-10")
        expect(month.locator(".summary-value")).to_have_text(str(COUNTS["2026-10"]))
        expect(month.locator(".summary-detail")).to_have_text(f"2026-10 | 上月 {COUNTS['2026-09']} 篇")
        diff = COUNTS["2026-10"] - COUNTS["2026-09"]
        sign = "+" if diff > 0 else ("−" if diff < 0 else "")
        expect(month.locator(".summary-compare")).to_have_text(f"较上月 {sign}{abs(diff)} 篇")
        expect(month.locator("button.month-filter")).to_have_attribute("aria-pressed", "false")

    choose_october_day()
    previous.click()
    verify_month("2026-09")
    choose_october_day()
    following.click()
    verify_month("2026-11")
    choose_october_day()
    month.locator(".month-filter").click()
    verify_month("2026-10")
    month.locator(".month-filter").click()
    result_count(page, COUNTS[CURRENT])
    expect(month.locator(".month-filter")).to_have_attribute("aria-pressed", "false")
    assert not query(page)
    picker.fill("2027-02")
    verify_month("2027-02")
    click_card(page, "month")
    result_count(page, COUNTS[CURRENT])
    print("Month controls: November 854, December 108, January 31, February 13, "
          "May 0 without a request; October 16 has 40 of 794. Previous, next, "
          "whole-month selection, future date sync and cached reset passed.", flush=True)


def check_research_tools(page):
    import bibtexparser

    panel = page.locator(".filter-panel")
    panel.evaluate("el => el.open = true")
    year_2026 = panel.locator('[data-year="2026"]')
    year_2026.click()
    grid = panel.locator(".month-filters")
    visible, total, height, flat = grid.evaluate("""grid => {
        const buttons = [...grid.querySelectorAll('.month-btn')];
        const hidden = buttons.map(button => button.hidden);
        const groupedHeight = grid.getBoundingClientRect().height;
        buttons.forEach(button => { button.hidden = false; });
        const flatHeight = grid.getBoundingClientRect().height;
        buttons.forEach((button, i) => { button.hidden = hidden[i]; });
        return [hidden.filter(value => !value).length, buttons.length, groupedHeight, flatHeight];
    }""")
    assert visible <= 13 and total == 74
    assert height < flat * .3, (height, flat)
    panel.locator('[data-year="2025"]').click()
    expect(panel.locator('[data-month="2025-12"]')).to_be_visible()
    panel.locator('[data-month="2025-12"]').click()
    assert query(page)["month"] == "2025-12"
    panel.locator('[data-window="7"]').click()
    expect(page.locator('[data-clear-filter="window"]')).to_contain_text("近7天")
    expect(page.locator(".paper-card").first).to_be_visible()
    dates = page.locator(".paper-card").evaluate_all("cards => cards.map(card => card.dataset.date)")
    assert dates and all("2026-11-27" <= day <= TODAY for day in dates)
    page.locator('[data-clear-filter="window"]').click()
    select_month(page, "2026-07")
    result_count(page, COUNTS["2026-07"])

    category = panel.locator(".category-filters")
    for label in ("智能 CFD", "传统流体与 CFD", "前沿求解与训练算法"):
        category.get_by_role("button", name=re.compile("^" + label + r" \(")).click()
        assert "category" in query(page)
    category.get_by_role("button", name=re.compile(r"^全部领域 \(")).click()
    expect(page.locator(".paper-card").first).to_be_visible()
    page.locator(".paper-card").first.locator("[data-card-category]").first.click()
    expect(page.locator('[data-clear-filter="category"]')).to_be_visible()
    page.locator('[data-clear-filter="category"]').click()
    panel.locator("#venueTier").select_option("cfd")
    expect(page.locator('[data-clear-filter="tier"]')).to_contain_text("核心刊")
    assert 0 < int(re.search(r"\d+", page.locator("#resultsCount").inner_text()).group()) < COUNTS["2026-07"]
    panel.locator("#sourceGroup").select_option("international")
    assert query(page)["source"] == "international"
    panel.locator("#hasCode").check()
    expect(page.locator('[data-clear-filter="code"]')).to_be_visible()
    page.locator('[data-clear-filter="tier"]').click()
    assert "tier" not in query(page) and query(page)["source"] == "international"
    page.locator('[data-clear-filter="all"]').click()
    result_count(page, COUNTS[CURRENT])
    assert not query(page)

    select_month(page, "2026-07")
    result_count(page, COUNTS["2026-07"])
    page.locator(".paper-card [data-card-keyword]").first.click()
    expect(page.locator('[data-clear-filter="kw"]')).to_be_visible()
    assert page.locator("#searchInput").input_value() == ""
    page.locator('[data-clear-filter="kw"]').click()
    search = page.locator("#searchInput")
    search.fill("WENO finite")
    expect(page.locator(".paper-title mark.search-hit").filter(has_text="WENO").first).to_be_visible()
    expect(page.locator(".paper-title mark.search-hit").filter(has_text=re.compile("finite", re.I)).first).to_be_visible()
    assert page.evaluate("""async () => {
        const url = Array.from(document.querySelectorAll('link[rel=modulepreload]'))
            .find(link => link.href.includes('/utils.js')).href;
        const {highlightSearch} = await import(url);
        const template = document.createElement('template');
        template.innerHTML = highlightSearch('WENO <img> [a+b] neural', 'weno <img> [a+b]');
        return !template.content.querySelector('img')
            && template.content.querySelectorAll('mark').length === 3
            && template.content.textContent.includes('<img>');
    }""")
    first = page.locator(".paper-card").first
    paper_id = first.get_attribute("data-paper-id")
    first.locator(".favorite-paper").click()
    expect(first.locator(".favorite-paper")).to_have_text("★ 已收藏")
    first.locator(".paper-title a").evaluate("link => { link.addEventListener('click', e => e.preventDefault(), {once:true}); link.click(); }")
    expect(first.locator(".read-badge")).to_be_visible()
    page.reload(wait_until="domcontentloaded")
    page.locator("#myFavorites").click()
    result_count(page, 1)
    first = page.locator(".paper-card").first
    assert first.get_attribute("data-paper-id") == paper_id
    expect(first.locator(".read-badge")).to_be_visible()
    first.locator(".paper-checkbox").check()
    with page.expect_download() as download:
        page.locator("#exportBib").click()
    file = download.value
    assert file.suggested_filename == "dailypaper-export.bib"
    library = bibtexparser.parse_file(str(file.path()))
    assert len(library.entries) == 1 and not library.failed_blocks
    assert library.entries[0].entry_type in {"article", "inproceedings", "misc"}
    page.locator('[data-clear-filter="all"]').click()
    result_count(page, COUNTS[CURRENT])
    page.evaluate("window.scrollTo(0, 800)")
    expect(page.locator("#backToTop")).to_be_visible()
    page.locator("#backToTop").click()
    expect(page.locator("#backToTop")).to_be_hidden()
    print(f"Research tools: {visible}/{total} month buttons, grid {height:.0f}px vs {flat:.0f}px; "
          "three category roots, venue/source/code filters, chips/reset, keyword and safe AND highlighting, "
          "favorites and read after reload, parsed BibTeX and back-to-top passed.", flush=True)


def check_retry(browser, base_url):
    page = get_page(browser)
    failed = []
    path = "**/data/2026-07.json*"

    def fail(route):
        failed.append(route.request.url)
        route.abort("connectionclosed")

    page.route(path, fail)
    open_page(page, base_url + "#date=2026-07-23")
    expect(page.locator("#loadStatus")).to_contain_text("加载失败：2026-07")
    expect(card(page, "today").locator(".summary-value")).to_have_text("—")
    assert len(failed) == 3
    page.unroute(path)
    page.locator("#loadStatus button").click()
    expect(card(page, "today").locator(".summary-value")).to_have_text("24")
    expect(page.locator("#loadStatus")).to_have_text("")
    page.close()
    print("Retry: three failed attempts show an unavailable count; manual retry recovered 24.", flush=True)


def run_checks(base_url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = get_page(browser)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        requests = []
        page.on("request", lambda request: requests.append(request) if MONTH_FILE.search(request.url) else None)
        start = monotonic()
        open_page(page, base_url)
        page.locator(".paper-card").first.wait_for(timeout=100000)
        print(f"First card visible in {monotonic() - start:.2f} s.", flush=True)
        check_defaults_and_cards(page, requests)
        check_cancellation(page)
        check_history(page)
        check_month_card(page, requests)
        check_research_tools(page)
        select_month(page, "all")
        expect(page.locator("#resultsCount")).to_contain_text("加载全部月份中 (")
        result_count(page, TOTAL)
        expect(page.locator("#loadStatus")).to_have_text("")
        assert query(page) == {"month": "all"}
        print(f"All complete: {TOTAL} papers across {len(INDEX)} months.", flush=True)
        check_retry(browser, base_url)
        explicit = get_page(browser)
        open_page(explicit, base_url + f"#month={CURRENT}")
        result_count(explicit, COUNTS[CURRENT])
        expect(card(explicit, "month")).to_have_class(re.compile(r"\bactive\b"))
        explicit.mouse.move(0, 0)
        explicit.keyboard.press("Tab")
        card(explicit, "month").locator(".month-filter").focus()
        assert BADGE in badge(explicit, "month")
        explicit.keyboard.press("Enter")
        expect(card(explicit, "month")).not_to_have_class(re.compile(r"\bactive\b"))
        assert not query(explicit)
        print("Explicit month hash and keyboard-focus badge/reset passed.", flush=True)
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="Test the deployed build instead of a local static server")
    args = parser.parse_args()
    expect.set_options(timeout=180000)
    if args.url:
        run_checks(args.url)
    else:
        with ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=DOCS)) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                run_checks(f"http://127.0.0.1:{server.server_port}/")
            finally:
                server.shutdown()
