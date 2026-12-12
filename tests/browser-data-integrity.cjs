const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const month = '2026-12';
const one = { id: 'A', month, tags: ['前沿算法'], has_abstract: true, abs_head: 1 };
const two = { id: 'B', month, tags: ['前沿算法 / 示例'], has_abstract: true, abs_head: 1 };
function fixture(responses, cached) {
    const calls = [], deleted = [];
    const state = {
        monthsIndex: [{ month, count: 2, abs_head_hash: 'hk', abs_bytes: 200 }],
        monthsCache: { [month]: [{ ...one }, { ...two }] },
        currentMonth: month, selectedPaperIds: new Set(), extraFilters: {},
        favorites: new Set(['legacy']), readPapers: new Set(),
    };
    const response = obj => ({ ok: true, json: async () => structuredClone(obj) });
    const ctx = vm.createContext({
        window: {
            location: { href: 'https://example.org/DailyPaper/' }, DATA_VERSION: 'v3',
            LITE_MONTHS_ENABLED: true, MONTHS_INDEX: state.monthsIndex, FRONTIER_COUNT: 2, ID_ALIASES_COUNT: 1,
            ID_ALIASES: {},
        },
        state, dom: {}, AbortController, URL, Promise, clearTimeout,
        setTimeout: (fn, ms) => setTimeout(fn, [600,1800].includes(ms) ? 0 : ms),
        filterAndSortPapers() {}, debugLog() {},
        document: { querySelectorAll: () => [], getElementById: () => null },
        fetch: async url => { calls.push(url.split('?')[0]); return response(responses.shift()); },
        caches: { open: async () => ({
            match: async () => cached === undefined ? null : response(cached),
            delete: async url => { deleted.push(url); cached = undefined; return true; },
        }) },
    });
    for (const file of ['utils.js', 'data-loader.js']) {
        const js = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
        vm.runInContext(js.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), ctx);
    }
    return { ctx, state, calls, deleted };
}

test('frontier rejects empty, truncated, duplicated and unrelated rows before persisting', async () => {
    for (const bad of [[], [one], [one, one], [one, { ...two, tags: ['机器学习'] }], [one, { ...two, month: '2025-11' }]]) {
        const { ctx, state, calls } = fixture([bad, [one, two]]);
        await ctx.loadFrontierData();
        assert.deepEqual(calls, ['data/frontier.json', 'data/frontier.json']);
        assert.deepEqual(state.frontierCache.map(p => p.id), ['A', 'B']);
    }
});
test('frontier cache failure reloads only frontier, while an empty build is valid', async () => {
    const { ctx, state, calls, deleted } = fixture([[one, two]], []);
    await ctx.loadFrontierData();
    assert.equal(deleted.length, 1);
    assert.equal(state.allPapersData.length, 2);
    assert.deepEqual(calls, ['data/frontier.json']);
    const empty = fixture([[]]);
    empty.ctx.window.FRONTIER_COUNT = 0;
    await empty.ctx.loadFrontierData();
    assert.equal(empty.state.loadedMonth, 'frontier');
    assert.equal(empty.calls.length, 1);
});
test('an empty alias cache cannot disable favorites migration', async () => {
    const { ctx, state, calls } = fixture([{ legacy: 'A' }], {});
    await ctx.ensureIdAliasesLoaded();
    ctx.migrateLocalPaperIDs();
    assert.deepEqual([...state.favorites], ['A']);
    assert.deepEqual(calls, ['data/id-aliases.json']);
});
test('incomplete or invalid head abstracts never stick to the paper or block full fallback', async () => {
    const wrong = { A: { text: 'bad' }, B: 'B abstract' };
    const full = { A: 'A abstract', B: 'B abstract' };
    const { ctx, state, calls } = fixture([wrong, { A: 'A abstract' }, {}, full], wrong);
    await ctx.ensureMonthAbstracts(month, undefined, { preferHead: true });
    assert.deepEqual(state.monthsCache[month].map(p => p.abstract), Object.values(full));
    assert.equal(calls.at(-1), 'data/abs/' + month + '.json');
});
