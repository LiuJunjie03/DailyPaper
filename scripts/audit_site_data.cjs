// Check the generated site against both monthly indexes and the actual card classifier.
const fs = require('node:fs');
const vm = require('node:vm');
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const classify = vm.runInNewContext(fs.readFileSync('docs/js/paper-card.js', 'utf8')
    .replace(/^import .*;$/gm, '').replace(/^export /gm, '') + '\nisPreprint');
const archive = new Map(read('data/index.json').map(entry => [entry.month, entry]));
const indexed = read('docs/data/index.json');
const preprintPlatforms = new Set(['research square', 'ssrn', 'techrxiv', 'preprints.org', 'authorea']);
let correctedPreprint = 0;
let shown = 0, recordMismatch = 0, indexMismatch = 0, sourceIndexMismatch = 0;
for (const [month, entry] of archive) {
    const rows = read('data/' + month + '.json');
    if (rows.filter(p => p.is_preprint === true).length !== entry.preprint_count) sourceIndexMismatch++;
}
for (const entry of indexed) {
    const rows = read('docs/data/' + entry.month + '.json');
    const flags = new Map(read('data/' + entry.month + '.json').map(p => {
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
    }
    shown += rows.length;
    if (entry.preprint_count !== preprints || entry.count !== rows.length ||
        entry.published_count !== rows.length - preprints) indexMismatch++;
}
const html = fs.readFileSync('docs/index.html', 'utf8');
const emptyButtons = [...html.matchAll(/data-month="[^"]+"[^>]*>[^<]*\(0\)<\/button>/g)].length;
console.log(JSON.stringify({shown, recordMismatch, sourceIndexMismatch, indexMismatch, emptyButtons, correctedPreprint}));
if (recordMismatch || sourceIndexMismatch || indexMismatch || emptyButtons) process.exitCode = 1;
