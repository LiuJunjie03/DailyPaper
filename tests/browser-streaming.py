"""Real-browser regression checks. Requires Playwright and Edge."""
import argparse
import json
import re
from collections import Counter
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
MONTHS = json.loads((DOCS / "data/index.json").read_text(encoding="utf-8"))
COUNTS = {entry["month"]: entry["count"] for entry in MONTHS}
TOTAL = sum(COUNTS.values())
FIXED_NOW = datetime(2026, 12, 3, 3, tzinfo=timezone.utc)
TODAY = "2026-12-03"
CURRENT = "2026-12"
TARGET = "2026-07"
SMART_CFD = "流体力学 / 智能CFD"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def card(page, action):
    return page.locator(f'[data-summary-action="{action}"]')


def month_button(page, month):
    return page.locator(f'[data-month="{month}"]')


def query(page):
    return {key: values[0] for key, values in parse_qs(urlsplit(page.url).fragment).items()}


def click_card(page, action):
    # Target the card itself, including the date card's blank area.
    card(page, action).evaluate("(element) => element.click()")


def result_count(page, count):
    expect(page.locator("#resultsCount")).to_have_text(f"显示 {count} 篇论文")


def wait_for_total(page):
    result_count(page, TOTAL)
    expect(page.locator("#loadStatus")).to_have_text("")


def toggle_cards(page):
    expected = {
        "today": ("date", TODAY), "month": ("month", CURRENT),
        "pdf": ("pdf", "available"), "published": ("status", "published"),
        "smart-cfd": ("category", SMART_CFD), "early-access": ("special", "early-access"),
    }
    for action, (key, value) in expected.items():
        click_card(page, action)
        assert "active" in card(page, action).get_attribute("class").split(), action
        assert query(page).get(key) == value, (action, page.url)
        if action in ("today", "month"):
            expect(month_button(page, CURRENT)).to_have_class(re.compile(r"\bactive\b"))
            if action == "month":
                result_count(page, COUNTS[CURRENT])
        else:
            assert page.locator(".paper-card").count() > 0, action
        click_card(page, action)
        assert "active" not in card(page, action).get_attribute("class").split(), action
        assert key not in query(page), (action, page.url)

    page.evaluate("""() => {
        const month = document.querySelector('[data-summary-action="month"]');
        month.click();
        if (!month.classList.contains('active')) throw Error('month did not activate');
        month.click();
        if (month.classList.contains('active')) throw Error('month did not reset');
    }""")
    expect(month_button(page, "all")).to_have_class(re.compile(r"\bactive\b"))


def check_days(page, july):
    day_counts = Counter(row["published"] for row in july)
    picker = page.locator("#dailyDatePicker")
    today = card(page, "today")
    for day in ("2026-07-23", "2026-07-01"):
        if picker.input_value() != day:
            picker.fill(day)
        expect(today.locator(".summary-value")).to_have_text(str(day_counts[day]))
        assert day_counts[day] > 0
    for selector, day in (("#datePrevBtn", "2026-06-30"), ("#dateNextBtn", "2026-07-01")):
        page.locator(selector).click()
        expect(picker).to_have_value(day)
        assert query(page)["date"] == day
    expect(today.locator(".summary-detail")).to_have_text(f"所属月份 {TARGET} 共 {len(july)} 篇")
    assert today.evaluate("""el => {
        const badge = getComputedStyle(el, '::after');
        return el.clientWidth > 0 && getComputedStyle(el).position === 'relative'
            && badge.position === 'absolute' && parseFloat(badge.right) >= 0
            && badge.content.includes('再次点击恢复默认');
    }""")
    click_card(page, "today")
    wait_for_total(page)
    expect(picker).to_have_value(TODAY)
    print(f"C: direct date link, date picker, prev/next, badge and reset passed. "
          f"Jul 23={day_counts['2026-07-23']}, Jul 1={day_counts['2026-07-01']}.", flush=True)


