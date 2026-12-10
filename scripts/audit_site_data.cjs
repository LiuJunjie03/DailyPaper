// Audit generated static site (docs/data/lite + docs/data/abs + docs/index.html) against source archive data/.
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');

function resolvePythonBin() {
    const repoRoot = path.resolve(__dirname, '..');
    const candidates = [
        path.join(repoRoot, '.venv', 'Scripts', 'python.exe'),
        path.join(repoRoot, '.venv', 'bin', 'python'),
        'python3',
        'python',
    ];
    for (const c of candidates) {
        if (c.includes(path.sep)) {
            if (fs.existsSync(c)) return c;
        } else {
            return c;
        }
    }
    return 'python';
}

function cleanAbstractsWithPython(dirtyItems) {
    const out = new Map();
    const entries = Object.entries(dirtyItems);
    if (!entries.length) return out;
    const py = resolvePythonBin();
    const tmpIn = path.join(os.tmpdir(), `dp_audit_abs_${process.pid}_${Date.now()}.json`);
    fs.writeFileSync(tmpIn, JSON.stringify(dirtyItems), 'utf8');
    try {
        const script = [
            'import json, sys',
            'from daily_paper.text import clean_scientific_text',
            'src = json.load(open(sys.argv[1], encoding="utf-8"))',
            'sys.stdout.buffer.write(json.dumps({k: clean_scientific_text(v).strip() for k, v in src.items()}, ensure_ascii=False).encode("utf-8"))',
        ].join('; ');
        const raw = execFileSync(py, ['-c', script, tmpIn], {
            cwd: path.resolve(__dirname, '..'),
            encoding: 'utf8',
            maxBuffer: 64 * 1024 * 1024,
        });
        const parsed = JSON.parse(raw);
        for (const [k, v] of Object.entries(parsed)) {
            out.set(k, String(v || '').trim());
        }
        return out;
    } finally {
        try { fs.unlinkSync(tmpIn); } catch {}
    }
}

