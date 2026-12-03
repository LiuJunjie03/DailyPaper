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
    assert query(page) == {"month": CURRENT}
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
        card(explicit, "month").focus()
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
