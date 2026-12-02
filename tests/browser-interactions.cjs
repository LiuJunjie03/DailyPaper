const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const inputs = {selectedPaperIds: new Set(['one']), allPapersData: [{id: 'one', doi: '10.1234/example'}], currentDate: 'invalid'};
let copies = 0;
let destroyed = 0;
const elements = {};
const document = {
    querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
    getElementById: id => elements[id], createElement: () => ({select() {}}),
    body: {appendChild() {}, removeChild() {}},
    execCommand(command) { assert.equal(command, 'copy'); copies++; return true; }
};
const base = {state: inputs, dom: {}, window: {location: {href: 'https://example.org'}},
    navigator: {}, URL, document, alert() {}, loadMonthsIndex() {}, debugLog() {}};
function load(file, context) {
    const source = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
    vm.runInContext(source.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), context);
}
async function run() {
    const app = vm.createContext({...base});
    load('utils.js', app);
    load('paper-card.js', app);
    assert.equal(app.safeURL('',''), '');
    assert.equal(app.safeURL('javascript:void(0)', '#'), '#');
    assert.ok(!app.createPaperHTML({published: '<img>'}).includes('<img'));
    for (const pdf_url of ['javascript:void(0)', 'relative.pdf', '']) {
        assert.equal(app.hasPDF({pdf_url}), false);
        const fallback = 'https://example.org/paper.pdf';
        assert.equal(app.getPaperPDFUrl({pdf_url, preprint_pdf_url: fallback}), fallback);
    }
    assert.equal(app.hasPDF({arxiv_id: '2411.12345'}), true);
    const filters = vm.createContext({...base});
    load('filters.js', filters);
    assert.ok(filters.isChinesePaper({source: 'crossref', title: '流体计算'}));
    load('main.js', app);
    app.copySelectedDOIs();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(copies, 1);
    app.localToday = () => '2024-02-28';
    assert.equal(vm.runInContext('_dateOffset(1)', app), '2024-02-29');
    elements.trendChart = {};
    elements.trendNotice = {};
    elements.trendYearSelect = {appendChild() {}, addEventListener() {}};
    app.window.SMART_CFD_TRENDS = {subdirs:['CFD'], years:['2024'], default_year:'2024',
        yearly:{2024:{labels:['01'], trends:{CFD:[1]}}}};
    app.Chart = class { destroy() { destroyed++; } };
    load('trend-chart.js', app);
    elements.trendYearSelect.value = '1900';
    app.renderTrendChart();
    assert.equal(destroyed, 1);
    assert.ok(elements.trendNotice.textContent);
}
run().catch(error => {console.error(error); process.exitCode = 1;});
