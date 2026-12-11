/**
 * 纯工具函数 — 无状态依赖，可独立测试
 */

export function debugLog(...args) {
    if (window.DEBUG) console.log(...args);
}

export function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    }[char]));
}

export function escapeAttribute(value) {
    return escapeHTML(value).replace(/`/g, '&#96;');
}

export function safeURL(value, fallback = '#') {
    try {
        const raw = String(value || '').trim();
        if (!raw) return fallback;
        const url = new URL(raw, window.location.href);
        return ['http:', 'https:'].includes(url.protocol) ? url.href : fallback;
    } catch (e) {
        return fallback;
    }
}

export function formatDate(dateStr, precision = '') {
    if (!dateStr || dateStr === 'unknown') return '未知';
    const prec = String(precision || '').trim().toLowerCase();
    if (prec === 'year' && /^\d{4}/.test(dateStr)) return dateStr.slice(0, 4) + '年';
    if (/^\d{4}$/.test(dateStr)) return dateStr + '年';
    if (/^\d{4}-\d{2}$/.test(dateStr)) {
        const [y, m] = dateStr.split('-');
        return y + '年' + parseInt(m, 10) + '月';
    }
    if (/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) {
        const [y, m, d] = dateStr.split('-');
        if (prec === 'month') return y + '年' + parseInt(m, 10) + '月';
        return y + '年' + parseInt(m, 10) + '月' + parseInt(d, 10) + '日';
    }
    return dateStr;
}

export function parseDate(dateStr) {
    if (!isCompleteDate(dateStr)) return new Date(0);
    return new Date(dateStr + 'T00:00:00Z');
}

export function isCompleteDate(dateStr) {
    return /^\d{4}-\d{2}-\d{2}$/.test(String(dateStr || ''));
}

const NON_DAY_PRECISIONS = new Set(['month', 'year', 'unknown', 'metadata']);
const NON_PUBLICATION_STATUSES = new Set(['year_only', 'unreliable', 'metadata_created', 'metadata_deposited']);

export function hasExactPublicationDay(paper) {
    if (!paper || typeof paper !== 'object') return false;
    if (!isCompleteDate(paper.published)) return false;
    const prec = String(paper.date_precision || paper._date_precision || '').trim().toLowerCase();
    if (NON_DAY_PRECISIONS.has(prec)) return false;
    const status = String(paper.date_status || '').trim().toLowerCase();
    if (NON_PUBLICATION_STATUSES.has(status)) return false;
    return true;
}

export const INGEST_WINDOW_DAYS = 30;

export function shiftIsoDay(dateStr, deltaDays) {
    const raw = String(dateStr || '');
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return '';
    const d = new Date(raw + 'T00:00:00Z');
    if (!Number.isFinite(d.getTime()) || d.toISOString().slice(0, 10) !== raw) return '';
    d.setUTCDate(d.getUTCDate() + Number(deltaDays || 0));
    return d.toISOString().slice(0, 10);
}

export function isDailyIngestedPaper(paper, targetSeenDate = '') {
    const fs = String(paper?.first_seen || '');
    if (!/^\d{4}-\d{2}-\d{2}$/.test(fs)) return false;
    if (targetSeenDate && fs !== targetSeenDate) return false;
    if (!hasExactPublicationDay(paper)) return false;
    const pub = String(paper?.published || '');
    const minPub = shiftIsoDay(fs, -INGEST_WINDOW_DAYS);
    return Boolean(minPub) && pub >= minPub;
}

export function sanitizeFilename(value) {
    return String(value || 'paper')
        .replace(/[\\/:*?"<>|]+/g, '_')
        .replace(/\s+/g, ' ')
        .trim()
        .slice(0, 120) || 'paper';
}

export function tagClass(tag) {
    const s = String(tag || '');
    if (s.startsWith('前沿算法')) return 'tag-frontier';
    if (s.includes('智能CFD')) return 'tag-smart';
    if (s.includes('机器学习')) return 'tag-ml';
    if (s.includes('湍流')) return 'tag-turbulence';
    if (s.includes('多相流')) return 'tag-multiphase';
    if (s.includes('流动控制') || s.includes('气动优化')) return 'tag-control';
    if (s.includes('计算流体力学方法') || s.includes('燃烧与传热')) return 'tag-method';
    return 'tag-fluid';
}

let monthHashLookup = null;
let monthHashSource = null;

export function dataURL(path) {
    let version = window.DATA_VERSION || 'dev';
    const m = /^data\/(lite|abs|abs-head)\/([^/?#]+)\.json$/.exec(path);
    if (m && Array.isArray(window.MONTHS_INDEX)) {
        if (monthHashSource !== window.MONTHS_INDEX) {
            monthHashSource = window.MONTHS_INDEX;
            monthHashLookup = new Map(window.MONTHS_INDEX.map(e => [e.month, e]));
        }
        const entry = monthHashLookup.get(m[2]);
        const h = m[1] === 'lite'
            ? entry?.lite_hash
            : (m[1] === 'abs-head' ? entry?.abs_head_hash : entry?.abs_hash);
        if (h) version = h;
    } else if (path === 'data/frontier.json' && window.FRONTIER_VERSION) {
        version = window.FRONTIER_VERSION;
    } else if (path === 'data/id-aliases.json' && window.ID_ALIASES_VERSION) {
        version = window.ID_ALIASES_VERSION;
    } else if (path === 'data/lite-bundle.json' && window.SMALL_MONTHS_BUNDLE?.lite_hash) {
        version = window.SMALL_MONTHS_BUNDLE.lite_hash;
    } else if (path === 'data/abs-bundle.json' && window.SMALL_MONTHS_BUNDLE?.abs_hash) {
        version = window.SMALL_MONTHS_BUNDLE.abs_hash;
    } else if (path === 'data/gallery-full.json' && window.GALLERY_VERSION) {
        version = window.GALLERY_VERSION;
    }
    const separator = path.includes('?') ? '&' : '?';
    return `${path}${separator}v=${encodeURIComponent(version)}`;
}

/**
 * 返回本地日期字符串 "YYYY-MM-DD"（避免 toISOString 的 UTC 偏移问题）
 */
export function localToday() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}


const SUB_DIGITS = {'0':'₀','1':'₁','2':'₂','3':'₃','4':'₄','5':'₅','6':'₆','7':'₇','8':'₈','9':'₉','+':'₊','-':'₋','=':'₌','(':'₍',')':'₎','x':'ₓ','n':'ₙ'};
const SUP_DIGITS = {'0':'⁰','1':'¹','2':'²','3':'³','4':'⁴','5':'⁵','6':'⁶','7':'⁷','8':'⁸','9':'⁹','+':'⁺','-':'⁻','=':'⁼','(':'⁽',')':'⁾','n':'ⁿ'};

export function cleanScholarlyText(value) {
    let raw = Array.isArray(value) ? value.join(', ') : String(value ?? '');
    if (!raw) return '';
    raw = raw.replace(/&amp;(amp|lt|gt|quot|#39|[a-zA-Z]+);/g, '&$1;')
        .replace(/&lt;(\/?(?:sub|sup|i|em|b|strong|scp)\b[^&]*?)&gt;/gi, '<$1>')
        .replace(/&amp;/g, '&');
    raw = raw.replace(/<(?:jats:)?sub(?:\s[^>]*)?>([\s\S]*?)<\/(?:jats:)?sub>/gi, (_, inner) => {
        const clean = inner.replace(/<[^>]+>/g, '').trim();
        if (!clean) return '';
        return [...clean].every(c => SUB_DIGITS[c] || c === '/')
            ? [...clean].map(c => SUB_DIGITS[c] || c).join('')
            : '_' + clean;
    });
    raw = raw.replace(/<(?:jats:)?sup(?:\s[^>]*)?>([\s\S]*?)<\/(?:jats:)?sup>/gi, (_, inner) => {
        const clean = inner.replace(/<[^>]+>/g, '').trim();
        if (!clean) return '';
        return [...clean].every(c => SUP_DIGITS[c])
            ? [...clean].map(c => SUP_DIGITS[c]).join('')
            : '^' + clean;
    });
    raw = raw.replace(/<\/?(?:i|em|b|strong|scp|u|small|span|p|br|jats:[a-z0-9_-]+|mml:[a-z0-9_-]+)(?:\s[^>]*)?>/gi, ' ');
    raw = raw.replace(/\s+/g, ' ').trim();
    raw = raw.replace(/([A-Za-z0-9)\]])\s+([₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₓₙ⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ]+)/g, '$1$2');
    return raw;
}

export function normalizePhraseSearchText(value) {
    return String(value || '')
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .toLowerCase()
        .replace(/[-‐‑‒–—_]+/g, ' ')
        .replace(/\s+/g, ' ');
}

export function searchWords(value) {
    const raw = String(value || '').trim().toLowerCase();
    if (!raw) return [];
    const tokens = [];
    const pattern = /["“]([^"”]+)["”]|(\S+)/g;
    for (const match of raw.matchAll(pattern)) {
        if (match[1] !== undefined) {
            const phrase = normalizePhraseSearchText(match[1]).trim();
            if (phrase) tokens.push(`"${phrase}"`);
        } else if (match[2]) {
            const word = match[2].replace(/^["“”']+|["“”']+$/g, '');
            if (word) tokens.push(word);
        }
    }
    return tokens;
}

export function compactSearchText(value) {
    return String(value || '').toLowerCase().replace(/[-‐‑‒–—_]+/g, '');
}

export function ensureSearchBuffers(paper, needPhrase = false) {
    if (!paper || typeof paper !== 'object') return paper;
    const absLen = (paper.abstract || '').length;
    if (typeof paper._s !== 'string' || paper._sAbsLen !== absLen) {
        const authors = Array.isArray(paper.authors) ? paper.authors.join(' ') : (paper.authors || '');
        const kws = Array.isArray(paper.keywords) ? paper.keywords.join(' ') : '';
        paper._s = [
            paper.title || '',
            authors,
            paper.abstract || '',
            paper.venue || '',
            paper.conference || '',
            kws,
            paper.doi || '',
            paper.arxiv_id || '',
        ].join(' ').toLowerCase();
        paper._c = undefined;
        paper._p = undefined;
        paper._sAbsLen = absLen;
    }
    if (needPhrase && paper._p === undefined) {
        paper._p = normalizePhraseSearchText(paper._s);
    }
    return paper;
}

export function preparePaperSearchCache(paper) {
    return ensureSearchBuffers(paper, false);
}

const phraseRegexCache = new Map();
const HYPHEN_LIKE_RE = /[-‐‑‒–—_]/;

export function textMatchesTerm(lowerText, compactText, term, normalizedPhraseText) {
    if (!term) return true;
    if (term.length > 2 && term.startsWith('"') && term.endsWith('"')) {
        const phrase = normalizePhraseSearchText(term.slice(1, -1)).trim();
        if (!phrase) return true;
        const haystack = normalizedPhraseText ?? normalizePhraseSearchText(lowerText);
        if (/^[a-z0-9 ]+$/.test(phrase)) {
            let rx = phraseRegexCache.get(phrase);
            if (!rx) {
                const escaped = phrase.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
                rx = new RegExp(`(?:^|[^a-z0-9])${escaped}(?=$|[^a-z0-9])`);
                if (phraseRegexCache.size > 128) phraseRegexCache.clear();
                phraseRegexCache.set(phrase, rx);
            }
            return rx.test(haystack);
        }
        return haystack.includes(phrase);
    }
    if (lowerText.includes(term)) return true;
    const compactTerm = compactSearchText(term);
    if (compactTerm.length >= 3 && /^[a-z0-9]+$/i.test(compactTerm)) {
        if (typeof compactText === 'string') {
            return compactText.includes(compactTerm);
        }
        if (!HYPHEN_LIKE_RE.test(lowerText)) return false;
        return compactSearchText(lowerText).includes(compactTerm);
    }
    return false;
}

const ZH_EN_CFD_SYNONYMS = [
    ['湍流建模', ['turbulence modeling', 'RANS', 'closure model']],
    ['湍流', ['turbulence', 'turbulent flow']],
    ['大涡模拟', ['large eddy simulation', 'LES']],
    ['雷诺平均', ['RANS', 'Reynolds-averaged']],
    ['壁面模型', ['wall model', 'wall-modeled LES']],
    ['边界层', ['boundary layer']],
    ['界面捕捉', ['interface capturing', 'VOF', 'level-set']],
    ['清晰界面', ['sharp interface', 'ghost fluid', 'cut-cell']],
    ['水平集', ['level-set', 'level set']],
    ['流体体积', ['volume of fluid', 'VOF']],
    ['相场', ['phase-field', 'Cahn-Hilliard']],
    ['两相流', ['two-phase flow', 'multiphase flow']],
    ['多相流', ['multiphase flow', 'two-phase flow']],
    ['液滴', ['droplet', 'atomization']],
    ['气泡', ['bubble dynamics', 'cavitation']],
    ['空化', ['cavitation']],
    ['激波', ['shock wave', 'shock capturing', 'WENO']],
    ['高精度格式', ['high-order scheme', 'WENO', 'discontinuous Galerkin']],
    ['间断伽辽金', ['discontinuous Galerkin', 'DG']],
    ['有限体积', ['finite volume', 'FVM']],
    ['黎曼', ['Riemann solver', 'HLLC']],
    ['守恒', ['conservation law', 'conservative', 'divergence-free']],
    ['硬约束', ['hard constraint', 'physics-constrained']],
    ['可微求解', ['differentiable solver', 'JAX-Fluids', 'solver-in-the-loop']],
    ['可微', ['differentiable CFD', 'differentiable physics', 'JAX-Fluids']],
    ['闭环', ['solver-in-the-loop', 'a posteriori', 'closed-loop']],
    ['后验', ['a posteriori', 'solver-in-the-loop']],
    ['伴随', ['adjoint', 'differentiable']],
    ['格子玻尔兹曼', ['lattice Boltzmann', 'LBM']],
    ['光滑粒子', ['smoothed particle hydrodynamics', 'SPH']],
    ['浸入边界', ['immersed boundary', 'IBM']],
    ['自适应网格', ['adaptive mesh refinement', 'AMR']],
    ['网格生成', ['mesh generation', 'grid generation']],
    ['物理信息', ['physics-informed', 'PINN']],
    ['神经算子', ['neural operator', 'Fourier neural operator', 'DeepONet']],
    ['算子学习', ['operator learning', 'neural operator']],
    ['代理模型', ['surrogate model', 'reduced-order model']],
    ['降阶模型', ['reduced-order model', 'ROM', 'POD']],
    ['超分辨', ['super-resolution', 'flow reconstruction']],
    ['流场重建', ['flow reconstruction', 'data assimilation']],
    ['数据同化', ['data assimilation', '4DVar', 'inverse problem']],
    ['反问题', ['inverse problem', 'parameter inference']],
    ['强化学习', ['reinforcement learning', 'DRL', 'flow control']],
    ['流动控制', ['active flow control', 'drag reduction']],
    ['减阻', ['drag reduction']],
    ['气动优化', ['aerodynamic optimization', 'shape optimization']],
    ['翼型', ['airfoil', 'aerofoil']],
    ['高超声速', ['hypersonic', 'supersonic']],
    ['超音速', ['supersonic', 'compressible flow']],
    ['可压缩', ['compressible flow', 'Navier-Stokes']],
    ['不可压缩', ['incompressible flow', 'Navier-Stokes']],
    ['传热', ['heat transfer', 'convection']],
    ['燃烧', ['combustion', 'reactive flow']],
    ['尾流', ['wake flow', 'wind turbine wake']],
    ['圆柱绕流', ['cylinder wake', 'vortex shedding']],
    ['涡激振动', ['vortex-induced vibration', 'VIV']],
    ['方腔', ['lid-driven cavity']],
];

export function suggestEnglishSynonyms(query) {
    const q = String(query || '').trim();
    if (!/[\u3400-\u9fff]/.test(q)) return [];
    const found = [];
    const seen = new Set();
    for (const [zh, enList] of ZH_EN_CFD_SYNONYMS) {
        if (q.includes(zh)) {
            for (const en of enList) {
                if (!seen.has(en.toLowerCase())) {
                    seen.add(en.toLowerCase());
                    found.push(en);
                    if (found.length >= 5) return found;
                }
            }
        }
    }
    return found;
}

function wordToHighlightPattern(word) {
    if (word.length > 2 && word.startsWith('"') && word.endsWith('"')) {
        const inner = word.slice(1, -1).trim();
        const parts = inner.split(/[\s\-‐‑‒–—_]+/).filter(Boolean);
        if (parts.length) {
            const joined = parts.map(p => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('[\\s\\-‐‑‒–—_]+');
            if (/^[a-z0-9]+$/i.test(parts[0]) && /^[a-z0-9]+$/i.test(parts[parts.length - 1])) {
                return `(?<![a-z0-9])${joined}(?![a-z0-9])`;
            }
            return joined;
        }
    }
    const clean = word.replace(/[-‐‑‒–—_]+/g, '');
    if (clean.length >= 3 && /^[a-z0-9]+$/i.test(clean)) {
        return [...clean].map(ch => ch.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('[-‐‑‒–—_]?');
    }
    return word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function highlightPlainSegment(segment, expression) {
    let result = '';
    let offset = 0;
    for (const match of segment.matchAll(expression)) {
        result += escapeHTML(segment.slice(offset, match.index));
        result += '<mark class="search-hit">' + escapeHTML(match[0]) + '</mark>';
        offset = match.index + match[0].length;
    }
    return result + escapeHTML(segment.slice(offset));
}

export function highlightSearch(value, query) {
    const words = [...new Set(searchWords(query))].sort((a, b) => b.length - a.length);
    const text = String(value || '');
    if (!words.length) return escapeHTML(text);
    const expression = new RegExp(words.map(wordToHighlightPattern).join('|'), 'gi');
    // 跳过 LaTeX 公式区间（$...$、$$...$$、\(...\)、\[...\]），避免 <mark> 切碎公式导致 KaTeX 不渲染
    const parts = text.split(/(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^\s$][^$\n]*?\$)/g);
    return parts.map((part, idx) => (idx % 2 === 1 ? escapeHTML(part) : highlightPlainSegment(part, expression))).join('');
}

export function localPaperIDs(key, ids) {
    try {
        const storageKey = 'dailypaper.' + key;
        if (ids) localStorage.setItem(storageKey, JSON.stringify([...ids]));
        else return new Set(JSON.parse(localStorage.getItem(storageKey) || '[]'));
    } catch {
        // Continue with working in-memory controls when storage is unavailable.
    }
    return ids || new Set();
}

export function makeBibTeX(papers) {
    const escape = value => String(value || '').replace(/[\\{}%&#_$^~]/g, char =>
        ({'\\':'\\textbackslash{}', '^':'\\textasciicircum{}', '~':'\\textasciitilde{}'}[char] || '\\' + char))
        .replace(/\s+/g, ' ').trim();
    return papers.map((paper, index) => {
        const venue = paper.venue || paper.conference;
        const type = paper.is_preprint ? 'misc' : paper.publication_type === 'conference'
            ? 'inproceedings' : venue || paper.publication_type === 'journal' ? 'article' : 'misc';
        const authorText = String(paper.authors || '');
        const authorList = Array.isArray(paper.authors) ? paper.authors
            : authorText.split(authorText.includes(';') ? /;/
                : /\s+and\s+|[,，、]/i);
        const fields = {
            title: paper.title,
            author: authorList.map(author => author.trim()).filter(Boolean).join(' and '),
            year: /^\d{4}/.exec(paper.published || '')?.[0],
            doi: paper.doi,
            url: paper.paper_url || paper.arxiv_url,
            journal: type === 'article' ? venue : '',
            booktitle: type === 'inproceedings' ? venue : '',
            eprint: paper.is_preprint ? paper.arxiv_id : '',
            archivePrefix: paper.is_preprint && paper.arxiv_id ? 'arXiv' : '',
        };
        const key = 'daily' + String(paper.id || '').replace(/[^\w:-]/g, '') + '_' + (index + 1);
        const body = Object.entries(fields).filter(([, value]) => value)
            .map(([field, value]) => '  ' + field + ' = {' + escape(value) + '}').join(',\n');
        return '@' + type + '{' + key + ',\n' + body + '\n}';
    }).join('\n\n') + '\n';
}

export function makeRIS(papers) {
    const cleanLine = val => String(val || '').replace(/[\r\n]+/g, ' ').trim();
    return papers.map(paper => {
        const venue = cleanLine(paper.venue || paper.conference);
        const ty = paper.is_preprint ? 'GEN' : (paper.publication_type === 'conference' ? 'CONF' : 'JOUR');
        const lines = [`TY  - ${ty}`];
        if (paper.title) lines.push(`TI  - ${cleanLine(cleanScholarlyText(paper.title))}`);
        const authorText = String(paper.authors || '');
        const authors = Array.isArray(paper.authors)
            ? paper.authors
            : authorText.split(authorText.includes(';') ? /;/ : /\s+and\s+|[,，、]/i);
        authors.map(a => cleanLine(a)).filter(Boolean).forEach(a => lines.push(`AU  - ${a}`));
        const pub = cleanLine(paper.published);
        const pubRaw = cleanLine(paper.published_raw || paper.published);
        const prec = String(paper.date_precision || paper._date_precision || '').trim().toLowerCase();
        const status = String(paper.date_status || '').trim().toLowerCase();
        const yearMatch = /^\d{4}/.exec(pubRaw || pub);
        if (yearMatch) lines.push(`PY  - ${yearMatch[0]}`);
        if (hasExactPublicationDay(paper)) {
            lines.push(`DA  - ${pub.replace(/-/g, '/')}`);
        } else if (prec === 'month' && !NON_PUBLICATION_STATUSES.has(status)) {
            const monthMatch = /^(\d{4}-\d{2})/.exec(pubRaw);
            if (monthMatch) lines.push(`DA  - ${monthMatch[1].replace('-', '/')}/`);
        }
        if (venue) lines.push(`${ty === 'CONF' ? 'T2' : 'JO'}  - ${venue}`);
        const doi = cleanLine(paper.doi).replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '');
        if (doi) lines.push(`DO  - ${doi}`);
        const url = cleanLine(paper.paper_url || paper.arxiv_url);
        if (url) lines.push(`UR  - ${url}`);
        const pdf = cleanLine(paper.pdf_url || paper.preprint_pdf_url);
        if (pdf) lines.push(`L1  - ${pdf}`);
        (paper.keywords || []).map(k => cleanLine(k)).filter(Boolean).forEach(k => lines.push(`KW  - ${k}`));
        if (paper.abstract && paper.abstract_status !== 'unreliable_google_scholar_snippet') {
            lines.push(`AB  - ${cleanLine(cleanScholarlyText(paper.abstract))}`);
        }
        lines.push('ER  - ');
        return lines.join('\r\n');
    }).join('\r\n\r\n') + '\r\n';
}
