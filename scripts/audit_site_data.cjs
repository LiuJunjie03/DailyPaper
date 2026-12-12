// Audit generated static site (docs/data/lite + docs/data/abs + docs/index.html) against source archive data/.
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { isDeepStrictEqual } = require('node:util');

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

function evaluatePythonProjection(dataDir, months, dirtyItems) {
    const cleaned = new Map();
    const irrelevant = new Set();
    if (!months.length && !Object.keys(dirtyItems).length) {
        return { cleaned, irrelevant };
    }
    const py = resolvePythonBin();
    const repoRoot = path.resolve(__dirname, '..');
    const tmpIn = path.join(os.tmpdir(), `dp_audit_proj_${process.pid}_${Date.now()}.json`);
    fs.writeFileSync(
        tmpIn,
        JSON.stringify({
            data_dir: path.resolve(dataDir),
            months,
            dirty_abstracts: dirtyItems,
        }),
        'utf8'
    );
    try {
        const script = [
            'import json, re, sys, yaml',
            'from pathlib import Path',
            'from daily_paper.text import clean_scientific_text',
            'from daily_paper.classify import is_relevant_paper, refresh_site_classification',
            'from daily_paper.normalizer import demote_non_pdf_urls, normalize_publication_status',
            'DIRTY_RE = re.compile(r"[&<\\u2070-\\u209f\\u00b2\\u00b3\\u00b9]")',
            'cfg = yaml.safe_load((Path.cwd() / "config.yaml").read_text(encoding="utf-8"))',
            'req = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))',
            'data_dir = Path(req["data_dir"])',
            'cleaned = {k: clean_scientific_text(v).strip() for k, v in (req.get("dirty_abstracts") or {}).items()}',
            'irrelevant = []',
            'for m in (req.get("months") or []):',
            '    mp = data_dir / f"{m}.json"',
            '    if not mp.is_file():',
            '        continue',
            '    for rec in json.loads(mp.read_text(encoding="utf-8")):',
            '        pid = str(rec.get("id") or "").strip()',
            '        if not pid:',
            '            continue',
            '        r = dict(rec)',
            '        for tf in ("title", "abstract", "venue", "conference"):',
            '            val = r.get(tf)',
            '            if isinstance(val, str) and val:',
            '                r[tf] = clean_scientific_text(val) if DIRTY_RE.search(val) else " ".join(val.split())',
            '        demote_non_pdf_urls(r)',
            '        normalize_publication_status(r)',
            '        if not is_relevant_paper(r):',
            '            refresh_site_classification(r, cfg)',
            '            if not is_relevant_paper(r):',
            '                irrelevant.append(f"{m}\\0{pid}")',
            'sys.stdout.buffer.write(json.dumps({"cleaned": cleaned, "irrelevant": irrelevant}, ensure_ascii=False).encode("utf-8"))',
        ].join('\n');
        const raw = execFileSync(py, ['-c', script, tmpIn], {
            cwd: repoRoot,
            encoding: 'utf8',
            maxBuffer: 64 * 1024 * 1024,
        });
        const parsed = JSON.parse(raw);
        for (const [k, v] of Object.entries(parsed.cleaned || {})) {
            cleaned.set(k, String(v || '').trim());
        }
        for (const key of parsed.irrelevant || []) {
            irrelevant.add(String(key));
        }
        return { cleaned, irrelevant };
    } finally {
        try { fs.unlinkSync(tmpIn); } catch {}
    }
}

// Derive safe deep links from the published subset of the source archive.
// Neither the alias table nor inline fallbacks may redirect an active ID.
function expectedSiteAliases(months) {
    const primary = new Map();
    const owners = new Map();
    const expected = new Map();
    for (const rows of months.values()) {
        for (const paper of rows) {
            const id = String(paper.id || '').trim();
            if (!id) continue;
            const primaryKey = id.toLowerCase();
            primary.set(primaryKey, primary.has(primaryKey) ? null : id);
            if (!Array.isArray(paper.previous_ids)) continue;
            for (const value of paper.previous_ids) {
                if (typeof value !== 'string' || !value.trim()) continue;
                const key = value.trim().toLowerCase();
                if (!owners.has(key)) owners.set(key, id);
                else if (owners.get(key) !== id) owners.set(key, null);
                expected.set(value.trim(), id);
            }
        }
    }
    for (const alias of expected.keys()) {
        const key = alias.toLowerCase();
        const target = expected.get(alias);
        if (alias === target || primary.get(target.toLowerCase()) !== target ||
            (primary.has(key) && primary.get(key) !== target) || owners.get(key) !== target) {
            expected.delete(alias);
        }
    }
    return expected;
}

