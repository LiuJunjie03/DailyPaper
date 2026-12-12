const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const templates = path.join(__dirname, '../scripts/templates');
const gallery = JSON.parse(fs.readFileSync(path.join(templates, 'gallery.json'), 'utf8'));
const full = ['flow', 'model', 'equation'].flatMap(pool => gallery.filter(it => it.pool === pool).slice(0, 3))
    .map(it => ({ ...it, svg_markup: '<svg>' + it.id + '</svg>' }));
const response = data => ({ ok: true, json: async () => data });
const settle = () => new Promise(resolve => setImmediate(resolve));

function setup(fetchPack) {
    const nodes = {};
    function node(id) {
        return nodes[id] ||= {
            dataset: {}, innerHTML: '', hidden: true, classList: { toggle() {} }, setAttribute() {},
            addEventListener(event, fn) { this[event] = fn; },
            insertAdjacentHTML(position, markup) { this.innerHTML = markup + this.innerHTML; },
            querySelector(selector) {
                if (selector === '.katex-html') return this.innerHTML.includes('katex-html') ? {} : null;
                if (selector === '[data-gallery-retry]') return this.innerHTML.includes('data-gallery-retry') ? {} : null;
                return node(id + '/' + selector);
            },
            querySelectorAll: () => [],
        };
    }
    const requests = [];
    const ctx = vm.createContext({
        document: { getElementById: node },
        window: { GALLERY_VERSION: 'test' },
        AbortController, clearTimeout, setTimeout: fn => setTimeout(fn, 30),
        renderLatexToElement: async () => {},
        fetch: async (url, options) => {
            requests.push({ url, options });
            if (url.includes('gallery-full.json')) return fetchPack(options);
            return { ok: false };
        },
    });
    for (const file of ['utils.js', 'gallery.js']) {
        const js = fs.readFileSync(path.join(templates, file), 'utf8');
        vm.runInContext(js.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), ctx);
    }
    ctx.beijingToday = () => '2026-12-12';
    const today = Object.values(ctx.pickDailyGalleryTrio(full, ctx.beijingToday()));
    node('heroGalleryData').textContent = JSON.stringify(full.map(it => {
        if (today.includes(it)) return it;
        const { id, pool, title_zh, title_en, year, origin, latex, search_query, svg } = it;
        return { id, pool, title_zh, title_en, year, origin, latex, search_query, svg };
    }));
    const app = ctx.initHeroGallery();
    return { node, requests, app };
}

test('opening the timeline shares the pending full pack, including tab switches', async () => {
    let finish;
    const pack = new Promise(resolve => { finish = resolve; });
    const { node, requests, app } = setup(() => pack);
    node('galleryOpenAllBtn').click();
    node('galleryTimelineModal').click({ target: {
        closest: sel => sel === '[data-gallery-pool]' && { dataset: { galleryPool: 'flow' } },
    } });
    const pending = requests.length;
    finish(response(full));
    await app.ensureFullGalleryItems();
    await settle();
    assert.equal(pending, 1);
    assert.equal(requests.length, 1);
    assert.doesNotMatch(node('galleryTimelineGrid').innerHTML, /gallery-tl-model/);
    for (const it of full.filter(x => x.pool === 'flow')) {
        assert.equal(node('galleryTimelineGrid').querySelector('[data-tl-svg="' + it.id + '"]').innerHTML, it.svg_markup);
    }
});

test('a failed timeline can be retried without an SVG request per card', async () => {
    let attempt = 0;
    const { app, node, requests } = setup(() => attempt++ ? response(full) : { ok: false });
    node('galleryOpenAllBtn').click();
    await settle();
    assert.equal(requests.length, 1);
    assert.match(node('galleryTimelineGrid').innerHTML, /重试/);
    node('galleryTimelineModal').click({ target: { closest: sel => sel === '[data-gallery-retry]' } });
    await settle();
    assert.equal(requests.length, 2);
    assert.ok(app.items.every(it => it.source));
    assert.doesNotMatch(node('galleryTimelineGrid').innerHTML, /重试/);
});

test('a partial or duplicate pack never marks the gallery complete and can be retried', async () => {
    const bad = [full.slice(0, -1), [...full.slice(1), full[1]], full.map((it, i) => i ? it : { ...it, source: '' })];
    const { app, requests } = setup(() => response(bad.shift() || full));
    for (let i = 0; i < 3; i++) {
        await app.ensureFullGalleryItems();
        assert.ok(app.items.some(it => !it.source));
    }
    await app.ensureFullGalleryItems();
    assert.equal(requests.length, 4);
    assert.equal(requests[1].options.cache, 'reload');
    assert.ok(app.items.every(it => it.source && it.latex_html));
});

for (const stall of ['header', 'body']) {
    test('stalled ' + stall + ' releases the shared request, clears stale details and supports retry', async () => {
        let attempt = 0;
        const hanging = new Promise(() => {});
        const { app, node, requests } = setup(() => {
            if (attempt++) return response(full);
            return stall === 'header' ? hanging : { ok: true, json: () => hanging };
        });
        const drawer = node('heroGalleryDrawerBody');
        node('heroFlowCard').click();
        const old = app.getCurrentTrio();
        assert.ok(drawer.innerHTML.includes(old.flow.title_zh));
        node('galleryShuffleBtn').click();
        assert.ok(!drawer.innerHTML.includes(old.flow.title_zh));
        assert.ok(!node('heroFlowSvgWrap').innerHTML.includes(old.flow.id));
        assert.ok(!node('heroModelSvgWrap').innerHTML.includes(old.model.id));
        assert.ok(!node('heroEqLatex').innerHTML.includes(old.equation.latex_html));
        await new Promise(resolve => setTimeout(resolve, 65));
        assert.equal(requests[0].options.signal.aborted, true);
        assert.match(drawer.innerHTML, /重试/);
        node('heroGalleryDrawer').click({ target: { closest: sel => sel === '[data-gallery-retry]' } });
        await settle();
        const current = app.getCurrentTrio();
        assert.ok(drawer.innerHTML.includes(current.flow.title_zh));
        assert.ok(current.flow.source);
        assert.ok(node('heroFlowSvgWrap').innerHTML.includes(current.flow.id));
        assert.ok(node('heroModelSvgWrap').innerHTML.includes(current.model.id));
        assert.ok(node('heroEqLatex').innerHTML.includes(current.equation.latex_html));
        assert.equal(requests.filter(r => r.url.includes('gallery-full.json')).length, 2);
    });
}

test('a late pack cannot reopen or replace a newer drawer', async () => {
    let finish;
    const pack = new Promise(resolve => { finish = resolve; });
    const { app, node } = setup(() => pack);
    node('galleryShuffleBtn').click();
    node('heroFlowCard').click();
    node('heroModelCard').click();
    finish(response(full));
    await app.ensureFullGalleryItems();
    await settle();
    assert.ok(node('heroGalleryDrawerBody').innerHTML.includes(app.getCurrentTrio().model.title_zh));
    assert.ok(!node('heroGalleryDrawerBody').innerHTML.includes(app.getCurrentTrio().flow.title_zh));
});
