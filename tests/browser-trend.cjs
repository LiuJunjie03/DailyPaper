const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../scripts/templates/trend-chart.js'), 'utf8');

function setup(version = '', initialYear = 2026) {
    const scripts = [], charts = [], timers = new Map();
    let current = initialYear, timerId = 0;
    const node = (dataset = {}) => ({
        dataset, children: [], classList: { toggle() {} },
        addEventListener(type, fn) { this[type] = fn; },
        appendChild(el) { this.children.push(el); },
        set textContent(s) { this.text = s; this.children = []; },
        get textContent() { return this.text; },
        set innerHTML(s) { this.children = []; },
        remove() { this.removed = true; },
    });
    const panel = node(), year = node(), notice = node(), quarter = node({ trendMode: 'quarter' });
    const bar = node({ chartType: 'bar' });
    const years = ['2025', '2026', '2027'];
    const trends = {
        default_year: '2026', years, subdirs: ['CFD'],
        yearly: Object.fromEntries(years.map(y => [y, { labels: [y + '-01'], trends: { CFD: [1] } }])),
        quarters: { labels: ['2026 Q4'], trends: { CFD: [2] } },
    };
    const document = Object.assign(node(), {
        getElementById: id => ({ trendYearSelect: year, trendNotice: notice, trendChart: {} })[id],
        querySelectorAll: sel => sel.includes('trend-mode') ? [quarter] : [bar],
        querySelector: sel => sel === '.trend-panel' ? panel : null,
        createElement: () => node(), head: { appendChild(script) { scripts.push(script); } },
    });
    const ctx = vm.createContext({
        window: { SMART_CFD_TRENDS: trends, CHART_VERSION: version },
        document,
        Date: class extends Date { constructor(...args) { super(...(args.length ? args : [current, 0, 2])); } },
        setTimeout(fn, ms) { timers.set(++timerId, { fn, ms }); return timerId; },
        clearTimeout(id) { timers.delete(id); },
    });
    vm.runInContext(source, ctx);
    function toggle(open) { panel.open = open; panel.toggle(); }
    function load(script) {
        ctx.Chart = class { constructor(canvas, cfg) { charts.push(cfg); } destroy() {} };
        script.onload();
    }
    function newYear() { current = 2027; document.visibilitychange?.(); }
    return { scripts, charts, timers, year, notice, quarter, bar, toggle, load, newYear };
}

test('stalled chart script times out, can be retried once, and ignores stale callbacks', () => {
    const { scripts, charts, timers, notice, quarter, bar, toggle, load } = setup('v 2');
    assert.equal(scripts.length, 0);
    toggle(true);
    const stale = scripts[0].onerror;
    quarter.click();
    bar.click();
    assert.equal(scripts.length, 1);
    const timeout = [...timers.values()].find(t => t.ms > 0 && t.ms <= 30000);
    assert.ok(timeout);
    timeout.fn();
    assert.ok(scripts[0].removed);
    assert.match(scripts[0].src, /chart-4\.4\.9\.umd\.js\?v=v%202/);
    const button = notice.children[0];
    assert.equal(button.textContent, '重试');
    button.click();
    button.click();
    assert.equal(scripts.length, 2);
    assert.notEqual(scripts[1].src, scripts[0].src);
    load(scripts[1]);
    stale();
    assert.equal(charts.length, 1);
    assert.equal(charts[0].type, 'bar');
    assert.equal(charts[0].data.labels[0], '2026 Q4');
    assert.equal(notice.textContent, '');
});

test('a failed script or missing Chart global can be retried from the visible controls', () => {
    const { scripts, notice, charts, quarter, bar, toggle, load } = setup();
    toggle(true);
    assert.equal(scripts[0].src, 'js/chart-4.4.9.umd.js');
    scripts[0].onerror();
    assert.equal(notice.children.length, 1);
    quarter.click();
    scripts[1].onload();
    assert.equal(notice.children.length, 1);
    bar.click();
    load(scripts[2]);
    assert.equal(charts.length, 1);
    assert.equal(notice.children.length, 0);
});

test('local year supersedes stale build year and calendar rollover preserves a manual year', () => {
    assert.equal(setup('', 2027).year.value, '2027');
    for (const manual of [true, false]) {
        const { scripts, year, charts, toggle, load, newYear } = setup();
        toggle(true);
        load(scripts[0]);
        if (manual) { year.value = '2025'; year.change(); }
        newYear();
        const expected = manual ? '2025' : '2027';
        assert.equal(year.value, expected);
        assert.equal(year.children.at(-1).textContent, '2027');
        assert.equal(charts.at(-1).data.labels[0], expected + '-01');
        assert.equal(scripts.length, 1);
    }
});