// Validate the entry points read by browsers, not just the files on disk.
// In particular, an inline [] overrides a perfectly good data/index.json.
function auditRelease(docsDir, html, indexed) {
    const errors = new Set();
    const check = (name, actual, expected) => {
        if (!isDeepStrictEqual(actual, expected)) errors.add(name);
    };
    function inline(name) {
        const matches = [...html.matchAll(new RegExp('<script>window\\.' + name + ' = ([^;]*);</script>', 'g'))];
        if (matches.length === 1) {
            try { return JSON.parse(matches[0][1]); } catch (_) {}
        }
        errors.add(name);
        return undefined;
    }
    function bytes(file) {
        const fullPath = path.join(docsDir, file);
        if (fs.existsSync(fullPath)) return fs.readFileSync(fullPath);
        errors.add(file);
        return Buffer.alloc(0);
    }
    const version = (raw, size = 12) => createHash('md5').update(raw).digest('hex').slice(0, size);
    const app = 'js/app.bundle.js?v=' + version(bytes('js/app.bundle.js'));
    const css = 'css/style.css?v=' + version(bytes('css/style.css'));
    const mathCss = version(bytes('vendor/katex/katex.min.css'));
    check('modulepreload', html.includes('<link rel="modulepreload" href="' + app + '">'), true);
    check('app.bundle.js', html.includes('<script type="module" src="' + app + '"></script>'), true);
    check('style.css', html.includes('<link rel="stylesheet" href="' + css + '">'), true);
    check('katex.min.css', html.split('href="vendor/katex/katex.min.css?v=' + mathCss + '"').length - 1, 2);
    check('KATEX_CSS_VERSION', inline('KATEX_CSS_VERSION'), mathCss);
    check('KATEX_VERSION', inline('KATEX_VERSION'), version(bytes('vendor/katex/katex-esm.js')));
    check('CHART_VERSION', inline('CHART_VERSION'), version(bytes('js/chart-4.4.9.umd.js')));
    check('GALLERY_VERSION', inline('GALLERY_VERSION'), version(bytes('data/gallery-full.json')));

    check('MONTHS_INDEX', inline('MONTHS_INDEX'), indexed);
    try {
        const preload = JSON.parse(html.match(/const preload = ([^;]+);/)[1]);
        if (preload !== null) {
            const entry = indexed.find(e => e.month === preload.month);
            if (!entry || preload.url !== 'data/lite/' + entry.month + '.json?v=' + entry.lite_hash) {
                errors.add('prefetch');
            }
        }
    } catch (_) { errors.add('prefetch'); }

    // Keep the digest order identical to generate_index_html, independent of OS paths.
    const digest = createHash('sha256');
    function dataVersion(file) {
        const raw = bytes('data/' + file);
        digest.update(file + '\0').update(raw);
        return version(raw, 10);
    }
    const months = [...indexed].sort((a, b) => a.month.localeCompare(b.month));
    for (const entry of months) {
        for (const [folder, field] of [['lite', 'lite_hash'], ['abs', 'abs_hash'], ['abs-head', 'abs_head_hash']]) {
            const file = folder + '/' + entry.month + '.json';
            if (folder === 'abs-head' && !entry[field] && !fs.existsSync(path.join(docsDir, 'data', file))) continue;
            check(file, entry[field], dataVersion(file));
        }
    }
    dataVersion('index.json');
    check('FRONTIER_VERSION', inline('FRONTIER_VERSION'), dataVersion('frontier.json'));
    check('ID_ALIASES_VERSION', inline('ID_ALIASES_VERSION'), dataVersion('id-aliases.json'));
    const liteBundle = path.join(docsDir, 'data/lite-bundle.json');
    const expectedBundle = fs.existsSync(liteBundle) ? {
        months: Object.keys(JSON.parse(fs.readFileSync(liteBundle, 'utf8'))).sort().reverse(),
        lite_hash: dataVersion('lite-bundle.json'),
        abs_hash: dataVersion('abs-bundle.json'),
    } : null;
    check('SMALL_MONTHS_BUNDLE', inline('SMALL_MONTHS_BUNDLE'), expectedBundle);
    check('DATA_VERSION', inline('DATA_VERSION'), digest.digest('hex').slice(0, 12));
    if (errors.size) console.error('Mismatched site resources:', [...errors].join(', '));
    return errors.size;
}

