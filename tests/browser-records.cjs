const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const app = vm.createContext({ state: {}, URL, window: { location: { href: 'https://example.org/DailyPaper/' } } });
for (const file of ['utils.js', 'paper-card.js', 'data-loader.js', 'math.js']) {
    const script = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
    vm.runInContext(script.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), app);
}

const thesis = {
    id: 'oa-W4393910562', source: 'openalex', publication_type: 'unknown',
    title: 'Boundary layer simulation', venue: 'Université Toulouse III',
    pdf_url: 'http://www.theses.fr/2022TOU30038/document',
};

function titleLink(paper) {
    return app.createPaperHTML(paper).match(/<h2 class="paper-title">([\s\S]*?)<\/h2>/)[1]
        .match(/href="([^"]+)"/)?.[1];
}

test('OpenAlex IDs produce a real work link in the title and both exports, even without a PDF', () => {
    for (const paper of [thesis, { ...thesis, pdf_url: '' }]) {
        const expected = 'https://openalex.org/W4393910562';
        assert.equal(titleLink(paper), expected);
        assert.ok(app.makeBibTeX([paper]).includes('url = {' + expected + '}'));
        assert.ok(app.makeRIS([paper]).includes('UR  - ' + expected));
        assert.doesNotMatch(app.createPaperHTML(paper), /arxiv\.org/);
    }
});

test('title links use explicit URLs and typed identifiers, never arbitrary archive keys', () => {
    assert.equal(titleLink({ ...thesis, paper_url: 'https://example.org/paper' }), 'https://example.org/paper');
    assert.equal(titleLink({ id: 'x', doi: 'doi:10.1234/example' }), 'https://doi.org/10.1234/example');
    assert.equal(titleLink({ id: 'x', arxiv_id: '2508.12345v2' }), 'https://arxiv.org/abs/2508.12345v2');
    assert.equal(titleLink({ id: 'x', paper_url: 'not available', arxiv_url: 'https://arxiv.org/abs/2508.12345' }),
        'https://arxiv.org/abs/2508.12345');
    assert.equal(titleLink({ id: 'internal-123', title: 'No landing page' }), undefined);
    assert.equal(titleLink({ id: 'oa-unknown', title: 'Unknown work' }), undefined);
});

test('unverified records retain venue information without claiming journal publication', () => {
    const bib = app.makeBibTeX([thesis]);
    const ris = app.makeRIS([thesis]);
    assert.match(bib, /^@misc/);
    assert.ok(bib.includes('howpublished = {' + thesis.venue + '}'));
    assert.doesNotMatch(bib, /\bjournal = /);
    assert.match(ris, /^TY  - GEN/);
    assert.ok(ris.includes('T2  - ' + thesis.venue));
    assert.doesNotMatch(ris, /JO  - /);
    assert.ok(ris.includes('L1  - ' + thesis.pdf_url));
    for (const [type, bibType, risType] of [['journal', 'article', 'JOUR'], ['conference', 'inproceedings', 'CONF']]) {
        const paper = { ...thesis, publication_type: type };
        assert.ok(app.makeBibTeX([paper]).startsWith('@' + bibType + '{'));
        assert.ok(app.makeRIS([paper]).startsWith('TY  - ' + risType));
    }
});

test('RIS L1 matches the card PDF link and never points to a landing page', () => {
    const cases = [
        [{ id: 'oa-W4225495486', pdf_url: 'https://www.osti.gov/biblio/1860756' }, ''],
        [{ id: '10.1016/j.jcp.2023.112243',
            pdf_url: 'https://www.sciencedirect.com/science/article/am/pii/S0021999123003388',
            preprint_pdf_url: 'https://arxiv.org/pdf/2201.01287' }, 'https://arxiv.org/pdf/2201.01287'],
        [{ id: 'arxiv', arxiv_id: '2607.10101' }, 'https://arxiv.org/pdf/2607.10101'],
        [{ id: 'published', pdf_url: 'https://example.org/final.pdf',
            preprint_pdf_url: 'https://arxiv.org/pdf/2201.01287' }, 'https://example.org/final.pdf'],
    ];
    for (const [paper, expected] of cases) {
        assert.equal(app.getPaperPDFUrl(paper), expected);
        const attachments = app.makeRIS([paper]).split('\r\n').filter(line => line.startsWith('L1  - '));
        assert.deepEqual(attachments, expected ? ['L1  - ' + expected] : []);
    }
});

test('source badges follow the indexed provider while action labels describe the target', () => {
    for (const [source, label] of [['openalex', 'OpenAlex'], ['crossref', 'Crossref']]) {
        const paper = { id: 'x', source, semantic_scholar_id: 'supplementary', arxiv_id: '2508.12345',
            paper_url: 'https://www.nature.com/articles/test' };
        assert.ok(app.createPaperHTML(paper).includes('<span class="meta-item meta-pill">' + label + '</span>'));
        assert.match(app.buildPaperActionLinks(paper), />Nature<\/a>/);
        assert.equal(app.sourceLabel(source, { arxiv_id: paper.arxiv_id }), label);
        assert.equal(app.sourceLabel(source, { semantic_scholar_id: 'supplementary' }), label);
    }
});

test('visible recommendation components add up to the score, including capped and fractional citation points', () => {
    for (const citation_count of [0, 4, 984]) {
        const paper = { ...thesis, citation_count, published: '2020-03-14' };
        const html = app.createPaperHTML(paper);
        const total = Number(html.match(/推荐分 ([\d.]+)<\/button>/)[1]);
        const chips = [...html.matchAll(/class="sb-chip">[^<]+<strong>\+([\d.]+)<\/strong>/g)];
        assert.equal(chips.length, 6);
        assert.equal(chips.reduce((sum, item) => sum + Number(item[1]), 0).toFixed(1), total.toFixed(1));
        assert.ok(html.includes('引用贡献 <strong>+' + app.recommendationDetails(paper).components.citation.toFixed(1)));
    }
});