function computeAudit(docsDir = 'docs', dataDir = 'data') {
    const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
    const cardSource = fs.readFileSync(path.join(docsDir, 'js/paper-card.js'), 'utf8')
        .replace(/^import .*;$/gm, '')
        .replace(/^export /gm, '');
    const { isPreprint: classify, publicationStatus: classifyStatus } = vm.runInNewContext(
        cardSource + '\n({ isPreprint, publicationStatus })'
    );

    const archive = new Map(read(path.join(dataDir, 'index.json')).map(entry => [entry.month, entry]));
    const indexed = read(path.join(docsDir, 'data/index.json'));
    const preprintPlatforms = new Set(['research square', 'ssrn', 'techrxiv', 'preprints.org', 'authorea']);
    const boilerplateRe = /中国科技期刊国际传播和知识服务平台|Explore millions of resources from scholarly journals|on the ProQuest Platform|worldwide independent organisation of engineers/i;

    let correctedPreprint = 0;
    let shown = 0;
    let recordMismatch = 0;
    let indexMismatch = 0;
    let sourceIndexMismatch = 0;
    let idSetMismatch = 0;
    let abstractMapMismatch = 0;
    let abstractContentMismatch = 0;
    let boilerplateAbstracts = 0;

    // 校验唯一月份集合（双向一致且无重复项）
    const indexedMonths = new Set(indexed.map(entry => entry.month));
    if (archive.size !== indexed.length || indexedMonths.size !== indexed.length) {
        indexMismatch++;
    } else {
        for (const m of archive.keys()) {
            if (!indexedMonths.has(m)) {
                indexMismatch++;
                break;
            }
        }
        for (const m of indexedMonths) {
            if (!archive.has(m)) {
                indexMismatch++;
                break;
            }
        }
    }

    for (const [month, entry] of archive) {
        const rows = read(path.join(dataDir, `${month}.json`));
        const srcPre = rows.filter(p => p.is_preprint === true).length;
        const srcUnk = rows.filter(p => p.is_preprint !== true && String(p.publication_type || '').trim().toLowerCase() === 'unknown').length;
        const srcPub = rows.length - srcPre - srcUnk;
        const expectedUnk = entry.unknown_count ?? 0;
        if (srcPre !== entry.preprint_count || srcPub !== entry.published_count || srcUnk !== expectedUnk) {
            sourceIndexMismatch++;
        }
    }

    const needsPythonClean = text => /[&<\u2070-\u209f\u00b2\u00b3\u00b9]/.test(text);

    // 收集所有月度源记录，并与 Python clean_scientific_text 对齐计算预期可发布摘要
    const srcByMonth = new Map();
    const dirtyAbstracts = {};
    for (const entry of indexed) {
        const srcPath = path.join(dataDir, `${entry.month}.json`);
        if (!fs.existsSync(srcPath)) {
            indexMismatch++;
            srcByMonth.set(entry.month, []);
            continue;
        }
        const srcRows = read(srcPath);
        srcByMonth.set(entry.month, srcRows);
        for (const p of srcRows) {
            const pid = String(p.id || '').trim();
            const rawAbs = String(p.abstract || '').trim();
            if (!pid || !rawAbs || p.abstract_status === 'unreliable_google_scholar_snippet') continue;
            if (needsPythonClean(rawAbs)) {
                dirtyAbstracts[`${entry.month}\0${pid}`] = String(p.abstract || '');
            }
        }
    }
    const cleanedDirtyMap = cleanAbstractsWithPython(dirtyAbstracts);

    for (const entry of indexed) {
        const litePath = path.join(docsDir, 'data/lite', `${entry.month}.json`);
        const absPath = path.join(docsDir, 'data/abs', `${entry.month}.json`);
        const rows = read(litePath);
        const absMap = read(absPath);
        const srcRows = srcByMonth.get(entry.month) || [];

        if (rows.length !== srcRows.length) {
            idSetMismatch++;
        }
        const srcIds = new Set(srcRows.map(p => String(p.id || '').trim()).filter(Boolean));
        const liteIds = new Set(rows.map(p => String(p.id || '').trim()).filter(Boolean));
        if (srcIds.size !== liteIds.size) {
            idSetMismatch++;
        }
        for (const sid of srcIds) {
            if (!liteIds.has(sid)) {
                idSetMismatch++;
                break;
            }
        }

        const expectedAbstractById = new Map();
        for (const p of srcRows) {
            const pid = String(p.id || '').trim();
            if (!pid) continue;
            const rawAbs = String(p.abstract || '').trim();
            if (!rawAbs || p.abstract_status === 'unreliable_google_scholar_snippet') {
                expectedAbstractById.set(pid, '');
            } else if (needsPythonClean(rawAbs)) {
                expectedAbstractById.set(pid, cleanedDirtyMap.get(`${entry.month}\0${pid}`) || '');
            } else {
                expectedAbstractById.set(pid, rawAbs.replace(/\s+/g, ' ').trim());
            }
        }

        const flags = new Map(srcRows.map(p => {
            const venue = String(p.venue || p.conference || '').trim().toLowerCase();
            const doi = String(p.doi || '').trim().toLowerCase().replace(/^https?:\/\/(dx\.)?doi\.org\//, '');
            const recognized = preprintPlatforms.has(venue) || doi.startsWith('10.21203/');
            if (recognized && !p.is_preprint) correctedPreprint++;
            return [p.id, Boolean(p.is_preprint || recognized)];
        }));

        const liteById = new Map();
        let preprints = 0;
        let unknowns = 0;
        let publisheds = 0;
        for (const p of rows) {
            const flag = classify(p);
            const st = classifyStatus(p);
            if (flag !== flags.get(p.id) || flag !== p.is_preprint) recordMismatch++;
            if (st === 'preprint') preprints++;
            else if (st === 'unknown') unknowns++;
            else publisheds++;
            const pid = String(p.id || '').trim();
            if (pid) liteById.set(pid, p);
            if (p.has_abstract) {
                if (!pid || typeof absMap[pid] !== 'string' || !absMap[pid].trim()) {
                    abstractMapMismatch++;
                }
            } else if (pid && Object.prototype.hasOwnProperty.call(absMap, pid)) {
                abstractMapMismatch++;
            }
        }

        // 逐条对照源记录清洗后摘要正文与发布摘要映射，彻底拦截摘要互换、漏项、伪摘要混入
        for (const [sid, expectedAbs] of expectedAbstractById.entries()) {
            const liteRow = liteById.get(sid);
            const hasPublishedKey = Object.prototype.hasOwnProperty.call(absMap, sid);
            const publishedAbs = hasPublishedKey ? String(absMap[sid] || '').trim() : '';
            if (expectedAbs) {
                if (!liteRow || !liteRow.has_abstract || !hasPublishedKey || publishedAbs !== expectedAbs) {
                    abstractContentMismatch++;
                }
            } else {
                if ((liteRow && liteRow.has_abstract) || hasPublishedKey) {
                    abstractContentMismatch++;
                }
            }
        }

        for (const [aid, text] of Object.entries(absMap)) {
            if (!liteIds.has(aid) || !srcIds.has(aid)) {
                abstractMapMismatch++;
            }
            if (typeof text === 'string' && boilerplateRe.test(text)) {
                boilerplateAbstracts++;
            }
        }

        shown += rows.length;
        const expectedUnk = entry.unknown_count ?? 0;
        if (
            entry.preprint_count !== preprints ||
            entry.published_count !== publisheds ||
            expectedUnk !== unknowns ||
            entry.count !== rows.length ||
            publisheds + preprints + unknowns !== rows.length
        ) {
            indexMismatch++;
        }
    }

    const html = fs.readFileSync(path.join(docsDir, 'index.html'), 'utf8');
    const emptyButtons = [...html.matchAll(/data-month="[^"]+"[^>]*>[^<]*\(0\)<\/button>/g)].length;
    let inlineJsonErrors = 0;
    for (const match of html.matchAll(/<script\b[^>]*type="application\/json"[^>]*>([\s\S]*?)<\/script>/gi)) {
        try {
            JSON.parse(match[1]);
        } catch {
            inlineJsonErrors++;
        }
    }

    return {
        shown,
        recordMismatch,
        sourceIndexMismatch,
        indexMismatch,
        idSetMismatch,
        abstractMapMismatch,
        abstractContentMismatch,
        boilerplateAbstracts,
        emptyButtons,
        inlineJsonErrors,
        correctedPreprint,
    };
}

if (require.main === module) {
    const docsDir = process.argv[2] || 'docs';
    const dataDir = process.argv[3] || 'data';
    const summary = computeAudit(docsDir, dataDir);
    console.log(JSON.stringify(summary));
    if (
        summary.recordMismatch ||
        summary.sourceIndexMismatch ||
        summary.indexMismatch ||
        summary.idSetMismatch ||
        summary.abstractMapMismatch ||
        summary.abstractContentMismatch ||
        summary.boilerplateAbstracts ||
        summary.emptyButtons ||
        summary.inlineJsonErrors
    ) {
        process.exitCode = 1;
    }
}

module.exports = { computeAudit };