function computeAudit(docsDir = 'docs', dataDir = 'data') {
    const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
    const cardSource = fs.readFileSync(path.join(docsDir, 'js/paper-card.js'), 'utf8')
        .replace(/^import .*;$/gm, '')
        .replace(/^export /gm, '');
    const { isPreprint: classify, publicationStatus: classifyStatus } = vm.runInNewContext(
        cardSource + '\n({ isPreprint, publicationStatus })'
    );

    const archiveEntries = read(path.join(dataDir, 'index.json'));
    const archive = new Map(archiveEntries.map(entry => [entry.month, entry]));
    const archiveFiles = fs.readdirSync(dataDir)
        .filter(name => /^(?:\d{4}-(?:0[1-9]|1[0-2]|unk)|unknown)\.json$/.test(name))
        .map(name => name.slice(0, -5));
    const indexed = read(path.join(docsDir, 'data/index.json'));
    const preprintPlatforms = new Set(['research square', 'ssrn', 'techrxiv', 'preprints.org', 'authorea']);
    const boilerplateRe = /中国科技期刊国际传播和知识服务平台|Explore millions of resources from scholarly journals|on the ProQuest Platform|worldwide independent organisation of engineers/i;

    let correctedPreprint = 0;
    let excludedIrrelevant = 0;
    let quarantined = 0;
    let shown = 0;
    let recordMismatch = 0;
    let indexMismatch = 0;
    let sourceIndexMismatch = archiveEntries.length - archive.size
        + archiveFiles.filter(month => !archive.has(month)).length;
    let idSetMismatch = 0;
    let abstractMapMismatch = 0;
    let abstractContentMismatch = 0;
    let boilerplateAbstracts = 0;
    let bundleMismatch = 0;
    let absHeadMismatch = 0;

    const needsPythonClean = text => /[&<\u2070-\u209f\u00b2\u00b3\u00b9]/.test(text);
    const allCandidateMonths = Array.from(new Set([...archive.keys(), ...indexed.map(entry => entry.month)]));
    const rawByMonth = new Map();
    const dirtyAbstracts = {};

    for (const month of allCandidateMonths) {
        const srcPath = path.join(dataDir, `${month}.json`);
        if (!fs.existsSync(srcPath)) {
            indexMismatch++;
            rawByMonth.set(month, []);
            continue;
        }
        const rows = read(srcPath);
        rawByMonth.set(month, rows);
        for (const p of rows) {
            const pid = String(p.id || '').trim();
            const rawAbs = String(p.abstract || '').trim();
            if (!pid || !rawAbs || p.abstract_status === 'unreliable_google_scholar_snippet') continue;
            if (needsPythonClean(rawAbs)) {
                dirtyAbstracts[`${month}\0${pid}`] = String(p.abstract || '');
            }
        }
    }

    for (const [month, entry] of archive) {
        const rows = rawByMonth.get(month) || [];
        const srcPre = rows.filter(p => p.is_preprint === true).length;
        const srcUnk = rows.filter(p => p.is_preprint !== true && String(p.publication_type || '').trim().toLowerCase() === 'unknown').length;
        const srcPub = rows.length - srcPre - srcUnk;
        const expectedUnk = entry.unknown_count ?? 0;
        const srcEarly = rows.filter(p => p.is_early_access).length;
        if (rows.length !== entry.count || srcEarly !== (entry.early_access_count ?? 0) ||
            srcPre !== entry.preprint_count || srcPub !== entry.published_count || srcUnk !== expectedUnk) {
            sourceIndexMismatch++;
        }
    }

    // 与 Python 分类相关性过滤及 clean_scientific_text 对齐计算预期公开记录与摘要
    const { cleaned: cleanedDirtyMap, irrelevant: irrelevantSet } = evaluatePythonProjection(
        dataDir,
        allCandidateMonths,
        dirtyAbstracts
    );

    const srcByMonth = new Map();
    const expectedPublishedMonths = new Set();
    for (const month of archive.keys()) {
        const allRows = rawByMonth.get(month) || [];
        const rawRows = allRows.filter(p => p.identity_status !== 'conflict');
        quarantined += allRows.length - rawRows.length;
        const relRows = rawRows.filter(p => !irrelevantSet.has(`${month}\0${String(p.id || '').trim()}`));
        srcByMonth.set(month, relRows);
        excludedIrrelevant += rawRows.length - relRows.length;
        if (relRows.length > 0) {
            expectedPublishedMonths.add(month);
        }
    }

    const expectedAliases = expectedSiteAliases(srcByMonth);
    const expectedFrontier = new Map();
    let frontierMismatch = 0;
    let aliasMismatch = 0;
    function auditInlineAliases(row) {
        if (row.previous_ids === undefined) return;
        const id = String(row.id || '').trim();
        if (!Array.isArray(row.previous_ids) || row.previous_ids.some(key => expectedAliases.get(key) !== id)) {
            aliasMismatch++;
        }
    }

    // 校验唯一发布月份集合（双向一致且无重复项）
    const indexedMonths = new Set(indexed.map(entry => entry.month));
    if (expectedPublishedMonths.size !== indexed.length || indexedMonths.size !== indexed.length) {
        indexMismatch++;
    } else {
        for (const m of expectedPublishedMonths) {
            if (!indexedMonths.has(m)) {
                indexMismatch++;
                break;
            }
        }
        for (const m of indexedMonths) {
            if (!expectedPublishedMonths.has(m)) {
                indexMismatch++;
                break;
            }
        }
    }

    for (const entry of indexed) {
        const litePath = path.join(docsDir, 'data/lite', `${entry.month}.json`);
        const absPath = path.join(docsDir, 'data/abs', `${entry.month}.json`);
        const rows = read(litePath);
        const absMap = read(absPath);
        const srcRows = srcByMonth.get(entry.month) || [];

        if (rows.length !== srcRows.length) {
            idSetMismatch++;
        }
        const srcById = new Map(srcRows.map(p => [String(p.id || '').trim(), p]));
        const srcIds = new Set(srcById.keys());
        const liteIds = new Set(rows.map(p => String(p.id || '').trim()).filter(Boolean));
        if (srcIds.size !== liteIds.size || liteIds.size !== rows.length) {
            idSetMismatch++;
        }
        for (const sid of srcIds) {
            if (!liteIds.has(sid)) {
                idSetMismatch++;
                break;
            }
        }
        for (const lid of liteIds) {
            if (!srcIds.has(lid)) {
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
            const recognized = preprintPlatforms.has(venue) ||
                ['10.21203/', '10.2139/ssrn.', '10.20944/preprints', '10.36227/techrxiv.'].some(prefix => doi.startsWith(prefix));
            if (recognized && !p.is_preprint) correctedPreprint++;
            return [p.id, Boolean(p.is_preprint || recognized)];
        }));

        const liteById = new Map();
        let preprints = 0;
        let unknowns = 0;
        let publisheds = 0;
        for (const p of rows) {
            auditInlineAliases(p);
            if (p.month !== entry.month) recordMismatch++;
            // Compare untransformed metadata directly, including a genuine zero citation count.
            const source = srcById.get(String(p.id || '').trim());
            if (source) {
                const fields = ['doi', 'arxiv_id', 'semantic_scholar_id', 'creator_role', 'citation_count',
                    'citation_source', 'published', 'published_raw', 'date_status', 'first_seen'];
                const pending = source.pending_identifiers || [];
                if (fields.some(key => (p[key] ?? '') !== (pending.includes(key) ? '' : (source[key] ?? ''))) ||
                    (pending.includes('arxiv_id') && (p.arxiv_url || p.preprint_pdf_url)) ||
                    (p.date_precision || '') !== (source.date_precision || source._date_precision || '')) {
                    recordMismatch++;
                }
            }
            if (p.tags?.some(t => t === '前沿算法' || String(t).startsWith('前沿算法 / '))) {
                // The head marker belongs to the monthly projection only.
                const { abs_head, ...published } = p;
                if (expectedFrontier.has(p.id)) frontierMismatch++;
                expectedFrontier.set(p.id, published);
            }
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

        const absHeadPath = path.join(docsDir, 'data/abs-head', `${entry.month}.json`);
        const hasAbsHeadFile = fs.existsSync(absHeadPath);
        if (entry.abs_head_hash && !hasAbsHeadFile) {
            absHeadMismatch++;
        } else if (hasAbsHeadFile) {
            const absHeadMap = read(absHeadPath);
            for (const [hid, hText] of Object.entries(absHeadMap || {})) {
                if (!Object.prototype.hasOwnProperty.call(absMap, hid) || String(absMap[hid]) !== String(hText)) {
                    absHeadMismatch++;
                }
            }
            for (const p of rows) {
                if (p.abs_head) {
                    const pid = String(p.id || '').trim();
                    if (!pid || !Object.prototype.hasOwnProperty.call(absHeadMap, pid)) {
                        absHeadMismatch++;
                    }
                }
            }
        }
    }

    const liteBundlePath = path.join(docsDir, 'data/lite-bundle.json');
    const absBundlePath = path.join(docsDir, 'data/abs-bundle.json');
    if (fs.existsSync(liteBundlePath) || fs.existsSync(absBundlePath)) {
        if (!fs.existsSync(liteBundlePath) || !fs.existsSync(absBundlePath)) {
            bundleMismatch++;
        } else {
            const liteBundle = read(liteBundlePath);
            const absBundle = read(absBundlePath);
            const liteKeys = Object.keys(liteBundle || {}).sort();
            const absKeys = Object.keys(absBundle || {}).sort();
            if (JSON.stringify(liteKeys) !== JSON.stringify(absKeys)) {
                bundleMismatch++;
            } else {
                for (const m of liteKeys) {
                    const monthLitePath = path.join(docsDir, 'data/lite', `${m}.json`);
                    const monthAbsPath = path.join(docsDir, 'data/abs', `${m}.json`);
                    if (!fs.existsSync(monthLitePath) || !fs.existsSync(monthAbsPath)) {
                        bundleMismatch++;
                        continue;
                    }
                    if (JSON.stringify(liteBundle[m]) !== JSON.stringify(read(monthLitePath))) {
                        bundleMismatch++;
                    }
                    if (JSON.stringify(absBundle[m]) !== JSON.stringify(read(monthAbsPath))) {
                        bundleMismatch++;
                    }
                }
            }
        }
    }

    const html = fs.readFileSync(path.join(docsDir, 'index.html'), 'utf8');
    const releaseMismatch = auditRelease(docsDir, html, indexed);
    const idAliasesPath = path.join(docsDir, 'data/id-aliases.json');
    const aliases = fs.existsSync(idAliasesPath) ? read(idAliasesPath) : null;
    if (!aliases || typeof aliases !== 'object' || Array.isArray(aliases)) {
        aliasMismatch++;
    } else {
        for (const [key, id] of expectedAliases) {
            if (!Object.hasOwn(aliases, key) || aliases[key] !== id) aliasMismatch++;
        }
        for (const key of Object.keys(aliases)) if (!expectedAliases.has(key)) aliasMismatch++;
    }
    const frontierPath = path.join(docsDir, 'data/frontier.json');
    const frontier = fs.existsSync(frontierPath) ? read(frontierPath) : null;
    if (!html.includes(`window.ID_ALIASES_COUNT = ${expectedAliases.size};`)) aliasMismatch++;
    if (!html.includes(`window.FRONTIER_COUNT = ${expectedFrontier.size};`)) frontierMismatch++;
    if (Array.isArray(frontier)) {
        for (const paper of frontier) {
            const row = expectedFrontier.get(paper?.id);
            if (!row || !isDeepStrictEqual(row, paper)) frontierMismatch++;
            expectedFrontier.delete(paper?.id);
        }
        frontierMismatch += expectedFrontier.size;
    } else {
        frontierMismatch++;
    }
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
        releaseMismatch,
        idSetMismatch,
        aliasMismatch,
        frontierMismatch,
        abstractMapMismatch,
        abstractContentMismatch,
        boilerplateAbstracts,
        bundleMismatch,
        absHeadMismatch,
        emptyButtons,
        inlineJsonErrors,
        correctedPreprint,
        excludedIrrelevant,
        quarantined,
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
        summary.releaseMismatch ||
        summary.idSetMismatch ||
        summary.aliasMismatch ||
        summary.frontierMismatch ||
        summary.abstractMapMismatch ||
        summary.abstractContentMismatch ||
        summary.boilerplateAbstracts ||
        summary.bundleMismatch ||
        summary.absHeadMismatch ||
        summary.emptyButtons ||
        summary.inlineJsonErrors
    ) {
        process.exitCode = 1;
    }
}

module.exports = { computeAudit };
