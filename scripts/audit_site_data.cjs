// Audit generated static site (docs/data/lite + docs/data/abs + docs/index.html) against source archive data/.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const docsDir = process.argv[2] || 'docs';
const dataDir = process.argv[3] || 'data';

const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const cardSource = fs.readFileSync(path.join(docsDir, 'js/paper-card.js'), 'utf8')
    .replace(/^import .*;$/gm, '')
    .replace(/^export /gm, '');
const classify = vm.runInNewContext(cardSource + '\nisPreprint');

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
let boilerplateAbstracts = 0;

if (archive.size !== indexed.length) {
    indexMismatch++;
}

for (const [month, entry] of archive) {
    const rows = read(path.join(dataDir, `${month}.json`));
    if (rows.filter(p => p.is_preprint === true).length !== entry.preprint_count) {
        sourceIndexMismatch++;
    }
}

for (const entry of indexed) {
    const litePath = path.join(docsDir, 'data/lite', `${entry.month}.json`);
    const absPath = path.join(docsDir, 'data/abs', `${entry.month}.json`);
    const srcPath = path.join(dataDir, `${entry.month}.json`);
    const rows = read(litePath);
    const absMap = read(absPath);
    const srcRows = read(srcPath);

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

    const flags = new Map(srcRows.map(p => {
        const venue = String(p.venue || p.conference || '').trim().toLowerCase();
        const doi = String(p.doi || '').trim().toLowerCase().replace(/^https?:\/\/(dx\.)?doi\.org\//, '');
        const recognized = preprintPlatforms.has(venue) || doi.startsWith('10.21203/');
        if (recognized && !p.is_preprint) correctedPreprint++;
        return [p.id, Boolean(p.is_preprint || recognized)];
    }));

    let preprints = 0;
    for (const p of rows) {
        const flag = classify(p);
        if (flag !== flags.get(p.id) || flag !== p.is_preprint) recordMismatch++;
        if (flag) preprints++;
        const pid = String(p.id || '').trim();
        if (p.has_abstract) {
            if (!pid || typeof absMap[pid] !== 'string' || !absMap[pid].trim()) {
                abstractMapMismatch++;
            }
        } else if (pid && Object.prototype.hasOwnProperty.call(absMap, pid)) {
            abstractMapMismatch++;
        }
    }

    for (const [aid, text] of Object.entries(absMap)) {
        if (!liteIds.has(aid)) {
            abstractMapMismatch++;
        }
        if (typeof text === 'string' && boilerplateRe.test(text)) {
            boilerplateAbstracts++;
        }
    }

    shown += rows.length;
    if (
        entry.preprint_count !== preprints ||
        entry.count !== rows.length ||
        entry.published_count !== rows.length - preprints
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

const summary = {
    shown,
    recordMismatch,
    sourceIndexMismatch,
    indexMismatch,
    idSetMismatch,
    abstractMapMismatch,
    boilerplateAbstracts,
    emptyButtons,
    inlineJsonErrors,
    correctedPreprint,
};
console.log(JSON.stringify(summary));
if (
    recordMismatch ||
    sourceIndexMismatch ||
    indexMismatch ||
    idSetMismatch ||
    abstractMapMismatch ||
    boilerplateAbstracts ||
    emptyButtons ||
    inlineJsonErrors
) {
    process.exitCode = 1;
}