def run_checks(base_url):
    july = json.loads((DOCS / f"data/{TARGET}.json").read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(timezone_id="Asia/Shanghai")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.clock.set_fixed_time(FIXED_NOW)
        page.add_init_script(r"""(() => {
            const fetchOriginal = window.fetch.bind(window);
            const blocked = new Promise(resolve => { window.releaseOtherMonths = resolve; });
            window.fetch = async (url, ...options) => {
                const month = String(url).match(/data\/(\d{4}-[\w-]+)\.json/);
                if (month && !['2026-11', '2026-12'].includes(month[1])) await blocked;
                return fetchOriginal(url, ...options);
            };
        })()""")
        started = monotonic()
        page.goto(base_url, wait_until="commit")
        page.locator(".paper-card").first.wait_for()
        initial_seconds = monotonic() - started
        expect(month_button(page, "all")).to_have_class(re.compile(r"\bactive\b"))
        expect(page.locator(".summary-action.active")).to_have_count(0)
        expect(page.locator("#loadStatus")).to_contain_text("已加载 2/")
        assert not urlsplit(page.url).fragment
        assert page.locator(".paper-card").count() >= 20
        assert page.evaluate("""!performance.getEntriesByType('resource')
            .some(e => /data\\/index\\.json/.test(e.name))""")

        toggle_cards(page)
        click_card(page, "early-access")
        click_card(page, "pdf")
        assert query(page)["special"] == "early-access"
        page.locator('[data-language="en"]').first.evaluate("element => element.click()")
        page.locator('[data-sort="date-asc"]').first.evaluate("element => element.click()")
        page.locator("#searchInput").fill("flow")
        page.wait_for_function("location.hash.includes('q=flow')")
        assert query(page)["special"] == "early-access"
        click_card(page, "pdf")
        click_card(page, "early-access")
        page.locator('[data-language="all"]').first.evaluate("element => element.click()")
        page.locator('[data-sort="date-desc"]').first.evaluate("element => element.click()")
        page.locator("#searchInput").fill("")
        page.wait_for_function("!location.hash")
        page.evaluate("""() => {
            const first = document.querySelector('.paper-card');
            window.firstRendered = first;
            first.scrollIntoView();
            window.releaseOtherMonths();
        }""")
        wait_for_total(page)
        expect(page.locator(".summary-action.active")).to_have_count(0)
        assert page.evaluate("window.firstRendered.isConnected")
        print(f"A: first cards in {initial_seconds:.2f}s, 2 months streamed first, "
              f"final {TOTAL}, no active cards, reading DOM preserved.", flush=True)
        print("D/loading: six toggles, rapid month double click and combined filters passed.", flush=True)

        for month in ("2026-11", "2026-07", "2026-12", "all"):
            month_button(page, month).evaluate("element => element.click()")
            result_count(page, COUNTS.get(month, TOTAL))
            expect(page.locator("#loadStatus")).to_have_text("")
        print("B: all requested month transitions passed.", flush=True)
        toggle_cards(page)
        wait_for_total(page)
        print("D/complete: all six toggles and rapid month double click passed.", flush=True)

        date_page = browser.new_page(timezone_id="Asia/Shanghai")
        date_page.on("pageerror", lambda error: errors.append(str(error)))
        date_page.clock.set_fixed_time(FIXED_NOW)
        requests = []

        def fail_request(route):
            requests.append(route.request.url)
            route.abort("connectionclosed")

        route_pattern = "**/data/2026-07.json*"
        date_page.route(route_pattern, fail_request)
        date_page.goto(base_url + "#month=2026-07&date=2026-07-23", wait_until="commit")
        expect(date_page.locator("#loadStatus")).to_contain_text("加载失败：2026-07")
        expect(card(date_page, "today").locator(".summary-value")).to_have_text("—")
        assert len(requests) == 3
        date_page.unroute(route_pattern)
        date_page.locator("#loadStatus button").click()
        day_count = sum(row["published"] == "2026-07-23" for row in july)
        expect(card(date_page, "today").locator(".summary-value")).to_have_text(str(day_count))
        expect(date_page.locator("#loadStatus")).to_have_text("")
        print(f"B/failure: three failed attempts, unavailable marker and successful retry ({day_count}).",
              flush=True)
        check_days(date_page, july)
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="Test a deployed copy of docs/ instead of serving it locally")
    args = parser.parse_args()
    expect.set_options(timeout=150000)
    if args.url:
        run_checks(args.url)
    else:
        handler = partial(QuietHandler, directory=DOCS)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                run_checks(f"http://127.0.0.1:{server.server_port}/")
            finally:
                server.shutdown()
