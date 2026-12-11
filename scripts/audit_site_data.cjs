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
    let excludedIrrelevant = 0;
    let shown = 0;
    let recordMismatch = 0;
    let indexMismatch = 0;
    let sourceIndexMismatch = 0;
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
        if (srcPre !== entry.preprint_count || srcPub !== entry.published_count || srcUnk !== expectedUnk) {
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
        const rawRows = rawByMonth.get(month) || [];
        const relRows = rawRows.filter(p => !irrelevantSet.has(`${month}\0${String(p.id || '').trim()}`));
        srcByMonth.set(month, relRows);
        excludedIrrelevant += rawRows.length - relRows.length;
        if (relRows.length > 0) {
            expectedPublishedMonths.add(month);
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
    const bundleJsPath = path.join(docsDir, 'js/app.bundle.js');
    if (!fs.existsSync(bundleJsPath)) {
        indexMismatch++;
    }
    const idAliasesPath = path.join(docsDir, 'data/id-aliases.json');
    if (fs.existsSync(idAliasesPath)) {
        const aliasesObj = read(idAliasesPath);
        if (!aliasesObj || typeof aliasesObj !== 'object' || Array.isArray(aliasesObj)) {
            indexMismatch++;
        }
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
        idSetMismatch,
        abstractMapMismatch,
        abstractContentMismatch,
        boilerplateAbstracts,
        bundleMismatch,
        absHeadMismatch,
        emptyButtons,
        inlineJsonErrors,
        correctedPreprint,
        excludedIrrelevant,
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
        summary.bundleMismatch ||
        summary.absHeadMismatch ||
        summary.emptyButtons ||
        summary.inlineJsonErrors
    ) {
        process.exitCode = 1;
    }
}

module.exports = { computeAudit };