test('explicitly zero citations are visible while an unknown count stays absent', () => {
    for (const citation_count of [0, '0', 3]) {
        const html = app.createPaperHTML({ ...thesis, citation_count });
        assert.ok(html.includes('>引用 ' + citation_count + '</span>'));
    }
    for (const citation_count of [null, undefined, '', '  ']) {
        assert.doesNotMatch(app.createPaperHTML({ ...thesis, citation_count }), />引用 [^<]*<\/span>/);
    }
});

test('missing author metadata does not imply institutional authorship', () => {
    for (const authors of [undefined, '', '   ', []]) {
        const html = app.createPaperHTML({ ...thesis, authors });
        assert.match(html, /作者信息暂缺/);
        assert.doesNotMatch(html, /机构或团体署名/);
    }
    assert.match(app.createPaperHTML({ ...thesis, authors: 'Flow Consortium' }), /作者：Flow Consortium/);
});

test('abstract language follows the actual text on initial and lazy renders, independent of title', () => {
    const p = { id: 'abstract', has_abstract: true, month: '2025-05' };
    const attrs = { 'data-paper-month': p.month, 'data-lazy-abstract': p.id };
    const el = { getAttribute: key => attrs[key], removeAttribute() {} };
    app.document = { querySelectorAll: () => [el] };
    try {
        for (const [title, abstract, lang] of [
            ['Physics-Informed Neural Networks', '流体动力学以 Navier-Stokes 方程为核心。', 'zh-CN'],
            ['Subsea Minerals 海洋鉱物資源', 'Subsea minerals, such as seafloor massive sulfides.', 'en'],
        ]) {
            assert.ok(app.createPaperHTML({ ...p, title, abstract }).includes('<p lang="' + lang + '">'));
            assert.match(app.createPaperHTML({ ...p, title }), /<p lang="zh-CN" data-lazy-abstract=/);
            app.hydrateLazyAbstractNodes(p.month, { [p.id]: abstract });
            assert.equal(el.lang, lang);
        }
    } finally {
        delete app.document;
    }
});

test('prices stay searchable and cannot turn the prose between two dollar signs into math', () => {
    for (const text of [
        '38.37 $/GJ, with an avoided carbon cost down to 35.96 $/GJ.',
        'Costs of <$90/ton. In contrast, carbon reduction at <$50 per ton.',
        'Carbon costs $100 and $200 depending on location.',
        'Carbon prices \\$50 and \\$60.',
    ]) {
        assert.equal(app.hasMathSyntax(text), false);
        assert.match(app.highlightSearch(text, 'carbon'), /<mark class="search-hit">carbon<\/mark>/i);
    }
});

test('mixed prices, escaped dollars and scientific math keep distinct boundaries', () => {
    const formulas = ['$Re = 1000$', '$1/L$', '$\\sim$', '$2θ_0 $', '$$x^2$$', '\\(a+b\\)', '\\[x=y\\]', '$\\text{cost \\$50}$'];
    const text = 'Costs $5 and $10, \\$12, then ' + formulas.join(' and ') + ' at $9/ton';
    assert.deepEqual(Array.from(app.splitMathText(text)).filter((_, i) => i % 2), formulas);
    assert.equal(app.splitMathText(text).join(''), text);
    assert.equal(app.normalizeDollarMath('Cost $5 and $9 at $Re = 100$ or $$E = mc^2$$.'),
        'Cost $5 and $9 at \\(Re = 100\\) or \\[E = mc^2\\].');
    assert.equal(app.normalizeDollarMath('\\$50; $\\text{cost \\$50}$'), '\\$50; \\(\\text{cost \\$50}\\)');
    assert.equal(app.hasMathSyntax('speed $\\times$10'), true);
    assert.match(app.highlightSearch(text, 'costs re'), /<mark class="search-hit">Costs<\/mark>.*\$Re = 1000\$/);
});

test('books and chapters keep their type in the card and citation exports', () => {
    for (const [kind, label, bib, ris] of [['book', 'Book', 'book', 'BOOK'], ['book-chapter', 'Book chapter', 'incollection', 'CHAP']]) {
        const p = { id: 'book-1', title: 'Fluid Dynamics', venue: 'Introductory Physics', publication_type: kind };
        assert.ok(app.createPaperHTML(p).includes('>' + label + '<'));
        assert.ok(app.makeBibTeX([p]).startsWith('@' + bib + '{'));
        assert.ok(app.makeRIS([p]).startsWith('TY  - ' + ris));
        assert.ok(!app.makeRIS([p]).includes('JO  - '));
        if (kind === 'book-chapter') {
            assert.ok(app.makeBibTeX([p]).includes('booktitle = {Introductory Physics}'));
            assert.ok(app.makeRIS([p]).includes('T2  - Introductory Physics'));
        }
    }
});

test('book editors are labeled and cited as editors', () => {
    const p = { id: 'book-2', title: 'Flow', authors: 'A. Lee, B. Wang', creator_role: 'editor', publication_type: 'book' };
    assert.ok(app.createPaperHTML(p).includes('编者：A. Lee'));
    assert.ok(app.makeBibTeX([p]).includes('editor = {A. Lee and B. Wang}'));
    assert.ok(app.makeRIS([p]).includes('ED  - B. Wang'));
    assert.ok(!app.makeRIS([p]).includes('AU  -'));
});
