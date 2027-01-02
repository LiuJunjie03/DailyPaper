// === state.js ===
/**
 * 共享状态对象 + DOM 引用
 * 所有模块通过此对象共享可变状态，避免全局变量污染
 */

const state = {
    allPapersData: [],
    currentMonth: 'all',
    defaultMonth: 'all',
    monthExplicit: false,
    monthProgress: null,
    currentStatus: 'all',
    currentPdf: 'all',
    currentLanguage: 'all',
    currentCategory: 'all',
    currentSort: 'date-desc',
    currentDate: '',
    currentSeenDate: '',
    seenWindowStart: '',
    seenWindowEnd: '',
    seenMinLoadMonth: '',
    loadedMonth: null,
    dataLoadStatus: 'idle',
    failedMonths: [],
    currentSpecial: '',
    searchTerm: '',
    extraFilters: {},
    favorites: new Set(),
    readPapers: new Set(),
    filteredPapers: [],
    loadedCount: 0,
    isLoading: false,
    observer: null,
    monthsIndex: null,
    monthsCache: {},
    frontierCache: null,
    recentYearPreloading: false,
    selectedPaperIds: new Set(),
    focusPaperId: '',
    focusedCardIndex: -1,
    abstractsExpanded: false,
    density: 'comfortable',
    scopeEscalatedFrom: null,
    pendingHistoryPush: false,
    suppressHashChange: false,
    abstractSearchLoading: false,
    abstractSearchProgress: null,
    lastAbstractSearchReport: null,
    gallerySearchOrigin: null,
    _lastFacets: null,
    initialBatchSize: 20,
    subsequentBatchSize: 10,
};

// DOM 元素引用，在 main.js 初始化时填充
const dom = {};

// === utils.js ===
/**
 * 纯工具函数 — 无状态依赖，可独立测试
 */

function debugLog(...args) {
    if (window.DEBUG) console.log(...args);
}

function defaultMonthForDate(monthsIndex, today) {
    const limit = today.slice(0, 7);
    let latest = '';
    for (const { month, count } of monthsIndex || []) {
        if (count > 0 && /^(?!0000)\d{4}-(?:0[1-9]|1[0-2])$/.test(month) && month <= limit && month > latest) {
            latest = month;
        }
    }
    return latest || 'all';
}

function searchExpandsScope(query) {
    const text = String(query || '').trim();
    return Boolean(text) && !/^[\x00-\x7f]$/.test(text);
}

function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    }[char]));
}

function escapeAttribute(value) {
    return escapeHTML(value).replace(/`/g, '&#96;');
}

function safeURL(value, fallback = '#') {
    try {
        const raw = String(value || '').trim();
        if (!raw) return fallback;
        const url = new URL(raw, globalThis.window?.location?.href);
        return ['http:', 'https:'].includes(url.protocol) ? url.href : fallback;
    } catch (e) {
        return fallback;
    }
}

function formatDate(dateStr, precision = '') {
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

function parseDate(dateStr) {
    if (!isCompleteDate(dateStr)) return new Date(0);
    return new Date(dateStr + 'T00:00:00Z');
}

function isCompleteDate(dateStr) {
    return Boolean(shiftIsoDay(dateStr, 0));
}

const NON_DAY_PRECISIONS = new Set(['month', 'year', 'unknown', 'metadata']);
const NON_PUBLICATION_STATUSES = new Set(['year_only', 'unreliable', 'metadata_created', 'metadata_deposited']);

function hasExactPublicationDay(paper) {
    if (!paper || typeof paper !== 'object') return false;
    if (!isCompleteDate(paper.published)) return false;
    const prec = String(paper.date_precision || paper._date_precision || '').trim().toLowerCase();
    if (NON_DAY_PRECISIONS.has(prec)) return false;
    const status = String(paper.date_status || '').trim().toLowerCase();
    if (NON_PUBLICATION_STATUSES.has(status)) return false;
    return true;
}

const INGEST_WINDOW_DAYS = 30;

function shiftIsoDay(dateStr, deltaDays) {
    const raw = String(dateStr || '');
    if (!/^(?!0000)\d{4}-\d{2}-\d{2}$/.test(raw)) return '';
    const d = new Date(raw + 'T00:00:00Z');
    if (!Number.isFinite(d.getTime()) || d.toISOString().slice(0, 10) !== raw) return '';
    if (!deltaDays) return raw;
    d.setUTCDate(d.getUTCDate() + Number(deltaDays || 0));
    if (!Number.isFinite(d.getTime()) || d.getUTCFullYear() < 1 || d.getUTCFullYear() > 9999) return '';
    return d.toISOString().slice(0, 10);
}

function isDailyIngestedPaper(paper, targetSeenDate = '') {
    const fs = String(paper?.first_seen || '');
    if (!fs) return false;
    if (targetSeenDate && fs !== targetSeenDate) return false;
    if (!hasExactPublicationDay(paper)) return false;
    const pub = String(paper?.published || '');
    const minPub = shiftIsoDay(fs, -INGEST_WINDOW_DAYS);
    return Boolean(minPub) && pub >= minPub;
}

function sanitizeFilename(value) {
    return String(value || 'paper')
        .replace(/[\\/:*?"<>|]+/g, '_')
        .replace(/\s+/g, ' ')
        .trim()
        .slice(0, 120) || 'paper';
}

function tagClass(tag) {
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

function dataURL(path) {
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
function localToday() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}


const SUB_DIGITS = {'0':'₀','1':'₁','2':'₂','3':'₃','4':'₄','5':'₅','6':'₆','7':'₇','8':'₈','9':'₉','+':'₊','-':'₋','=':'₌','(':'₍',')':'₎','x':'ₓ','n':'ₙ'};
const SUP_DIGITS = {'0':'⁰','1':'¹','2':'²','3':'³','4':'⁴','5':'⁵','6':'⁶','7':'⁷','8':'⁸','9':'⁹','+':'⁺','-':'⁻','=':'⁼','(':'⁽',')':'⁾','n':'ⁿ'};

function cleanScholarlyText(value) {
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

function abstractLanguage(text) {
    if (/[\u3040-\u30ff]/.test(text)) return 'ja';
    return /[\u3400-\u9fff]/.test(text) ? 'zh-CN' : 'en';
}

function normalizePhraseSearchText(value) {
    return String(value || '')
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .toLowerCase()
        .replace(/[-‐‑‒–—_]+/g, ' ')
        .replace(/\s+/g, ' ');
}

function searchWords(value) {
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

function compactSearchText(value) {
    return String(value || '').toLowerCase().replace(/[-‐‑‒–—_]+/g, '');
}

function ensureSearchBuffers(paper, needPhrase = false) {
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

function preparePaperSearchCache(paper) {
    return ensureSearchBuffers(paper, false);
}

const phraseRegexCache = new Map();
const HYPHEN_LIKE_RE = /[-‐‑‒–—_]/;

function textMatchesTerm(lowerText, compactText, term, normalizedPhraseText) {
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

function suggestEnglishSynonyms(query) {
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

// 偶数段为正文，奇数段保留公式及其定界符。搜索高亮和 KaTeX 共用同一组边界。
function splitMathText(value) {
    const text = String(value || '');
    const pattern = /(?<!\\)(?:\$\$[\s\S]+?(?<!\\)\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?![\s$/])(?:\\[^\n]|[^\\$\n])+?\$)/g;
    const parts = [];
    let offset = 0;
    let match;
    while ((match = pattern.exec(text))) {
        const formula = match[0];
        // 排除 $/GJ（上方正则）、$90/ton … $50 和 $5 and $Re$ 中的价格。
        // 被误配为结尾的 $ 仍可能是真正公式的开头，需要重新扫描它。
        if (/^\$\d/.test(formula) && !/(?:\\(?!\$)|[\^_=])/.test(formula)
            && (/\d/.test(text[pattern.lastIndex] || '') || /\s\$$/.test(formula))) {
            pattern.lastIndex -= 1;
            continue;
        }
        parts.push(text.slice(offset, match.index), formula);
        offset = pattern.lastIndex;
    }
    parts.push(text.slice(offset));
    return parts;
}

function highlightSearch(value, query) {
    const words = [...new Set(searchWords(query))].sort((a, b) => b.length - a.length);
    const text = String(value || '');
    if (!words.length) return escapeHTML(text);
    const expression = new RegExp(words.map(wordToHighlightPattern).join('|'), 'gi');
    // 跳过 LaTeX 公式区间（$...$、$$...$$、\(...\)、\[...\]），避免 <mark> 切碎公式导致 KaTeX 不渲染
    const parts = splitMathText(text);
    return parts.map((part, idx) => (idx % 2 === 1 ? escapeHTML(part) : highlightPlainSegment(part, expression))).join('');
}

// Each live Set keeps its own last persisted snapshot, including during ID migration.
const localIDBaselines = new WeakMap();

function localPaperIDs(key, ids, { refresh = false, onChange, onError } = {}) {
    const storageKey = 'dailypaper.' + key;
    function read() {
        const rows = JSON.parse(localStorage.getItem(storageKey) || '[]');
        if (!Array.isArray(rows)) throw new Error('Invalid stored paper list');
        return new Set(rows.map(String).filter(Boolean));
    }
    if (!ids) {
        let initial;
        try { initial = read(); } catch { initial = new Set(); }
        localIDBaselines.set(initial, new Set(initial));
        return initial;
    }
    function merge() {
        const base = localIDBaselines.get(ids);
        let latest, merged;
        try {
            // Read inside the lock. Only this tab's additions/removals override other tabs.
            latest = base || refresh ? read() : new Set(ids);
            merged = new Set(latest);
            if (base) {
                for (const id of base) if (!ids.has(id)) merged.delete(id);
                for (const id of ids) if (!base.has(id)) merged.add(id);
            }
            if (!refresh) localStorage.setItem(storageKey, JSON.stringify([...merged]));
        } catch {
            // Keep the old baseline so a later successful edit retries unsaved changes.
            if (!refresh) onError?.();
            return;
        }
        localIDBaselines.set(ids, refresh ? latest : merged);
        if (ids.size === merged.size && [...ids].every(id => merged.has(id))) return;
        ids.clear();
        for (const id of merged) ids.add(id);
        onChange?.();
    }
    if (!refresh && globalThis.navigator?.locks?.request) {
        navigator.locks.request(storageKey, merge).catch(() => onError?.());
    } else {
        merge();
    }
    return ids;
}

function cleanDoiValue(rawDoi) {
    return String(rawDoi || '').trim()
        .replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '')
        .replace(/^doi:\s*/i, '').trim();
}

// Cards and citations must agree. An archive key alone is not an arXiv ID.
function paperLandingURL(paper) {
    for (const value of [paper.paper_url, paper.arxiv_url]) {
        const raw = String(value || '').trim();
        if (!/^https?:\/\//i.test(raw)) continue;
        try { return new URL(raw).href; } catch (_) { /* Try the next identifier. */ }
    }
    const id = String(paper.id || '').trim();
    const doi = cleanDoiValue(paper.doi || id);
    if (/^10\.\d{4,9}\/\S+$/i.test(doi)) return 'https://doi.org/' + doi;
    const openalex = /^oa-(W\d+)$/i.exec(id);
    if (openalex) return 'https://openalex.org/' + openalex[1].toUpperCase();
    const arxiv = String(paper.arxiv_id || (paper.source === 'arxiv' ? id : '')).trim();
    if (/^(?:\d{4}\.\d{4,5}|[a-z.-]+\/\d{7})(?:v\d+)?$/i.test(arxiv)) return 'https://arxiv.org/abs/' + arxiv;
    return '';
}

function makeBibTeX(papers) {
    const escape = value => String(value || '').replace(/[\\{}%&#_$^~]/g, char =>
        ({'\\':'\\textbackslash{}', '^':'\\textasciicircum{}', '~':'\\textasciitilde{}'}[char] || '\\' + char))
        .replace(/\s+/g, ' ').trim();
    return papers.map((paper, index) => {
        const venue = paper.venue || paper.conference;
        const unknown = String(paper.publication_type || '').trim().toLowerCase() === 'unknown';
        const type = paper.is_preprint || unknown ? 'misc'
            : paper.publication_type === 'book' ? 'book'
            : paper.publication_type === 'book-chapter' ? 'incollection'
            : paper.publication_type === 'conference' ? 'inproceedings'
            : venue || paper.publication_type === 'journal' ? 'article' : 'misc';
        const authorText = String(paper.authors || '');
        const authorList = Array.isArray(paper.authors) ? paper.authors
            : authorText.split(authorText.includes(';') ? /;/
                : /\s+and\s+|[,，、]/i);
        const fields = {
            title: paper.title,
            [type === 'book' && paper.creator_role === 'editor' ? 'editor' : 'author']:
                authorList.map(author => author.trim()).filter(Boolean).join(' and '),
            year: /^\d{4}/.exec(paper.published || '')?.[0],
            doi: cleanDoiValue(paper.doi),
            url: paperLandingURL(paper),
            howpublished: unknown ? venue : '',
            journal: type === 'article' ? venue : '',
            booktitle: type === 'inproceedings' || type === 'incollection' ? venue : '',
            eprint: paper.is_preprint ? paper.arxiv_id : '',
            archivePrefix: paper.is_preprint && paper.arxiv_id ? 'arXiv' : '',
        };
        const key = 'daily' + String(paper.id || '').replace(/[^\w:-]/g, '') + '_' + (index + 1);
        const body = Object.entries(fields).filter(([, value]) => value)
            .map(([field, value]) => '  ' + field + ' = {' + escape(value) + '}').join(',\n');
        return '@' + type + '{' + key + ',\n' + body + '\n}';
    }).join('\n\n') + '\n';
}

// Use the same direct-file rules for paper cards, batch downloads and RIS attachments.
function isDirectPdfLink(rawUrl) {
    const safe = safeURL(rawUrl, '');
    if (!safe) return false;
    try {
        const u = new URL(safe);
        const host = u.hostname.toLowerCase().replace(/^www\./, '');
        if (host === 'doi.org' || host === 'dx.doi.org' || host === 'hdl.handle.net') return false;
        const path = u.pathname || '';
        const pathClean = path.replace(/\/+$/, '');
        if (/\.(?:jpe?g|png|gif|webp|svg|bmp|html?|xml|json|zip|tar|gz)$/i.test(pathClean)) return false;
        if ((u.search || '').toLowerCase().includes('needaccess=true')) return false;
        if (/\.pdf$/i.test(pathClean)) return true;
        if ((host === 'arxiv.org' || host === 'export.arxiv.org') && /^\/pdf\//i.test(pathClean)) return true;
        if ((host === 'hal.science' || host === 'theses.hal.science' || host === 'hal.archives-ouvertes.fr' || host === 'theses.fr') && /\/document$/i.test(pathClean)) return true;
        if (host === 'osti.gov' && /^\/servlets\/purl\//i.test(pathClean)) return true;
        if (/\/(?:pdf(?:\/|$)|_pdf(?:\/|$)|pdfdirect\/|articlepdf\/|article-pdf\/|pdfft(?:\/|$)|epdf\/|citation-pdf-url\/)/i.test(path)) return true;
        if (/\/(?:article\/download\/|download\/article-file\/|bitstreams\/[^/]+\/download(?:\/|$)|manuscript\/[^/]+\/v\d+\/download(?:\/|$)|preprint\/download\/)/i.test(path)) return true;
        return false;
    } catch (_) {
        return false;
    }
}

function paperPDFURL(paper) {
    for (const value of [paper.pdf_url, paper.preprint_pdf_url]) {
        if (/^https?:\/\//i.test(String(value || '').trim())) {
            const url = safeURL(value, '');
            if (url && isDirectPdfLink(url)) return url;
        }
    }
    if (paper.arxiv_id) return safeURL(`https://arxiv.org/pdf/${paper.arxiv_id}`, '');
    return '';
}

function makeRIS(papers) {
    const cleanLine = val => String(val || '').replace(/[\r\n]+/g, ' ').trim();
    return papers.map(paper => {
        const venue = cleanLine(paper.venue || paper.conference);
        const unknown = String(paper.publication_type || '').trim().toLowerCase() === 'unknown';
        const ty = paper.is_preprint || unknown ? 'GEN'
            : paper.publication_type === 'book' ? 'BOOK'
            : paper.publication_type === 'book-chapter' ? 'CHAP'
            : paper.publication_type === 'conference' ? 'CONF' : 'JOUR';
        const lines = [`TY  - ${ty}`];
        if (paper.title) lines.push(`TI  - ${cleanLine(cleanScholarlyText(paper.title))}`);
        const authorText = String(paper.authors || '');
        const authors = Array.isArray(paper.authors)
            ? paper.authors
            : authorText.split(authorText.includes(';') ? /;/ : /\s+and\s+|[,，、]/i);
        const role = ty === 'BOOK' && paper.creator_role === 'editor' ? 'ED' : 'AU';
        authors.map(a => cleanLine(a)).filter(Boolean).forEach(a => lines.push(`${role}  - ${a}`));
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
        if (venue && ty !== 'BOOK') lines.push(`${ty === 'JOUR' ? 'JO' : 'T2'}  - ${venue}`);
        const doi = cleanDoiValue(cleanLine(paper.doi));
        if (doi) lines.push(`DO  - ${doi}`);
        const url = cleanLine(paperLandingURL(paper));
        if (url) lines.push(`UR  - ${url}`);
        const pdf = cleanLine(paperPDFURL(paper));
        if (pdf) lines.push(`L1  - ${pdf}`);
        (paper.keywords || []).map(k => cleanLine(k)).filter(Boolean).forEach(k => lines.push(`KW  - ${k}`));
        if (paper.abstract && paper.abstract_status !== 'unreliable_google_scholar_snippet') {
            lines.push(`AB  - ${cleanLine(cleanScholarlyText(paper.abstract))}`);
        }
        lines.push('ER  - ');
        return lines.join('\r\n');
    }).join('\r\n\r\n') + '\r\n';
}

// === math.js ===
/**
 * 本地化 KaTeX 公式渲染 — 采用原生 ES Module 加载，彻底免疫浏览器插件 (define.amd) 劫持
 */



let katexBundlePromise = null;

function hasMathSyntax(text) {
    if (!text) return false;
    return splitMathText(text).length > 1;
}

function ensureKatexLoaded() {
    if (globalThis.__dailypaperKatexBundle) {
        return Promise.resolve(globalThis.__dailypaperKatexBundle);
    }
    if (globalThis.katex && typeof globalThis.renderMathInElement === 'function') {
        const fallback = { katex: globalThis.katex, renderMathInElement: globalThis.renderMathInElement };
        globalThis.__dailypaperKatexBundle = fallback;
        return Promise.resolve(fallback);
    }
    if (!katexBundlePromise) {
        const doc = globalThis.document;
        if (doc?.head?.appendChild && !doc.querySelector?.('link[data-katex-css], link[href*="katex.min.css"]')) {
            const link = doc.createElement('link');
            link.rel = 'stylesheet';
            const version = globalThis.window?.KATEX_CSS_VERSION;
            link.href = 'vendor/katex/katex.min.css' + (version ? '?v=' + encodeURIComponent(version) : '');
            link.dataset.katexCss = '1';
            doc.head.appendChild(link);
        }
        const version = globalThis.window?.KATEX_VERSION;
        katexBundlePromise = import('../vendor/katex/katex-esm.js' + (version ? '?v=' + encodeURIComponent(version) : ''))
            .then(mod => {
                const bundle = {
                    katex: mod.katex || mod.default,
                    renderMathInElement: mod.renderMathInElement,
                };
                if (bundle.katex && typeof bundle.renderMathInElement === 'function') {
                    globalThis.__dailypaperKatexBundle = bundle;
                    return bundle;
                }
                katexBundlePromise = null;
                return null;
            })
            .catch(() => {
                katexBundlePromise = null;
                return null;
            });
    }
    return katexBundlePromise;
}

// KaTeX 的自动渲染会将同段中的价格也配对。只为已识别的公式转换美元定界符。
function normalizeDollarMath(text) {
    return splitMathText(text).map((part, index) => {
        if (index % 2 === 0 || !part.startsWith('$')) return part;
        return part.startsWith('$$')
            ? '\\[' + part.slice(2, -2) + '\\]'
            : '\\(' + part.slice(1, -1) + '\\)';
    }).join('');
}

async function renderMathInNode(el) {
    if (!el || el.dataset?.mathRendered === '1') return false;
    const raw = el.textContent || '';
    if (!hasMathSyntax(raw)) return false;
    const bundle = await ensureKatexLoaded();
    if (!bundle || typeof bundle.renderMathInElement !== 'function' || el.dataset?.mathRendered === '1') return false;
    try {
        const ignoredTags = ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'mark'];
        if (raw.includes('$')) {
            const walker = el.ownerDocument.createTreeWalker(el, 4 /* SHOW_TEXT */);
            const skip = ignoredTags.join(',') + ',.katex';
            for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                if (node.data.includes('$') && !node.parentElement?.closest(skip)) {
                    node.data = normalizeDollarMath(node.data);
                }
            }
        }
        bundle.renderMathInElement(el, {
            delimiters: [
                { left: '\\[', right: '\\]', display: true },
                { left: '\\(', right: '\\)', display: false },
            ],
            throwOnError: false,
            strict: 'ignore',
            ignoredTags,
            ignoredClasses: ['katex'],
        });
        if (el.dataset) el.dataset.mathRendered = '1';
        return true;
    } catch (_) {
        return false;
    }
}

async function renderLatexToElement(el, latex, displayMode = false) {
    if (!el) return false;
    const raw = String(latex || '').trim();
    if (!raw) {
        el.textContent = '';
        return false;
    }
    const bundle = await ensureKatexLoaded();
    if (bundle?.katex && typeof bundle.katex.render === 'function') {
        try {
            bundle.katex.render(raw, el, {
                displayMode: Boolean(displayMode),
                throwOnError: false,
                strict: 'ignore',
            });
            if (el.dataset) el.dataset.mathRendered = '1';
            return true;
        } catch (_) {
            // Fall through to plain text fallback
        }
    }
    el.textContent = raw;
    return false;
}

function renderMathInCards(container) {
    if (!container?.querySelectorAll) return;
    const targets = container.querySelectorAll(
        '.paper-title > :is(a, span:not(.read-badge)):not([data-math-rendered="1"]), .paper-abstract details[open] p:not([data-lazy-abstract]):not([data-math-rendered="1"])'
    );
    targets.forEach(node => {
        if (hasMathSyntax(node.textContent || '')) {
            renderMathInNode(node);
        }
    });
}

// === paper-card.js ===
/**
 * 论文卡片渲染 + 论文属性辅助函数
 */




function isPreprint(paper) {
    return paper.is_preprint === true;
}

function publicationStatus(paper) {
    if (isPreprint(paper)) return 'preprint';
    if (String(paper?.publication_type || '').trim().toLowerCase() === 'unknown') return 'unknown';
    return 'published';
}

function hasPDF(paper) {
    return Boolean(getPaperPDFUrl(paper));
}

function sourceLabel(source) {
    if (source === 'crossref') return 'Crossref';
    if (source === 'openalex') return 'OpenAlex';
    if (source === 'semantic_scholar') return 'Semantic Scholar';
    if (source === 'openreview') return 'OpenReview';
    if (source === 'arxiv') return 'arXiv';
    if (source === 'cnki') return '知网';
    if (source === 'wanfang') return '万方';
    if (source === 'cqvip') return '维普';
    if (source === 'official_journal') return '期刊官网';
    if (String(source || '').startsWith('manual_')) return '人工导入';
    if (source === 'google_scholar') return 'Google Scholar';
    return source ? String(source) : 'Literature';
}

function pageLabel(url) {
    const host = new URL(url).hostname.toLowerCase().replace(/^www\./, '');
    if (host === 'nature.com') return 'Nature';
    if (host === 'doi.org' || host === 'dx.doi.org') return 'DOI';
    if (host === 'semanticscholar.org') return 'Semantic Scholar';
    if (host === 'arxiv.org' || host === 'export.arxiv.org') return 'arXiv';
    if (host === 'openalex.org') return 'OpenAlex';
    if (host === 'openreview.net') return 'OpenReview';
    return '来源页';
}

function publicationTypeLabel(type, preprint) {
    if (preprint) return 'Preprint';
    if (type === 'journal') return 'Journal';
    if (type === 'conference') return 'Conference';
    if (type === 'book') return 'Book';
    if (type === 'book-chapter') return 'Book chapter';
    if (String(type || '').trim().toLowerCase() === 'unknown') return 'Unverified';
    return 'Published';
}

function sourceScore(paper) {
    const source = paper.source || '';
    if (source === 'semantic_scholar') return 10;
    if (source === 'openreview') return 9;
    if (source === 'arxiv') return 8;
    if (source === 'google_scholar' && paper.abstract_status === 'enriched') return 7;
    if (source === 'google_scholar') return 4;
    return 5;
}

function daysSincePublished(paper) {
    if (!isCompleteDate(paper.published)) return 365;
    const date = parseDate(paper.published);
    if (Number.isNaN(date.getTime())) return 365;
    return Math.max(0, Math.floor((Date.now() - date.getTime()) / 86400000));
}

function tagScore(paper) {
    const tags = paper.tags || [];
    let score = 0;
    if (tags.includes('流体力学 / 智能CFD')) score += 8;
    if (tags.includes('机器学习')) score += 3;
    if (tags.some(tag => tag.includes('流动控制与强化学习'))) score += 3;
    return score;
}

function recommendationDetails(paper) {
    const citation = Number(paper.citation_count || 0);
    const citationScore = citation > 0 ? Math.min(14, Math.log10(citation + 1) * 6) : 0;
    const recencyScore = Math.max(0, 12 - Math.min(daysSincePublished(paper), 180) / 15);
    const pubStatus = publicationStatus(paper);
    const publishedScore = pubStatus === 'published' ? 8 : 2;
    const pdfScore = hasPDF(paper) ? 6 : 0;
    const reliableAbstract = (Boolean(paper.abstract) || paper.has_abstract === true)
        && paper.abstract_status !== 'unreliable_google_scholar_snippet';
    const abstractScore = reliableAbstract ? 5 : 0;
    const keywordScore = Array.isArray(paper.keywords) && paper.keywords.length > 0 ? 3 : 0;
    const srcVal = sourceScore(paper);
    const domainVal = tagScore(paper);
    const score = srcVal + citationScore + recencyScore + publishedScore + pdfScore + abstractScore + keywordScore + domainVal;
    const reasons = [];
    if (pubStatus === 'published') reasons.push('已发表');
    if (hasPDF(paper)) reasons.push('有PDF');
    if (reliableAbstract) reasons.push('摘要可靠');
    if ((paper.tags || []).includes('流体力学 / 智能CFD')) reasons.push('智能CFD');
    if (citation > 0) reasons.push(`引用${citation}`);
    if (citation === 0 && !paper.impact_factor) reasons.push('数据不足按日期补偿');
    return {
        score,
        reasons,
        components: {
            source: srcVal,
            recency: recencyScore,
            publishedAndPdf: publishedScore + pdfScore,
            content: abstractScore + keywordScore,
            domain: domainVal,
            citation: citationScore,
        },
    };
}

function recommendationScore(paper) {
    return recommendationDetails(paper).score;
}

function influenceScore(paper) {
    const if_val = Number(paper.impact_factor || 0);
    const ifScore = if_val > 0 ? Math.min(45, Math.log10(if_val + 1) * 22) : 0;
    const citation = Number(paper.citation_count || 0);
    const citationScore = citation > 0 ? Math.min(35, Math.log10(citation + 1) * 14) : 0;
    const publishedScore = publicationStatus(paper) === 'published' ? 10 : 2;
    const source = paper.source || '';
    const srcBonus = (source === 'semantic_scholar' || source === 'openalex' || source === 'crossref') ? 5 : (source === 'google_scholar' ? 2 : 0);
    return ifScore + citationScore + publishedScore + srcBonus;
}

function sortTimestamp(paper) {
    if (paper && typeof paper === 'object' && paper._tsPub === paper.published && typeof paper._ts === 'number') {
        return paper._ts;
    }
    const parsed = parseDate(paper?.published);
    const value = parsed.getTime();
    const ts = Number.isNaN(value) ? 0 : value;
    if (paper && typeof paper === 'object') {
        paper._tsPub = paper.published;
        paper._ts = ts;
    }
    return ts;
}

function isDirectPdfUrl(rawUrl) {
    return isDirectPdfLink(rawUrl);
}

function getPaperPDFUrl(paper) {
    return paperPDFURL(paper);
}

function normalizeActionUrlKey(rawUrl, kind = 'page') {
    const safe = safeURL(rawUrl, '');
    if (!safe) return '';
    try {
        const u = new URL(safe);
        const host = u.hostname.toLowerCase().replace(/^www\./, '');
        const pathClean = u.pathname.replace(/\/+$/, '');
        if (host === 'doi.org' || host === 'dx.doi.org') {
            const doi = decodeURIComponent(pathClean.replace(/^\/+/, '')).toLowerCase();
            return doi ? `${kind}:doi:${doi}` : '';
        }
        if (host === 'arxiv.org' || host === 'export.arxiv.org') {
            const m = pathClean.match(/^\/(?:abs|pdf|html)\/([0-9]{4}\.[0-9]{4,5}|[a-z-]+\/[0-9]{7})(?:v\d+)?(?:\.pdf)?$/i);
            if (m) return `${kind}:arxiv:${m[1].toLowerCase()}`;
        }
        return `${kind}:${host}${pathClean}${u.search}`;
    } catch (_) {
        return `${kind}:${safe}`;
    }
}

function buildPaperActionLinks(paper) {
    const seenPdfs = new Set();
    const seenPages = new Set();
    const links = [];

    const addPdf = (rawUrl, label) => {
        const href = safeURL(rawUrl, '');
        if (!href) return;
        const key = normalizeActionUrlKey(href, 'pdf');
        if (!key || seenPdfs.has(key)) return;
        seenPdfs.add(key);
        links.push(`<a data-paper-pdf href="${escapeAttribute(href)}" target="_blank" rel="noopener noreferrer" class="code-link action-chip action-chip-pdf">${escapeHTML(label)}</a>`);
    };

    const addPage = (rawUrl, label, extraClass = '', titleAttr = '') => {
        const href = safeURL(rawUrl, '');
        if (!href) return;
        const pageKey = normalizeActionUrlKey(href, 'page');
        if (!pageKey || seenPages.has(pageKey) || (isDirectPdfUrl(href) && seenPdfs.has(normalizeActionUrlKey(href, 'pdf')))) return;
        seenPages.add(pageKey);
        const cls = extraClass ? `code-link action-chip ${extraClass}` : 'code-link action-chip';
        const ttl = titleAttr ? ` title="${escapeAttribute(titleAttr)}"` : '';
        links.push(`<a href="${escapeAttribute(href)}" target="_blank" rel="noopener noreferrer" class="${cls}"${ttl}>${escapeHTML(label)}</a>`);
    };

    const demotedPages = [];
    if (paper.pdf_url) {
        if (isDirectPdfUrl(paper.pdf_url)) {
            addPdf(paper.pdf_url, 'PDF 全文');
        } else if (!/\.(?:jpe?g|png|gif|webp|svg|bmp)$/i.test(paper.pdf_url)) {
            demotedPages.push(paper.pdf_url);
        }
    }
    if (paper.preprint_pdf_url) {
        if (isDirectPdfUrl(paper.preprint_pdf_url)) {
            addPdf(paper.preprint_pdf_url, seenPdfs.size ? 'Preprint PDF' : 'PDF 全文');
        } else if (!/\.(?:jpe?g|png|gif|webp|svg|bmp)$/i.test(paper.preprint_pdf_url)) {
            demotedPages.push(paper.preprint_pdf_url);
        }
    }
    if (!seenPdfs.size && paper.arxiv_id) {
        addPdf(`https://arxiv.org/pdf/${paper.arxiv_id}`, 'PDF 全文');
    }

    if (paper.arxiv_url) {
        addPage(paper.arxiv_url, 'arXiv');
    } else if (paper.arxiv_id) {
        addPage(`https://arxiv.org/abs/${paper.arxiv_id}`, 'arXiv');
    }

    const cleanDoi = cleanDoiValue(paper.doi);
    if (cleanDoi) {
        addPage(`https://doi.org/${cleanDoi}`, 'DOI');
    }

    const landing = paperLandingURL(paper);
    if (landing) addPage(landing, pageLabel(landing));

    for (const demoted of demotedPages) {
        addPage(demoted, '全文入口');
    }

    if (paper.access_url && paper.access_url !== paper.pdf_url) {
        addPage(paper.access_url, '全文入口');
    }

    if (paper.zotero_lookup_url) {
        addPage(paper.zotero_lookup_url, 'Zotero 入口', '', '用 Zotero Connector 在来源页识别并保存');
    }

    if (paper.code_link) {
        addPage(paper.code_link, 'Code / Project', 'action-chip-code');
    }

    return links.join('');
}

function renderReadBtnInner(isRead) {
    return isRead
        ? '<svg class="ui-icon read-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="8" cy="8" r="6"/><path d="M5.2 8.2l1.9 1.9 3.8-4"/></svg><span>已读</span>'
        : '<svg class="ui-icon read-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><circle cx="8" cy="8" r="5.75"/></svg><span>标已读</span>';
}

function getVenueBadge(conference) {
    if (!conference) return null;
    const conferenceUpper = conference.toUpperCase();
    let badgeClass = 'badge-published';
    if (conferenceUpper.includes('NEURIPS')) badgeClass = 'badge-neurips';
    else if (conferenceUpper.includes('ICLR')) badgeClass = 'badge-iclr';
    else if (conferenceUpper.includes('ICML')) badgeClass = 'badge-icml';
    else if (conferenceUpper.includes('CVPR')) badgeClass = 'badge-cvpr';
    else if (conferenceUpper.includes('ICCV')) badgeClass = 'badge-iccv';
    else if (conferenceUpper.includes('ECCV')) badgeClass = 'badge-eccv';
    else if (conferenceUpper.includes('ACL')) badgeClass = 'badge-acl';
    else if (conferenceUpper.includes('EMNLP')) badgeClass = 'badge-emnlp';
    else if (conferenceUpper.includes('NAACL')) badgeClass = 'badge-naacl';
    else if (conferenceUpper.includes('AAAI')) badgeClass = 'badge-aaai';
    else if (conferenceUpper.includes('IJCAI')) badgeClass = 'badge-ijcai';
    return { class: badgeClass, text: conference };
}

function cardCategoryLabel(category) {
    if (category === 'all') return '全部';
    const parts = category.split('/').map(p => p.trim()).filter(Boolean);
    return parts[parts.length - 1] || category;
}

function createPaperHTML(paper) {
    const paperId = String(paper.id || '');
    const escapedId = escapeAttribute(paperId);
    const query = state.searchTerm || '';
    const terms = searchWords(query);
    const hasTermHit = text => {
        if (!terms.length || !text) return false;
        const lower = String(text).toLowerCase();
        const compact = typeof compactSearchText === 'function' ? compactSearchText(lower) : lower;
        return terms.some(w => typeof textMatchesTerm === 'function' ? textMatchesTerm(lower, compact, w) : lower.includes(w));
    };

    const rawTitle = cleanScholarlyText(paper.title);
    const rawAuthors = cleanScholarlyText(paper.authors);
    const rawVenue = cleanScholarlyText(paper.venue || paper.conference || '');
    const hasLoadedAbstract = Boolean(String(paper.abstract || '').trim());
    const hasReliableAbstract = (hasLoadedAbstract || paper.has_abstract === true)
        && paper.abstract_status !== 'unreliable_google_scholar_snippet';
    const rawAbstract = (hasReliableAbstract && hasLoadedAbstract) ? cleanScholarlyText(paper.abstract) : '';

    const hitTitle = hasTermHit(rawTitle);
    const hitAuthor = hasTermHit(rawAuthors);
    const hitVenue = hasTermHit(rawVenue);
    const hitKeyword = hasTermHit((paper.keywords || []).join(' ') + ' ' + (paper.tags || []).join(' '));
    const hitAbstract = hasReliableAbstract && hasTermHit(rawAbstract);
    const idBlob = [paper.doi, paper.arxiv_id].filter(Boolean).join(' / ');
    const hitId = hasTermHit(idBlob);

    const matchChips = [];
    if (terms.length) {
        if (hitTitle) matchChips.push('<span class="sm-chip sm-title">标题</span>');
        if (hitAuthor) matchChips.push('<span class="sm-chip sm-author">作者</span>');
        if (hitVenue) matchChips.push('<span class="sm-chip sm-venue">期刊/会议</span>');
        if (hitKeyword) matchChips.push('<span class="sm-chip sm-kw">关键词/领域</span>');
        if (hitAbstract) matchChips.push('<span class="sm-chip sm-abs">摘要</span>');
        if (hitId) matchChips.push('<span class="sm-chip sm-id">DOI / arXiv</span>');
    }
    const searchMatchBar = matchChips.length
        ? `<div class="search-match-bar"><span class="sm-prefix">搜索命中字段：</span>${matchChips.join('')}</div>`
        : '';

    const title = highlightSearch(rawTitle, query);
    const authors = highlightSearch(rawAuthors, query);
    const paperMonthKey = paper.month || (/^\d{4}-\d{2}/.test(String(paper.published || ''))
        ? String(paper.published).slice(0, 7)
        : (/^\d{4}$/.test(String(paper.published || ''))
            ? `${paper.published}-unk`
            : (String(paper.published || '') === 'unknown' ? 'unknown' : '')));
    const lazyAbsAttrs = (hasReliableAbstract && !hasLoadedAbstract)
        ? ` data-lazy-abstract="${escapedId}" data-paper-month="${escapeAttribute(paperMonthKey)}"${paper.abs_head ? ' data-abs-head="1"' : ''}`
        : '';
    const isGsUnreliable = paper.abstract_status === 'unreliable_google_scholar_snippet';
    const abstract = hasReliableAbstract
        ? (hasLoadedAbstract ? highlightSearch(rawAbstract, query) : '正在加载摘要全文…')
        : (isGsUnreliable
            ? '暂无可靠摘要。Google Scholar 仅提供搜索片段，已隐藏原始片段以避免误读。'
            : '出版商未开放该文献的公开摘要元数据，请点击下方 DOI 或来源链接查阅原文。');
    const abstractSummary = hasReliableAbstract
        ? (hitAbstract ? '查看摘要（命中搜索词）' : '查看摘要')
        : (isGsUnreliable ? '摘要待补全' : '暂无公开摘要');
    const published = escapeHTML(paper.published);
    const publishedFormatted = escapeHTML(formatDate(paper.published_raw || paper.published, paper.date_precision));
    const dateStatusLow = String(paper.date_status || '').trim().toLowerCase();
    const isMetaTimestamp = dateStatusLow === 'metadata_created' || dateStatusLow === 'metadata_deposited';
    const dateFlag = isMetaTimestamp
        ? '<span class="date-flag" title="元数据建档日期，非正式发表日">⚠</span>'
        : ((dateStatusLow === 'year_only' || dateStatusLow === 'unreliable')
            ? '<span class="date-flag" title="日期待核实">⚠</span>' : '');
    const earlyAccessBadge = paper.is_early_access
        ? '<span class="early-access-badge" title="预出版 / Ahead of Print">预出版</span>' : '';
    const rawFirstSeen = String(paper.first_seen || '');
    const latestSeenGlobal = String(globalThis.window?.LATEST_SEEN_DATE || '');
    const showIngestBadge = /^\d{4}-\d{2}-\d{2}$/.test(rawFirstSeen)
        && (typeof isDailyIngestedPaper === 'function' ? isDailyIngestedPaper(paper) : true)
        && Boolean(state.currentSeenDate || state.extraFilters?.seen_window || (latestSeenGlobal && rawFirstSeen === latestSeenGlobal));
    const ingestBadgeHTML = showIngestBadge
        ? `<span class="meta-item ingest-badge" title="系统首次抓获入库日期：${escapeAttribute(rawFirstSeen)}">${escapeHTML(rawFirstSeen.slice(5))} 新入库</span>`
        : '';
    const tags = paper.tags ? paper.tags.map(tag => `<button type="button" class="tag ${tagClass(tag)}" data-card-category="${escapeAttribute(tag)}">${highlightSearch(cardCategoryLabel(tag), query)}</button>`).join('') : '';
    const keywords = paper.keywords ? paper.keywords.map(kw => `<button type="button" class="tag keyword" data-card-keyword="${escapeAttribute(kw)}">${highlightSearch(cleanScholarlyText(kw), query)}</button>`).join('') : '';
    const isSelected = Boolean(state.selectedPaperIds?.has(paperId));
    const checked = isSelected ? 'checked' : '';
    const isRead = Boolean(state.readPapers?.has(paperId));
    const isSaved = Boolean(state.favorites?.has(paperId));
    const paperURL = paperLandingURL(paper) || getPaperPDFUrl(paper);
    const titleHTML = paperURL
        ? `<a href="${escapeAttribute(paperURL)}" target="_blank" rel="noopener noreferrer">${title}</a>`
        : `<span>${title}</span>`;
    const keywordsSection = keywords ? `<div class="paper-keywords"><span class="keyword-label">关键词</span>${keywords}</div>` : '';
    const preprint = isPreprint(paper);
    const status = publicationStatus(paper);
    const venue = rawVenue;
    const publicationType = publicationTypeLabel(paper.publication_type, preprint);
    const sourceBadge = `<span class="meta-item meta-pill">${escapeHTML(sourceLabel(paper.source))}</span>`;
    const typeBadge = `<span class="meta-item meta-pill">${escapeHTML(publicationType)}</span>`;

    const actionLinksHTML = buildPaperActionLinks(paper);
    const absLang = rawAbstract ? abstractLanguage(rawAbstract) : 'zh-CN';

    let venueBadge = '';
    if (venue) {
        const badgeInfo = getVenueBadge(venue);
        if (badgeInfo) {
            venueBadge = `<span class="venue-badge ${badgeInfo.class}">${highlightSearch(badgeInfo.text, query)}</span>`;
        }
    }
    const idHitPill = hitId && idBlob
        ? `<span class="meta-item meta-pill meta-id-hit">${highlightSearch(idBlob, query)}</span>`
        : '';
    const citationText = String(paper.citation_count ?? '').trim();
    const citationProvider = paper.citation_source === 'datacite' ? 'DataCite '
        : paper.citation_source === 'openalex_work' ? 'OpenAlex 作品' : '';
    const safeCitationText = citationText ? `${citationProvider}引用 ${escapeHTML(citationText)}` : '';
    const creatorLabel = paper.publication_type === 'book' && paper.creator_role === 'editor' ? '编者' : '作者';
    const ifText = paper.impact_factor ? `IF ${escapeHTML(Number(paper.impact_factor).toFixed(1))}` : '';
    const recommendation = recommendationDetails(paper);
    const safeScoreText = recommendation.score.toFixed(1);
    const infScoreText = influenceScore(paper).toFixed(1);
    const scoreReasons = recommendation.reasons.length ? recommendation.reasons.join(' / ') : '数据不足时按日期补偿';
    const comp = recommendation.components;
    const tierClass = recommendation.score >= 38
        ? ' tier-high'
        : ((paper.tags || []).includes('流体力学 / 智能CFD') ? ' tier-smart' : '');
    const openAbstractAttr = (state.abstractsExpanded || hitAbstract) ? ' open' : '';

    return `
    <article class="paper-card${isRead ? ' paper-read' : ''}${isSelected ? ' is-selected' : ''}${tierClass}" data-date="${published}" data-status="${status}" data-tags="${paper.tags ? escapeAttribute(paper.tags.join(',')) : ''}" data-paper-id="${escapedId}">
        <div class="paper-select">
            <label title="勾选加入批量操作"><input type="checkbox" class="paper-checkbox" data-paper-id="${escapedId}" ${checked}></label>
        </div>
        <div class="paper-content">
            <div class="paper-header-row">
                <h2 class="paper-title">
                    <span class="read-badge" ${isRead ? '' : 'hidden'}>已读</span>${titleHTML}
                </h2>
                <div class="paper-quick-actions">
                    <button type="button" class="card-tool-btn toggle-read-btn${isRead ? ' is-active' : ''}" data-toggle-read="${escapedId}" aria-pressed="${isRead}" title="切换已读/未读状态 (快捷键 e)">${renderReadBtnInner(isRead)}</button>
                    <button type="button" class="card-tool-btn copy-bib-btn" data-copy-bib="${escapedId}" title="一键复制本篇 BibTeX 引用">复制引用</button>
                    <button type="button" class="card-tool-btn share-paper-btn" data-share-paper="${escapedId}" data-share-month="${escapeAttribute(paperMonthKey)}" title="复制本篇论文直达链接">分享</button>
                    <button type="button" class="filter-btn favorite-paper${isSaved ? ' is-active' : ''}" aria-pressed="${isSaved}" title="收藏论文 (快捷键 f)">${isSaved ? '★ 已收藏' : '☆ 收藏'}</button>
                </div>
            </div>
            ${searchMatchBar}
            <div class="paper-meta">
                ${paper.is_early_access
                    ? `${earlyAccessBadge}<span class="early-access-date">暂未出版</span>`
                    : `<span class="meta-item meta-date" title="${published}">${publishedFormatted}</span>${dateFlag}`
                }
                ${ingestBadgeHTML}
                ${sourceBadge}
                ${typeBadge}
                ${venueBadge}
                ${idHitPill}
                ${ifText ? `<span class="meta-item meta-pill meta-if">${ifText}</span>` : ''}
                ${safeCitationText ? `<span class="meta-item meta-pill">${safeCitationText}</span>` : ''}
                <button type="button" class="score-pill" data-toggle-score="${escapedId}" aria-expanded="false" title="点击展开评分拆解 (${escapeAttribute(scoreReasons)})">推荐分 ${safeScoreText}</button>
            </div>
            <div class="score-breakdown" hidden>
                <span class="sb-chip">来源可信 <strong>+${comp.source.toFixed(0)}</strong></span>
                <span class="sb-chip">时效新颖 <strong>+${comp.recency.toFixed(1)}</strong></span>
                <span class="sb-chip">发表与PDF <strong>+${comp.publishedAndPdf.toFixed(0)}</strong></span>
                <span class="sb-chip">领域契合 <strong>+${comp.domain.toFixed(0)}</strong></span>
                <span class="sb-chip">信息完整 <strong>+${comp.content.toFixed(0)}</strong></span>
                <span class="sb-chip">引用贡献 <strong>+${comp.citation.toFixed(1)}</strong></span>
                <span class="sb-chip sb-influence">影响力指数 <strong>${infScoreText}</strong></span>
            </div>
            ${authors ? `<div class="paper-authors">${creatorLabel}：${authors}</div>` : '<div class="paper-authors paper-authors-muted">作者信息暂缺（详见原文）</div>'}
            ${tags ? `<div class="paper-tags">${tags}</div>` : ''}
            ${keywordsSection}
            <div class="paper-abstract">
                <details${openAbstractAttr}>
                    <summary>${abstractSummary}</summary>
                    <p lang="${absLang}"${lazyAbsAttrs}>${abstract}</p>
                </details>
            </div>
            ${actionLinksHTML ? `<div class="paper-action-bar">${actionLinksHTML}</div>` : ''}
        </div>
    </article>
`;
}

// === dashboard.js ===
/**
 * 仪表盘辅助函数 — 日期选择器同步、Summary 卡片状态管理
 */




let cachedSeenCounts = null;
let cachedSeenCountsRaw = null;
function readSeenCounts() {
    const el = globalThis.document?.getElementById?.('seenCountsData');
    if (!el) return null;
    const raw = el.textContent || '{}';
    if (cachedSeenCounts && cachedSeenCountsRaw === raw) return cachedSeenCounts;
    try {
        cachedSeenCounts = JSON.parse(raw);
        cachedSeenCountsRaw = raw;
        return cachedSeenCounts;
    } catch (_) {
        return null;
    }
}

function getLatestSeenDate() {
    const card = globalThis.document?.querySelector?.('.summary-action[data-summary-action="today"]');
    const dsDate = card?.dataset?.latestSeen;
    if (/^\d{4}-\d{2}-\d{2}$/.test(dsDate || '')) return dsDate;
    const counts = readSeenCounts();
    if (counts) {
        const today = localToday();
        const pos = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0 && d <= today).sort();
        if (pos.length) return pos[pos.length - 1];
        const allPos = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0).sort();
        if (allPos.length) return allPos[allPos.length - 1];
    }
    return localToday();
}

function getPrevSeenDate() {
    const latest = getLatestSeenDate();
    const card = globalThis.document?.querySelector?.('.summary-action[data-summary-action="today"]');
    const dsPrev = card?.dataset?.prevSeen;
    if (/^\d{4}-\d{2}-\d{2}$/.test(dsPrev || '')) return dsPrev;
    const counts = readSeenCounts();
    if (counts) {
        const earlier = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0 && d < latest).sort();
        if (earlier.length) return earlier[earlier.length - 1];
    }
    return shiftIsoDay(latest, -1) || latest;
}

function getMinSeenDate() {
    const card = globalThis.document?.querySelector?.('.summary-action[data-summary-action="today"]');
    const dsMin = card?.dataset?.minSeen;
    if (/^\d{4}-\d{2}-\d{2}$/.test(dsMin || '')) return dsMin;
    const counts = readSeenCounts();
    if (counts) {
        const keys = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0).sort();
        if (keys.length) return keys[0];
    }
    return '';
}

/** Set the ingestion-day filter (#seen=YYYY-MM-DD). Clearing it restores the default month scope. */
function navigateToSeenDate(seenDate) {
    const minSeen = getMinSeenDate();
    let next = seenDate || '';
    if (next && minSeen && next < minSeen) next = minSeen;
    state.currentSeenDate = next;
    state.currentDate = '';
    if (state.extraFilters) {
        delete state.extraFilters.window;
        delete state.extraFilters.seen_window;
    }
    state.monthExplicit = false;
    state.currentMonth = next ? 'all' : state.defaultMonth;
    syncMonthControls();
}

/** Set the advanced publication-day filter (#date=YYYY-MM-DD in Filter Drawer). Clearing it restores the default month scope. */
function navigateToDate(dateStr) {
    state.currentDate = dateStr;
    state.currentSeenDate = '';
    if (state.extraFilters) {
        delete state.extraFilters.window;
        delete state.extraFilters.seen_window;
    }
    state.currentMonth = dateStr ? dateStr.slice(0, 7) : state.defaultMonth;
    state.monthExplicit = false;
    syncMonthControls();
}

function isCalendarMonth(month) {
    return /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(month);
}

function isUndatedMonth(month) {
    return month === 'unknown' || /^\d{4}-unk$/.test(month);
}

function activeCardMonth() {
    const dateMonth = String(state.currentDate || '').slice(0, 7);
    if (/^\d{4}-\d{2}-\d{2}$/.test(state.currentDate || '') && isCalendarMonth(dateMonth)) return dateMonth;
    if (isCalendarMonth(state.currentMonth)) return state.currentMonth;
    return isCalendarMonth(state.defaultMonth) ? state.defaultMonth : localToday().slice(0, 7);
}

function shiftMonth(month, delta) {
    const [year, monthNumber] = month.split('-').map(Number);
    const total = year * 12 + monthNumber - 1 + delta;
    const targetYear = Math.floor(total / 12);
    if (targetYear < 1 || targetYear > 9999) return null;
    return `${String(targetYear).padStart(4, '0')}-${String(total % 12 + 1).padStart(2, '0')}`;
}

let cachedRecentPubCounts = null;
let cachedRecentPubCountsRaw = null;
function readRecentPubCounts() {
    const el = globalThis.document?.getElementById?.('recentPubCountsData');
    if (!el) return null;
    const raw = el.textContent || '{}';
    if (cachedRecentPubCounts && cachedRecentPubCountsRaw === raw) return cachedRecentPubCounts;
    try {
        cachedRecentPubCounts = JSON.parse(raw);
        cachedRecentPubCountsRaw = raw;
        return cachedRecentPubCounts;
    } catch (_) {
        return null;
    }
}

function syncMonthControls() {
    const today = localToday();
    const month = state.currentMonth;
    const otherMonth = isCalendarMonth(month) && month !== today.slice(0, 7);
    if (dom.dailyDatePicker) {
        dom.dailyDatePicker.value = state.currentDate || (otherMonth ? `${month}-01` : today);
    }
    setSegmentedActive(dom.monthBtns, 'month', month);
}

/**
 * 在一组按钮中切换 active 状态（单选逻辑）
 */
function setSegmentedActive(buttons, key, value) {
    buttons?.forEach(btn => btn.classList.toggle('active', btn.dataset[key] === value));
}

function computeWindowBounds(windowDays, today = localToday()) {
    const days = Math.max(1, Number(windowDays) || 1);
    const end = /^\d{4}-\d{2}-\d{2}$/.test(today) ? today : localToday();
    const startObj = new Date(end + 'T00:00:00Z');
    startObj.setUTCDate(startObj.getUTCDate() - days + 1);
    const start = startObj.toISOString().slice(0, 10);
    const prevEndObj = new Date(start + 'T00:00:00Z');
    prevEndObj.setUTCDate(prevEndObj.getUTCDate() - 1);
    const prevEnd = prevEndObj.toISOString().slice(0, 10);
    const prevStartObj = new Date(prevEnd + 'T00:00:00Z');
    prevStartObj.setUTCDate(prevStartObj.getUTCDate() - days + 1);
    const prevStart = prevStartObj.toISOString().slice(0, 10);
    return { days, start, end, prevStart, prevEnd };
}

function windowMonthsFromIndex(start, end) {
    const minM = start.slice(0, 7);
    const maxM = end.slice(0, 7);
    if (Array.isArray(state.monthsIndex) && state.monthsIndex.length) {
        return state.monthsIndex
            .map(entry => entry.month)
            .filter(m => /^\d{4}-\d{2}$/.test(m) && m >= minM && m <= maxM);
    }
    return minM === maxM ? [minM] : [minM, maxM];
}

function countCachedWindowPapers(start, end, buildToday) {
    const months = windowMonthsFromIndex(start, end);
    // 旧构建的稀疏日计数仅覆盖构建日及之前 59 天。跨月时只为缺失的月份补数。
    const endMonth = end.slice(0, 7);
    if (buildToday && end > buildToday && !months.includes(endMonth)) return null;
    const seen = new Set();
    let total = 0;
    for (const m of months) {
        const rows = state.monthsCache?.[m];
        if (!Array.isArray(rows)) {
            const recent = readRecentPubCounts();
            const earliest = shiftIsoDay(buildToday, -59);
            const first = m === start.slice(0, 7) ? start : m + '-01';
            const last = m === endMonth ? end : shiftIsoDay(shiftMonth(m, 1) + '-01', -1);
            if (!recent || !earliest || first < earliest || last > buildToday) return null;
            for (const [date, count] of Object.entries(recent)) {
                if (date >= first && date <= last) total += Number(count || 0);
            }
            continue;
        }
        for (const paper of rows) {
            const pub = String(paper.published || '');
            if (pub >= start && pub <= end && hasExactPublicationDay(paper)) {
                const pid = String(paper.id || `${pub}-${total}`);
                if (!seen.has(pid)) {
                    seen.add(pid);
                    total += 1;
                }
            }
        }
    }
    return total;
}

function countCachedSeenPapers(seenStart, seenEnd) {
    const minPub = shiftIsoDay(seenStart, -30);
    if (!minPub) return null;
    const minM = minPub.slice(0, 7);
    let months = [];
    if (Array.isArray(state.monthsIndex) && state.monthsIndex.length) {
        months = state.monthsIndex
            .map(entry => entry.month)
            .filter(m => /^\d{4}-\d{2}$/.test(m) && m >= minM);
    } else {
        months = Object.keys(state.monthsCache || {}).filter(m => /^\d{4}-\d{2}$/.test(m) && m >= minM);
        if (!months.length) return null;
    }
    if (!months.every(m => Array.isArray(state.monthsCache?.[m]))) {
        return null;
    }
    const seen = new Set();
    let total = 0;
    for (const m of months) {
        for (const paper of state.monthsCache[m]) {
            const fs = String(paper.first_seen || '');
            if (fs >= seenStart && fs <= seenEnd && isDailyIngestedPaper(paper)) {
                const pid = String(paper.id || `${fs}-${total}`);
                if (!seen.has(pid)) {
                    seen.add(pid);
                    total += 1;
                }
            }
        }
    }
    return total;
}

/**
 * 判断某个 summary action 卡片当前是否处于激活状态
 */
function summaryActionIsActive(action) {
    if (action === 'today') {
        return state.currentDate !== ''
            || state.extraFilters?.window === '7'
            || Boolean(state.currentSeenDate)
            || state.extraFilters?.seen_window === '7';
    }
    if (action === 'month') return (state.monthExplicit && !state.currentDate && !state.currentSeenDate
        && (isCalendarMonth(state.currentMonth) || isUndatedMonth(state.currentMonth))) || state.extraFilters?.window === '30';
    if (action === 'pdf') return state.currentPdf === 'available';
    if (action === 'published') return state.currentStatus === 'published';
    if (action === 'smart-cfd') return state.currentCategory === '流体力学 / 智能CFD';
    if (action === 'early-access') return state.currentSpecial === 'early-access';
    return false;
}

function hasNonWindowFilter() {
    const extra = state.extraFilters || {};
    return Boolean(
        state.searchTerm
        || state.currentCategory !== 'all'
        || state.currentStatus !== 'all'
        || state.currentPdf !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentSpecial
        || extra.tier || extra.source || extra.code || extra.saved || extra.unread || extra.kw
    );
}

function filteredCountFor(month) {
    return state.dataLoadStatus === 'ready' && !state.failedMonths?.length
        && (month === undefined || state.loadedMonth === month) && Array.isArray(state.filteredPapers)
        ? state.filteredPapers.length : null;
}

/**
 * 动态更新左一卡片：默认展示「今日发表」，点击「近 7 天」展示近 7 天发表，点击「本期新抓获」展示本期新入库
 */
function updateTodayCount() {
    const card = document.querySelector('.summary-action[data-summary-action="today"]');
    if (!card) return;
    const value = card.querySelector('.summary-value');
    const label = card.querySelector('.summary-label');
    const detail = card.querySelector('.summary-detail');
    value.dataset.todayCount ??= value.textContent;

    const today = localToday();
    const latestSeen = getLatestSeenDate();
    const seenCounts = readSeenCounts();
    const buildToday = card.dataset?.buildToday;
    const unknown = state.dataLoadStatus === 'loading' ? '…' : '—';

    // 模式 1：按收录日查看（点击「本期新抓获」或 #seen= / #seen_window=7）
    if (state.extraFilters?.seen_window === '7') {
        const end = latestSeen;
        const start = shiftIsoDay(end, -6) || end;
        let precomputed = null;
        if (seenCounts) {
            precomputed = Object.entries(seenCounts).reduce(
                (acc, [d, cnt]) => (d >= start && d <= end ? acc + Number(cnt || 0) : acc),
                0
            );
        }
        const liveCount = countCachedSeenPapers(start, end);
        const baseCount = precomputed !== null ? precomputed : liveCount;
        label.textContent = '近 7 天新抓获';
        if (hasNonWindowFilter()) {
            value.textContent = String(filteredCountFor() ?? unknown);
            detail.textContent = baseCount !== null
                ? `${start.slice(5)} ~ ${end.slice(5)} | 窗口共 ${baseCount} 篇`
                : `${start.slice(5)} ~ ${end.slice(5)} | 当前筛选匹配`;
        } else {
            detail.textContent = `${start.slice(5)} ~ ${end.slice(5)} | 近 7 天新入库`;
            value.textContent = baseCount !== null
                ? String(baseCount)
                : unknown;
        }
        return;
    }

    if (state.currentSeenDate) {
        const target = state.currentSeenDate;
        const isLatest = target === latestSeen;
        let baseCount = null;
        if (seenCounts) {
            baseCount = Number(seenCounts[target] || 0);
        } else {
            baseCount = countCachedSeenPapers(target, target);
            if (baseCount === null && isLatest && card.dataset?.latestSeenCount !== undefined) {
                baseCount = Number(card.dataset.latestSeenCount);
            }
        }
        label.textContent = isLatest ? `本期新抓获（${target.slice(5)}）` : `当期新抓获（${target.slice(5)}）`;
        if (hasNonWindowFilter()) {
            value.textContent = String(filteredCountFor() ?? unknown);
            detail.textContent = baseCount !== null
                ? `${target} 新入库 | 本期共 ${baseCount} 篇`
                : `${target} 新入库 | 当前筛选匹配`;
        } else {
            detail.textContent = `${target} 新入库 | 跨日收录近 30 天文献`;
            value.textContent = baseCount !== null
                ? String(baseCount)
                : unknown;
        }
        return;
    }

    // 日期选择器只在明确选择其他月份时代表该月首日，默认视图随本地日期变化。
    const otherMonth = state.monthExplicit && isCalendarMonth(state.currentMonth) && state.currentMonth !== today.slice(0, 7);
    const date = state.currentDate || (otherMonth ? state.currentMonth + '-01' : today);
    const isToday = !state.currentDate && date === today;
    if (dom.dailyDatePicker && dom.dailyDatePicker.value !== date) dom.dailyDatePicker.value = date;
    const { start, end } = computeWindowBounds(7, today);
    const baseCount = (isToday || state.extraFilters?.window === '7')
        ? countCachedWindowPapers(start, end, buildToday)
            ?? (buildToday === today && card.dataset?.win7Count !== undefined ? Number(card.dataset.win7Count) : null)
        : null;

    // 模式 2：点击「近 7 天」展示近 7 天发表数量
    if (state.extraFilters?.window === '7') {
        label.textContent = '近 7 天发表';
        if (hasNonWindowFilter()) {
            value.textContent = String(filteredCountFor('all') ?? unknown);
            detail.textContent = baseCount !== null
                ? `${start.slice(5)} ~ ${end.slice(5)} | 窗口共 ${baseCount} 篇`
                : `${start.slice(5)} ~ ${end.slice(5)} | 当前筛选匹配`;
        } else {
            detail.textContent = `${start.slice(5)} ~ ${end.slice(5)} | 滚动 7 天发表`;
            value.textContent = baseCount !== null ? String(baseCount) : unknown;
        }
        return;
    }

    // 模式 3：默认「今日发表」或通过日历选择的特定发表日「当日发表」
    const month = date.slice(0, 7);
    const rows = state.monthsCache[month];
    const entry = state.monthsIndex?.find(item => item.month === month);
    const count = countCachedWindowPapers(date, date, buildToday);
    if (state.currentDate && hasNonWindowFilter()) {
        label.textContent = '当日匹配';
        detail.textContent = `${date} | 当日共 ${count ?? unknown} 篇`;
        value.textContent = String(filteredCountFor(month) ?? unknown);
        return;
    }
    label.textContent = isToday ? '今日发表' : '当日发表';
    detail.textContent = isToday
        ? `近 7 天 ${baseCount ?? unknown} 篇 | 本期新抓获 ${card.dataset?.latestSeenCount ?? seenCounts?.[latestSeen] ?? '—'} 篇`
        : `${date} | 所属 ${month} 共 ${entry?.count ?? rows?.length ?? 0} 篇`;
    if (count !== null) {
        value.textContent = String(count);
    } else if (isToday && buildToday === today) {
        value.textContent = value.dataset.todayCount;
    } else {
        value.textContent = unknown;
    }
}

// 上一周期只有全量计数。限定语言等条件后，用当前范围的匹配占比代替不可比的环比。
function showMonthMatches(card, month, total, label, detail) {
    const count = filteredCountFor(month);
    const unknown = state.dataLoadStatus === 'loading' ? '…' : '—';
    const percent = count !== null && total > 0 ? count * 100 / total : null;
    card.querySelector('.summary-value').textContent = String(count ?? unknown);
    card.querySelector('.summary-label').textContent = label;
    card.querySelector('.summary-detail').textContent = `${detail} ${total ?? unknown} 篇`;
    card.querySelector('.summary-compare').textContent = percent === null ? '当前筛选匹配'
        : `筛选占比 ${percent > 0 && percent < 0.01 ? '<0.01' : Number(percent.toFixed(2))}%`;
    card.querySelector('.summary-spark > span').style.width = `${percent ?? 0}%`;
}

function updateMonthCard() {
    const undated = state.monthExplicit && isUndatedMonth(state.currentMonth)
        && !state.currentDate && !state.currentSeenDate && !state.extraFilters?.window;
    const month = undated ? state.currentMonth : activeCardMonth();
    if (dom.monthlyPicker) dom.monthlyPicker.value = undated ? '' : month;
    for (const id of ['monthPrevBtn', 'monthNextBtn']) {
        const button = document.getElementById?.(id);
        if (button) button.disabled = Boolean(undated);
    }
    const card = document.querySelector('.summary-action[data-summary-action="month"]');
    if (!card || !state.monthsIndex) return;
    const toggle = card.querySelector('button.month-filter');
    if (toggle) toggle.title = summaryActionIsActive('month') ? '恢复默认视图' : '按该月筛选论文';
    if (state.extraFilters?.window === '30') {
        const today = localToday();
        const { start, end, prevStart, prevEnd } = computeWindowBounds(30, today);
        const liveCount = countCachedWindowPapers(start, end, card.dataset?.buildToday);
        const fallbackCount = card.dataset?.buildToday === today && card.dataset?.win30Count !== undefined
            ? Number(card.dataset.win30Count) : null;
        const count = liveCount ?? fallbackCount;
        if (hasNonWindowFilter()) {
            return showMonthMatches(card, 'all', count, '近 30 天匹配', `${start.slice(5)} ~ ${end.slice(5)} | 窗口共`);
        }
        const livePrev = countCachedWindowPapers(prevStart, prevEnd, card.dataset?.buildToday);
        const fallbackPrev = card.dataset?.buildToday === today && card.dataset?.prevWin30Count !== undefined
            ? Number(card.dataset.prevWin30Count) : null;
        const prevCount = livePrev ?? fallbackPrev;

        card.querySelector('.summary-label').textContent = '近 30 天新增';
        card.querySelector('.summary-detail').textContent = `${start.slice(5)} ~ ${end.slice(5)} | 跨月滚动 30 天`;
        card.querySelector('.summary-value').textContent = count !== null
            ? String(count) : (state.dataLoadStatus === 'loading' ? '…' : '—');
        if (count !== null && prevCount !== null) {
            const delta = count - prevCount;
            card.querySelector('.summary-compare').textContent = delta
                ? `较前 30 天 ${delta > 0 ? '+' : '−'}${Math.abs(delta)} 篇` : '较前 30 天持平';
            const pct = Math.max(8, Math.min(100, Math.round((count * 100) / Math.max(count, prevCount, 1))));
            card.querySelector('.summary-spark > span').style.width = `${pct}%`;
        } else {
            card.querySelector('.summary-compare').textContent = '跨月按发表日排序';
            card.querySelector('.summary-spark > span').style.width = count !== null ? `${Math.min(count, 100)}%` : '50%';
        }
        return;
    }
    const countFor = key => state.monthsIndex.find(entry => entry.month === key)?.count
        ?? state.monthsCache[key]?.length ?? 0;
    const count = countFor(month);
    if (undated) {
        const scope = month === 'unknown' ? '年份未详' : `${month.slice(0, 4)} 年`;
        if (hasNonWindowFilter()) return showMonthMatches(card, month, count, '月份未详匹配', `${scope} | 共`);
        card.querySelector('.summary-label').textContent = '月份未详';
        card.querySelector('.summary-value').textContent = String(count);
        card.querySelector('.summary-detail').textContent = `${scope} | 未标明发表月份`;
        card.querySelector('.summary-compare').textContent = '不参与月度比较';
        card.querySelector('.summary-spark > span').style.width = '0%';
        return;
    }
    if (state.monthExplicit && state.currentMonth === month && !state.currentDate && !state.currentSeenDate && hasNonWindowFilter()) {
        return showMonthMatches(card, month, count, '当月匹配', `${month} | 当月共`);
    }
    const previousCount = countFor(shiftMonth(month, -1));
    const delta = count - previousCount;
    card.querySelector('.summary-value').textContent = count;
    card.querySelector('.summary-label').textContent =
        month === localToday().slice(0, 7) ? '本月新增' : '当月新增';
    card.querySelector('.summary-detail').textContent = `${month} | 上月 ${previousCount} 篇`;
    card.querySelector('.summary-compare').textContent = delta
        ? `较上月 ${delta > 0 ? '+' : '−'}${Math.abs(delta)} 篇` : '较上月持平';
    card.querySelector('.summary-spark > span').style.width = `${Math.min(count, 100)}%`;
}

let cachedQualityCombos = null;
function readQualityCombos() {
    if (cachedQualityCombos) return cachedQualityCombos;
    const el = globalThis.document?.getElementById?.('qualityCombosData');
    if (!el) return null;
    try {
        cachedQualityCombos = JSON.parse(el.textContent || '{}');
        return cachedQualityCombos;
    } catch (_) {
        return null;
    }
}

/**
 * 更新智能 CFD 方向雷达卡片右上角计数与副标题联动（杜绝未完成加载时的部分计数跳变）
 */
function updateRadarCard() {
    const countEl = globalThis.document?.getElementById?.('radarCountValue');
    const detailEl = globalThis.document?.getElementById?.('radarSubDetail');
    const sparkBar = globalThis.document?.querySelector?.('#radarSpark > span');
    if (!countEl || !detailEl) return;

    const defaultCount = Number(countEl.dataset.defaultCount || countEl.textContent || 0);
    const defaultDetail = detailEl.dataset.defaultDetail || detailEl.textContent || '';
    const defaultRate = Number(sparkBar?.dataset?.defaultRate || 0);

    const extra = state.extraFilters || {};
    const hasScopedConstraint = Boolean(
        (state.monthExplicit && state.currentMonth !== 'all')
        || state.currentDate
        || state.currentSeenDate
        || state.searchTerm
        || state.currentStatus !== 'all'
        || state.currentPdf !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentSpecial
        || extra.tier || extra.source || extra.code || extra.window || extra.seen_window || extra.saved || extra.unread || extra.kw
    );
    const unknown = state.dataLoadStatus === 'loading' ? '…' : '—';

    let activeChip = null;
    globalThis.document?.querySelectorAll?.('[data-quick-cat]')?.forEach(btn => {
        if (state.currentCategory === btn.dataset.quickCat) activeChip = btn;
    });

    if (activeChip) {
        const archiveCount = Number(activeChip.dataset.catCount || 0);
        const shownCount = hasScopedConstraint ? filteredCountFor() : archiveCount;
        const shortName = activeChip.dataset.catShort || activeChip.textContent || state.currentCategory;
        countEl.textContent = String(shownCount ?? unknown);
        detailEl.textContent = hasScopedConstraint && archiveCount > 0
            ? `聚焦：${shortName} | 全库 ${archiveCount} 篇`
            : `聚焦：${shortName} | 全库共 ${archiveCount} 篇`;
        if (sparkBar) {
            const pct = defaultCount > 0 && shownCount > 0 ? Math.max(6, Math.min(100, Math.round((shownCount * 100) / defaultCount))) : 0;
            sparkBar.style.width = `${pct}%`;
        }
        return;
    }

    if (state.currentCategory === '流体力学 / 智能CFD') {
        const scoped = state.currentMonth !== 'all' || hasScopedConstraint;
        const shownCount = scoped ? filteredCountFor() : defaultCount;
        countEl.textContent = String(shownCount ?? unknown);
        const scopeName = state.currentSeenDate
            ? `收录 ${state.currentSeenDate}`
            : (extra.seen_window
                ? `近 ${extra.seen_window} 天收录`
                : (state.currentDate
                    ? state.currentDate
                    : (extra.window ? `近 ${extra.window} 天` : (state.currentMonth && state.currentMonth !== 'all' ? state.currentMonth : '当前范围'))));
        detailEl.textContent = scoped
            ? `${scopeName}匹配 | 全库 ${defaultCount} 篇`
            : defaultDetail;
        if (sparkBar) {
            const pct = defaultCount > 0 && shownCount > 0 ? Math.max(6, Math.min(100, Math.round((shownCount * 100) / defaultCount))) : 0;
            sparkBar.style.width = `${pct}%`;
        }
        return;
    }

    countEl.textContent = String(defaultCount);
    detailEl.textContent = defaultDetail;
    if (sparkBar) sparkBar.style.width = `${defaultRate}%`;
}

function getActiveQualityScope() {
    const extra = state.extraFilters || {};
    const bPdf = state.currentPdf === 'available' ? 1 : 0;
    const bPub = state.currentStatus === 'published' ? 1 : 0;
    const bEa = state.currentSpecial === 'early-access' ? 1 : 0;
    const bCode = extra.code ? 1 : 0;
    const mask = `${bPdf}${bPub}${bEa}${bCode}`;
    if (mask === '0000') return null;
    const combos = readQualityCombos();
    const archiveCount = (combos && Object.prototype.hasOwnProperty.call(combos, mask))
        ? Number(combos[mask])
        : null;
    const names = [];
    if (bPdf) names.push('有 PDF');
    if (bPub) names.push('已发表');
    if (bEa) names.push('预出版');
    if (bCode) names.push('开源代码');
    // 展开到全部月份会保留这些筛选，四位质量组合无法预测其交集。
    const hasAdditionalFilters = Boolean(
        state.searchTerm
        || (state.currentCategory && state.currentCategory !== 'all')
        || (state.currentLanguage && state.currentLanguage !== 'all')
        || state.currentPdf === 'missing'
        || (state.currentStatus && state.currentStatus !== 'all' && state.currentStatus !== 'published')
        || extra.tier || extra.source || extra.saved || extra.unread || extra.kw
    );
    return { mask, archiveCount, hasAdditionalFilters, label: names.join(' + ') };
}

/**
 * 更新卡片 4（全文与出版质量）右上角动态计数与副标题联动（基于预计算 16 组合全库交集，零部分加载误差）
 */
function updateQualityCard() {
    const countEl = globalThis.document?.getElementById?.('qualityCountValue');
    if (!countEl) return;
    const detailEl = globalThis.document?.getElementById?.('qualitySubDetail');
    const defaultCount = Number(countEl.dataset.defaultCount || countEl.textContent || 0);
    const defaultDetail = detailEl?.dataset?.defaultDetail || detailEl?.textContent || '';

    const extra = state.extraFilters || {};
    const qScope = getActiveQualityScope();
    if (!qScope) {
        countEl.textContent = String(defaultCount);
        if (detailEl) detailEl.textContent = defaultDetail;
        return;
    }

    const unknown = state.dataLoadStatus === 'loading' ? '…' : '—';
    if (qScope.hasAdditionalFilters || qScope.archiveCount === null) {
        countEl.textContent = String(filteredCountFor() ?? unknown);
        if (detailEl) detailEl.textContent = `已选：${qScope.label} | 当前筛选匹配`;
        return;
    }
    const archiveComboCount = qScope.archiveCount;

    const hasExternalScope = Boolean(
        (state.monthExplicit && state.currentMonth !== 'all')
        || state.currentDate
        || state.currentSeenDate
        || extra.window || extra.seen_window
    );
    const shownCount = hasExternalScope ? filteredCountFor() : archiveComboCount;

    countEl.textContent = String(shownCount ?? unknown);
    if (detailEl) {
        if (hasExternalScope) {
            detailEl.textContent = `已选：${qScope.label} | 当前 ${shownCount ?? unknown} 篇 / 全库 ${archiveComboCount} 篇`;
        } else if (state.dataLoadStatus === 'ready' && state.currentMonth !== 'all') {
            detailEl.textContent = `本月 ${state.filteredPapers.length} 篇 | 全库共 ${archiveComboCount} 篇`;
        } else {
            detailEl.textContent = `已选：${qScope.label} | 全库共 ${archiveComboCount} 篇`;
        }
    }
}

/**
 * 更新所有 summary action 卡片及四大 Bento 卡片顶部中央「再次点击恢复默认」徽章状态
 */
function updateSummaryActionStates() {
    if (dom.summaryActions) {
        dom.summaryActions.forEach(card => {
            const action = card.dataset.summaryAction;
            const active = summaryActionIsActive(action);
            card.classList.toggle('active', active);
            card.querySelector?.('button.today-filter, button.month-filter')?.setAttribute('aria-pressed', String(active));
            if (card.tagName === 'BUTTON') card.setAttribute('aria-pressed', String(active));
        });
    }

    const today = localToday();
    const yesterday = shiftIsoDay(today, -1);
    const latestSeen = getLatestSeenDate();
    const prevSeen = getPrevSeenDate();
    const extra = state.extraFilters || {};

    document.querySelectorAll('[data-quick-day]').forEach(btn => {
        const mode = btn.dataset.quickDay;
        btn.classList.toggle('active', mode === 'today' ? state.currentDate === today : state.currentDate === yesterday);
    });
    document.querySelectorAll('[data-quick-seen]').forEach(btn => {
        const mode = btn.dataset.quickSeen;
        btn.classList.toggle('active', mode === 'prev' ? state.currentSeenDate === prevSeen : state.currentSeenDate === latestSeen);
    });
    document.querySelectorAll('[data-quick-seen-window]').forEach(btn => {
        const isActive = btn.dataset.quickSeenWindow === extra.seen_window;
        btn.classList.toggle('active', isActive);
        btn.setAttribute?.('aria-pressed', String(isActive));
    });
    document.querySelectorAll('[data-quick-month]').forEach(btn => {
        const mode = btn.dataset.quickMonth;
        const homeMonth = isCalendarMonth(state.defaultMonth) ? state.defaultMonth : today.slice(0, 7);
        const isCurr = mode === 'current' && state.monthExplicit && !state.currentDate && !state.currentSeenDate && !extra.window && !extra.seen_window && state.currentMonth === homeMonth;
        const isAll = mode === 'all' && state.monthExplicit && !state.currentDate && !state.currentSeenDate && !extra.window && !extra.seen_window && state.currentMonth === 'all';
        btn.classList.toggle('active', isCurr || isAll);
    });

    let anyRadarChipActive = false;
    document.querySelectorAll('[data-quick-cat]').forEach(btn => {
        if (state.currentCategory === btn.dataset.quickCat) anyRadarChipActive = true;
    });

    const bentoStates = {
        day: Boolean(state.currentDate) || extra.window === '7' || Boolean(state.currentSeenDate) || extra.seen_window === '7',
        month: (state.monthExplicit && !state.currentDate && !state.currentSeenDate) || extra.window === '30',
        radar: state.currentCategory === '流体力学 / 智能CFD' || anyRadarChipActive,
        quality: state.currentPdf === 'available' || state.currentStatus === 'published'
            || state.currentSpecial === 'early-access' || Boolean(extra.code),
    };

    document.querySelectorAll('[data-bento-card]').forEach(card => {
        const key = card.dataset.bentoCard;
        const active = Boolean(bentoStates[key]);
        card.classList.toggle('has-active-filter', active);
        const badge = card.querySelector?.('.card-reset-badge');
        if (badge) badge.hidden = !active;
    });
}

// === filters.js ===
/**
 * 筛选/排序/分类导航/URL状态管理
 */








// ===== 分类辅助函数 =====

// 中文文献来源（知网、万方、维普）
const CN_SOURCES = ['cnki', 'wanfang', 'cqvip'];
function isChinesePaper(paper) {
    return CN_SOURCES.includes(paper.source) || paper.source === "official_journal" || String(paper.source).startsWith("manual_") || /[\u3400-\u9fff]/.test(paper.title || "");
}

const SMART = '流体力学 / 智能CFD';
const TRADITIONAL = '传统流体与 CFD';
const FRONTIER = '前沿算法';
const ROOTS = ['all', SMART, TRADITIONAL, FRONTIER];

function categoryLabel(category) {
    if (category === 'all') return '全部领域';
    if (category === SMART) return '智能 CFD';
    if (category === FRONTIER) return '前沿求解与训练算法';
    return category.split(' / ').at(-1);
}

function groupFor(category) {
    if (ROOTS.includes(category)) return category;
    if (category.startsWith(SMART + ' / ')) return SMART;
    if (category.startsWith(FRONTIER + ' / ')) return FRONTIER;
    return TRADITIONAL;
}

function matchesCategory(tags, category) {
    if (category === 'all') return true;
    if (category === TRADITIONAL) return tags.some(
        tag => tag.startsWith('流体力学 / ') && groupFor(tag) === TRADITIONAL)
        || (tags.includes('流体力学') && !matchesCategory(tags, SMART));
    if (category === FRONTIER) return tags.some(
        tag => tag === FRONTIER || groupFor(tag) === FRONTIER)
        || (tags.includes('机器学习') && !tags.includes('流体力学'));
    return tags.some(tag => tag === category || tag.startsWith(category + ' / '));
}

function yearFor(month) {
    const year = month.slice(0, 4);
    return /^\d{4}$/.test(year) && Number(year) >= Number(localToday().slice(0, 4)) - 4 ? year : 'earlier';
}

function renderTimeNavigation() {
    const years = document.getElementById('yearGroups');
    if (!years || !state.monthsIndex) return;
    const groups = [...new Set(state.monthsIndex.map(entry => yearFor(entry.month)))];
    const selected = state.timeYear || yearFor(state.currentMonth === 'all' ? state.defaultMonth : state.currentMonth);
    const current = localToday().slice(0, 4);
    years.innerHTML = groups.map(year => {
        const label = year === 'earlier' ? '更早' : year > current ? year + '预排期' : year;
        return `<button type="button" class="filter-btn ${year === selected ? 'active' : ''}" data-year="${year}">${label}</button>`;
    }).join('');
    document.querySelectorAll('.month-filters .month-btn').forEach(button => {
        button.hidden = yearFor(button.dataset.month) !== selected;
    });
}

function paperMatchesBaseConstraints(paper, terms, hasPhrase, kwTarget, cleanKwTarget) {
    const extra = state.extraFilters || {};
    const source = paper.source || '';
    const sourceMatch = !extra.source || (extra.source === 'international'
        ? ['crossref', 'openalex', 'semantic_scholar', 'webofscience', 'wos', 'openreview'].includes(source)
        : extra.source === 'zh' ? CN_SOURCES.includes(source) || source === 'official_journal' || source.startsWith('manual_')
        : source === 'arxiv');
    if (!sourceMatch || (extra.tier && extra.tier !== paper.venue_tier) ||
        (extra.code && !paper.code_link) || (extra.saved && !state.favorites?.has(String(paper.id))) ||
        (extra.unread && state.readPapers?.has(String(paper.id)))) return false;
    if (kwTarget) {
        const kws = Array.isArray(paper.keywords) ? paper.keywords : [];
        const hasKw = kws.some(k => {
            const rawK = String(k || '').trim().toLowerCase();
            if (rawK === kwTarget) return true;
            return typeof cleanScholarlyText === 'function' && cleanScholarlyText(k).toLowerCase() === cleanKwTarget;
        });
        if (!hasKw) return false;
    }
    if (extra.window && (!hasExactPublicationDay(paper) ||
        paper.published < state.windowStart || paper.published > state.windowEnd)) return false;
    if (extra.seen_window) {
        const fs = String(paper.first_seen || '');
        if (!fs || fs < state.seenWindowStart || fs > state.seenWindowEnd || !isDailyIngestedPaper(paper)) return false;
    }
    if (state.currentSeenDate && !isDailyIngestedPaper(paper, state.currentSeenDate)) return false;
    if (state.currentDate && (!hasExactPublicationDay(paper) || paper.published !== state.currentDate)) return false;
    if (state.currentSpecial === 'early-access' && paper.is_early_access !== true) return false;
    if (terms.length) {
        const cached = ensureSearchBuffers(paper, hasPhrase);
        const ok = terms.every(term => typeof textMatchesTerm === 'function'
            ? textMatchesTerm(cached._s, cached._c, term, hasPhrase ? cached._p : undefined)
            : cached._s.includes(term));
        if (!ok) return false;
    }
    return true;
}

function matchesFilters(paper, ignore, terms) {
    terms ??= searchWords(state.searchTerm);
    const hasPhrase = terms.some(t => t.length > 2 && t.startsWith('"') && t.endsWith('"'));
    const extra = state.extraFilters || {};
    const kwTarget = extra.kw ? String(extra.kw).trim().toLowerCase() : '';
    const cleanKwTarget = kwTarget && typeof cleanScholarlyText === 'function'
        ? cleanScholarlyText(kwTarget).toLowerCase()
        : kwTarget;
    if (!paperMatchesBaseConstraints(paper, terms, hasPhrase, kwTarget, cleanKwTarget)) return false;

    const status = publicationStatus(paper);
    const tags = paper.tags || [];
    const matchStatus = ignore === "Status" || state.currentStatus === 'all' || status === state.currentStatus;
    const matchPdf = ignore === "Pdf" || state.currentPdf === 'all' || (state.currentPdf === 'available' ? hasPDF(paper) : !hasPDF(paper));
    const matchLanguage = ignore === "Language" || state.currentLanguage === 'all' || (state.currentLanguage === 'zh' ? isChinesePaper(paper) : !isChinesePaper(paper));
    const matchCategory = ignore === "Category" || state.currentCategory === 'all' || matchesCategory(tags, state.currentCategory);

    return matchStatus && matchPdf && matchLanguage && matchCategory;
}

function computeSinglePassFacets(terms) {
    const hasPhrase = terms.some(t => t.length > 2 && t.startsWith('"') && t.endsWith('"'));
    const extra = state.extraFilters || {};
    const kwTarget = extra.kw ? String(extra.kw).trim().toLowerCase() : '';
    const cleanKwTarget = kwTarget && typeof cleanScholarlyText === 'function'
        ? cleanScholarlyText(kwTarget).toLowerCase()
        : kwTarget;

    const rows = state.allPapersData || [];
    const filtered = Array.isArray(rows) ? rows.slice(0, 0) : [];
    const catScoped = Array.isArray(rows) ? rows.slice(0, 0) : [];
    let statusTotal = 0, statusPub = 0, statusPre = 0, statusUnk = 0;
    let langTotal = 0, langZh = 0;
    let pdfTotal = 0, pdfAvail = 0;

    const curStatus = state.currentStatus;
    const curPdf = state.currentPdf;
    const curLang = state.currentLanguage;
    const curCat = state.currentCategory;

    for (let i = 0; i < rows.length; i++) {
        const paper = rows[i];
        if (!paperMatchesBaseConstraints(paper, terms, hasPhrase, kwTarget, cleanKwTarget)) continue;

        const pubStat = publicationStatus(paper);
        const mStatus = curStatus === 'all' || pubStat === curStatus;
        const avail = hasPDF(paper);
        const mPdf = curPdf === 'all' || (curPdf === 'available' ? avail : !avail);
        const zh = isChinesePaper(paper);
        const mLang = curLang === 'all' || (curLang === 'zh' ? zh : !zh);
        const mCat = curCat === 'all' || matchesCategory(paper.tags || [], curCat);

        if (mPdf && mLang && mCat) {
            statusTotal++;
            if (pubStat === 'preprint') statusPre++;
            else if (pubStat === 'unknown') statusUnk++;
            else statusPub++;
        }
        if (mStatus && mPdf && mCat) {
            langTotal++;
            if (zh) langZh++;
        }
        if (mStatus && mLang && mCat) {
            pdfTotal++;
            if (avail) pdfAvail++;
        }
        if (mStatus && mPdf && mLang) {
            catScoped.push(paper);
            if (mCat) filtered.push(paper);
        }
    }

    const facets = {
        sourceRef: rows,
        status: { total: statusTotal, published: statusPub, preprint: statusPre, unknown: statusUnk },
        lang: { total: langTotal, zh: langZh, en: langTotal - langZh },
        pdf: { total: pdfTotal, available: pdfAvail, missing: pdfTotal - pdfAvail },
        catScoped,
    };
    state._lastFacets = facets;
    return { filtered, facets };
}

function renderCategoryNav() {
    if (!dom.categoryFilters) return;
    const current = state.currentCategory;
    const group = groupFor(current);
    const scoped = state._lastFacets?.sourceRef === state.allPapersData
        ? state._lastFacets.catScoped
        : state.allPapersData.filter(paper => matchesFilters(paper, "Category"));
    const button = category => {
        const selected = current === category;
        const count = scoped.filter(paper => matchesCategory(paper.tags || [], category)).length;
        return `<button class="filter-btn category-btn${selected ? ' active' : ''}" data-category="${escapeAttribute(category)}">${escapeHTML(categoryLabel(category))} (${count})</button>`;
    };
    const children = (window.CATEGORIES || []).filter(label => {
        if (group === SMART) return label.startsWith(SMART + ' / ');
        if (group === FRONTIER) return label.startsWith(FRONTIER + ' / ');
        return group === TRADITIONAL && label.startsWith('流体力学 / ') && groupFor(label) === TRADITIONAL;
    });
    dom.categoryFilters.innerHTML = `<div class="filters">${ROOTS.map(button).join('')}</div>`
        + (children.length ? `<div class="filters category-children">${children.map(button).join('')}</div>` : '');
}

function renderExtraFilters() {
    renderTimeNavigation();
    const extra = state.extraFilters || {};
    const bar = document.getElementById('activeFilters');
    if (!bar) return;
    const selector = (id, value) => { const el = document.getElementById(id); if (el) el.value = value || ''; };
    selector('venueTier', extra.tier);
    selector('sourceGroup', extra.source);
    selector('pubDatePicker', state.currentDate);
    const hasCodeEl = document.getElementById('hasCode');
    if (hasCodeEl) hasCodeEl.checked = Boolean(extra.code);
    const saved = document.getElementById('myFavorites');
    if (saved) {
        saved.textContent = `★ 我的收藏 (${state.favorites.size})`;
        saved.setAttribute('aria-pressed', String(Boolean(extra.saved)));
        saved.classList.toggle('active', Boolean(extra.saved));
    }
    const hideRead = document.getElementById('hideReadBtn');
    if (hideRead) {
        hideRead.setAttribute('aria-pressed', String(Boolean(extra.unread)));
        hideRead.classList.toggle('active', Boolean(extra.unread));
    }
    document.querySelectorAll('[data-quick-cat]').forEach(btn => {
        const isActive = state.currentCategory === btn.dataset.quickCat;
        btn.classList.toggle('active', isActive);
        btn.setAttribute?.('aria-pressed', String(isActive));
    });
    document.querySelectorAll('[data-quick-code]').forEach(btn => {
        const isActive = Boolean(extra.code);
        btn.classList.toggle('active', isActive);
        btn.setAttribute?.('aria-pressed', String(isActive));
    });
    document.querySelectorAll('[data-quick-window]').forEach(btn => {
        const isActive = btn.dataset.quickWindow === extra.window;
        btn.classList.toggle('active', isActive);
        btn.setAttribute?.('aria-pressed', String(isActive));
    });
    document.querySelectorAll('[data-quick-seen-window]').forEach(btn => {
        const isActive = btn.dataset.quickSeenWindow === extra.seen_window;
        btn.classList.toggle('active', isActive);
        btn.setAttribute?.('aria-pressed', String(isActive));
    });
    document.querySelector('.month-btn[data-month="all"]')?.classList.toggle(
        'active', state.currentMonth === 'all' && !extra.window && !extra.seen_window && !state.currentSeenDate);
    document.querySelectorAll('[data-window]').forEach(button =>
        button.classList.toggle('active', button.dataset.window === extra.window));
    document.querySelectorAll('[data-card-keyword]').forEach(button => {
        const activeKw = extra.kw && String(button.dataset.cardKeyword || '').trim().toLowerCase() === String(extra.kw).trim().toLowerCase();
        button.classList.toggle('active', Boolean(activeKw));
    });
    const optionText = id => document.getElementById(id)?.selectedOptions?.[0]?.textContent;
    const chips = {
        seen: state.currentSeenDate && `本期新抓获：${state.currentSeenDate}`,
        seen_window: extra.seen_window && `近${extra.seen_window}天新抓获`,
        month: !extra.window && !extra.seen_window && !state.currentDate && !state.currentSeenDate && state.monthExplicit && (state.currentMonth === 'all' ? '全部月份' : state.currentMonth),
        window: extra.window && `近${extra.window}天`,
        date: state.currentDate,
        category: state.currentCategory !== 'all' && categoryLabel(state.currentCategory),
        tier: extra.tier && optionText('venueTier'), source: extra.source && optionText('sourceGroup'),
        pdf: {available:'有 PDF', missing:'无 PDF'}[state.currentPdf],
        status: {published:'已发表', preprint:'预印本', unknown:'待核实'}[state.currentStatus],
        language: {zh:'中文', en:'英文'}[state.currentLanguage],
        special: state.currentSpecial && '预出版', code: extra.code && '有开源代码',
        saved: extra.saved && '我的收藏', unread: extra.unread && '隐藏已读',
        kw: extra.kw && `关键词：${typeof cleanScholarlyText === 'function' ? cleanScholarlyText(extra.kw) : extra.kw}`,
        q: state.searchTerm && `搜索：${state.searchTerm}`,
    };
    const buttons = Object.entries(chips).filter(([, label]) => label).map(([key, label]) =>
        `<button type="button" class="filter-btn" data-clear-filter="${key}">${escapeHTML(label)} ×</button>`);
    bar.hidden = !buttons.length;
    bar.innerHTML = buttons.length ? buttons.join('') + '<button type="button" class="filter-btn" data-clear-filter="all">清空全部筛选</button>' : '';
}

// ===== 按钮计数更新 =====

function updateStatusButtonCounts() {
    let totalCount = 0;
    let publishedCount = 0;
    let preprintCount = 0;
    let unknownCount = 0;
    if (state._lastFacets?.sourceRef === state.allPapersData) {
        totalCount = state._lastFacets.status.total;
        publishedCount = state._lastFacets.status.published;
        preprintCount = state._lastFacets.status.preprint;
        unknownCount = state._lastFacets.status.unknown || 0;
    } else {
        const categoryFilteredPapers = state.allPapersData.filter(paper => matchesFilters(paper, "Status"));
        totalCount = categoryFilteredPapers.length;
        categoryFilteredPapers.forEach(paper => {
            const pubStat = publicationStatus(paper);
            if (pubStat === 'preprint') preprintCount++;
            else if (pubStat === 'unknown') unknownCount++;
            else publishedCount++;
        });
    }

    const isStreamingAll = state.dataLoadStatus === 'loading' && Boolean(state.monthProgress);
    dom.statusBtns.forEach(btn => {
        const status = btn.dataset.status;
        if (status === 'all') {
            btn.textContent = isStreamingAll ? '全部 (…)' : `全部 (${totalCount})`;
        } else if (status === 'published') {
            btn.textContent = isStreamingAll ? '已发表 (…)' : `已发表 (${publishedCount})`;
        } else if (status === 'preprint') {
            btn.textContent = isStreamingAll ? '预印本 (…)' : `预印本 (${preprintCount})`;
        } else if (status === 'unknown') {
            btn.textContent = isStreamingAll ? '待核实 (…)' : `待核实 (${unknownCount})`;
        }
    });
}

function updateLanguageButtonCounts() {
    let totalCount = 0;
    let zhCount = 0;
    let enCount = 0;
    if (state._lastFacets?.sourceRef === state.allPapersData) {
        totalCount = state._lastFacets.lang.total;
        zhCount = state._lastFacets.lang.zh;
        enCount = state._lastFacets.lang.en;
    } else {
        const scopedPapers = state.allPapersData.filter(paper => matchesFilters(paper, "Language"));
        totalCount = scopedPapers.length;
        zhCount = scopedPapers.filter(isChinesePaper).length;
        enCount = totalCount - zhCount;
    }

    dom.languageBtns.forEach(btn => {
        const lang = btn.dataset.language;
        if (lang === 'all') {
            btn.textContent = `全部 (${totalCount})`;
        } else if (lang === 'zh') {
            btn.textContent = `中文 (${zhCount})`;
        } else if (lang === 'en') {
            btn.textContent = `英文 (${enCount})`;
        }
    });
}

function updateCategoryButtonCounts() {
    renderCategoryNav();
}

function updatePDFButtonCounts() {
    let totalCount = 0;
    let availableCount = 0;
    let missingCount = 0;
    if (state._lastFacets?.sourceRef === state.allPapersData) {
        totalCount = state._lastFacets.pdf.total;
        availableCount = state._lastFacets.pdf.available;
        missingCount = state._lastFacets.pdf.missing;
    } else {
        const statusCategoryFilteredPapers = state.allPapersData.filter(paper => matchesFilters(paper, "Pdf"));
        totalCount = statusCategoryFilteredPapers.length;
        availableCount = statusCategoryFilteredPapers.filter(hasPDF).length;
        missingCount = totalCount - availableCount;
    }

    const isStreamingAll = state.dataLoadStatus === 'loading' && Boolean(state.monthProgress);
    dom.pdfBtns.forEach(btn => {
        const pdf = btn.dataset.pdf;
        if (pdf === 'all') {
            btn.textContent = isStreamingAll ? '全部 (…)' : `全部 (${totalCount})`;
        } else if (pdf === 'available') {
            btn.textContent = isStreamingAll ? '有PDF (…)' : `有PDF (${availableCount})`;
        } else if (pdf === 'missing') {
            btn.textContent = isStreamingAll ? '无PDF (…)' : `无PDF (${missingCount})`;
        }
    });
}

// ===== URL 状态管理 =====

function saveStateToURL({ push = false } = {}) {
    // A partial render during history restoration must not overwrite a newer location.
    if (state.suppressHashChange && !push) return;
    const params = new URLSearchParams();
    const implicitAllScope = state.currentMonth === 'all' && !state.monthExplicit
        && Boolean(state.currentSeenDate || state.extraFilters?.seen_window || state.searchTerm || state.extraFilters?.window || state.extraFilters?.saved || state.extraFilters?.kw);
    if (!state.currentDate && !state.currentSeenDate && !implicitAllScope && (state.monthExplicit || state.currentMonth !== state.defaultMonth)) {
        params.set('month', state.currentMonth);
    }
    if (state.currentStatus !== 'all') params.set('status', state.currentStatus);
    if (state.currentPdf !== 'all') params.set('pdf', state.currentPdf);
    if (state.currentLanguage !== 'all') params.set('language', state.currentLanguage);
    if (state.currentCategory !== 'all') params.set('category', state.currentCategory);
    if (state.currentSort !== 'date-desc') params.set('sort', state.currentSort);
    if (state.currentSeenDate) params.set('seen', state.currentSeenDate);
    if (state.currentDate) params.set('date', state.currentDate);
    if (state.currentSpecial) params.set('special', state.currentSpecial);
    if (state.searchTerm) params.set('q', state.searchTerm);
    for (const [key, value] of Object.entries(state.extraFilters || {})) if (value) params.set(key, value);
    const hash = params.toString();
    const nextHash = hash ? '#' + hash : '';
    const nextUrl = nextHash || ((window.location.pathname || '/') + (window.location.search || ''));
    const curRawHash = window.location.hash || '';
    const curNormHash = curRawHash === '#' ? '' : curRawHash;
    if (push && typeof history.pushState === 'function' && nextHash !== curNormHash) {
        history.pushState(null, '', nextUrl);
    } else {
        history.replaceState(null, '', nextUrl);
    }
}

// ===== 筛选和排序 =====

function expandQualityLabel(scope) {
    return scope.hasAdditionalFilters ? '查看全库' : `查看全库 (${scope.archiveCount} 篇)`;
}

function sharedPaperIndex(rows, reference) {
    const raw = String(reference).trim();
    if (!raw) return -1;
    // A journal article and a preprint may share an arXiv number.
    const exact = rows.findIndex(p => p.id === raw);
    if (exact >= 0) return exact;
    const alias = globalThis.window?.ID_ALIASES?.[raw];
    const lower = x => String(x || '').trim().toLowerCase();
    const ids = new Set([lower(raw)]);
    if (typeof alias === 'string' && alias.trim()) ids.add(lower(alias));
    const idIndex = rows.findIndex(p => ids.has(lower(p.id)));
    if (idIndex >= 0) return idIndex;
    const previous = rows.findIndex(p => Array.isArray(p.previous_ids)
        && p.previous_ids.some(id => ids.has(lower(id))));
    if (previous >= 0) return previous;
    const doi = x => lower(x).replace(/^https?:\/\/(?:dx\.)?doi\.org\//, '');
    const dois = new Set([...ids].map(doi).filter(Boolean));
    const doiIndex = rows.findIndex(p => p.doi && dois.has(doi(p.doi)));
    if (doiIndex >= 0) return doiIndex;
    // A partial result cannot establish uniqueness for a secondary identifier.
    if (state.failedMonths?.length) return -1;
    const arxiv = x => lower(x).replace(/^arxiv:\s*/, '').replace(/v\d+$/, '');
    const key = arxiv(raw);
    if (!key) return -1;
    let match = -1;
    for (let i = 0; i < rows.length; i++) {
        if (arxiv(rows[i].arxiv_id) !== key) continue;
        if (match !== -1) return -1;
        match = i;
    }
    return match;
}

function filterAndSortPapers({ preserve = false } = {}) {
    const rendered = preserve ? state.filteredPapers.slice(0, state.loadedCount) : [];
    debugLog('Filtering papers:', { currentStatus: state.currentStatus, currentPdf: state.currentPdf, currentCategory: state.currentCategory, searchTerm: state.searchTerm, currentSort: state.currentSort });

    // 单遍筛选 + 分面计数（预规范化文本缓存，全库检索亚百毫秒级）
    const terms = searchWords(state.searchTerm);
    const now = localToday();
    const windowStart = new Date(now + 'T00:00:00Z');
    windowStart.setUTCDate(windowStart.getUTCDate() - (Number(state.extraFilters?.window) || 1) + 1);
    state.windowStart = windowStart.toISOString().slice(0, 10);
    state.windowEnd = now;
    const latestSeen = typeof getLatestSeenDate === 'function' ? getLatestSeenDate() : now;
    const seenWinDays = Math.max(1, Number(state.extraFilters?.seen_window) || 7);
    state.seenWindowEnd = latestSeen;
    state.seenWindowStart = shiftIsoDay(latestSeen, -seenWinDays + 1) || latestSeen;
    const { filtered } = computeSinglePassFacets(terms);
    state.filteredPapers = filtered;

    debugLog(`Filtered to ${state.filteredPapers.length} papers`);

    // 排序
    state.filteredPapers.sort((a, b) => {
        const dateA = sortTimestamp(a);
        const dateB = sortTimestamp(b);

        if (state.currentSort === 'date-desc') {
            // 预出版（暂未出版）论文的日期是预计出版日，排到日期排序的末尾
            if (a.is_early_access && !b.is_early_access) return 1;
            if (!a.is_early_access && b.is_early_access) return -1;
            return dateB - dateA;
        } else if (state.currentSort === 'date-asc') {
            if (a.is_early_access && !b.is_early_access) return 1;
            if (!a.is_early_access && b.is_early_access) return -1;
            return dateA - dateB;
        } else if (state.currentSort === 'importance-desc') {
            const scoreDiff = recommendationScore(b) - recommendationScore(a);
            if (scoreDiff !== 0) return scoreDiff;
            return dateB - dateA;
        } else if (state.currentSort === 'influence-desc') {
            const scoreDiff = influenceScore(b) - influenceScore(a);
            if (scoreDiff !== 0) return scoreDiff;
            const citationDiff = Number(b.citation_count || 0) - Number(a.citation_count || 0);
            if (citationDiff !== 0) return citationDiff;
            return dateB - dateA;
        }
        return 0;
    });

    // 更新按钮数量和显示
    updateStatusButtonCounts();
    updateLanguageButtonCounts();
    updatePDFButtonCounts();
    updateCategoryButtonCounts();
    updateTodayCount();
    updateMonthCard();
    updateRadarCard();
    updateQualityCard();
    renderExtraFilters();
    updateSummaryActionStates();
    if (dom.resultsCount) {
        const abstractInfo = state.searchTerm && state.dataLoadStatus === 'ready' && !state.abstractSearchLoading
            ? (typeof getUnloadedSearchAbstractInfo === 'function'
                ? getUnloadedSearchAbstractInfo()
                : { count: (typeof hasUnloadedSearchAbstracts === 'function' && hasUnloadedSearchAbstracts()) ? 1 : 0 })
            : null;
        if (state.dataLoadStatus === 'failed') {
            dom.resultsCount.textContent = '暂时无法统计论文';
        } else if (state.dataLoadStatus === 'loading' && state.monthProgress) {
            const { loaded, total } = state.monthProgress;
            const scopeLabel = state.currentSeenDate
                ? `${state.currentSeenDate} 收录窗口`
                : (state.extraFilters?.seen_window
                    ? `近 ${state.extraFilters.seen_window} 天收录`
                    : (state.extraFilters?.window ? `近 ${state.extraFilters.window} 天数据` : '全部月份'));
            dom.resultsCount.textContent =
                `加载${scopeLabel}中 (${loaded}/${total}) | 当前匹配 ${state.filteredPapers.length} 篇`;
        } else if (state.dataLoadStatus === 'loading' && !state.allPapersData.length) {
            dom.resultsCount.textContent = '加载中…';
        } else if (state.currentSeenDate) {
            dom.resultsCount.textContent = `${state.currentSeenDate} 新收录 ${state.filteredPapers.length} 篇论文`;
        } else if (state.extraFilters?.seen_window) {
            dom.resultsCount.textContent =
                `近 ${state.extraFilters.seen_window} 天新收录（${state.seenWindowStart} ~ ${state.seenWindowEnd}）共 ${state.filteredPapers.length} 篇论文`;
        } else if (state.currentDate) {
            const rows = state.allPapersData;
            const count = state.filteredPapers.length;
            const month = state.currentMonth;
            const emptyDay = !count && rows.length && !rows.some(paper => paper.published === state.currentDate && hasExactPublicationDay(paper));
            const context = emptyDay
                ? `（${month} 共收录 ${rows.length} 篇，仅标注到月的论文不计入单日统计）` : '';
            dom.resultsCount.textContent = `${state.currentDate} 发表 ${count} 篇论文${context}`;
        } else if (state.extraFilters?.window) {
            dom.resultsCount.textContent =
                `近 ${state.extraFilters.window} 天（${state.windowStart} ~ ${state.windowEnd}）共 ${state.filteredPapers.length} 篇论文`;
        } else {
            const qScope = typeof getActiveQualityScope === 'function' ? getActiveQualityScope() : null;
            const singleMonthDefault = !state.monthExplicit && state.currentMonth !== 'all' && state.loadedMonth !== 'frontier';
            if (singleMonthDefault && qScope && qScope.archiveCount !== null && qScope.archiveCount > state.filteredPapers.length && dom.resultsCount.innerHTML !== undefined) {
                const archive = qScope.hasAdditionalFilters ? '' : `（全库共 ${qScope.archiveCount} 篇）`;
                dom.resultsCount.innerHTML =
                    `当前月匹配 ${state.filteredPapers.length} 篇${archive} `
                    + `<button type="button" class="inline-scope-btn" data-expand-all-months="1">${expandQualityLabel(qScope)} →</button>`;
            } else if (state.searchTerm && state.monthExplicit && state.currentMonth !== 'all' && dom.resultsCount.innerHTML !== undefined) {
                dom.resultsCount.innerHTML =
                    `当前月份（${escapeHTML(state.currentMonth)}）匹配 ${state.filteredPapers.length} 篇 `
                    + `<button type="button" class="inline-scope-btn" data-expand-all-months="1">在全库中搜索 →</button>`;
            } else if (state.searchTerm && state.currentMonth === 'all' && state.dataLoadStatus === 'ready') {
                if (state.abstractSearchLoading && state.abstractSearchProgress) {
                    const { loaded, total } = state.abstractSearchProgress;
                    dom.resultsCount.textContent = `显示 ${state.filteredPapers.length} 篇论文（正在检索全文摘要 ${loaded}/${total}…）`;
                } else {
                    if (globalThis.window?.LITE_MONTHS_ENABLED && !state.failedMonths?.length && !abstractInfo?.count) {
                        const rep = state.lastAbstractSearchReport?.query === state.searchTerm ? state.lastAbstractSearchReport : null;
                        const added = rep ? rep.added ?? Math.max(0, state.filteredPapers.length - rep.beforeCount) : 0;
                        const suffix = rep?.auto
                            ? '（已自动包含摘要匹配）'
                            : (added > 0 ? `（含全文摘要新增 ${added} 篇，已包含全部匹配）` : '（已包含全部匹配）');
                        dom.resultsCount.textContent = `显示 ${state.filteredPapers.length} 篇论文${suffix}`;
                    } else {
                        dom.resultsCount.textContent = `显示 ${state.filteredPapers.length} 篇论文`;
                    }
                }
            } else {
                dom.resultsCount.textContent = `显示 ${state.filteredPapers.length} 篇论文`;
            }
        }
        if (abstractInfo && dom.resultsCount.innerHTML !== undefined) {
            const missing = state.failedMonths?.length || 0;
            const failed = abstractInfo.failedCount || 0;
            const report = state.lastAbstractSearchReport;
            const failedLabel = report?.query === state.searchTerm && report.failedCount === failed && report.total
                ? `${failed}/${report.total}` : String(failed);
            const issues = [missing && `${missing} 个月的论文加载失败`, failed && `${failedLabel} 个月摘要加载失败`].filter(Boolean);
            const warning = issues.length ? `（${issues.join('，')}，结果可能不完整）` : '';
            const sizeHint = abstractInfo.label ? `（${escapeHTML(abstractInfo.label)}）` : '';
            const retry = abstractInfo.count && (failed || state.currentMonth === 'all')
                ? ` <button type="button" class="inline-scope-btn" data-search-abstracts="1">${failed ? '重试摘要搜索' : '在全文摘要中继续搜索'}${sizeHint} →</button>` : '';
            if (warning || retry) dom.resultsCount.innerHTML += warning + retry;
        }
        const navSummaryEl = globalThis.document?.getElementById?.('navCollapsedSummary');
        if (navSummaryEl && dom.resultsCount) {
            navSummaryEl.textContent = dom.resultsCount.textContent || '';
        }
    }

    const galBar = globalThis.document?.getElementById?.('galleryOriginBar');
    if (state.gallerySearchOrigin && state.searchTerm !== state.gallerySearchOrigin.query) {
        state.gallerySearchOrigin = null;
    }
    if (galBar) {
        if (state.gallerySearchOrigin && state.searchTerm) {
            const countLabel = state.dataLoadStatus === 'loading' && !state.allPapersData.length
                ? '检索中…'
                : `${state.filteredPapers.length} 篇`;
            galBar.hidden = false;
            galBar.innerHTML =
                `<span class="gallery-origin-text">来自图鉴：<strong>${escapeHTML(state.gallerySearchOrigin.title)}</strong> | ${escapeHTML(countLabel)}</span>`
                + `<button type="button" class="gallery-origin-clear" data-clear-filter="q" aria-label="清除图鉴检索">${escapeHTML('×')}</button>`;
        } else {
            galBar.hidden = true;
            galBar.innerHTML = '';
        }
    }

    const synBar = globalThis.document?.getElementById?.('synonymHintBar');
    if (synBar) {
        const canSuggest = Boolean(state.searchTerm) && state.dataLoadStatus === 'ready' && state.filteredPapers.length < 5;
        const suggestions = canSuggest && typeof suggestEnglishSynonyms === 'function'
            ? suggestEnglishSynonyms(state.searchTerm)
            : [];
        if (suggestions.length) {
            synBar.hidden = false;
            synBar.innerHTML = `<span class="synonym-hint-label">中文匹配较少，试试英文同义词检索：</span>`
                + suggestions.map(en => `<button type="button" class="synonym-chip" data-synonym-query="${escapeAttribute(en)}">${escapeHTML(en)}</button>`).join('');
        } else {
            synBar.hidden = true;
            synBar.innerHTML = '';
        }
    }

    const locating = state.focusPaperId && state.dataLoadStatus === 'ready';
    let targetIdx = locating ? sharedPaperIndex(state.filteredPapers, state.focusPaperId) : -1;
    if (targetIdx >= 0) {
        // Keep the shared paper visible without mounting the entire archive.
        if (targetIdx >= state.initialBatchSize) {
            const [target] = state.filteredPapers.splice(targetIdx, 1);
            state.filteredPapers.unshift(target);
            targetIdx = 0;
        }
        rendered.length = 0;
    }
    const currentResults = new Set(state.filteredPapers);
    const canKeep = rendered.length && rendered.every(paper => currentResults.has(paper));
    const samePrefix = canKeep && rendered.every((paper, i) => paper === state.filteredPapers[i]);
    const reading = canKeep && dom.papersContainer?.getBoundingClientRect().top < 100;
    if (reading && !samePrefix) {
        const existing = new Set(rendered);
        state.filteredPapers = [...rendered, ...state.filteredPapers.filter(paper => !existing.has(paper))];
    }
    if (canKeep && !samePrefix && !reading) {
        reconcileRenderedPapers(rendered);
    } else if (!samePrefix && !reading) {
        state.loadedCount = 0;
        dom.papersContainer?.replaceChildren();
        state.observer?.disconnect();
        if (state.filteredPapers.length) {
            loadMorePapers();
        } else if (state.dataLoadStatus !== 'loading' || state.allPapersData.length) {
            renderEmptyResults();
        }
    } else {
        updateLoadTrigger();
    }

    if (locating) {
        if (targetIdx >= 0) {
            const id = String(state.filteredPapers[targetIdx].id);
            const card = Array.from(dom.papersContainer?.querySelectorAll?.('.paper-card') || [])
                .find(node => node.dataset.paperId === id);
            if (card) {
                card.classList.add('card-spotlight');
                const details = card.querySelector?.('.paper-abstract details');
                if (details) details.open = true;
                card.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
            }
            state.focusedCardIndex = targetIdx;
            state.focusPaperId = '';
        } else if (state.failedMonths?.length) {
            // Retry the same share link after the missing months have arrived.
            return;
        } else if (state.currentMonth !== 'all' && typeof loadMonthData === 'function') {
            state.monthExplicit = false;
            state.currentMonth = 'all';
            loadMonthData('all');
            return;
        } else {
            state.focusPaperId = '';
        }
    }

    // 将筛选状态保存到 URL hash（离散筛选操作写入历史栈，支持浏览器后退/前进）
    const pushNow = Boolean(state.pendingHistoryPush);
    state.pendingHistoryPush = false;
    saveStateToURL({ push: pushNow });
}

function hasActiveFilterConstraints() {
    const extra = state.extraFilters || {};
    return Boolean(
        state.monthExplicit
        || state.currentSeenDate
        || state.currentDate
        || state.searchTerm
        || state.currentStatus !== 'all'
        || state.currentPdf !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentCategory !== 'all'
        || state.currentSpecial
        || Object.values(extra).some(Boolean)
    );
}

function renderEmptyResults() {
    if (!dom.papersContainer) return;
    const empty = document.createElement('div');
    empty.className = 'no-results';
    const rows = state.allPapersData;
    const date = state.currentDate;
    const qScope = typeof getActiveQualityScope === 'function' ? getActiveQualityScope() : null;
    if (state.dataLoadStatus === 'failed') {
        empty.textContent = '论文数据加载失败，请使用上方的重试按钮。';
    } else if (isCalendarMonth(state.currentMonth) && !rows.length) {
        empty.textContent = '该月暂无收录论文';
    } else if (state.currentSeenDate) {
        empty.textContent = `该日期（${state.currentSeenDate}）暂无新收录记录（已自动排除历史回填论文）`;
        const clearBtn = document.createElement('button');
        clearBtn.type = 'button';
        clearBtn.className = 'filter-btn empty-clear-btn';
        clearBtn.dataset.clearFilter = 'seen';
        clearBtn.textContent = '恢复默认视图';
        empty.append?.(document.createElement('br'), clearBtn);
    } else if (date && rows.length && !rows.some(paper => paper.published === date && hasExactPublicationDay(paper))) {
        const month = state.currentMonth;
        empty.textContent = `该日期（${date}）暂无发表记录，所属月份 ${month} 共收录 ${rows.length} 篇（仅标注到月的论文不计入单日统计）`;
        const button = document.createElement('button');
        button.type = 'button';
        button.id = 'show-month-results';
        button.className = 'filter-btn';
        button.textContent = '按月查看';
        empty.append(document.createElement('br'), button);
    } else if ((Boolean(state.extraFilters?.window) || (!state.monthExplicit && state.currentMonth !== 'all')) && qScope && qScope.archiveCount > 0) {
        const scopeDesc = state.extraFilters?.window
            ? `近 ${state.extraFilters.window} 天窗口内`
            : `当前月份（${state.currentMonth}）`;
        empty.textContent = qScope.hasAdditionalFilters
            ? `${scopeDesc}暂无符合当前筛选条件的论文。`
            : `${scopeDesc}暂无匹配的「${qScope.label}」论文，全库共收录 ${qScope.archiveCount} 篇。`;
        const actionsWrap = document.createElement('div');
        actionsWrap.className = 'empty-actions-row';
        const allBtn = document.createElement('button');
        allBtn.type = 'button';
        allBtn.className = 'filter-btn active';
        allBtn.dataset.expandAllMonths = '1';
        allBtn.textContent = expandQualityLabel(qScope);
        const clearBtn = document.createElement('button');
        clearBtn.type = 'button';
        clearBtn.className = 'filter-btn';
        clearBtn.dataset.clearFilter = 'all';
        clearBtn.textContent = '清空全部筛选';
        actionsWrap.append?.(allBtn, clearBtn);
        empty.append?.(actionsWrap);
    } else {
        empty.textContent = '没有匹配的论文，可尝试放宽筛选条件。';
        if (hasActiveFilterConstraints()) {
            const clearBtn = document.createElement('button');
            clearBtn.type = 'button';
            clearBtn.className = 'filter-btn empty-clear-btn';
            clearBtn.dataset.clearFilter = 'all';
            clearBtn.textContent = '清空全部筛选';
            empty.append?.(document.createElement('br'), clearBtn);
        }
    }
    dom.papersContainer.appendChild(empty);
}

// ===== 懒加载 =====

function paperElement(paper) {
    const temp = document.createElement('div');
    temp.innerHTML = createPaperHTML(paper);
    return temp.firstElementChild;
}

function hydrateOpenLazyAbstracts(root) {
    if (typeof ensureMonthAbstracts !== 'function' || !root?.querySelectorAll) return;
    const monthHeadOnly = new Map();
    root.querySelectorAll('.paper-abstract details[open] p[data-lazy-abstract]').forEach(pEl => {
        const m = pEl.getAttribute('data-paper-month');
        if (!m) return;
        const isHead = pEl.getAttribute?.('data-abs-head') === '1';
        monthHeadOnly.set(m, (monthHeadOnly.get(m) ?? true) && isHead);
    });
    monthHeadOnly.forEach((preferHead, m) => ensureMonthAbstracts(m, undefined, { preferHead }));
}

/** Reorder the visible prefix without discarding cards that still belong to it. */
function reconcileRenderedPapers(previous) {
    const container = dom.papersContainer;
    const nodes = Array.from(container.querySelectorAll('.paper-card'));
    const visible = state.filteredPapers.slice(0, state.loadedCount);
    const byPaper = new Map(previous.map((paper, i) => [paper, nodes[i]]));
    const keep = new Set(visible);
    previous.forEach((paper, i) => {
        if (!keep.has(paper)) nodes[i]?.remove();
    });
    visible.forEach((paper, i) => {
        const node = byPaper.get(paper) || paperElement(paper);
        const position = container.children[i] || null;
        if (node !== position) container.insertBefore(node, position);
    });
    state.loadedCount = visible.length;
    if (typeof renderMathInCards === 'function') renderMathInCards(container);
    hydrateOpenLazyAbstracts(container);
    updateLoadTrigger();
}

function loadMorePapers() {
    if (state.isLoading || state.loadedCount >= state.filteredPapers.length) {
        debugLog('Skip loading:', { isLoading: state.isLoading, loadedCount: state.loadedCount, total: state.filteredPapers.length });
        return;
    }

    state.isLoading = true;
    const batchSize = state.loadedCount === 0 ? state.initialBatchSize : state.subsequentBatchSize;
    const endIndex = Math.min(state.loadedCount + batchSize, state.filteredPapers.length);
    const fragment = document.createDocumentFragment();

    for (let i = state.loadedCount; i < endIndex; i++) {
        fragment.appendChild(paperElement(state.filteredPapers[i]));
    }

    // 移除旧加载指示器
    const oldIndicator = document.getElementById('loading-indicator');
    if (oldIndicator) {
        oldIndicator.remove();
    }

    dom.papersContainer.appendChild(fragment);
    state.loadedCount = endIndex;
    state.isLoading = false;
    if (typeof renderMathInCards === 'function') renderMathInCards(dom.papersContainer);
    hydrateOpenLazyAbstracts(dom.papersContainer);

    updateLoadTrigger();
}

function updateLoadTrigger() {
    if (state.loadedCount < state.filteredPapers.length) {
        setupLoadTrigger();
    } else {
        document.getElementById('loading-indicator')?.remove();
        state.observer?.disconnect();
    }
}

function setupLoadTrigger() {
    let indicator = document.getElementById('loading-indicator');
    if (!indicator) {
        indicator = document.createElement('div');
        indicator.id = 'loading-indicator';
        indicator.className = 'loading-indicator';
        indicator.style.height = '100px';
        indicator.style.margin = '20px 0';
        indicator.style.textAlign = 'center';
        indicator.style.color = '#666';
        indicator.textContent = '加载更多...';
        dom.papersContainer.appendChild(indicator);
    }

    if (state.observer) {
        state.observer.disconnect();
    }

    state.observer = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                loadMorePapers();
            }
        });
    }, { rootMargin: '200px' });

    state.observer.observe(indicator);
}

// === data-loader.js ===
/**
 * 数据加载与缓存 — 月份索引、月度 JSON 加载
 */







let activeLoad;
let navigationSequence = 0;
let activeAbstractSearch = null;
let preloadAbortController = null;
let preloadTargetKey = '';
let lastForegroundActivityAt = 0;
let activeForegroundAbsCount = 0;
const inflightLite = new Map();
const inflightAbs = new Map();
const inflightAbsHead = new Map();
let inflightLiteBundle = null;
let inflightAbsBundle = null;
let inflightIdAliases = null;
let idAliasesLoaded = false;
let liteBundleLoaded = false;
let absBundleLoaded = false;
const absLoadedMonths = new Set();
const absHeadLoadedMonths = new Set();
const absMapCache = new Map();
const absHeadMapCache = new Map();
const absFailedMonths = new Set();

function markForegroundActivity(keepKey = '') {
    lastForegroundActivityAt = Date.now();
    if (preloadAbortController) {
        const normalizedKeep = keepKey
            ? ((keepKey.includes(':') || keepKey === 'frontier') ? keepKey : `lite:${keepKey}`)
            : '';
        if (normalizedKeep && preloadTargetKey === normalizedKeep) {
            return;
        }
        try {
            preloadAbortController.abort();
        } catch (_) {}
        preloadAbortController = null;
        preloadTargetKey = '';
    }
}

function hydrateRowsFromAbsMap(rows, absMap) {
    if (!Array.isArray(rows) || !absMap || typeof absMap !== 'object') return false;
    let updated = false;
    for (const paper of rows) {
        const pid = String(paper?.id || '');
        if (pid && absMap[pid] && !paper.abstract) {
            paper.abstract = absMap[pid];
            if (typeof ensureSearchBuffers === 'function') ensureSearchBuffers(paper);
            updated = true;
        }
    }
    return updated;
}

// A well-formed JSON array can still be an incomplete month. Check before
// persisting it or letting publish() discard selections missing from the data.
function isCompleteLiteMonth(month, rows) {
    if (!Array.isArray(rows)) return false;
    const entry = state.monthsIndex?.find(item => item.month === month);
    if (Number.isInteger(entry?.count) && rows.length !== entry.count) return false;
    const seen = new Set();
    for (const row of rows) {
        const id = String(row?.id || '').trim();
        if (!id || seen.has(id) || row.month !== month) return false;
        seen.add(id);
    }
    return true;
}

function saveLiteMonthRows(month, rows) {
    if (!Array.isArray(rows)) return rows;
    const cachedAbs = absMapCache.get(month);
    if (cachedAbs && !isCompleteAbstractMap(month, cachedAbs, rows)) {
        // The bundle may have arrived before the lite rows were available for validation.
        absMapCache.delete(month);
        absLoadedMonths.delete(month);
    } else if (cachedAbs) {
        hydrateRowsFromAbsMap(rows, cachedAbs);
    }
    const cachedHead = absHeadMapCache.get(month);
    if (cachedHead && !isCompleteHeadMap(month, cachedHead, rows)) {
        absHeadMapCache.delete(month);
        absHeadLoadedMonths.delete(month);
    } else if (cachedHead) {
        hydrateRowsFromAbsMap(rows, cachedHead);
    }
    if (typeof ensureSearchBuffers === 'function') rows.forEach(p => ensureSearchBuffers(p));
    state.monthsCache[month] = rows;
    return rows;
}

function hydrateLazyAbstractNodes(month, absMap, { partial = false } = {}) {
    if (!month || !globalThis.document?.querySelectorAll) return;
    const query = state.searchTerm || '';
    const map = absMap && typeof absMap === 'object' ? absMap : {};
    globalThis.document.querySelectorAll('p[data-lazy-abstract]').forEach(el => {
        if (el.getAttribute?.('data-paper-month') !== month) return;
        const pid = el.getAttribute('data-lazy-abstract');
        const raw = pid ? map[pid] : '';
        if (raw) {
            const cleaned = typeof cleanScholarlyText === 'function' ? cleanScholarlyText(raw) : raw;
            el.lang = abstractLanguage(cleaned);
            el.innerHTML = typeof highlightSearch === 'function' ? highlightSearch(cleaned, query) : cleaned;
            el.removeAttribute('data-lazy-abstract');
            el.removeAttribute?.('data-abstract-error');
            if (el.closest?.('details')?.open && typeof renderMathInNode === 'function') {
                renderMathInNode(el);
            }
        } else if (!partial) {
            el.textContent = '出版商未开放该文献的公开摘要元数据，请点击下方 DOI 或来源链接查阅原文。';
            el.removeAttribute('data-lazy-abstract');
            el.removeAttribute?.('data-abstract-error');
        }
    });
}

function hasOpenLazyNodesForMonth(month) {
    if (!month || !globalThis.document?.querySelectorAll) return false;
    let remaining = false;
    globalThis.document.querySelectorAll('p[data-lazy-abstract]').forEach(el => {
        if (!remaining && el.getAttribute?.('data-paper-month') === month && el.closest?.('details')?.open) {
            remaining = true;
        }
    });
    return remaining;
}

function markLazyAbstractNodesFailed(month) {
    if (!month || !globalThis.document?.querySelectorAll) return;
    const safeMonth = typeof escapeAttribute === 'function' ? escapeAttribute(month) : String(month).replace(/"/g, '&quot;');
    globalThis.document.querySelectorAll('p[data-lazy-abstract]').forEach(el => {
        if (el.getAttribute?.('data-paper-month') !== month) return;
        el.setAttribute?.('data-abstract-error', '1');
        el.innerHTML = `摘要加载超时或网络异常 <button type="button" class="inline-scope-btn" data-retry-abstract-month="${safeMonth}">点击重试</button>`;
    });
}

function getSmallBundleMonthSet() {
    const months = globalThis.window?.SMALL_MONTHS_BUNDLE?.months;
    return Array.isArray(months) && months.length ? new Set(months) : null;
}

function getMonthsIndexMap() {
    if (!Array.isArray(state.monthsIndex)) return null;
    return new Map(state.monthsIndex.map(e => [e.month, e]));
}

function hasMonthAbstractFailed(month) {
    return absFailedMonths.has(month);
}

function resetAbstractLoaderState() {
    if (preloadAbortController) {
        try {
            preloadAbortController.abort();
        } catch (_) {}
        preloadAbortController = null;
        preloadTargetKey = '';
    }
    inflightLite.clear();
    inflightAbs.clear();
    inflightAbsHead.clear();
    inflightLiteBundle = null;
    inflightAbsBundle = null;
    inflightIdAliases = null;
    idAliasesLoaded = false;
    liteBundleLoaded = false;
    absBundleLoaded = false;
    absLoadedMonths.clear();
    absHeadLoadedMonths.clear();
    absMapCache.clear();
    absHeadMapCache.clear();
    absFailedMonths.clear();
    activeForegroundAbsCount = 0;
}

function cancelAbstractSearch() {
    if (activeAbstractSearch) {
        activeAbstractSearch.abort();
        activeAbstractSearch = null;
    }
    state.abstractSearchLoading = false;
    state.abstractSearchProgress = null;
}

function useLiteMonths() {
    return Boolean(globalThis.window?.LITE_MONTHS_ENABLED);
}

function awaitWithSignal(promise, signal) {
    if (!signal) return promise;
    if (signal.aborted) return Promise.reject(signal.reason);
    return new Promise((resolve, reject) => {
        const onAbort = () => reject(signal.reason);
        signal.addEventListener('abort', onAbort, { once: true });
        promise.then(
            val => { signal.removeEventListener('abort', onAbort); resolve(val); },
            err => { signal.removeEventListener('abort', onAbort); reject(err); },
        );
    });
}

function awaitWithTimeout(promise, timeoutMs, signal, onTimeout) {
    const guarded = awaitWithSignal(promise, signal);
    if (!timeoutMs || timeoutMs <= 0) return guarded;
    return new Promise((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
            if (settled) return;
            settled = true;
            try { if (typeof onTimeout === 'function') onTimeout(); } catch (_) {}
            reject(new Error('Prefetch timeout'));
        }, timeoutMs);
        guarded.then(
            val => { if (!settled) { settled = true; clearTimeout(timer); resolve(val); } },
            err => { if (!settled) { settled = true; clearTimeout(timer); reject(err); } },
        );
    });
}

const DATA_CACHE_NAME = 'dailypaper-data-v1';
// Cache Storage is optional. Never let a blocked storage backend hold up the network.
const CACHE_TIMEOUT_MS = 350;
const cacheOperation = promise => awaitWithTimeout(promise, CACHE_TIMEOUT_MS);

function isValidPayload(rows, allowObject) {
    if (!allowObject) return Array.isArray(rows);
    return Boolean(rows && typeof rows === 'object' && !Array.isArray(rows));
}

function canonicalCacheUrl(url) {
    try {
        const base = globalThis.window?.location?.href || 'https://example.org/';
        return new URL(String(url), base).href;
    } catch (_) {
        return String(url);
    }
}

function cachePathname(url) {
    try {
        const base = globalThis.window?.location?.href || 'https://example.org/';
        return new URL(String(url), base).pathname;
    } catch (_) {
        return String(url).split('?')[0];
    }
}

async function deletePersistentDataCache(url) {
    if (!String(url).includes('?v=')) return;
    try {
        if (!globalThis.caches?.open) return;
        const cache = await cacheOperation(globalThis.caches.open(DATA_CACHE_NAME));
        await cacheOperation(cache.delete(canonicalCacheUrl(url)));
    } catch (_) {}
}

async function readPersistentDataCache(url, allowObject, validate) {
    if (!String(url).includes('?v=')) return null;
    let match;
    try {
        if (!globalThis.caches?.open) return null;
        const cache = await cacheOperation(globalThis.caches.open(DATA_CACHE_NAME));
        match = await cacheOperation(cache.match(canonicalCacheUrl(url)));
        if (!match) return null;
        const rows = await cacheOperation(match.json());
        if (isValidPayload(rows, allowObject) && (!validate || validate(rows))) return rows;
    } catch (_) {
        if (!match) return null;
    }
    await deletePersistentDataCache(url);
    return null;
}

async function writePersistentDataCache(url, response) {
    if (!String(url).includes('?v=') || typeof response?.clone !== 'function') return;
    try {
        if (!globalThis.caches?.open) return;
        const cloned = response.clone();
        const cache = await cacheOperation(globalThis.caches.open(DATA_CACHE_NAME));
        const fullUrl = canonicalCacheUrl(url);
        await cache.put(fullUrl, cloned);
        const targetPath = cachePathname(fullUrl);
        if (typeof cache.keys === 'function') {
            const keys = await cache.keys();
            for (const req of keys) {
                const reqFull = canonicalCacheUrl(req?.url || req);
                if (reqFull !== fullUrl && cachePathname(reqFull) === targetPath) {
                    await cache.delete(req);
                }
            }
        }
    } catch (_) {}
}

async function fetchJSON(url, { signal, allowObject = false, priority = '', bypassCache = false, validate } = {}) {
    if (!bypassCache) {
        const cached = await readPersistentDataCache(url, allowObject, validate);
        if (signal?.aborted) throw signal.reason;
        if (cached !== null) return cached;
    }
    const backoff = [0, 600, 1800];
    const headerTimeouts = [15000, 20000, 25000];
    const bodyTimeout = 45000;
    for (const [attempt, delay] of backoff.entries()) {
        if (signal?.aborted) throw signal.reason;
        if (delay) {
            await new Promise((resolve, reject) => {
                const onAbort = () => {
                    clearTimeout(timer);
                    reject(signal.reason);
                };
                const timer = setTimeout(() => {
                    signal?.removeEventListener('abort', onAbort);
                    resolve();
                }, delay);
                signal?.addEventListener('abort', onAbort, { once: true });
            });
        }
        if (signal?.aborted) throw signal.reason;

        const controller = new AbortController();
        const onAbort = () => controller.abort(signal.reason);
        signal?.addEventListener('abort', onAbort, { once: true });
        let timer = setTimeout(() => controller.abort(), headerTimeouts[attempt] || 25000);
        try {
            const fetchOpts = {
                cache: (bypassCache || attempt >= 2) ? 'reload' : 'default',
                signal: controller.signal,
            };
            if (priority === 'high' || priority === 'low') {
                fetchOpts.priority = priority;
            }
            const response = await fetch(url, fetchOpts);
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            clearTimeout(timer);
            timer = setTimeout(() => controller.abort(), bodyTimeout);
            const cacheCopy = typeof response.clone === 'function' ? response.clone() : null;
            const rows = await response.json();
            if (!isValidPayload(rows, allowObject) || (validate && !validate(rows))) {
                throw new Error(allowObject ? 'Unexpected JSON object' : 'Unexpected JSON format');
            }
            if (cacheCopy) writePersistentDataCache(url, cacheCopy);
            return rows;
        } catch (error) {
            if (signal?.aborted || attempt === backoff.length - 1) throw error;
        } finally {
            clearTimeout(timer);
            signal?.removeEventListener('abort', onAbort);
        }
    }
}

async function runPool(items, concurrency, worker, signal) {
    if (!Array.isArray(items) || !items.length) return;
    const queue = [...items];
    const width = Math.max(1, Math.min(concurrency || 4, queue.length));
    const runners = Array.from({ length: width }, async () => {
        while (queue.length) {
            if (signal?.aborted) return;
            const next = queue.shift();
            await worker(next, item => queue.push(item));
        }
    });
    await Promise.all(runners);
}

function preloadLiteMonth(month, signal) {
    if (state.monthsCache[month]) return Promise.resolve(state.monthsCache[month]);
    if (inflightLite.has(month)) return inflightLite.get(month);
    const req = fetchJSON(dataURL(`data/lite/${month}.json`), {
        signal, priority: 'low', validate: rows => isCompleteLiteMonth(month, rows),
    }).then(rows => {
        if (inflightLite.get(month) === req) inflightLite.delete(month);
        return saveLiteMonthRows(month, rows);
    }).catch(err => {
        if (inflightLite.get(month) === req) inflightLite.delete(month);
        throw err;
    });
    inflightLite.set(month, req);
    return req;
}

async function fetchMonth(month, signal, priority = 'high') {
    if (state.monthsCache[month]) return;
    if (useLiteMonths()) {
        const relUrl = dataURL(`data/lite/${month}.json`);
        const pref = globalThis.window?.__INITIAL_LITE_PREFETCH__;
        if (pref && pref.month === month && pref.url === relUrl && pref.promise) {
            globalThis.window.__INITIAL_LITE_PREFETCH__ = null;
            const timeouts = globalThis.window?.__PREFETCH_TIMEOUTS__ || {};
            const headerMs = Number.isFinite(timeouts.headerMs) ? timeouts.headerMs : 15000;
            const bodyMs = Number.isFinite(timeouts.bodyMs) ? timeouts.bodyMs : 45000;
            const abortPrefetch = () => {
                try { if (typeof pref.abort === 'function') pref.abort(); } catch (_) {}
            };
            let fromCache = false;
            try {
                const prefVal = await awaitWithTimeout(pref.promise, headerMs, signal, abortPrefetch);
                const resp = prefVal && typeof prefVal === 'object' && 'resp' in prefVal ? prefVal.resp : prefVal;
                fromCache = Boolean(prefVal && typeof prefVal === 'object' && prefVal.fromCache);
                if (resp && resp.ok) {
                    const cacheCopy = !fromCache && typeof resp.clone === 'function' ? resp.clone() : null;
                    const rows = await awaitWithTimeout(resp.json(), fromCache ? CACHE_TIMEOUT_MS : bodyMs, signal, abortPrefetch);
                    if (isCompleteLiteMonth(month, rows) && !signal?.aborted) {
                        if (cacheCopy) writePersistentDataCache(relUrl, cacheCopy);
                        saveLiteMonthRows(month, rows);
                        return;
                    }
                    if (fromCache) await deletePersistentDataCache(relUrl);
                }
            } catch (err) {
                if (signal?.aborted) throw err;
                abortPrefetch();
                if (fromCache) await deletePersistentDataCache(relUrl);
            }
        }
        if (inflightLite.has(month)) {
            try {
                await awaitWithSignal(inflightLite.get(month), signal);
                if (state.monthsCache[month]) return;
            } catch (err) {
                if (signal?.aborted) throw err;
            }
        }
        const req = fetchJSON(relUrl, {
            signal, priority, validate: rows => isCompleteLiteMonth(month, rows),
        }).then(rows => {
            if (inflightLite.get(month) === req) inflightLite.delete(month);
            if (!signal?.aborted) {
                saveLiteMonthRows(month, rows);
            }
            return rows;
        }).catch(err => {
            if (inflightLite.get(month) === req) inflightLite.delete(month);
            throw err;
        });
        inflightLite.set(month, req);
        await req;
        return;
    }
    const rows = await fetchJSON(dataURL(`data/${month}.json`), { signal, priority });
    if (!signal?.aborted) {
        saveLiteMonthRows(month, rows);
    }
}

async function fetchSmallLiteBundle(signal) {
    if (liteBundleLoaded) return true;
    if (!inflightLiteBundle) {
        const req = fetchJSON(dataURL('data/lite-bundle.json'), { allowObject: true }).then(bundle => {
            if (inflightLiteBundle === req) inflightLiteBundle = null;
            for (const [m, rows] of Object.entries(bundle || {})) {
                if (!state.monthsCache[m] && isCompleteLiteMonth(m, rows)) {
                    saveLiteMonthRows(m, rows);
                }
            }
            liteBundleLoaded = true;
            return true;
        }).catch(() => {
            if (inflightLiteBundle === req) inflightLiteBundle = null;
            return false;
        });
        inflightLiteBundle = req;
    }
    return awaitWithSignal(inflightLiteBundle, signal).catch(() => false);
}

function applyMonthHeadAbstractMap(month, headMap) {
    const frontierForMonth = (state.frontierCache || []).filter(
        p => (p.month ? p.month === month : String(p.published || '').startsWith(month))
    );
    absHeadMapCache.set(month, headMap || {});
    absHeadLoadedMonths.add(month);
    const uMonth = hydrateRowsFromAbsMap(state.monthsCache[month], headMap);
    const uFrontier = hydrateRowsFromAbsMap(frontierForMonth, headMap);
    hydrateLazyAbstractNodes(month, headMap, { partial: true });
    return uMonth || uFrontier;
}

function applyMonthAbstractMap(month, absMap) {
    const frontierForMonth = (state.frontierCache || []).filter(
        p => (p.month ? p.month === month : String(p.published || '').startsWith(month))
    );
    absFailedMonths.delete(month);
    absMapCache.set(month, absMap || {});
    absLoadedMonths.add(month);
    const uMonth = hydrateRowsFromAbsMap(state.monthsCache[month], absMap);
    const uFrontier = hydrateRowsFromAbsMap(frontierForMonth, absMap);
    hydrateLazyAbstractNodes(month, absMap);
    return uMonth || uFrontier;
}

async function ensureMonthHeadAbstracts(month, signal, { priority = 'high', bypassCache = false } = {}) {
    if (!useLiteMonths() || !month || month === 'all' || month === 'frontier') return false;
    if (absLoadedMonths.has(month)) {
        const cachedAbs = absMapCache.get(month) || {};
        hydrateRowsFromAbsMap(state.monthsCache[month], cachedAbs);
        hydrateLazyAbstractNodes(month, cachedAbs);
        return true;
    }
    if (!bypassCache && absHeadLoadedMonths.has(month)) {
        const cachedHead = absHeadMapCache.get(month) || {};
        applyMonthHeadAbstractMap(month, cachedHead);
        return true;
    }
    const idxEntry = getMonthsIndexMap()?.get(month);
    if (idxEntry && !idxEntry.abs_head_hash) return false;
    if (!idxEntry && !globalThis.document?.querySelector?.(`p[data-lazy-abstract][data-paper-month="${month}"][data-abs-head="1"]`)) {
        return false;
    }
    if (inflightAbsHead.has(month)) {
        const ok = await awaitWithSignal(inflightAbsHead.get(month), signal).catch(() => false);
        if (!signal?.aborted && absHeadLoadedMonths.has(month)) {
            hydrateLazyAbstractNodes(month, absHeadMapCache.get(month) || {}, { partial: true });
        }
        return ok;
    }
    const req = fetchJSON(dataURL(`data/abs-head/${month}.json`), {
        allowObject: true,
        validate: map => isCompleteHeadMap(month, map),
        signal,
        priority,
        bypassCache,
    }).then(headMap => {
        if (inflightAbsHead.get(month) === req) inflightAbsHead.delete(month);
        if (signal?.aborted) return false;
        applyMonthHeadAbstractMap(month, headMap);
        return true;
    }).catch(() => {
        if (inflightAbsHead.get(month) === req) inflightAbsHead.delete(month);
        return false;
    });
    if (!signal) inflightAbsHead.set(month, req);
    return req;
}

function hasValidAbstracts(map) {
    return isValidPayload(map, true) && Object.values(map).every(text => typeof text === 'string' && text.trim());
}

function isCompleteHeadMap(month, map, rows = state.monthsCache?.[month]) {
    if (!hasValidAbstracts(map) || !Object.keys(map).length) return false;
    return !rows || rows.every(p => !p.abs_head || Object.hasOwn(map, p.id));
}

function isCompleteAbstractMap(month, map, rows = state.monthsCache?.[month]) {
    if (!hasValidAbstracts(map)) return false;
    if (getMonthsIndexMap()?.get(month)?.abs_bytes > 0 && !Object.keys(map).length) return false;
    const covered = p => !p.has_abstract || (typeof map[p.id] === 'string' && map[p.id].trim().length > 0);
    if (rows && !rows.every(covered)) return false;
    return (state.frontierCache || []).every(p =>
        (p.month || String(p.published || '').slice(0, 7)) !== month || covered(p)
    );
}

async function fetchSmallAbsBundle(signal) {
    if (absBundleLoaded) return true;
    if (!inflightAbsBundle) {
        const req = fetchJSON(dataURL('data/abs-bundle.json'), { allowObject: true }).then(bundle => {
            if (inflightAbsBundle === req) inflightAbsBundle = null;
            for (const [m, absMap] of Object.entries(bundle || {})) {
                if (isCompleteAbstractMap(m, absMap)) {
                    applyMonthAbstractMap(m, absMap);
                }
            }
            absBundleLoaded = true;
            return true;
        }).catch(() => {
            if (inflightAbsBundle === req) inflightAbsBundle = null;
            return false;
        });
        inflightAbsBundle = req;
    }
    return awaitWithSignal(inflightAbsBundle, signal).catch(() => false);
}

/**
 * 按需加载指定月份的摘要字典并就地回填缓存与已展开卡片
 */
async function ensureMonthAbstracts(month, signal, { preferHead = false, bypassCache = false, priority = '' } = {}) {
    if (!useLiteMonths() || !month || month === 'all' || month === 'frontier') return false;
    const isForeground = !signal && priority !== 'low';
    if (isForeground) {
        markForegroundActivity();
        activeForegroundAbsCount += 1;
    }
    try {
        if (bypassCache) {
            absLoadedMonths.delete(month);
            absFailedMonths.delete(month);
            absMapCache.delete(month);
            if (preferHead) {
                absHeadLoadedMonths.delete(month);
                absHeadMapCache.delete(month);
            }
        }
        const frontierForMonth = () => (state.frontierCache || []).filter(
            p => (p.month ? p.month === month : String(p.published || '').startsWith(month))
        );
        if (absLoadedMonths.has(month)) {
            const cachedAbs = absMapCache.get(month) || {};
            const u1 = hydrateRowsFromAbsMap(state.monthsCache[month], cachedAbs);
            const u2 = hydrateRowsFromAbsMap(frontierForMonth(), cachedAbs);
            hydrateLazyAbstractNodes(month, cachedAbs);
            return u1 || u2;
        }
        const monthRows = state.monthsCache[month];
        if (Array.isArray(monthRows) && !monthRows.some(p => p.has_abstract && !p.abstract)) {
            let map = absMapCache.get(month);
            if (!map) {
                map = {};
                for (const p of monthRows) {
                    const pid = String(p?.id || '');
                    if (pid && p.abstract) map[pid] = p.abstract;
                }
                absMapCache.set(month, map);
            }
            absFailedMonths.delete(month);
            absLoadedMonths.add(month);
            hydrateLazyAbstractNodes(month, map);
            return false;
        }
        if (preferHead) {
            const headOk = await ensureMonthHeadAbstracts(month, signal, {
                priority: priority || 'high',
                bypassCache,
            });
            if (signal?.aborted) return false;
            if (headOk && !hasOpenLazyNodesForMonth(month)) {
                return true;
            }
        }
        if (!bypassCache && inflightAbs.has(month)) {
            const res = await awaitWithSignal(inflightAbs.get(month), signal).catch(() => false);
            if (!signal?.aborted && absLoadedMonths.has(month)) {
                hydrateLazyAbstractNodes(month, absMapCache.get(month) || {});
            }
            return res;
        }
        const effectivePriority = priority || (signal ? '' : 'high');
        const req = fetchJSON(dataURL(`data/abs/${month}.json`), {
            validate: map => isCompleteAbstractMap(month, map),
            allowObject: true,
            signal,
            priority: effectivePriority,
            bypassCache,
        }).then(absMap => {
            if (inflightAbs.get(month) === req) inflightAbs.delete(month);
            if (signal?.aborted) return false;
            return applyMonthAbstractMap(month, absMap);
        }).catch(() => {
            if (inflightAbs.get(month) === req) inflightAbs.delete(month);
            if (!signal?.aborted) {
                absFailedMonths.add(month);
                markLazyAbstractNodesFailed(month);
            }
            return false;
        });
        if (!signal) inflightAbs.set(month, req);
        return await req;
    } finally {
        if (isForeground) {
            activeForegroundAbsCount = Math.max(0, activeForegroundAbsCount - 1);
            lastForegroundActivityAt = Date.now();
        }
    }
}

function getPendingAbstractMonths() {
    if (!useLiteMonths()) return [];
    const idxByMonth = getMonthsIndexMap();
    const hasMissingAbs = m => {
        if (absLoadedMonths.has(m)) return false;
        const entry = idxByMonth?.get(m);
        if (entry && entry.abs_bytes === 0) {
            absMapCache.set(m, {});
            absLoadedMonths.add(m);
            return false;
        }
        const rows = state.monthsCache?.[m];
        if (!Array.isArray(rows) || !rows.length) return false;
        return rows.some(p => p.has_abstract !== false && !p.abstract);
    };
    if (state.currentMonth && state.currentMonth !== 'all') {
        return hasMissingAbs(state.currentMonth) ? [state.currentMonth] : [];
    }
    // Other months can remain cached after leaving an all-library search.
    const scoped = state.extraFilters?.window || state.extraFilters?.seen_window || state.currentSeenDate;
    const months = scoped
        ? [...new Set(state.allPapersData.map(p => p.month).filter(Boolean))]
        : Object.keys(state.monthsCache || {});
    return months.filter(hasMissingAbs).sort((a, b) => b.localeCompare(a));
}

function getUnloadedSearchAbstractInfo() {
    const months = getPendingAbstractMonths();
    if (!months.length) return { count: 0, bytes: 0, label: '' };
    const idxByMonth = getMonthsIndexMap();
    let totalBytes = 0;
    for (const m of months) {
        const entry = idxByMonth?.get(m);
        if (entry && typeof entry.abs_bytes === 'number') {
            totalBytes += entry.abs_bytes;
        } else {
            totalBytes += (state.monthsCache?.[m]?.length || 0) * 430;
        }
    }
    if (totalBytes <= 0) return { count: 0, bytes: 0, label: '' };
    const label = totalBytes >= 1024 * 1024
        ? `约 ${(totalBytes / 1048576).toFixed(1)} MB`
        : `约 ${Math.max(1, Math.round(totalBytes / 1024))} KB`;
    return { count: months.length, bytes: totalBytes, label, failedCount: months.filter(hasMonthAbstractFailed).length };
}

function hasUnloadedSearchAbstracts() {
    return getUnloadedSearchAbstractInfo().count > 0;
}

async function ensureLoadedAbstractsForSearch(expectedQuery, { auto = false } = {}) {
    if (!useLiteMonths() || !expectedQuery) return;
    const targetMonths = getPendingAbstractMonths();
    if (!targetMonths.length) return;

    markForegroundActivity();
    cancelAbstractSearch();
    const controller = new AbortController();
    activeAbstractSearch = controller;
    const { signal } = controller;
    const beforeCount = state.filteredPapers?.length || 0;
    const trackProgress = targetMonths.length > 1;
    let doneCount = 0;
    let lastRefreshAt = Date.now();
    if (trackProgress) {
        state.abstractSearchLoading = true;
        state.abstractSearchProgress = { loaded: 0, total: targetMonths.length };
        if (dom.resultsCount) {
            dom.resultsCount.textContent = `显示 ${beforeCount} 篇论文（正在检索全文摘要 0/${targetMonths.length}…）`;
        }
    }
    const advanceProgress = (step, anyUpdated) => {
        if (signal.aborted || state.searchTerm !== expectedQuery) return;
        doneCount = Math.min(targetMonths.length, doneCount + step);
        if (trackProgress) {
            state.abstractSearchProgress = { loaded: doneCount, total: targetMonths.length };
        }
        const now = Date.now();
        if (anyUpdated && now - lastRefreshAt >= 500) {
            lastRefreshAt = now;
            filterAndSortPapers({ preserve: true });
        } else if (trackProgress && dom.resultsCount) {
            dom.resultsCount.textContent = `显示 ${state.filteredPapers?.length ?? beforeCount} 篇论文（正在检索全文摘要 ${doneCount}/${targetMonths.length}…）`;
        }
    };
    try {
        const bundleSet = getSmallBundleMonthSet();
        const bundleMonths = bundleSet ? targetMonths.filter(m => bundleSet.has(m)) : [];
        let regularMonths = bundleSet ? targetMonths.filter(m => !bundleSet.has(m)) : [...targetMonths];
        const useBundle = bundleMonths.length >= 2;
        if (!useBundle && bundleMonths.length) {
            regularMonths = [...regularMonths, ...bundleMonths];
        }

        const workItems = useBundle ? ['__ABS_BUNDLE__', ...regularMonths] : regularMonths;
        await runPool(workItems, 4, async (item, enqueue) => {
            if (item === '__ABS_BUNDLE__') {
                const ok = await fetchSmallAbsBundle(signal);
                if (signal.aborted || state.searchTerm !== expectedQuery) return;
                if (ok) {
                    const loadedFromBundle = bundleMonths.filter(m => absLoadedMonths.has(m));
                    const remaining = bundleMonths.filter(m => !absLoadedMonths.has(m));
                    if (loadedFromBundle.length) advanceProgress(loadedFromBundle.length, true);
                    remaining.forEach(m => enqueue(m));
                } else {
                    bundleMonths.forEach(m => enqueue(m));
                }
                return;
            }
            const updated = await ensureMonthAbstracts(item, signal, { bypassCache: absFailedMonths.has(item) });
            advanceProgress(1, updated);
        }, signal);
    } finally {
        if (activeAbstractSearch === controller) {
            activeAbstractSearch = null;
            state.abstractSearchLoading = false;
            state.abstractSearchProgress = null;
            if (!signal.aborted && state.searchTerm === expectedQuery) {
                const failedMonths = targetMonths.filter(m => absFailedMonths.has(m));
                const failedCount = failedMonths.length;
                // Only the renderer can decide whether lite data and abstracts are both complete.
                const report = { query: expectedQuery, beforeCount, auto: Boolean(auto), failedCount, failedMonths, total: targetMonths.length };
                state.lastAbstractSearchReport = report;
                filterAndSortPapers({ preserve: true });
                report.added = Math.max(0, (state.filteredPapers?.length || 0) - beforeCount);
            }
        }
    }
}

function resolvePaperAlias(id) {
    const aliases = globalThis.window?.ID_ALIASES;
    const seen = new Set();
    let current = id;
    while (aliases && Object.prototype.hasOwnProperty.call(aliases, current)) {
        if (seen.has(current)) return id;
        seen.add(current);
        const next = aliases[current];
        if (typeof next !== 'string' || !next.trim()) return id;
        current = next.trim();
    }
    return current;
}

function migrateLocalPaperIDs() {
    let changed = false;
    for (const [key, ids] of [['favorites', state.favorites], ['read', state.readPapers]]) {
        if (!ids?.size) continue;
        const migrated = new Set([...ids].map(resolvePaperAlias));
        if (migrated.size === ids.size && [...ids].every(id => migrated.has(id))) continue;
        ids.clear();
        for (const id of migrated) ids.add(id);
        localPaperIDs(key, ids);
        changed = true;
    }
    return changed;
}

async function ensureIdAliasesLoaded() {
    if (idAliasesLoaded) return;
    if (!inflightIdAliases) {
        const expected = globalThis.window?.ID_ALIASES_COUNT;
        const req = fetchJSON(dataURL('data/id-aliases.json'), {
            allowObject: true,
            validate: aliases => (!Number.isInteger(expected) || Object.keys(aliases).length === expected)
                && Object.entries(aliases).every(([key, value]) =>
                    key.trim() && typeof value === 'string' && value.trim() && value !== key),
        }).then(aliases => {
            if (inflightIdAliases === req) inflightIdAliases = null;
            idAliasesLoaded = true;
            if (globalThis.window && aliases && typeof aliases === 'object') {
                globalThis.window.ID_ALIASES = { ...(globalThis.window.ID_ALIASES || {}), ...aliases };
            }
        }).catch(() => {
            if (inflightIdAliases === req) inflightIdAliases = null;
        });
        inflightIdAliases = req;
    }
    await inflightIdAliases;
}

async function applyLocationHashToState() {
    const monthsIndex = state.monthsIndex;
    if (!monthsIndex) return loadMonthsIndex();

    const navigation = ++navigationSequence;
    activeLoad?.abort();
    cancelAbstractSearch();
    const hash = (globalThis.window?.location?.hash || '').slice(1);
    const isCurrent = () => navigation === navigationSequence
        && (globalThis.window?.location?.hash || '').slice(1) === hash;
    const params = new URLSearchParams(hash);
    // Outdated links must not silently enable an unlabelled exclusion filter.
    function choice(name, allowed, fallback) {
        const value = params.get(name);
        return allowed.includes(value) ? value : fallback;
    }
    const requestedMonth = params.get('month');
    if (requestedMonth !== null && requestedMonth !== 'all'
        && !/^\d{4}-(?:0[1-9]|1[0-2])$/.test(requestedMonth)
        && !monthsIndex.some(entry => entry.month === requestedMonth)) {
        params.delete('month');
    }

    state.scopeEscalatedFrom = null;
    state.pendingHistoryPush = false;
    state.suppressHashChange = true;
    try {
        state.extraFilters = {};
        const options = {
            tier: ['cfd', 'ai', 'zh'],
            source: ['arxiv', 'international', 'zh'],
            code: ['1'],
            saved: ['1'],
            unread: ['1'],
            window: ['7', '30'],
            seen_window: ['7'],
        };
        for (const [key, values] of Object.entries(options)) {
            const value = params.get(key);
            if (values.includes(value)) state.extraFilters[key] = value;
        }
        const kwVal = params.get('kw');
        if (kwVal && kwVal.trim()) {
            state.extraFilters.kw = kwVal.trim();
        }
        state.currentSpecial = choice('special', ['early-access'], '');
        state.currentStatus = choice('status', ['published', 'preprint', 'unknown'], 'all');
        dom.statusBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.status === state.currentStatus);
        });
        state.currentPdf = choice('pdf', ['available', 'missing'], 'all');
        dom.pdfBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.pdf === state.currentPdf);
        });
        state.currentLanguage = choice('language', ['zh', 'en'], 'all');
        dom.languageBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.language === state.currentLanguage);
        });
        state.currentCategory = params.get('category') || 'all';
        state.currentSort = choice('sort', ['date-asc', 'importance-desc', 'influence-desc'], 'date-desc');
        dom.sortBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.sort === state.currentSort);
        });
        const rawSeen = params.get('seen') || '';
        let parsedSeen = shiftIsoDay(rawSeen, 0);
        const minSeen = typeof getMinSeenDate === 'function' ? getMinSeenDate() : '';
        if (parsedSeen && minSeen && parsedSeen < minSeen) parsedSeen = minSeen;
        state.currentSeenDate = parsedSeen;
        if (state.currentSeenDate) {
            delete state.extraFilters.window;
            delete state.extraFilters.seen_window;
        }
        state.currentDate = state.currentSeenDate ? '' : shiftIsoDay(params.get('date'), 0);
        if (dom.dailyDatePicker) {
            dom.dailyDatePicker.value = state.currentDate || localToday();
        }
        const rawQ = params.get('q') || '';
        state.searchTerm = rawQ.toLowerCase();
        if (state.gallerySearchOrigin && state.searchTerm !== state.gallerySearchOrigin.query) {
            state.gallerySearchOrigin = null;
        }
        const searchInput = globalThis.document?.getElementById?.('searchInput');
        if (searchInput) searchInput.value = rawQ;
        const clearBtn = globalThis.document?.getElementById?.('clearSearchBtn');
        if (clearBtn) clearBtn.hidden = !rawQ;

        state.focusPaperId = params.get('paper') || '';
        state.monthExplicit = params.has('month');

        const hasLocalIDs = state.favorites?.size || state.readPapers?.size;
        if (state.focusPaperId || hasLocalIDs) {
            const aliases = ensureIdAliasesLoaded();
            if (state.focusPaperId || state.extraFilters.saved || state.extraFilters.unread) {
                await aliases;
                if (!isCurrent()) return;
                migrateLocalPaperIDs();
            } else {
                // Keep the normal first render independent of the alias request.
                aliases.then(() => {
                    if (navigation === navigationSequence && migrateLocalPaperIDs() && state.dataLoadStatus === 'ready') {
                        filterAndSortPapers({ preserve: true });
                    }
                });
            }
        }

        const isFrontierQuickCat = String(state.currentCategory || '').startsWith('前沿算法 / ');
        const expandSearch = state.searchTerm && searchExpandsScope(state.searchTerm);
        const canUseFastFrontier = isFrontierQuickCat
            && !params.has('month')
            && !state.currentDate
            && !state.currentSeenDate
            && !state.extraFilters.window
            && !state.extraFilters.seen_window
            && !state.extraFilters.saved
            && !state.extraFilters.kw
            && !expandSearch
            && !state.focusPaperId;

        if (canUseFastFrontier) {
            state.currentMonth = state.defaultMonth;
            syncMonthControls();
            await loadFrontierData();
            return;
        }

        let inferredPaperMonth = '';
        if (state.focusPaperId && !params.has('month') && !state.currentDate && !state.currentSeenDate && !state.extraFilters.window && !state.extraFilters.seen_window && !state.extraFilters.saved && !state.extraFilters.kw) {
            const rawFocus = String(state.focusPaperId).trim();
            const resolvedFocus = resolvePaperAlias(rawFocus);
            state.focusPaperId = resolvedFocus;
            const m = resolvedFocus.match(/^(\d{2})(0[1-9]|1[0-2])\.\d{4,5}/)
                || rawFocus.match(/^(\d{2})(0[1-9]|1[0-2])\.\d{4,5}/);
            const candidateMonth = m ? `20${m[1]}-${m[2]}` : '';
            inferredPaperMonth = monthsIndex.some(e => e.month === candidateMonth) ? candidateMonth : 'all';
        }
        state.currentMonth = state.currentDate
            ? state.currentDate.slice(0, 7)
            : params.get('month') || inferredPaperMonth || (state.currentSeenDate || state.extraFilters.seen_window || expandSearch || state.extraFilters.window || state.extraFilters.saved || state.extraFilters.kw ? 'all' : state.defaultMonth);
        syncMonthControls();
        await loadMonthData(state.currentMonth);
    } finally {
        if (navigation === navigationSequence) state.suppressHashChange = false;
    }
}

/**
 * 加载月份索引，解析 URL hash 恢复筛选状态，触发初始数据加载
 */
async function loadMonthsIndex() {
    const previousLoad = activeLoad;
    try {
        const monthsIndex = window.MONTHS_INDEX ?? await fetchJSON(dataURL('data/index.json'));
        if (activeLoad !== previousLoad) return;
        state.monthsIndex = monthsIndex;
        state.defaultMonth = defaultMonthForDate(monthsIndex, localToday());

        await applyLocationHashToState();
    } catch (e) {
        if (activeLoad !== previousLoad) return;
        state.allPapersData = [];
        state.dataLoadStatus = 'failed';
        filterAndSortPapers();
        showStatus('月份索引加载失败', loadMonthsIndex);
    }
}

function syncWindowBoundsForLoader() {
    const now = localToday();
    const days = Math.max(1, Number(state.extraFilters?.window) || 1);
    const startObj = new Date(now + 'T00:00:00Z');
    startObj.setUTCDate(startObj.getUTCDate() - days + 1);
    state.windowStart = startObj.toISOString().slice(0, 10);
    state.windowEnd = now;
    const prevEndObj = new Date(state.windowStart + 'T00:00:00Z');
    prevEndObj.setUTCDate(prevEndObj.getUTCDate() - 1);
    const prevStartObj = new Date(prevEndObj.toISOString().slice(0, 10) + 'T00:00:00Z');
    prevStartObj.setUTCDate(prevStartObj.getUTCDate() - days + 1);
    state.prevWindowStart = prevStartObj.toISOString().slice(0, 10);
    state.prevWindowEnd = prevEndObj.toISOString().slice(0, 10);
    const latestSeen = typeof getLatestSeenDate === 'function' ? getLatestSeenDate() : now;
    if (state.currentSeenDate) {
        const minPub = shiftIsoDay(state.currentSeenDate, -30);
        state.seenMinLoadMonth = minPub ? minPub.slice(0, 7) : '';
    } else if (state.extraFilters?.seen_window) {
        const seenWinDays = Math.max(1, Number(state.extraFilters.seen_window) || 7);
        const seenStart = shiftIsoDay(latestSeen, -seenWinDays + 1) || latestSeen;
        const minPub = shiftIsoDay(seenStart, -30);
        state.seenMinLoadMonth = minPub ? minPub.slice(0, 7) : '';
    } else {
        state.seenMinLoadMonth = '';
    }
}

/**
 * 加载指定月份的数据（或全部月份）
 */
async function loadMonthData(month) {
    markForegroundActivity(month && month !== 'all' ? month : '');
    cancelAbstractSearch();
    state.lastAbstractSearchReport = null;
    activeLoad?.abort();
    activeLoad = new AbortController();
    const { signal } = activeLoad;
    const all = month === 'all';
    syncWindowBoundsForLoader();
    state.loadedMonth = null;
    state.dataLoadStatus = 'loading';
    state.failedMonths = [];
    state.monthProgress = null;

    function publish(months, done, preserve = false) {
        const loaded = months.filter(key => state.monthsCache[key]);
        state.allPapersData = loaded.flatMap(key => state.monthsCache[key]);
        state.monthProgress = all ? { loaded: loaded.length, total: months.length } : null;
        if (done) {
            state.dataLoadStatus = state.failedMonths.length && !loaded.length ? 'failed' : 'ready';
            if (!state.failedMonths.length) {
                state.loadedMonth = month;
                // A month or window can only prove which papers it contains, not which have been removed.
                if (all && loaded.length === state.monthsIndex?.length && state.selectedPaperIds?.size) {
                    const ids = new Set(state.allPapersData.map(paper => String(paper.id || '')));
                    for (const id of state.selectedPaperIds) {
                        if (!ids.has(id)) state.selectedPaperIds.delete(id);
                    }
                }
                if (dom.selectedCount) dom.selectedCount.textContent = state.selectedPaperIds.size;
            }
        }
        if (preserve) filterAndSortPapers({ preserve: true });
        else filterAndSortPapers();
        const failures = state.failedMonths.length
            ? `已加载 ${loaded.length}/${months.length} 个月，加载失败：${state.failedMonths.join('、')}` : '';
        showStatus(failures || (done && !months.length ? '所选范围暂无收录论文' : ''),
            done && failures ? () => loadMonthData(month) : null);
        // Direct links, month switches and retries must search the same fields.
        if (done && !all && loaded.length && !signal.aborted && state.currentMonth === month && state.searchTerm) {
            void ensureLoadedAbstractsForSearch(state.searchTerm, { auto: true });
        }
    }

    if (month !== 'all' && state.monthsCache[month]) {
        publish([month], true);
        return;
    }

    let index = state.monthsIndex;
    if (!index) {
        publish([], false);
        try {
            index = await fetchJSON(dataURL('data/index.json'), { signal });
        } catch (error) {
            if (signal.aborted) return;
            state.dataLoadStatus = 'failed';
            filterAndSortPapers();
            showStatus('月份索引加载失败', () => loadMonthData(month));
            return;
        }
        if (signal.aborted) return;
        state.monthsIndex = index;
    }

    const months = index.map(entry => entry.month).filter(key => {
        if (!all) return key === month;
        if (state.extraFilters?.window) return /^\d{4}-\d{2}$/.test(key) && key >= state.windowStart.slice(0, 7) && key <= state.windowEnd.slice(0, 7);
        if ((state.currentSeenDate || state.extraFilters?.seen_window) && state.seenMinLoadMonth && !state.monthExplicit) {
            return /^\d{4}-\d{2}$/.test(key) && key >= state.seenMinLoadMonth;
        }
        return true;
    });
    const currentMonth = localToday().slice(0, 7);
    const missing = months.filter(key => !state.monthsCache[key]).sort((left, right) => {
        const past = key => /^\d{4}-\d{2}$/.test(key) && key <= currentMonth;
        return Number(past(right)) - Number(past(left)) || right.localeCompare(left);
    });

    publish(months, !missing.length);
    if (missing.length) {
        const bundleSet = useLiteMonths() ? getSmallBundleMonthSet() : null;
        const bundleMonths = bundleSet ? missing.filter(k => bundleSet.has(k)) : [];
        let regularMonths = bundleSet ? missing.filter(k => !bundleSet.has(k)) : [...missing];
        const useBundle = bundleMonths.length >= 2;
        if (!useBundle && bundleMonths.length) {
            regularMonths = [...regularMonths, ...bundleMonths].sort((a, b) => missing.indexOf(a) - missing.indexOf(b));
        }

        let lastPublishAt = 0;
        const maybePublishProgress = () => {
            if (signal.aborted) return;
            const now = Date.now();
            if (!state.allPapersData.length || now - lastPublishAt >= 220) {
                lastPublishAt = now;
                publish(months, false, true);
            }
        };
        const fetchOneMonth = async key => {
            try {
                await fetchMonth(key, signal);
                if (all && !signal.aborted) maybePublishProgress();
            } catch (error) {
                if (!signal.aborted) {
                    state.failedMonths.push(key);
                    console.warn(`月份 ${key} 加载失败`, error);
                }
            }
        };

        const workItems = useBundle ? ['__LITE_BUNDLE__', ...regularMonths] : regularMonths;
        const concurrency = missing.length > 6 ? 5 : 4;
        await runPool(workItems, concurrency, async (item, enqueue) => {
            if (item === '__LITE_BUNDLE__') {
                const ok = await fetchSmallLiteBundle(signal);
                if (signal.aborted) return;
                if (ok) {
                    maybePublishProgress();
                    bundleMonths.filter(k => !state.monthsCache[k]).forEach(k => enqueue(k));
                } else {
                    bundleMonths.forEach(k => enqueue(k));
                }
                return;
            }
            await fetchOneMonth(item);
        }, signal);
        if (signal.aborted) return;
        publish(months, true, all);
    }
    if (all && !signal.aborted && state.extraFilters?.window === '30' && state.prevWindowStart) {
        const prevMin = state.prevWindowStart.slice(0, 7);
        const prevMax = (state.prevWindowEnd || state.windowStart).slice(0, 7);
        const prevMonths = index.map(entry => entry.month).filter(
            key => /^\d{4}-\d{2}$/.test(key) && key >= prevMin && key <= prevMax && !state.monthsCache[key]
        );
        if (prevMonths.length) {
            Promise.all(prevMonths.map(key => fetchMonth(key, signal).catch(() => {}))).then(() => {
                if (!signal.aborted && typeof updateMonthCard === 'function') {
                    updateMonthCard();
                }
            });
        }
    }
}

function showStatus(message, retry) {
    const status = globalThis.document?.getElementById('loadStatus');
    if (!status) return;
    status.textContent = message;
    if (retry) {
        const button = document.createElement('button');
        button.textContent = '重试';
        button.onclick = retry;
        status.appendChild(button);
    }
}

function recentYearMonths() {
    if (!Array.isArray(state.monthsIndex)) return [];
    const nowMonth = localToday().slice(0, 7);
    const [ny, nm] = nowMonth.split('-').map(Number);
    const minTotal = ny * 12 + (nm - 1) - 12;
    const minMonth = `${String(Math.floor(minTotal / 12)).padStart(4, '0')}-${String((minTotal % 12) + 1).padStart(2, '0')}`;
    return state.monthsIndex
        .filter(e => e.count > 0 && /^\d{4}-\d{2}$/.test(e.month) && e.month >= minMonth && e.month <= nowMonth)
        .map(e => e.month)
        .sort((a, b) => b.localeCompare(a));
}

function restoreDefaultScopeOrLoad(loadMonthDataFn) {
    state.currentMonth = state.defaultMonth;
    state.currentDate = '';
    state.currentSeenDate = '';
    if (state.extraFilters) delete state.extraFilters.seen_window;
    state.monthExplicit = false;
    syncMonthControls();
    return (loadMonthDataFn || loadMonthData)(state.defaultMonth);
}

function isCompleteFrontier(rows) {
    const expected = globalThis.window?.FRONTIER_COUNT;
    if (Number.isInteger(expected) && rows.length !== expected) return false;
    const months = getMonthsIndexMap();
    const ids = new Set();
    for (const paper of rows) {
        const id = String(paper?.id || '').trim();
        if (!id || ids.has(id) || (months && !months.has(paper.month))) return false;
        if (!Array.isArray(paper.tags) || !paper.tags.some(tag =>
            tag === '前沿算法' || String(tag).startsWith('前沿算法 / '))) return false;
        ids.add(id);
    }
    return true;
}

let inflightFrontier = null;
let inflightFrontierSignal = null;
function fetchSharedFrontier(signal, priority = '') {
    if (state.frontierCache) {
        for (const [month, absMap] of absMapCache.entries()) {
            hydrateRowsFromAbsMap(
                state.frontierCache.filter(p => (p.month ? p.month === month : String(p.published || '').startsWith(month))),
                absMap
            );
        }
        return Promise.resolve(state.frontierCache);
    }
    if (inflightFrontier && !inflightFrontierSignal?.aborted) {
        return awaitWithSignal(inflightFrontier, signal);
    }
    const req = fetchJSON(dataURL('data/frontier.json'), { signal, priority, validate: isCompleteFrontier }).then(rows => {
        if (inflightFrontier === req) {
            inflightFrontier = null;
            inflightFrontierSignal = null;
        }
        if (signal?.aborted) return rows;
        for (const [month, absMap] of absMapCache.entries()) {
            hydrateRowsFromAbsMap(
                rows.filter(p => (p.month ? p.month === month : String(p.published || '').startsWith(month))),
                absMap
            );
        }
        if (typeof ensureSearchBuffers === 'function') rows.forEach(p => ensureSearchBuffers(p));
        state.frontierCache = rows;
        return rows;
    }).catch(err => {
        if (inflightFrontier === req) {
            inflightFrontier = null;
            inflightFrontierSignal = null;
        }
        throw err;
    });
    inflightFrontier = req;
    inflightFrontierSignal = signal || null;
    return req;
}

async function loadFrontierData() {
    markForegroundActivity('frontier');
    cancelAbstractSearch();
    activeLoad?.abort();
    activeLoad = new AbortController();
    const { signal } = activeLoad;
    state.failedMonths = [];
    state.monthProgress = null;

    if (state.frontierCache) {
        state.allPapersData = state.frontierCache;
        state.loadedMonth = 'frontier';
        state.dataLoadStatus = 'ready';
        showStatus('', null);
        filterAndSortPapers();
        return;
    }

    // 同步先刷新按钮高亮、重置胶囊与卡片右上角计数（彻底杜绝网络等待期间点击无反应！）
    state.dataLoadStatus = 'loading';
    state.loadedMonth = 'frontier';
    state.allPapersData = [];
    filterAndSortPapers();

    const isAbortErr = err => Boolean(
        err && (err.name === 'AbortError' || String(err.message || err).toLowerCase().includes('abort'))
    );
    try {
        let rows;
        try {
            rows = await awaitWithSignal(fetchSharedFrontier(signal, 'high'), signal);
        } catch (err) {
            if (signal.aborted) return;
            if (isAbortErr(err)) {
                inflightFrontier = null;
                inflightFrontierSignal = null;
                rows = await awaitWithSignal(fetchSharedFrontier(signal, 'high'), signal);
            } else {
                throw err;
            }
        }
        if (signal.aborted) return;
        state.allPapersData = rows;
        state.loadedMonth = 'frontier';
        state.dataLoadStatus = 'ready';
        showStatus('', null);
        filterAndSortPapers();
    } catch (err) {
        if (signal.aborted) return;
        return loadMonthData('all');
    }
}

async function waitUntilPreloadQuiet() {
    while (true) {
        const busy = state.dataLoadStatus === 'loading'
            || activeForegroundAbsCount > 0
            || state.abstractSearchLoading;
        const quietFor = Date.now() - lastForegroundActivityAt;
        if (!busy && quietFor >= 1500) return;
        const waitMs = busy ? 250 : Math.max(150, 1500 - quietFor);
        await new Promise(r => setTimeout(r, waitMs));
    }
}

/**
 * 首屏秒开后，串行、低优先级且随时礼让前台地预热：
 * 1) 前沿算法索引；2) 默认月首屏摘要；3) 相邻上月轻量索引；4) 相邻上月首屏摘要
 */
async function startRecentYearPreload() {
    if (state.recentYearPreloading) return;
    const conn = globalThis.navigator?.connection;
    if (conn && (conn.saveData || ['slow-2g', '2g', '3g'].includes(conn.effectiveType))) {
        return;
    }
    state.recentYearPreloading = true;
    try {
        await new Promise(resolve => {
            if (typeof globalThis.requestIdleCallback === 'function') {
                globalThis.requestIdleCallback(() => setTimeout(resolve, 400), { timeout: 2200 });
            } else {
                setTimeout(resolve, 1500);
            }
        });
        const runPoliteStep = async (key, fn) => {
            await waitUntilPreloadQuiet();
            const controller = new AbortController();
            preloadAbortController = controller;
            preloadTargetKey = key;
            try {
                await fn(controller.signal);
            } catch (_) {
                // 静默容错或被前台操作主动中止：绝不抢占用户交互带宽
            } finally {
                if (preloadAbortController === controller) {
                    preloadAbortController = null;
                    preloadTargetKey = '';
                }
            }
        };

        if (!state.frontierCache) {
            await runPoliteStep('frontier', sig => fetchSharedFrontier(sig, 'low'));
        }

        const idxMap = getMonthsIndexMap();
        if (useLiteMonths() && state.defaultMonth && state.defaultMonth !== 'all'
            && state.currentMonth === state.defaultMonth && !state.monthExplicit) {
            const defEntry = idxMap?.get(state.defaultMonth);
            if (defEntry?.abs_head_hash) {
                if (!absHeadLoadedMonths.has(state.defaultMonth) && !absLoadedMonths.has(state.defaultMonth)) {
                    await runPoliteStep(`abs-head:${state.defaultMonth}`, sig =>
                        ensureMonthHeadAbstracts(state.defaultMonth, sig, { priority: 'low' })
                    );
                }
            } else if (!absLoadedMonths.has(state.defaultMonth)) {
                await runPoliteStep(`abs:${state.defaultMonth}`, sig =>
                    ensureMonthAbstracts(state.defaultMonth, sig, { priority: 'low' })
                );
            }
        }

        const recents = recentYearMonths();
        const prevMonth = recents.find(m => m !== state.defaultMonth) || '';
        if (prevMonth) {
            if (!state.monthsCache[prevMonth]) {
                await runPoliteStep(`lite:${prevMonth}`, async sig => {
                    if (useLiteMonths()) {
                        await preloadLiteMonth(prevMonth, sig);
                    } else {
                        const rows = await fetchJSON(dataURL(`data/${prevMonth}.json`), { signal: sig, priority: 'low' });
                        saveLiteMonthRows(prevMonth, rows);
                    }
                    updateTodayCount();
                    updateMonthCard();
                });
            }
            const prevEntry = idxMap?.get(prevMonth);
            if (useLiteMonths() && prevEntry?.abs_head_hash
                && !absHeadLoadedMonths.has(prevMonth) && !absLoadedMonths.has(prevMonth)) {
                await runPoliteStep(`abs-head:${prevMonth}`, sig =>
                    ensureMonthHeadAbstracts(prevMonth, sig, { priority: 'low' })
                );
            }
        }
    } finally {
        state.recentYearPreloading = false;
    }
}

// === gallery.js ===
/**
 * Hero 区「每日模型与方程图鉴」
 * - 按北京时间 (UTC+8) 轮次随机排列轮换，走完一轮才重复
 * - 支持本地「换一组」与「回到今日」（不写存储，刷新归位）
 * - 点击展开下方详情面板，支持一键在本站检索相关论文 + 时间线全部图鉴
 */




const POOL_SALTS = {
    flow: 0x13579BDF,
    model: 0x2468ACE1,
    equation: 0x5A5A3C3C,
};

const POOL_LABELS = {
    flow: '经典流动',
    model: '神经网络与数据驱动',
    equation: '核心控制与离散方程',
};

const SHORT_POOL_LABELS = {
    flow: '经典流动',
    model: '网络模型',
    equation: '方程',
};

function beijingToday() {
    try {
        const fmt = new Intl.DateTimeFormat('en-CA', {
            timeZone: 'Asia/Shanghai',
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
        });
        const formatted = fmt.format(new Date());
        if (/^\d{4}-\d{2}-\d{2}$/.test(formatted)) return formatted;
    } catch (_) {}
    const bjMs = Date.now() + 8 * 3600 * 1000;
    return new Date(bjMs).toISOString().slice(0, 10);
}

function daysSinceEpoch(dateStr) {
    const clean = /^\d{4}-\d{2}-\d{2}$/.test(String(dateStr || '')) ? String(dateStr) : '2026-01-01';
    const [y, m, d] = clean.split('-').map(Number);
    const targetUtc = Date.UTC(y, m - 1, d);
    const epochUtc = Date.UTC(2026, 0, 1);
    return Math.floor((targetUtc - epochUtc) / 86400000);
}

function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
        a = (a + 0x6D2B79F5) >>> 0;
        let t = Math.imul(a ^ (a >>> 15), 1 | a);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) >>> 0;
        t = (t ^ (t >>> 14)) >>> 0;
        return t / 4294967296;
    };
}

function seededShuffle(items, seed) {
    const arr = Array.from(items || []);
    const rand = mulberry32(seed >>> 0);
    for (let i = arr.length - 1; i > 0; i -= 1) {
        const j = Math.floor(rand() * (i + 1));
        const tmp = arr[i];
        arr[i] = arr[j];
        arr[j] = tmp;
    }
    return arr;
}

function pickFromPool(poolItems, salt, effectiveDay) {
    if (!poolItems.length) return null;
    const n = poolItems.length;
    const cycle = Math.floor(effectiveDay / n);
    const pos = ((effectiveDay % n) + n) % n;
    const cycleSeed = ((salt >>> 0) + Math.imul(cycle, 2654435761)) >>> 0;
    const arr = seededShuffle(poolItems, cycleSeed);
    if (n > 1 && cycle !== 0) {
        const prevSeed = ((salt >>> 0) + Math.imul(cycle - 1, 2654435761)) >>> 0;
        const prevLast = seededShuffle(poolItems, prevSeed)[n - 1];
        if (prevLast && arr[0]?.id === prevLast.id) {
            const tmp = arr[0];
            arr[0] = arr[1];
            arr[1] = tmp;
        }
    }
    return arr[pos];
}

function pickDailyGalleryTrio(items, dateStr = beijingToday(), offset = 0) {
    const all = Array.isArray(items) ? items : [];
    const effectiveDay = daysSinceEpoch(dateStr) + (Number(offset) || 0);
    const flows = all.filter(it => it.pool === 'flow');
    const models = all.filter(it => it.pool === 'model');
    const equations = all.filter(it => it.pool === 'equation');
    return {
        dateStr,
        offset: Number(offset) || 0,
        flow: pickFromPool(flows, POOL_SALTS.flow, effectiveDay),
        model: pickFromPool(models, POOL_SALTS.model, effectiveDay),
        equation: pickFromPool(equations, POOL_SALTS.equation, effectiveDay),
    };
}

function shortOriginLabel(origin) {
    const raw = String(origin || '').replace(/\([^)]*\)/g, '').trim();
    if (!raw) return '';
    const parts = raw.split(/\s*(?:,|&)\s*/).map(s => s.trim()).filter(Boolean);
    const surnameOf = name => {
        let cleaned = name.replace(/^Lord\s+/i, '').trim();
        if (parts.length >= 2) {
            cleaned = cleaned.replace(/^(?:.*\s+)?(?:von|van|de|d')\s*/i, '');
        }
        const m = cleaned.match(/((?:von|van|de|d')\s*\S+|\S+)$/i);
        return m ? m[1] : cleaned;
    };
    if (parts.length === 1) return surnameOf(parts[0]);
    if (parts.length === 2) return `${surnameOf(parts[0])} & ${surnameOf(parts[1])}`;
    return `${surnameOf(parts[0])} et al.`;
}

let closeCallbacks = {
    closeModal: () => false,
    closeDrawer: () => false,
};

function closeGalleryOverlaysOnEscape() {
    if (closeCallbacks.closeModal()) return true;
    if (closeCallbacks.closeDrawer()) return true;
    return false;
}

function initHeroGallery({ onSearchSite } = {}) {
    const doc = globalThis.document;
    if (!doc?.getElementById) return null;

    const dataEl = doc.getElementById('heroGalleryData');
    if (!dataEl?.textContent) return null;

    let items = [];
    try {
        items = JSON.parse(dataEl.textContent);
    } catch (_) {
        return null;
    }
    if (!Array.isArray(items) || !items.length) return null;

    const svgCache = new Map();
    const inlineSvgEl = doc.getElementById('heroGalleryInlineSvgs');
    if (inlineSvgEl?.textContent) {
        try {
            const parsed = JSON.parse(inlineSvgEl.textContent);
            for (const [k, v] of Object.entries(parsed || {})) {
                if (typeof v === 'string' && v.trim().startsWith('<svg')) {
                    svgCache.set(k, v);
                }
            }
        } catch (_) {}
    }

    const flowCard = doc.getElementById('heroFlowCard');
    const modelCard = doc.getElementById('heroModelCard');
    const eqBar = doc.getElementById('heroEquationBar');
    const flowSvgWrap = doc.getElementById('heroFlowSvgWrap');
    const modelSvgWrap = doc.getElementById('heroModelSvgWrap');
    const flowCaption = doc.getElementById('heroFlowCaption');
    const modelCaption = doc.getElementById('heroModelCaption');
    const eqLatexEl = doc.getElementById('heroEqLatex');
    const eqCaptionEl = doc.getElementById('heroEqCaption');

    const mobileFlowChip = doc.getElementById('heroMobileFlowChip');
    const mobileModelChip = doc.getElementById('heroMobileModelChip');
    const mobileEqChip = doc.getElementById('heroMobileEqChip');

    const shuffleBtn = doc.getElementById('galleryShuffleBtn');
    const resetTodayBtn = doc.getElementById('galleryResetTodayBtn');
    const openAllBtn = doc.getElementById('galleryOpenAllBtn');

    const drawer = doc.getElementById('heroGalleryDrawer');
    const drawerBody = doc.getElementById('heroGalleryDrawerBody');
    const timelineModal = doc.getElementById('galleryTimelineModal');
    const timelineGrid = doc.getElementById('galleryTimelineGrid');
    const timelineTabs = doc.getElementById('galleryTimelineTabs');
    const closeTimelineBtn = doc.getElementById('closeGalleryTimeline');

    let localOffset = 0;
    let currentTrio = pickDailyGalleryTrio(items, beijingToday(), 0);
    let activeDrawerItemId = '';
    let activeTimelineFilter = 'all';
    let lastModalTrigger = null;
    let fullGalleryPromise = null;
    let triedFullGallery = false;
    const hasDetails = it => [it?.source, it?.purpose, it?.significance, it?.latex_html, it?.reference?.text]
        .every(value => typeof value === 'string' && value.trim());
    let fullGalleryLoaded = items.every(hasDetails);

    async function fetchGalleryAsset(url, format, cache = 'default') {
        const controller = new AbortController();
        let timer;
        try {
            // Bound both response headers and body, even if a stalled reader ignores abort.
            return await Promise.race([
                globalThis.fetch(url, { signal: controller.signal, cache })
                    .then(res => res.ok ? res[format]() : null),
                new Promise(resolve => {
                    timer = setTimeout(() => {
                        controller.abort();
                        resolve(null);
                    }, 15000);
                }),
            ]);
        } catch (_) {
            return null;
        } finally {
            clearTimeout(timer);
        }
    }

    async function ensureFullGalleryItems() {
        if (fullGalleryLoaded) return items;
        if (fullGalleryPromise) return fullGalleryPromise;
        if (typeof globalThis.fetch !== 'function') return items;
        const ver = globalThis.window?.GALLERY_VERSION || globalThis.window?.DATA_VERSION || '2';
        const cache = triedFullGallery ? 'reload' : 'default';
        triedFullGallery = true;
        fullGalleryPromise = fetchGalleryAsset(`data/gallery-full.json?v=${encodeURIComponent(ver)}`, 'json', cache)
            .then(fullList => {
                // Validate the entire pack before mutating any already-visible entry.
                if (!Array.isArray(fullList) || fullList.length !== items.length) return items;
                const byId = new Map(fullList.map(it => [it?.id, it]));
                if (!items.every(it => byId.get(it.id)?.pool === it.pool && hasDetails(byId.get(it.id)))) return items;
                for (const item of items) {
                    const rich = byId.get(item.id);
                    if (typeof rich.svg_markup === 'string' && rich.svg_markup.trim().startsWith('<svg')) {
                        svgCache.set(rich.id, rich.svg_markup);
                    }
                    Object.assign(item, rich);
                }
                fullGalleryLoaded = true;
                // A retry from the drawer or timeline also repairs an empty hero preview.
                if (cache === 'reload') renderHeroTrio();
                return items;
            })
            .finally(() => { fullGalleryPromise = null; });
        return fullGalleryPromise;
    }

    function fitHeroEquationScale() {
        if (!eqLatexEl || !eqLatexEl.clientWidth) return;
        const inner = eqLatexEl.querySelector?.('.hero-eq-scale-inner');
        if (!inner?.style) return;
        inner.style.transform = '';
        inner.style.transformOrigin = '';
        const availW = eqLatexEl.clientWidth - 6;
        const naturalW = inner.scrollWidth || 0;
        if (availW > 0 && naturalW > availW + 1) {
            const s = Math.max(0.46, availW / naturalW);
            inner.style.transformOrigin = 'left center';
            inner.style.transform = `scale(${s.toFixed(4)})`;
        }
    }

    function getCachedSvgSync(item) {
        if (!item?.id) return '';
        if (svgCache.has(item.id)) return svgCache.get(item.id);
        if (typeof item.svg_markup === 'string' && item.svg_markup.trim().startsWith('<svg')) {
            svgCache.set(item.id, item.svg_markup);
            return item.svg_markup;
        }
        return '';
    }

    async function loadItemSvg(item) {
        if (fullGalleryPromise) await fullGalleryPromise;
        const cached = getCachedSvgSync(item);
        if (cached) return cached;
        if (!item?.id || !item.svg || typeof globalThis.fetch !== 'function') return '';
        try {
            const ver = globalThis.window?.GALLERY_VERSION || globalThis.window?.DATA_VERSION || '2';
            const sep = item.svg.includes('?') ? '&' : '?';
            const raw = await fetchGalleryAsset(`${item.svg}${sep}v=${encodeURIComponent(ver)}`, 'text');
            let txt = (raw || '').trim();
            if (txt.startsWith('<svg')) {
                if (!txt.slice(0, 120).includes('aria-hidden=')) {
                    txt = txt.replace(/^<svg\b/, '<svg aria-hidden="true"');
                }
                svgCache.set(item.id, txt);
                return txt;
            }
        } catch (_) {}
        return '';
    }

    function syncAriaExpanded() {
        const fActive = Boolean(activeDrawerItemId && currentTrio.flow?.id === activeDrawerItemId);
        const mActive = Boolean(activeDrawerItemId && currentTrio.model?.id === activeDrawerItemId);
        const eActive = Boolean(activeDrawerItemId && currentTrio.equation?.id === activeDrawerItemId);
        flowCard?.setAttribute('aria-expanded', String(fActive));
        flowCard?.classList?.toggle('is-open', fActive);
        modelCard?.setAttribute('aria-expanded', String(mActive));
        modelCard?.classList?.toggle('is-open', mActive);
        eqBar?.setAttribute('aria-expanded', String(eActive));
        eqBar?.classList?.toggle('is-open', eActive);
        mobileFlowChip?.setAttribute('aria-expanded', String(fActive));
        mobileModelChip?.setAttribute('aria-expanded', String(mActive));
        mobileEqChip?.setAttribute('aria-expanded', String(eActive));
    }

    async function renderHeroTrio() {
        currentTrio = pickDailyGalleryTrio(items, beijingToday(), localOffset);
        if (resetTodayBtn) resetTodayBtn.hidden = localOffset === 0;

        const { flow, model, equation } = currentTrio;
        if (flow) {
            const fCap = `Fig. a  ${flow.title_zh}（${shortOriginLabel(flow.origin)}, ${flow.year}）`;
            if (flowCaption) {
                flowCaption.textContent = fCap;
                flowCaption.title = `${flow.title_zh} — ${flow.origin} (${flow.year})`;
            }
            if (mobileFlowChip) mobileFlowChip.textContent = `流动：${flow.title_zh}`;
            if (!(flowCard?.dataset?.renderedId === flow.id && flowSvgWrap?.innerHTML?.trim())) {
                const syncSvg = getCachedSvgSync(flow);
                if (syncSvg && flowSvgWrap) {
                    flowSvgWrap.innerHTML = syncSvg;
                    if (flowCard?.dataset) flowCard.dataset.renderedId = flow.id;
                } else {
                    if (flowSvgWrap) flowSvgWrap.innerHTML = '';
                    if (flowCard?.dataset) delete flowCard.dataset.renderedId;
                    loadItemSvg(flow).then(svg => {
                        if (svg && flowSvgWrap && currentTrio.flow?.id === flow.id) {
                            flowSvgWrap.innerHTML = svg;
                            if (flowCard?.dataset) flowCard.dataset.renderedId = flow.id;
                        }
                    });
                }
            }
        }
        if (model) {
            const mCap = `Fig. b  ${model.title_zh}（${shortOriginLabel(model.origin)}, ${model.year}）`;
            if (modelCaption) {
                modelCaption.textContent = mCap;
                modelCaption.title = `${model.title_zh} — ${model.origin} (${model.year})`;
            }
            if (mobileModelChip) mobileModelChip.textContent = `模型：${model.title_zh}`;
            if (!(modelCard?.dataset?.renderedId === model.id && modelSvgWrap?.innerHTML?.trim())) {
                const syncSvg = getCachedSvgSync(model);
                if (syncSvg && modelSvgWrap) {
                    modelSvgWrap.innerHTML = syncSvg;
                    if (modelCard?.dataset) modelCard.dataset.renderedId = model.id;
                } else {
                    if (modelSvgWrap) modelSvgWrap.innerHTML = '';
                    if (modelCard?.dataset) delete modelCard.dataset.renderedId;
                    loadItemSvg(model).then(svg => {
                        if (svg && modelSvgWrap && currentTrio.model?.id === model.id) {
                            modelSvgWrap.innerHTML = svg;
                            if (modelCard?.dataset) modelCard.dataset.renderedId = model.id;
                        }
                    });
                }
            }
        }
        if (equation) {
            const eCap = `${equation.title_zh}（${shortOriginLabel(equation.origin)}, ${equation.year}）`;
            if (eqCaptionEl) {
                eqCaptionEl.textContent = eCap;
                eqCaptionEl.title = `${equation.title_zh} — ${equation.origin} (${equation.year})`;
            }
            if (mobileEqChip) mobileEqChip.textContent = `方程：${equation.title_zh}`;
            if (eqLatexEl) {
                const alreadyRendered = eqBar?.dataset?.renderedId === equation.id
                    && Boolean(eqLatexEl.querySelector?.('.katex-html'));
                if (alreadyRendered) {
                    fitHeroEquationScale();
                } else if (equation.latex_html) {
                    eqLatexEl.innerHTML = `<span class="hero-eq-scale-inner">${equation.latex_html}</span>`;
                    if (eqBar?.dataset) eqBar.dataset.renderedId = equation.id;
                    fitHeroEquationScale();
                } else {
                    eqLatexEl.innerHTML = '';
                    if (eqBar?.dataset) delete eqBar.dataset.renderedId;
                    ensureFullGalleryItems().then(() => {
                        if (currentTrio.equation?.id !== equation.id) return;
                        if (equation.latex_html) {
                            eqLatexEl.innerHTML = `<span class="hero-eq-scale-inner">${equation.latex_html}</span>`;
                            if (eqBar?.dataset) eqBar.dataset.renderedId = equation.id;
                            fitHeroEquationScale();
                        } else {
                            eqLatexEl.innerHTML = '<span class="hero-eq-scale-inner"></span>';
                            const inner = eqLatexEl.querySelector?.('.hero-eq-scale-inner') || eqLatexEl;
                            renderLatexToElement(inner, equation.latex, true).then?.(() => fitHeroEquationScale());
                        }
                    });
                }
            }
        }
        syncAriaExpanded();
    }

    async function openDrawerForItem(item) {
        if (!item || !drawer || !drawerBody) return;
        activeDrawerItemId = item.id;
        drawer.hidden = false;
        syncAriaExpanded();
        if (!hasDetails(item)) {
            drawerBody.innerHTML = '<div class="gallery-drawer-actions" role="status">正在加载图鉴详情…'
                + '<button type="button" class="gallery-close-text-btn" id="closeGalleryDrawerBtn">收起</button></div>';
            await ensureFullGalleryItems();
            if (activeDrawerItemId !== item.id) return;
            if (!hasDetails(item)) {
                drawerBody.innerHTML = '<div class="gallery-drawer-actions" role="status">图鉴详情加载失败。'
                    + '<button type="button" class="gallery-all-btn" data-gallery-retry>重试</button>'
                    + '<button type="button" class="gallery-close-text-btn" id="closeGalleryDrawerBtn">收起</button></div>';
                return;
            }
        }

        const poolLabel = POOL_LABELS[item.pool] || item.pool;
        const refHtml = item.reference?.url
            ? `<a href="${escapeAttribute(item.reference.url)}" target="_blank" rel="noopener noreferrer" class="gallery-ref-link">${escapeHTML(item.reference.text)}</a>`
            : `<span>${escapeHTML(item.reference?.text || '')}</span>`;

        drawerBody.innerHTML = `
            <div class="gallery-drawer-layout">
                <div class="gallery-drawer-visual" id="galleryDrawerSvgBox" aria-hidden="true"></div>
                <div class="gallery-drawer-content">
                    <div class="gallery-drawer-top">
                        <div>
                            <div class="gallery-drawer-meta">
                                <span class="gal-meta-pill">${escapeHTML(poolLabel)}</span>
                                <span class="gal-meta-pill">${escapeHTML(String(item.year))} 年</span>
                                <span class="gal-meta-pill">${escapeHTML(item.origin)}</span>
                            </div>
                            <h3 class="gallery-drawer-title">${escapeHTML(item.title_zh)} <span class="gallery-drawer-en">${escapeHTML(item.title_en)}</span></h3>
                        </div>
                        <button type="button" class="gallery-close-text-btn" id="closeGalleryDrawerBtn" aria-label="收起图鉴详情">收起</button>
                    </div>
                    <div class="gallery-drawer-formula" id="galleryDrawerFormula"></div>
                    <dl class="gallery-drawer-grid">
                        <div><dt>提出背景</dt><dd>${escapeHTML(item.source)}</dd></div>
                        <div><dt>物理/算法作用</dt><dd>${escapeHTML(item.purpose)}</dd></div>
                        <div><dt>学科意义</dt><dd>${escapeHTML(item.significance)}</dd></div>
                        ${item.cfd_nn_link ? `<div><dt>与 CFD+NN 的联系</dt><dd>${escapeHTML(item.cfd_nn_link)}</dd></div>` : ''}
                    </dl>
                    <div class="gallery-drawer-ref"><strong>原始文献：</strong>${refHtml}</div>
                    <div class="gallery-drawer-actions">
                        <button type="button" class="gallery-search-btn" data-gallery-search="${escapeAttribute(item.search_query)}">在本站检索相关论文 → ${escapeHTML(item.search_query)}</button>
                        <button type="button" class="gallery-all-btn" id="galleryViewAllFromDrawerBtn">查看全部图鉴 (${items.length})</button>
                        <span class="gallery-disclaimer">简介仅作入门参考，以原始文献为准</span>
                    </div>
                </div>
            </div>
        `;

        const fEl = doc.getElementById('galleryDrawerFormula');
        if (fEl) {
            if (item.latex_html) {
                fEl.innerHTML = item.latex_html;
                if (fEl.dataset) fEl.dataset.mathRendered = '1';
            } else if (item.latex) {
                renderLatexToElement(fEl, item.latex, true);
            }
        }
        const svgBox = doc.getElementById('galleryDrawerSvgBox');
        const syncDrawerSvg = getCachedSvgSync(item);
        if (syncDrawerSvg && svgBox) {
            svgBox.innerHTML = syncDrawerSvg;
        } else {
            loadItemSvg(item).then(svg => {
                if (svg && svgBox && activeDrawerItemId === item.id) {
                    svgBox.innerHTML = svg;
                }
            });
        }
    }

    function closeDrawer() {
        if (!drawer || drawer.hidden) return false;
        drawer.hidden = true;
        activeDrawerItemId = '';
        syncAriaExpanded();
        return true;
    }

    function toggleSlot(slotKey) {
        const target = currentTrio[slotKey];
        if (!target) return;
        if (activeDrawerItemId === target.id && drawer && !drawer.hidden) {
            closeDrawer();
        } else {
            openDrawerForItem(target);
        }
    }

    function renderTimelineModal() {
        if (!timelineGrid) return;
        const filtered = items
            .filter(it => activeTimelineFilter === 'all' || it.pool === activeTimelineFilter)
            .slice()
            .sort((a, b) => (a.year - b.year) || a.id.localeCompare(b.id));

        timelineTabs?.querySelectorAll?.('[data-gallery-pool]')?.forEach(btn => {
            const active = btn.dataset.galleryPool === activeTimelineFilter;
            btn.classList?.toggle('active', active);
            btn.setAttribute('aria-selected', String(active));
        });

        timelineGrid.innerHTML = filtered.map(it => `
            <button type="button" class="gallery-timeline-card" data-gallery-pick="${escapeAttribute(it.id)}">
                <div class="gallery-tl-top">
                    <span class="gallery-tl-year">${escapeHTML(String(it.year))}</span>
                    <span class="gallery-tl-badge gallery-tl-${escapeAttribute(it.pool)}">${escapeHTML(SHORT_POOL_LABELS[it.pool] || POOL_LABELS[it.pool] || it.pool)}</span>
                </div>
                <div class="gallery-tl-svg" data-tl-svg="${escapeAttribute(it.id)}"></div>
                <div class="gallery-tl-title">${escapeHTML(it.title_zh)}</div>
                <div class="gallery-tl-origin">${escapeHTML(shortOriginLabel(it.origin))}</div>
            </button>
        `).join('');

        function paintThumbnails() {
            for (const it of filtered) {
                const svg = getCachedSvgSync(it);
                if (!svg) continue;
                const box = timelineGrid.querySelector?.(`[data-tl-svg="${it.id}"]`);
                if (box) box.innerHTML = svg;
            }
        }
        paintThumbnails();
        if (!fullGalleryLoaded) {
            const tab = activeTimelineFilter;
            ensureFullGalleryItems().then(() => {
                if (timelineModal?.hidden || activeTimelineFilter !== tab) return;
                if (fullGalleryLoaded) paintThumbnails();
                else if (!timelineGrid.querySelector?.('[data-gallery-retry]')) {
                    timelineGrid.insertAdjacentHTML?.('afterbegin',
                        '<button type="button" class="gallery-all-btn" data-gallery-retry>图鉴加载失败，点击重试</button>');
                }
            });
        }
    }

    function openTimelineModal(triggerEl) {
        if (!timelineModal) return;
        lastModalTrigger = triggerEl || doc.activeElement || openAllBtn || null;
        timelineModal.hidden = false;
        renderTimelineModal();
        closeTimelineBtn?.focus?.();
    }

    function closeTimelineModal() {
        if (!timelineModal || timelineModal.hidden) return false;
        timelineModal.hidden = true;
        const restoreEl = lastModalTrigger;
        lastModalTrigger = null;
        if (restoreEl && typeof restoreEl.focus === 'function') {
            restoreEl.focus();
        }
        return true;
    }

    closeCallbacks = {
        closeModal: closeTimelineModal,
        closeDrawer,
    };

    flowCard?.addEventListener('click', () => toggleSlot('flow'));
    modelCard?.addEventListener('click', () => toggleSlot('model'));
    eqBar?.addEventListener('click', () => toggleSlot('equation'));
    mobileFlowChip?.addEventListener('click', () => toggleSlot('flow'));
    mobileModelChip?.addEventListener('click', () => toggleSlot('model'));
    mobileEqChip?.addEventListener('click', () => toggleSlot('equation'));

    shuffleBtn?.addEventListener('click', () => {
        const prevPool = items.find(x => x.id === activeDrawerItemId)?.pool || '';
        localOffset += 1;
        ensureFullGalleryItems();
        renderHeroTrio();
        if (prevPool && drawer && !drawer.hidden && currentTrio[prevPool]) {
            openDrawerForItem(currentTrio[prevPool]);
        }
    });

    resetTodayBtn?.addEventListener('click', () => {
        const prevPool = items.find(x => x.id === activeDrawerItemId)?.pool || '';
        localOffset = 0;
        renderHeroTrio();
        if (prevPool && drawer && !drawer.hidden && currentTrio[prevPool]) {
            openDrawerForItem(currentTrio[prevPool]);
        }
    });

    openAllBtn?.addEventListener('click', () => openTimelineModal(openAllBtn));

    drawer?.addEventListener('click', event => {
        if (event.target.closest?.('[data-gallery-retry]')) {
            openDrawerForItem(items.find(it => it.id === activeDrawerItemId));
            return;
        }
        if (event.target.closest?.('#closeGalleryDrawerBtn')) {
            closeDrawer();
            return;
        }
        const viewAllBtn = event.target.closest?.('#galleryViewAllFromDrawerBtn');
        if (viewAllBtn) {
            openTimelineModal(viewAllBtn);
            return;
        }
        const searchBtn = event.target.closest?.('[data-gallery-search]');
        if (searchBtn && typeof onSearchSite === 'function') {
            const q = searchBtn.dataset.gallerySearch || '';
            const activeItem = items.find(x => x.id === activeDrawerItemId) || null;
            if (q) {
                closeDrawer();
                onSearchSite(q, activeItem?.title_zh || '');
            }
        }
    });

    closeTimelineBtn?.addEventListener('click', () => closeTimelineModal());
    timelineModal?.addEventListener?.('keydown', event => {
        if (event.key !== 'Tab' || timelineModal.hidden) return;
        const focusables = Array.from(
            timelineModal.querySelectorAll?.('button:not([hidden]):not([disabled]), [href], [tabindex]:not([tabindex="-1"])') || []
        );
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (event.shiftKey && doc.activeElement === first) {
            event.preventDefault();
            last.focus?.();
        } else if (!event.shiftKey && doc.activeElement === last) {
            event.preventDefault();
            first.focus?.();
        }
    });
    timelineModal?.addEventListener('click', event => {
        if (event.target === timelineModal) {
            closeTimelineModal();
            return;
        }
        if (event.target.closest?.('[data-gallery-retry]')) {
            renderTimelineModal();
            return;
        }
        const tabBtn = event.target.closest?.('[data-gallery-pool]');
        if (tabBtn) {
            activeTimelineFilter = tabBtn.dataset.galleryPool || 'all';
            renderTimelineModal();
            return;
        }
        const cardBtn = event.target.closest?.('[data-gallery-pick]');
        if (cardBtn) {
            const chosen = items.find(x => x.id === cardBtn.dataset.galleryPick);
            if (chosen) {
                timelineModal.hidden = true;
                lastModalTrigger = null;
                openDrawerForItem(chosen);
                drawer?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
            }
        }
    });

    globalThis.window?.addEventListener?.('resize', fitHeroEquationScale, { passive: true });
    doc.fonts?.ready?.then?.(() => fitHeroEquationScale())?.catch?.(() => {});

    function isSaveDataActive() {
        const conn = globalThis.navigator?.connection;
        return Boolean(conn && (conn.saveData || ['slow-2g', '2g'].includes(conn.effectiveType)));
    }

    function maybePrefetchOnIntent() {
        if (fullGalleryLoaded || fullGalleryPromise || isSaveDataActive()) return;
        ensureFullGalleryItems();
    }

    [flowCard, modelCard, eqBar, shuffleBtn, openAllBtn, mobileFlowChip, mobileModelChip, mobileEqChip].forEach(el => {
        el?.addEventListener?.('pointerenter', maybePrefetchOnIntent, { once: true, passive: true });
        el?.addEventListener?.('focusin', maybePrefetchOnIntent, { once: true, passive: true });
        el?.addEventListener?.('touchstart', maybePrefetchOnIntent, { once: true, passive: true });
    });

    renderHeroTrio();
    return { items, getCurrentTrio: () => currentTrio, closeDrawer, fitHeroEquationScale, ensureFullGalleryItems };
}

// === main.js ===
/**
 * DailyPaper 前端入口 — ES module
 * 职责：DOM 查询、事件绑定、初始化调度
 */










// ===== DOM 元素查询 =====

dom.monthBtns = document.querySelectorAll('.month-btn');
dom.statusBtns = document.querySelectorAll('.status-btn');
dom.pdfBtns = document.querySelectorAll('.pdf-btn');
dom.languageBtns = document.querySelectorAll('.language-btn');
dom.categoryBtns = document.querySelectorAll('.category-btn');
dom.categoryFilters = document.querySelector('.category-filters');
dom.sortBtns = document.querySelectorAll('.sort-btn');
dom.searchInput = document.getElementById('searchInput');
dom.exportBtn = document.getElementById('exportBtn');
dom.selectAllBtn = document.getElementById('selectAllBtn');
dom.clearAllBtn = document.getElementById('clearAllBtn');
dom.selectedCount = document.getElementById('selectedCount');
dom.resultsCount = document.getElementById('resultsCount');
dom.papersContainer = document.getElementById('papers-container');
dom.dailyDatePicker = document.getElementById('dailyDatePicker');
dom.pubDatePicker = document.getElementById('pubDatePicker');
dom.monthlyPicker = document.getElementById('monthlyPicker');
dom.summaryActions = document.querySelectorAll('.summary-action');

// ===== 轻量悬浮提示（兼容单元测试无 DOM 环境） =====

let toastTimer;
function showNotice(message, durationMs = 4200) {
    const toast = document.getElementById('uiToast');
    if (!toast || !toast.classList) {
        globalThis.alert?.(message);
        return;
    }
    toast.textContent = message;
    toast.hidden = false;
    toast.classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
        toast.classList.remove('is-visible');
        toast.hidden = true;
    }, durationMs);
}

async function copyTextWithFeedback(text, message) {
    let copied = false;
    try {
        if (window.isSecureContext && navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
            copied = true;
        }
    } catch (_) {
        // Permissions or browser policy can block the asynchronous API.
    }
    if (!copied && typeof document.execCommand === 'function') {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        try {
            ta.select();
            copied = document.execCommand('copy') === true;
        } catch (_) {
            copied = false;
        } finally {
            document.body.removeChild(ta);
        }
    }
    showNotice(copied ? message : '复制失败，请检查浏览器的剪贴板权限后重试。');
}

// ===== 辅助函数（仅本模块使用） =====

function updateSelectedCount() {
    if (dom.selectedCount) {
        dom.selectedCount.textContent = state.selectedPaperIds.size;
    }
}

function resolveSelectedPapers() {
    // 切换前沿分类或月份加载中，当前列表可能只包含部分已选论文。
    const missing = new Set(state.selectedPaperIds);
    const papers = [];
    for (const rows of [state.allPapersData, ...Object.values(state.monthsCache || {}), state.frontierCache]) {
        if (!missing.size) break;
        for (const paper of rows || []) {
            if (missing.delete(String(paper.id || ''))) papers.push(paper);
            if (!missing.size) break;
        }
    }
    if (missing.size) {
        showNotice(`已选论文中有 ${missing.size} 篇尚未加载，已中止操作。请加载对应月份后重试。`);
        return null;
    }
    return papers;
}

function downloadSelectedPDFs() {
    if (state.selectedPaperIds.size === 0) {
        showNotice('请至少勾选一篇论文后再打开 PDF！');
        return;
    }

    const selectedPapers = resolveSelectedPapers();
    if (!selectedPapers) return;
    const missing = [];
    let downloadCount = 0;

    selectedPapers.forEach((paper, index) => {
        const pdfUrl = getPaperPDFUrl(paper);
        if (!pdfUrl) {
            missing.push(paper.title || paper.id || `paper ${index + 1}`);
            return;
        }

        const link = document.createElement('a');
        link.href = pdfUrl;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.download = `${sanitizeFilename(paper.title || paper.id || `paper_${index + 1}`)}.pdf`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        downloadCount += 1;
    });

    if (missing.length > 0) {
        showNotice(`已打开 ${downloadCount} 个 PDF；${missing.length} 篇暂无可用 PDF 链接。`);
    } else if (downloadCount > 0) {
        showNotice(`已在新标签页打开 ${downloadCount} 篇 PDF`);
    }
}

function copySelectedDOIs() {
    if (state.selectedPaperIds.size === 0) {
        showNotice('请至少选择一篇论文！');
        return;
    }
    const selectedPapers = resolveSelectedPapers();
    if (!selectedPapers) return;

    const dois = selectedPapers
        .map(p => (p.doi || '').trim())
        .filter(d => d.length > 0);

    const arxivByPaper = selectedPapers
        .map(p => {
            const aid = (p.arxiv_id || '').trim();
            if (aid) return `https://arxiv.org/abs/${aid}`;
            const aurl = (p.arxiv_url || '').trim();
            if (aurl && aurl.includes('arxiv.org')) return aurl;
            const pid = String(p.id || '');
            const m = pid.match(/^(\d{4}\.\d{4,5})/);
            if (m) return `https://arxiv.org/abs/${m[1]}`;
            return '';
        });

    const uniqueDois = [...new Set(dois)];
    const uniqueArxiv = [...new Set(arxivByPaper.filter(Boolean))];
    const skipped = selectedPapers.filter((p, i) => !(p.doi || '').trim() && !arxivByPaper[i]).length;

    if (uniqueDois.length === 0 && uniqueArxiv.length === 0) {
        showNotice('选中论文中没有可用的 DOI 或 arXiv ID。');
        return;
    }

    let text = '';
    if (uniqueDois.length > 0) {
        text += '=== DOI ===\n';
        text += uniqueDois.join('\n');
    }
    if (uniqueArxiv.length > 0) {
        if (text) text += '\n\n';
        text += '=== arXiv URL ===\n';
        text += uniqueArxiv.join('\n');
    }

    const total = uniqueDois.length + uniqueArxiv.length;
    const note = skipped ? `，另有 ${skipped} 篇缺少 DOI 和 arXiv 标识，已略过。` : '';
    copyTextWithFeedback(text, `✓ 已复制 ${total} 个标识符（${uniqueDois.length} DOI + ${uniqueArxiv.length} arXiv）` + note);
}

// ===== 事件绑定 =====

function markHistoryPush() {
    // A deliberate filter change supersedes a pending #paper lookup. The
    // network retry button reloads the same scope without marking a push.
    state.focusPaperId = '';
    state.pendingHistoryPush = true;
}

function clearPointerDeselected(el) {
    if (el?.dataset) delete el.dataset.justDeselected;
}

function markPointerDeselected(el, event) {
    if (!el) return;
    if (!event || event.detail !== 0) {
        if (el.dataset) el.dataset.justDeselected = '1';
        el.addEventListener?.('pointerleave', () => clearPointerDeselected(el), { once: true });
        el.addEventListener?.('mouseleave', () => clearPointerDeselected(el), { once: true });
        el.blur?.();
    }
}

function isQuickFrontierCategory(cat = state.currentCategory) {
    return String(cat || '').startsWith('前沿算法 / ');
}

function hasFixedTimeScope() {
    return state.monthExplicit || state.currentDate || state.currentSeenDate
        || state.extraFilters?.window || state.extraFilters?.seen_window;
}

function needsAllMonths() {
    return searchExpandsScope(state.searchTerm) || state.extraFilters?.kw || state.extraFilters?.saved;
}

function selectCategory(category) {
    const wasFrontier = isQuickFrontierCategory();
    state.currentCategory = category;
    if (isQuickFrontierCategory() && !hasFixedTimeScope() && !needsAllMonths()) {
        if (state.loadedMonth === 'frontier') return applyFilters();
        captureScopeBeforeEscalation();
        state.currentMonth = state.defaultMonth;
        syncMonthControls();
        return loadFrontierData();
    }
    const restored = maybeRestoreEscalatedScope();
    if (restored) return restored;
    // A deep link has no saved escalation context. Leave the subset (or its network fallback)
    // before applying ordinary categories to avoid filtering only frontier papers.
    if (state.loadedMonth === 'frontier'
        || (wasFrontier && !hasFixedTimeScope() && !needsAllMonths() && state.loadedMonth !== state.currentMonth)) {
        return loadMonthData(state.currentMonth);
    }
    return applyFilters();
}

function captureScopeBeforeEscalation() {
    if (state.scopeEscalatedFrom) return;
    state.scopeEscalatedFrom = {
        month: state.currentMonth || state.defaultMonth,
        monthExplicit: Boolean(state.monthExplicit),
        date: state.currentDate || '',
        seenDate: state.currentSeenDate || '',
        window: state.extraFilters?.window || '',
        seenWindow: state.extraFilters?.seen_window || '',
        wasFrontier: state.loadedMonth === 'frontier',
    };
}

function hasActiveEscalationHolder() {
    const extra = state.extraFilters || {};
    const hasQuality = state.currentPdf === 'available'
        || state.currentStatus === 'published'
        || state.currentSpecial === 'early-access'
        || Boolean(extra.code);
    return Boolean(
        hasQuality
        || isQuickFrontierCategory()
        || needsAllMonths()
    );
}

function restoreAfterWindowCleared() {
    // 与无显式时间条件的 URL 回放保持一致。前沿子集由 selectMonth 处理。
    return selectMonth(needsAllMonths() ? 'all' : state.defaultMonth, false);
}

function maybeRestoreEscalatedScope() {
    if (!state.scopeEscalatedFrom || hasActiveEscalationHolder()) return null;
    const saved = state.scopeEscalatedFrom;
    state.scopeEscalatedFrom = null;
    if (saved.seenWindow) {
        state.extraFilters.seen_window = saved.seenWindow;
        state.currentMonth = 'all';
        state.currentDate = '';
        state.currentSeenDate = '';
        state.monthExplicit = false;
        syncMonthControls();
        return loadMonthData('all');
    }
    if (saved.seenDate) {
        return selectSeenDate(saved.seenDate);
    }
    if (saved.window) {
        state.extraFilters.window = saved.window;
        state.currentMonth = 'all';
        state.currentDate = '';
        state.currentSeenDate = '';
        state.monthExplicit = false;
        syncMonthControls();
        return loadMonthData('all');
    }
    if (saved.date) {
        return selectDate(saved.date);
    }
    if (saved.wasFrontier && isQuickFrontierCategory()) {
        state.currentMonth = state.defaultMonth;
        state.monthExplicit = false;
        syncMonthControls();
        return loadFrontierData();
    }
    return selectMonth(saved.month || state.defaultMonth, Boolean(saved.monthExplicit));
}

function selectMonth(month, explicit = true, { keepEscalation = false } = {}) {
    if (!keepEscalation) state.scopeEscalatedFrom = null;
    state.currentMonth = month;
    state.currentDate = '';
    state.currentSeenDate = '';
    state.timeYear = '';
    if (state.extraFilters) {
        delete state.extraFilters.window;
        delete state.extraFilters.seen_window;
    }
    state.monthExplicit = explicit;
    syncMonthControls();
    if (!explicit && month === state.defaultMonth && isQuickFrontierCategory() && !needsAllMonths()) {
        return loadFrontierData();
    }
    return loadMonthData(month);
}

function selectSeenDate(seenDate) {
    state.scopeEscalatedFrom = null;
    state.timeYear = '';
    navigateToSeenDate(seenDate);
    if (!state.currentSeenDate) {
        return restoreAfterWindowCleared();
    }
    return loadMonthData('all');
}

function selectDate(date) {
    if (!date) return restoreAfterWindowCleared();
    state.scopeEscalatedFrom = null;
    state.timeYear = '';
    if (state.extraFilters) {
        delete state.extraFilters.window;
        delete state.extraFilters.seen_window;
    }
    navigateToDate(date);
    return loadMonthData(state.currentMonth);
}

function applyFilters() {
    filterAndSortPapers();
}

document.addEventListener('click', async event => {
    const resetBadge = event.target.closest('[data-reset-bento]');
    if (resetBadge) {
        event.stopPropagation();
        markHistoryPush();
        const kind = resetBadge.dataset.resetBento;
        if (kind === 'day' || kind === 'month') return restoreAfterWindowCleared();
        if (kind === 'radar') {
            state.currentCategory = 'all';
            const restored = maybeRestoreEscalatedScope();
            if (restored) return restored;
            if (state.loadedMonth === 'frontier' || (!hasFixedTimeScope() && !needsAllMonths())) {
                const targetMonth = state.monthExplicit ? state.currentMonth : state.defaultMonth;
                return selectMonth(targetMonth, Boolean(state.monthExplicit));
            }
            applyFilters();
            return;
        }
        if (kind === 'quality') {
            state.currentPdf = 'all';
            state.currentStatus = 'all';
            state.currentSpecial = '';
            delete state.extraFilters.code;
            const codeCheckbox = document.getElementById('hasCode');
            if (codeCheckbox) codeCheckbox.checked = false;
            setSegmentedActive(dom.pdfBtns, 'pdf', 'all');
            setSegmentedActive(dom.statusBtns, 'status', 'all');
            const restored = maybeRestoreEscalatedScope();
            if (restored) return restored;
            applyFilters();
            return;
        }
    }

    const monthButton = event.target.closest('.month-btn');
    if (monthButton) {
        markHistoryPush();
        await selectMonth(monthButton.dataset.month);
    }
    if (event.target.closest('#show-month-results')) {
        markHistoryPush();
        await selectCalendarMonth(state.currentMonth);
    }

    const quickDay = event.target.closest('[data-quick-day]');
    if (quickDay) {
        markHistoryPush();
        const mode = quickDay.dataset.quickDay;
        const today = localToday();
        if (mode === 'today') {
            if (state.currentDate || state.currentSeenDate || state.extraFilters?.window || state.extraFilters?.seen_window) {
                markPointerDeselected(quickDay, event);
                return selectDate('');
            }
            clearPointerDeselected(quickDay);
            return selectDate(today);
        }
        if (mode === 'yesterday') {
            const yd = shiftIsoDay(today, -1);
            if (state.currentDate === yd) {
                markPointerDeselected(quickDay, event);
                return selectDate('');
            }
            clearPointerDeselected(quickDay);
            return selectDate(yd);
        }
    }

    const quickSeen = event.target.closest('[data-quick-seen]');
    if (quickSeen) {
        markHistoryPush();
        const mode = quickSeen.dataset.quickSeen;
        const latestSeen = getLatestSeenDate();
        const prevSeen = getPrevSeenDate();
        const targetSeen = mode === 'prev' ? prevSeen : latestSeen;
        if (state.currentSeenDate === targetSeen) {
            markPointerDeselected(quickSeen, event);
            return selectSeenDate('');
        }
        clearPointerDeselected(quickSeen);
        return selectSeenDate(targetSeen);
    }

    const quickSeenWin = event.target.closest('[data-quick-seen-window]');
    if (quickSeenWin) {
        markHistoryPush();
        state.scopeEscalatedFrom = null;
        const winVal = quickSeenWin.dataset.quickSeenWindow;
        if (state.extraFilters.seen_window === winVal) {
            markPointerDeselected(quickSeenWin, event);
            delete state.extraFilters.seen_window;
            return restoreAfterWindowCleared();
        }
        clearPointerDeselected(quickSeenWin);
        delete state.extraFilters.window;
        state.extraFilters.seen_window = winVal;
        state.currentMonth = 'all';
        state.currentDate = '';
        state.currentSeenDate = '';
        state.monthExplicit = false;
        syncMonthControls();
        return loadMonthData('all');
    }

    const quickMonth = event.target.closest('[data-quick-month]');
    if (quickMonth) {
        markHistoryPush();
        if (quickMonth.dataset.quickMonth === 'current') {
            const homeMonth = isCalendarMonth(state.defaultMonth) ? state.defaultMonth : localToday().slice(0, 7);
            if (state.currentMonth === homeMonth && state.monthExplicit) {
                markPointerDeselected(quickMonth, event);
                return restoreAfterWindowCleared();
            }
            if (state.currentMonth !== homeMonth || hasFixedTimeScope()) {
                clearPointerDeselected(quickMonth);
                return selectCalendarMonth(homeMonth);
            }
            clearPointerDeselected(quickMonth);
            return selectMonth(homeMonth, true);
        }
        const alreadyAll = state.monthExplicit && !state.currentDate && !state.currentSeenDate && !state.extraFilters?.window && !state.extraFilters?.seen_window && state.currentMonth === 'all';
        if (alreadyAll) {
            markPointerDeselected(quickMonth, event);
            return restoreAfterWindowCleared();
        }
        clearPointerDeselected(quickMonth);
        return selectMonth('all', true);
    }

    const quickWin = event.target.closest('[data-quick-window]');
    if (quickWin) {
        markHistoryPush();
        state.scopeEscalatedFrom = null;
        const winVal = quickWin.dataset.quickWindow;
        if (state.extraFilters.window === winVal) {
            markPointerDeselected(quickWin, event);
            delete state.extraFilters.window;
            return restoreAfterWindowCleared();
        }
        clearPointerDeselected(quickWin);
        delete state.extraFilters.seen_window;
        state.extraFilters.window = winVal;
        state.currentMonth = 'all';
        state.currentDate = '';
        state.currentSeenDate = '';
        state.monthExplicit = false;
        syncMonthControls();
        return loadMonthData('all');
    }

    const quickCat = event.target.closest('[data-quick-cat]');
    if (quickCat) {
        markHistoryPush();
        const cat = quickCat.dataset.quickCat;
        const nextCat = state.currentCategory === cat ? 'all' : cat;
        if (nextCat === 'all') markPointerDeselected(quickCat, event);
        else clearPointerDeselected(quickCat);
        return selectCategory(nextCat);
    }

    const quickCode = event.target.closest('[data-quick-code]');
    if (quickCode) {
        markHistoryPush();
        const next = !state.extraFilters.code;
        const codeCheckbox = document.getElementById('hasCode');
        if (codeCheckbox) codeCheckbox.checked = next;
        if (next) {
            clearPointerDeselected(quickCode);
            state.extraFilters.code = '1';
        } else {
            markPointerDeselected(quickCode, event);
            delete state.extraFilters.code;
            const restored = maybeRestoreEscalatedScope();
            if (restored) return restored;
        }
        applyFilters();
    }
});

dom.dailyDatePicker?.addEventListener('change', function() {
    markHistoryPush();
    if (!this.value || (this.value === localToday() && state.currentDate)) {
        return selectDate('');
    }
    return selectDate(this.value);
});

// 发表日期切换按钮 — ◀ ▶ 加减一天（回到今天自动恢复默认状态，不再残留恢复提示）
const _dateOffset = (days) => {
    const date = state.currentDate || dom.dailyDatePicker?.value || localToday();
    let d = new Date(date);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(d.getTime()) || d.toISOString().slice(0, 10) !== date) {
        d = new Date(localToday());
    }
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
};
function _shiftDate(days) {
    markHistoryPush();
    const nextDate = _dateOffset(days);
    if (nextDate === localToday()) {
        return selectDate('');
    }
    return selectDate(nextDate);
}
if (document.getElementById('datePrevBtn')) {
    document.getElementById('datePrevBtn').addEventListener('click', () => _shiftDate(-1));
    document.getElementById('dateNextBtn').addEventListener('click', () => _shiftDate(1));
}

function selectCalendarMonth(month) {
    if (isCalendarMonth(month)) {
        const homeMonth = isCalendarMonth(state.defaultMonth) ? state.defaultMonth : localToday().slice(0, 7);
        // 全库检索或前沿分类下，明确选择本月也要写入 URL，否则刷新会恢复跨月范围。
        if (month === homeMonth && !needsAllMonths() && !isQuickFrontierCategory()) {
            return selectMonth(homeMonth, false);
        }
        return selectMonth(month, true);
    }
    if (dom.monthlyPicker) dom.monthlyPicker.value = activeCardMonth();
}

document.getElementById('monthPrevBtn')?.addEventListener('click', () => {
    markHistoryPush();
    return selectCalendarMonth(shiftMonth(activeCardMonth(), -1));
});
document.getElementById('monthNextBtn')?.addEventListener('click', () => {
    markHistoryPush();
    return selectCalendarMonth(shiftMonth(activeCardMonth(), 1));
});
dom.monthlyPicker?.addEventListener('change', function() {
    markHistoryPush();
    return selectCalendarMonth(this.value);
});

// Summary action 卡片
dom.summaryActions.forEach(card => {
    card.addEventListener('click', async function(event) {
        if (event.target.closest('[data-reset-bento]')) return;
        const action = this.dataset.summaryAction;
        const wasActive = summaryActionIsActive(action);
        if (action === 'today') {
            if (!event.target.closest('.today-date-controls')) {
                markHistoryPush();
                state.scopeEscalatedFrom = null;
                if (wasActive) {
                    markPointerDeselected(this, event);
                    await restoreAfterWindowCleared();
                } else {
                    clearPointerDeselected(this);
                    const pickerVal = dom.dailyDatePicker?.value || '';
                    const targetDate = /^\d{4}-\d{2}-\d{2}$/.test(pickerVal) ? pickerVal : localToday();
                    await selectDate(targetDate);
                }
            }
            return;
        }

        if (action === 'month') {
            if (!event.target.closest('.month-date-controls')) {
                markHistoryPush();
                state.scopeEscalatedFrom = null;
                if (wasActive) {
                    markPointerDeselected(this, event);
                    await restoreAfterWindowCleared();
                } else {
                    clearPointerDeselected(this);
                    await selectMonth(activeCardMonth(), true);
                }
            }
            return;
        }

        markHistoryPush();
        if (wasActive) markPointerDeselected(this, event);
        else clearPointerDeselected(this);
        if (action === 'pdf') {
            state.currentPdf = wasActive ? 'all' : 'available';
            setSegmentedActive(dom.pdfBtns, 'pdf', state.currentPdf);
        } else if (action === 'published') {
            state.currentStatus = wasActive ? 'all' : 'published';
            setSegmentedActive(dom.statusBtns, 'status', state.currentStatus);
        } else if (action === 'smart-cfd') {
            state.currentCategory = wasActive ? 'all' : '流体力学 / 智能CFD';
            if (state.loadedMonth === 'frontier') {
                const targetMonth = state.monthExplicit ? state.currentMonth : state.defaultMonth;
                await loadMonthData(targetMonth);
                return;
            }
        } else if (action === 'early-access') {
            state.currentSpecial = wasActive ? '' : 'early-access';
        }

        if (wasActive) {
            const restored = maybeRestoreEscalatedScope();
            if (restored) {
                await restored;
                return;
            }
        }
        applyFilters();
    });
});

// 发表状态按钮
dom.statusBtns.forEach(btn => {
    btn.addEventListener('click', function() {
        markHistoryPush();
        dom.statusBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
        state.currentStatus = this.dataset.status;
        if (state.currentStatus === 'all') {
            const restored = maybeRestoreEscalatedScope();
            if (restored) return;
        }
        applyFilters();
    });
});

// PDF 按钮
dom.pdfBtns.forEach(btn => {
    btn.addEventListener('click', function() {
        markHistoryPush();
        dom.pdfBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
        state.currentPdf = this.dataset.pdf;
        if (state.currentPdf === 'all') {
            const restored = maybeRestoreEscalatedScope();
            if (restored) return;
        }
        applyFilters();
    });
});

// 语言按钮
dom.languageBtns.forEach(btn => {
    btn.addEventListener('click', function() {
        markHistoryPush();
        dom.languageBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
        state.currentLanguage = this.dataset.language;
        applyFilters();
    });
});

// 分类导航 — 事件委托（由 renderCategoryNav 生成的按钮）
if (dom.categoryFilters) {
    dom.categoryFilters.addEventListener('click', function(e) {
        const backButton = e.target.closest('[data-category-back]');
        const categoryButton = e.target.closest('.category-btn');

        if (backButton || categoryButton) {
            markHistoryPush();
            return selectCategory(backButton?.dataset.categoryBack || categoryButton?.dataset.category || 'all');
        }
    });
}

// 排序按钮
dom.sortBtns.forEach(btn => {
    btn.addEventListener('click', function(e) {
        e.preventDefault();
        markHistoryPush();
        dom.sortBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
        state.currentSort = this.dataset.sort;
        applyFilters();
    });
});

// 搜索输入与清空按钮（未显式锁定单月时，输入搜索词自动检索全库；清空后自动恢复原范围）
let searchTimer;
let searchSessionPushed = false;
const clearSearchBtn = document.getElementById('clearSearchBtn');

function applySearchQueryChange() {
    const trimmed = state.searchTerm.trim();
    if (trimmed) {
        if (!hasFixedTimeScope() && !needsAllMonths() && state.currentMonth === 'all' && state.defaultMonth !== 'all') {
            return selectMonth(state.defaultMonth, false);
        }
        if (!hasFixedTimeScope() && needsAllMonths() && state.currentMonth !== 'all') {
            captureScopeBeforeEscalation();
            state.currentMonth = 'all';
            syncMonthControls();
            return loadMonthData('all');
        }
        if (state.currentMonth !== 'all' && typeof ensureMonthAbstracts === 'function' && globalThis.window?.LITE_MONTHS_ENABLED) {
            const month = state.currentMonth;
            ensureMonthAbstracts(month).then?.(updated => {
                if (state.currentMonth !== month || state.searchTerm.trim() !== trimmed) return;
                if (updated || (typeof hasMonthAbstractFailed === 'function' && hasMonthAbstractFailed(month))) applyFilters();
            });
        }
        return applyFilters();
    }
    const restored = maybeRestoreEscalatedScope();
    if (restored) return restored;
    if (state.currentMonth === 'all' && !state.monthExplicit && !state.currentSeenDate && !state.extraFilters?.window && !state.extraFilters?.seen_window && !state.extraFilters?.saved && !state.extraFilters?.kw) {
        return selectMonth(state.defaultMonth, false);
    }
    return applyFilters();
}

if (dom.searchInput) {
    dom.searchInput.addEventListener?.('blur', () => {
        searchSessionPushed = false;
    });
    dom.searchInput.addEventListener('input', function() {
        if (clearSearchBtn) clearSearchBtn.hidden = !this.value;
        clearTimeout(searchTimer);
        if (typeof cancelAbstractSearch === 'function') cancelAbstractSearch();
        state.lastAbstractSearchReport = null;
        state.gallerySearchOrigin = null;
        if (!this.value) {
            searchSessionPushed = false;
            markHistoryPush();
            state.searchTerm = '';
            applySearchQueryChange();
            return;
        }
        searchTimer = setTimeout(() => {
            if (!searchSessionPushed) {
                markHistoryPush();
                searchSessionPushed = true;
            }
            state.searchTerm = this.value.toLowerCase();
            applySearchQueryChange();
        }, 180);
    });
}
clearSearchBtn?.addEventListener('click', () => {
    clearTimeout(searchTimer);
    if (typeof cancelAbstractSearch === 'function') cancelAbstractSearch();
    state.lastAbstractSearchReport = null;
    state.gallerySearchOrigin = null;
    searchSessionPushed = false;
    markHistoryPush();
    state.searchTerm = '';
    if (dom.searchInput) {
        dom.searchInput.value = '';
        dom.searchInput.focus();
    }
    clearSearchBtn.hidden = true;
    applySearchQueryChange();
});

// 快捷键浏览：左手游戏键位 `w/s` 上下切换卡片，`a` 展开摘要，`d` 打开正文，`e` 已读，`f` 收藏，`x` 勾选，`/` 搜索，`?` 面板
const shortcutModal = document.getElementById('shortcutModal');
const scoringModal = document.getElementById('scoringModal');
let lastDialogTrigger = null;
function bindModalFocusTrap(modalEl) {
    modalEl?.addEventListener?.('keydown', event => {
        if (event.key !== 'Tab' || modalEl.hidden) return;
        const focusables = Array.from(
            modalEl.querySelectorAll?.('button:not([hidden]):not([disabled]), [href], [tabindex]:not([tabindex="-1"])') || []
        );
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus?.();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus?.();
        }
    });
}
bindModalFocusTrap(shortcutModal);
bindModalFocusTrap(scoringModal);
function toggleShortcutModal(forceOpen) {
    if (!shortcutModal) return;
    const next = typeof forceOpen === 'boolean' ? forceOpen : shortcutModal.hidden;
    if (next) lastDialogTrigger = document.activeElement;
    shortcutModal.hidden = !next;
    if (next) {
        document.getElementById('closeShortcutModal')?.focus?.();
    } else if (lastDialogTrigger && typeof lastDialogTrigger.focus === 'function') {
        const el = lastDialogTrigger;
        lastDialogTrigger = null;
        el.focus();
    }
}
function toggleScoringModal(forceOpen) {
    if (!scoringModal) return;
    const next = typeof forceOpen === 'boolean' ? forceOpen : scoringModal.hidden;
    if (next) lastDialogTrigger = document.activeElement;
    scoringModal.hidden = !next;
    if (next) {
        if (typeof renderMathInNode === 'function') renderMathInNode(scoringModal);
        document.getElementById('closeScoringModal')?.focus?.();
    } else if (lastDialogTrigger && typeof lastDialogTrigger.focus === 'function') {
        const el = lastDialogTrigger;
        lastDialogTrigger = null;
        el.focus();
    }
}
document.getElementById('shortcutHelpBtn')?.addEventListener('click', () => toggleShortcutModal());
document.getElementById('closeShortcutModal')?.addEventListener('click', () => toggleShortcutModal(false));
shortcutModal?.addEventListener('click', e => {
    if (e.target === shortcutModal) toggleShortcutModal(false);
});
document.getElementById('scoringHelpBtn')?.addEventListener('click', () => toggleScoringModal());
document.getElementById('closeScoringModal')?.addEventListener('click', () => toggleScoringModal(false));
scoringModal?.addEventListener('click', e => {
    if (e.target === scoringModal) toggleScoringModal(false);
});

function focusPaperCardAt(index) {
    const total = state.filteredPapers?.length || 0;
    if (!total || !dom.papersContainer?.querySelectorAll) return null;
    const clamped = Math.max(0, Math.min(index, total - 1));
    while (state.loadedCount <= clamped && state.loadedCount < total) {
        loadMorePapers();
    }
    const cards = Array.from(dom.papersContainer.querySelectorAll('.paper-card'));
    if (!cards.length) return null;
    const targetCard = cards[Math.min(clamped, cards.length - 1)];
    cards.forEach(c => c.classList?.remove?.('card-kb-focus'));
    targetCard.classList?.add?.('card-kb-focus');
    targetCard.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    state.focusedCardIndex = clamped;
    return targetCard;
}

function keyboardCardIndex(cards) {
    const highlighted = cards.findIndex(card => card.classList?.contains?.('card-kb-focus'));
    if (highlighted >= 0) return highlighted;
    const focused = cards.indexOf(document.activeElement?.closest?.('.paper-card'));
    if (focused >= 0) return focused;
    return cards.findIndex(card => card.classList?.contains?.('card-spotlight'));
}

dom.papersContainer?.addEventListener?.('focusin', event => {
    const card = event.target.closest?.('.paper-card');
    if (!card) return;
    const cards = Array.from(dom.papersContainer.querySelectorAll('.paper-card'));
    state.focusedCardIndex = cards.indexOf(card);
    cards.forEach(el => el.classList.toggle('card-kb-focus', el === card));
});

function getActiveKeyboardCard() {
    if (!dom.papersContainer?.querySelectorAll) return null;
    const cards = Array.from(dom.papersContainer.querySelectorAll('.paper-card'));
    if (!cards.length) return null;
    const idx = Math.max(0, keyboardCardIndex(cards));
    state.focusedCardIndex = idx;
    cards.forEach((c, i) => c.classList?.toggle?.('card-kb-focus', i === idx));
    return cards[idx];
}

document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
    const activeEl = document.activeElement;
    const activeTag = activeEl?.tagName;
    const inEditable = activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT' || activeEl?.isContentEditable;

    if (event.key === 'Escape') {
        if (shortcutModal && !shortcutModal.hidden) {
            event.preventDefault();
            return toggleShortcutModal(false);
        }
        if (scoringModal && !scoringModal.hidden) {
            event.preventDefault();
            return toggleScoringModal(false);
        }
        if (isFloatingNavOpen) {
            event.preventDefault();
            closeFloatingNavConsole();
            return;
        }
        if (typeof closeGalleryOverlaysOnEscape === 'function' && closeGalleryOverlaysOnEscape()) {
            event.preventDefault();
            return;
        }
        if (inEditable) activeEl.blur?.();
        return;
    }

    if (inEditable || [shortcutModal, scoringModal, document.getElementById('galleryTimelineModal')]
        .some(modal => modal && !modal.hidden)) return;

    const lowerKey = event.key.length === 1 ? event.key.toLowerCase() : event.key;

    if (lowerKey === '/') {
        event.preventDefault();
        dom.searchInput?.focus();
        dom.searchInput?.select?.();
        return;
    }
    if (event.key === '?') {
        event.preventDefault();
        toggleShortcutModal();
        return;
    }
    if (lowerKey === 'w' || lowerKey === 's') {
        if (!(state.filteredPapers?.length)) return;
        event.preventDefault();
        const base = keyboardCardIndex(Array.from(dom.papersContainer?.querySelectorAll?.('.paper-card') || []));
        const nextIdx = lowerKey === 's' ? base + 1 : Math.max(0, base - 1);
        focusPaperCardAt(nextIdx);
        return;
    }
    if (['a', 'd', 'e', 'f', 'x'].includes(lowerKey)) {
        const card = getActiveKeyboardCard();
        if (!card) return;
        event.preventDefault();
        if (lowerKey === 'a') {
            const details = card.querySelector?.('.paper-abstract details');
            if (details) details.open = !details.open;
        } else if (lowerKey === 'd') {
            const link = card.querySelector?.('.paper-title a');
            if (link?.href) link.click?.();
        } else if (lowerKey === 'e') {
            card.querySelector?.('.toggle-read-btn')?.click?.();
        } else if (lowerKey === 'f') {
            card.querySelector?.('.favorite-paper')?.click?.();
        } else if (lowerKey === 'x') {
            const cb = card.querySelector?.('.paper-checkbox');
            if (cb) {
                cb.checked = !cb.checked;
                cb.dispatchEvent?.(new Event('change', { bubbles: true }));
            }
        }
    }
});

// 论文复选框 — 事件委托
if (dom.papersContainer) {
    dom.papersContainer.addEventListener('change', function(e) {
        if (e.target.classList.contains('paper-checkbox')) {
            const card = e.target.closest('.paper-card');
            if (e.target.checked) {
                state.selectedPaperIds.add(e.target.dataset.paperId);
                card?.classList.add('is-selected');
            } else {
                state.selectedPaperIds.delete(e.target.dataset.paperId);
                card?.classList.remove('is-selected');
            }
            updateSelectedCount();
        }
    });
}

// 全选/清空按钮
if (dom.selectAllBtn) {
    dom.selectAllBtn.addEventListener('click', function() {
        state.filteredPapers.slice(0, state.loadedCount).forEach(paper => state.selectedPaperIds.add(String(paper.id || '')));
        document.querySelectorAll('.paper-checkbox').forEach(cb => {
            cb.checked = true;
            cb.closest('.paper-card')?.classList.add('is-selected');
        });
        updateSelectedCount();
        showNotice(`✓ 已选中当前已加载的 ${state.selectedPaperIds.size} 篇论文`);
    });
}

if (dom.clearAllBtn) {
    dom.clearAllBtn.addEventListener('click', function() {
        state.selectedPaperIds.clear();
        document.querySelectorAll('.paper-checkbox').forEach(cb => {
            cb.checked = false;
            cb.closest('.paper-card')?.classList.remove('is-selected');
        });
        updateSelectedCount();
    });
}

// 导出按钮
if (dom.exportBtn) {
    dom.exportBtn.addEventListener('click', function(e) {
        e.preventDefault();
        downloadSelectedPDFs();
    });
}

// 复制 DOI 按钮
const copyDoiBtn = document.getElementById('copyDoiBtn');
if (copyDoiBtn) {
    copyDoiBtn.addEventListener('click', function(e) {
        e.preventDefault();
        copySelectedDOIs();
    });
}

// Research tools and additional filters
state.favorites = localPaperIDs('favorites');
state.readPapers = localPaperIDs('read');

function updatePaperMark(card, key, active) {
    if (key === 'read') {
        card.classList.toggle?.('paper-read', active);
        const badge = card.querySelector('.read-badge');
        if (badge) badge.hidden = !active;
    }
    const button = card.querySelector(key === 'read' ? '.toggle-read-btn' : '.favorite-paper');
    if (!button || button.getAttribute?.('aria-pressed') === String(active)) return;
    if (key === 'read') {
        button.innerHTML = typeof renderReadBtnInner === 'function' ? renderReadBtnInner(active) : (active ? '✓ 已读' : '标已读');
    } else {
        button.textContent = active ? '★ 已收藏' : '☆ 收藏';
    }
    button.setAttribute('aria-pressed', String(active));
    button.classList.toggle('is-active', active);
}

function syncPaperMarks(key, refresh = false) {
    const isRead = key === 'read';
    const ids = isRead ? state.readPapers : state.favorites;
    localPaperIDs(key, ids, {
        refresh,
        onChange() {
            if (isRead ? state.extraFilters.unread : state.extraFilters.saved) {
                filterAndSortPapers({ preserve: true });
            } else if (!isRead) {
                renderExtraFilters();
            }
            dom.papersContainer?.querySelectorAll?.('.paper-card').forEach(card => {
                updatePaperMark(card, key, ids.has(card.dataset.paperId));
            });
        },
        onError() {
            showNotice((isRead ? '已读状态' : '收藏') + '仅在当前页面生效，未能保存到浏览器。请检查存储空间或网站权限。');
        },
    });
}

function refreshPaperMarks(storageKey) {
    if (storageKey === null || storageKey === 'dailypaper.favorites') syncPaperMarks('favorites', true);
    if (storageKey === null || storageKey === 'dailypaper.read') syncPaperMarks('read', true);
}
window.addEventListener?.('storage', event => refreshPaperMarks(event.key));
window.addEventListener?.('pageshow', event => {
    if (event.persisted) refreshPaperMarks(null);
});

function changeExtra(key, value) {
    markHistoryPush();
    if (value) {
        state.extraFilters[key] = value;
    } else {
        delete state.extraFilters[key];
        const restored = maybeRestoreEscalatedScope();
        if (restored) return restored;
    }
    applyFilters();
}

document.getElementById('venueTier')?.addEventListener('change', event => changeExtra('tier', event.target.value));
document.getElementById('sourceGroup')?.addEventListener('change', event => changeExtra('source', event.target.value));
document.getElementById('hasCode')?.addEventListener('change', event => changeExtra('code', event.target.checked ? '1' : ''));
document.getElementById('myFavorites')?.addEventListener('click', () => {
    markHistoryPush();
    if (state.extraFilters.saved) {
        delete state.extraFilters.saved;
        const restored = maybeRestoreEscalatedScope();
        if (restored) return restored;
        if (state.currentMonth === 'all' && !hasFixedTimeScope() && !needsAllMonths()) {
            return restoreAfterWindowCleared();
        }
        return applyFilters();
    }
    if (!state.currentDate && !state.currentSeenDate && !state.extraFilters.window && !state.extraFilters.seen_window && !state.monthExplicit && state.currentMonth !== 'all') {
        captureScopeBeforeEscalation();
        state.extraFilters.saved = '1';
        return selectMonth('all', false, { keepEscalation: true });
    }
    state.extraFilters.saved = '1';
    applyFilters();
});

// 隐藏已读开关
document.getElementById('hideReadBtn')?.addEventListener('click', () => {
    changeExtra('unread', state.extraFilters.unread ? '' : '1');
});

// 一键展开 / 收起全部摘要
const toggleAllAbstractsBtn = document.getElementById('toggleAllAbstractsBtn');
toggleAllAbstractsBtn?.addEventListener('click', () => {
    state.abstractsExpanded = !state.abstractsExpanded;
    toggleAllAbstractsBtn.setAttribute('aria-pressed', String(state.abstractsExpanded));
    toggleAllAbstractsBtn.classList.toggle('active', state.abstractsExpanded);
    toggleAllAbstractsBtn.textContent = state.abstractsExpanded ? '收起全部摘要' : '展开全部摘要';
    const pendingMonths = new Map();
    document.querySelectorAll('#papers-container .paper-abstract details').forEach(el => {
        el.open = state.abstractsExpanded;
        if (state.abstractsExpanded) {
            const pEl = el.querySelector?.('p');
            const m = pEl?.getAttribute?.('data-paper-month');
            if (pEl?.hasAttribute?.('data-lazy-abstract') && m) {
                const isHead = pEl.getAttribute?.('data-abs-head') === '1';
                pendingMonths.set(m, (pendingMonths.get(m) ?? true) && isHead);
            } else if (pEl && typeof renderMathInNode === 'function') {
                renderMathInNode(pEl);
            }
        }
    });
    if (typeof ensureMonthAbstracts === 'function') {
        pendingMonths.forEach((preferHead, m) => ensureMonthAbstracts(m, undefined, { preferHead }));
    }
});

dom.papersContainer?.addEventListener?.('toggle', event => {
    const details = event.target;
    if (details?.tagName === 'DETAILS' && details.open) {
        const pEl = details.querySelector?.('p');
        const m = pEl?.getAttribute?.('data-paper-month');
        if (pEl?.hasAttribute?.('data-lazy-abstract') && m && typeof ensureMonthAbstracts === 'function') {
            const preferHead = pEl.getAttribute?.('data-abs-head') === '1';
            ensureMonthAbstracts(m, undefined, { preferHead });
        } else if (pEl && typeof renderMathInNode === 'function') {
            renderMathInNode(pEl);
        }
    }
}, true);

// 舒适视图 / 紧凑视图密度切换
const densityToggleBtn = document.getElementById('densityToggleBtn');
function syncDensityUI() {
    const compact = state.density === 'compact';
    document.body?.classList?.toggle('density-compact', compact);
    if (densityToggleBtn) {
        densityToggleBtn.setAttribute('aria-pressed', String(compact));
        densityToggleBtn.classList.toggle('active', compact);
        densityToggleBtn.textContent = compact ? '紧凑视图' : '舒适视图';
    }
}
try {
    if (typeof localStorage !== 'undefined' && localStorage.getItem('dailypaper.density') === 'compact') {
        state.density = 'compact';
        syncDensityUI();
    }
} catch (_) {}
densityToggleBtn?.addEventListener('click', () => {
    state.density = state.density === 'compact' ? 'comfortable' : 'compact';
    try { localStorage.setItem('dailypaper.density', state.density); } catch (_) {}
    syncDensityUI();
    showNotice(state.density === 'compact' ? '已切换为紧凑高密度扫描视图' : '已切换为舒适精读卡片视图');
});

// 随机漫游高分论文
document.getElementById('randomPaperBtn')?.addEventListener('click', () => {
    const pool = state.filteredPapers || [];
    if (!pool.length) {
        showNotice('当前筛选下没有可漫游的论文');
        return;
    }
    const candidates = [...pool]
        .sort((a, b) => recommendationScore(b) - recommendationScore(a))
        .slice(0, Math.min(25, pool.length));
    const chosen = candidates[Math.floor(Math.random() * candidates.length)];
    const targetIdx = pool.indexOf(chosen);
    while (state.loadedCount <= targetIdx && state.loadedCount < pool.length) {
        loadMorePapers();
    }
    const escaped = String(chosen.id || '').replace(/"/g, '\\"');
    const card = dom.papersContainer?.querySelector(`.paper-card[data-paper-id="${escaped}"]`);
    if (card) {
        document.querySelectorAll('.paper-card.card-spotlight').forEach(c => c.classList.remove('card-spotlight'));
        card.classList.add('card-spotlight');
        const details = card.querySelector('.paper-abstract details');
        if (details) details.open = true;
        card.scrollIntoView({ behavior: 'smooth', block: 'center' });
        showNotice(`已为你定位高推荐分论文（${recommendationScore(chosen).toFixed(1)} 分）`);
    }
});

document.getElementById('timeWindows')?.addEventListener('click', event => {
    const button = event.target.closest('[data-window], [data-year]');
    if (!button) return;
    if (button.dataset.year) {
        state.timeYear = button.dataset.year;
        return renderExtraFilters();
    }
    markHistoryPush();
    state.scopeEscalatedFrom = null;
    if (state.extraFilters.window === button.dataset.window) {
        delete state.extraFilters.window;
        return restoreAfterWindowCleared();
    }
    delete state.extraFilters.seen_window;
    state.extraFilters.window = button.dataset.window;
    state.currentMonth = 'all';
    state.currentDate = '';
    state.currentSeenDate = '';
    state.monthExplicit = false;
    syncMonthControls();
    return loadMonthData('all');
});

const segmentedFilters = {
    pdf: ['currentPdf', dom.pdfBtns],
    status: ['currentStatus', dom.statusBtns],
    language: ['currentLanguage', dom.languageBtns],
    sort: ['currentSort', dom.sortBtns],
};
function clearFilterByKey(key) {
    if (!key) return;
    markHistoryPush();
    if (key === 'all' || segmentedFilters[key]) {
        for (const [name, [field, buttons]] of Object.entries(segmentedFilters)) {
            if (key !== 'all' && key !== name) continue;
            state[field] = name === 'sort' ? 'date-desc' : 'all';
            setSegmentedActive(buttons, name, state[field]);
        }
    }
    if (key === 'category') return selectCategory('all');
    if (key === 'all') state.currentCategory = 'all';
    if (key === 'all' || key === 'special') state.currentSpecial = '';
    if (key === 'all' || key === 'q') {
        clearTimeout(searchTimer);
        if (typeof cancelAbstractSearch === 'function') cancelAbstractSearch();
        state.lastAbstractSearchReport = null;
        state.gallerySearchOrigin = null;
        searchSessionPushed = false;
        state.searchTerm = '';
        if (dom.searchInput) dom.searchInput.value = '';
        if (clearSearchBtn) clearSearchBtn.hidden = true;
    }
    if (key === 'all') {
        state.extraFilters = {};
        state.currentSeenDate = '';
        state.currentDate = '';
        state.scopeEscalatedFrom = null;
        return selectMonth(state.defaultMonth, false);
    }
    delete state.extraFilters[key];
    if (['seen', 'window', 'seen_window', 'month', 'date'].includes(key)) {
        return restoreAfterWindowCleared();
    }
    const restored = maybeRestoreEscalatedScope();
    if (restored) return restored;
    if ((key === 'saved' || key === 'q' || key === 'kw') && state.currentMonth === 'all' && !hasFixedTimeScope() && !needsAllMonths()) {
        return restoreAfterWindowCleared();
    }
    applyFilters();
}
document.addEventListener('click', event => {
    const synChip = event.target.closest?.('[data-synonym-query]');
    if (synChip) {
        clearTimeout(searchTimer);
        if (typeof cancelAbstractSearch === 'function') cancelAbstractSearch();
        state.lastAbstractSearchReport = null;
        state.gallerySearchOrigin = null;
        searchSessionPushed = false;
        markHistoryPush();
        state.searchTerm = (synChip.dataset.synonymQuery || '').toLowerCase();
        if (dom.searchInput) dom.searchInput.value = synChip.dataset.synonymQuery || '';
        if (clearSearchBtn) clearSearchBtn.hidden = !state.searchTerm;
        return applySearchQueryChange();
    }
    const searchAbsBtn = event.target.closest?.('[data-search-abstracts]');
    if (searchAbsBtn) {
        if (typeof ensureLoadedAbstractsForSearch === 'function' && state.searchTerm) {
            return ensureLoadedAbstractsForSearch(state.searchTerm);
        }
        return;
    }
    const expandAll = event.target.closest?.('[data-expand-all-months]');
    if (expandAll) {
        markHistoryPush();
        captureScopeBeforeEscalation();
        return selectMonth('all', true, { keepEscalation: true });
    }
    const clearEl = event.target.closest?.('[data-clear-filter]');
    if (clearEl) {
        return clearFilterByKey(clearEl.dataset.clearFilter);
    }
});

dom.papersContainer?.addEventListener('click', event => {
    const retryAbsBtn = event.target.closest?.('[data-retry-abstract-month]');
    if (retryAbsBtn) {
        event.preventDefault();
        const retryMonth = retryAbsBtn.getAttribute('data-retry-abstract-month');
        if (retryMonth) {
            let preferHead = false;
            let hasOpen = false;
            let allOpenHead = true;
            dom.papersContainer?.querySelectorAll?.('p[data-lazy-abstract]')?.forEach?.(pEl => {
                if (pEl.getAttribute?.('data-paper-month') === retryMonth) {
                    pEl.removeAttribute?.('data-abstract-error');
                    pEl.textContent = '正在加载摘要全文…';
                    if (pEl.closest?.('details')?.open) {
                        hasOpen = true;
                        if (pEl.getAttribute?.('data-abs-head') !== '1') {
                            allOpenHead = false;
                        }
                    }
                }
            });
            preferHead = hasOpen && allOpenHead;
            if (typeof ensureMonthAbstracts === 'function') {
                ensureMonthAbstracts(retryMonth, undefined, { preferHead, bypassCache: true });
            }
        }
        return;
    }
    const card = event.target.closest('.paper-card');
    if (!card) return;
    const identifier = card.dataset.paperId;
    const category = event.target.closest('[data-card-category]');
    const keyword = event.target.closest('[data-card-keyword]');
    const scoreBtn = event.target.closest('[data-toggle-score]');
    const copyBibBtn = event.target.closest('[data-copy-bib]');
    const shareBtn = event.target.closest('[data-share-paper]');
    const toggleReadBtn = event.target.closest('[data-toggle-read]');

    if (category) {
        markHistoryPush();
        return selectCategory(category.dataset.cardCategory);
    } else if (keyword) {
        markHistoryPush();
        const clickedKw = String(keyword.dataset.cardKeyword || '').trim();
        if (!clickedKw) return;
        const curKw = String(state.extraFilters?.kw || '').trim();
        if (curKw && curKw.toLowerCase() === clickedKw.toLowerCase()) {
            delete state.extraFilters.kw;
            const restored = maybeRestoreEscalatedScope();
            if (restored) return;
            if (state.currentMonth === 'all' && !hasFixedTimeScope() && !needsAllMonths()) {
                return restoreAfterWindowCleared();
            }
            applyFilters();
            return;
        }
        if (!state.monthExplicit && !state.currentDate && !state.currentSeenDate && !state.extraFilters?.window && !state.extraFilters?.seen_window && state.currentMonth !== 'all') {
            captureScopeBeforeEscalation();
            state.extraFilters.kw = clickedKw;
            selectMonth('all', false, { keepEscalation: true });
            return;
        }
        state.extraFilters.kw = clickedKw;
        applyFilters();
    } else if (scoreBtn) {
        const drawer = card.querySelector('.score-breakdown');
        if (drawer) {
            const nextOpen = drawer.hidden;
            drawer.hidden = !nextOpen;
            scoreBtn.setAttribute('aria-expanded', String(nextOpen));
            scoreBtn.classList.toggle('is-open', nextOpen);
        }
    } else if (copyBibBtn && identifier) {
        const paper = state.allPapersData.find(p => String(p.id || '') === identifier);
        if (paper) {
            copyTextWithFeedback(makeBibTeX([paper]), '✓ 已复制本篇论文的 BibTeX 引用');
        }
    } else if (shareBtn && identifier) {
        const pMonth = shareBtn.dataset.shareMonth || '';
        const hashParts = [];
        if (pMonth && /^\d{4}-/.test(pMonth)) hashParts.push(`month=${encodeURIComponent(pMonth)}`);
        hashParts.push(`paper=${encodeURIComponent(identifier)}`);
        const shareUrl = `${window.location.origin}${window.location.pathname}${window.location.search}#${hashParts.join('&')}`;
        copyTextWithFeedback(shareUrl, '✓ 已复制本篇论文直达链接');
    } else if (toggleReadBtn && identifier) {
        const wasRead = state.readPapers.has(identifier);
        if (wasRead) state.readPapers.delete(identifier);
        else state.readPapers.add(identifier);
        syncPaperMarks('read');
        if (state.extraFilters.unread) {
            applyFilters();
        } else {
            updatePaperMark(card, 'read', !wasRead);
        }
    } else if (event.target.closest('.favorite-paper') && identifier) {
        if (state.favorites.has(identifier)) state.favorites.delete(identifier);
        else state.favorites.add(identifier);
        syncPaperMarks('favorites');
        if (state.extraFilters.saved) applyFilters();
        else {
            updatePaperMark(card, 'favorites', state.favorites.has(identifier));
            renderExtraFilters();
        }
    } else if (event.target.closest('.paper-title a, [data-paper-pdf]') && identifier) {
        state.readPapers.add(identifier);
        syncPaperMarks('read');
        if (state.extraFilters.unread) {
            // 保留本次点击的原生链接打开行为，再从未读列表移除卡片。
            setTimeout(() => {
                if (state.extraFilters.unread) applyFilters();
            }, 0);
            return;
        }
        updatePaperMark(card, 'read', true);
    }
});

document.getElementById('exportBib')?.addEventListener('click', () => {
    const papers = resolveSelectedPapers();
    if (!papers) return;
    if (!papers.length) return showNotice('请先勾选要导出的论文（也可直接点单张卡片右上角的「复制引用」）。');
    const url = URL.createObjectURL(new Blob([makeBibTeX(papers)], {type: 'application/x-bibtex;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'dailypaper-export.bib';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showNotice(`✓ 已导出 ${papers.length} 篇论文的 BibTeX 文件`);
});

document.getElementById('exportRis')?.addEventListener('click', async () => {
    const papers = resolveSelectedPapers();
    if (!papers) return;
    if (!papers.length) return showNotice('请先勾选要导出到 Zotero 的论文。');
    const monthsToHydrate = [...new Set(
        papers
            .filter(paper => paper.has_abstract && !paper.abstract)
            .map(paper => String(paper.month || String(paper.published || '').slice(0, 7)).trim())
            .filter(month => /^(?:\d{4}-(?:\d{2}|unk)|unknown)$/.test(month))
    )];
    let hydrateThrew = false;
    if (monthsToHydrate.length) {
        await Promise.all(monthsToHydrate.map(month => ensureMonthAbstracts(month).catch(() => {
            hydrateThrew = true;
            return false;
        })));
    }
    const failedMonths = monthsToHydrate.filter(month => hasMonthAbstractFailed(month));
    const unresolvedAbstracts = papers.some(paper => paper.has_abstract && !paper.abstract);
    if (hydrateThrew || failedMonths.length > 0 || unresolvedAbstracts) {
        showNotice('⚠️ 摘要按需加载失败，已中止 RIS 导出以避免丢失摘要，请稍后重试。');
        return;
    }
    const url = URL.createObjectURL(new Blob([makeRIS(papers)], {type: 'application/x-research-info-systems;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'dailypaper-export.ris';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showNotice(`✓ 已导出 ${papers.length} 篇论文的 RIS 文件（可直接拖入 Zotero）`);
});

// ===== 导航盘收放 + 下翻任意位置原地弹出（收起不改变当前阅览界面） =====
const navConsole = document.getElementById('navConsole');
const navConsoleAnchor = document.getElementById('navConsoleAnchor');
const navConsoleBody = document.getElementById('navConsoleBody');
const navCollapseToggleBtn = document.getElementById('navCollapseToggleBtn');
const floatingNavTriggerBtn = document.getElementById('floatingNavTriggerBtn');
const navFloatingBackdrop = document.getElementById('navFloatingBackdrop');
const floatingDock = document.getElementById('floatingDock');
const topButton = document.getElementById('backToTop');
let isFloatingNavOpen = false;

function syncNavCollapseButtons() {
    const collapsed = Boolean(state.navCollapsed);
    if (navCollapseToggleBtn) {
        if (isFloatingNavOpen) {
            navCollapseToggleBtn.textContent = '收起窗口';
            navCollapseToggleBtn.setAttribute('aria-expanded', 'true');
        } else {
            navCollapseToggleBtn.textContent = collapsed ? '展开导航盘' : '收起导航盘';
            navCollapseToggleBtn.setAttribute('aria-expanded', String(!collapsed));
        }
    }
    if (floatingNavTriggerBtn) {
        floatingNavTriggerBtn.textContent = isFloatingNavOpen ? '收起导航盘' : '弹出导航盘';
        floatingNavTriggerBtn.setAttribute('aria-expanded', String(isFloatingNavOpen));
    }
}

function openFloatingNavConsole() {
    if (!navConsole || isFloatingNavOpen) return;
    const prevScrollY = typeof window.scrollY === 'number' ? window.scrollY : 0;
    const mainEl = document.querySelector?.('main');
    const mainTopBefore = mainEl?.getBoundingClientRect ? mainEl.getBoundingClientRect().top : null;
    const baseHeight = navConsole.offsetHeight || 0;

    if (navConsoleAnchor?.style) {
        navConsoleAnchor.style.height = `${baseHeight}px`;
    }
    isFloatingNavOpen = true;
    if (floatingDock) floatingDock.hidden = true;
    navConsole.classList?.add?.('is-floating-open');
    navConsole.classList?.remove?.('is-collapsed');
    if (navConsoleBody) navConsoleBody.hidden = false;
    if (navFloatingBackdrop) navFloatingBackdrop.hidden = false;

    if (mainTopBefore !== null && mainEl?.getBoundingClientRect && navConsoleAnchor?.style) {
        const drift = mainEl.getBoundingClientRect().top - mainTopBefore;
        if (Math.abs(drift) > 0.25) {
            const corrected = Math.max(0, baseHeight - drift);
            navConsoleAnchor.style.height = `${corrected}px`;
        }
        const residual = mainEl.getBoundingClientRect().top - mainTopBefore;
        if (Math.abs(residual) > 0.5 && typeof window.scrollTo === 'function') {
            window.scrollTo(0, Math.max(0, Math.round(prevScrollY + residual)));
        }
    }
    syncNavCollapseButtons();
}

function closeFloatingNavConsole() {
    if (!navConsole || !isFloatingNavOpen) return false;
    const prevScrollY = typeof window.scrollY === 'number' ? window.scrollY : 0;
    const mainEl = document.querySelector?.('main');
    const mainTopBefore = mainEl?.getBoundingClientRect ? mainEl.getBoundingClientRect().top : null;

    isFloatingNavOpen = false;
    if (floatingDock) floatingDock.hidden = false;
    navConsole.classList?.remove?.('is-floating-open');
    const collapsed = Boolean(state.navCollapsed);
    navConsole.classList?.toggle?.('is-collapsed', collapsed);
    if (navConsoleBody) navConsoleBody.hidden = collapsed;
    if (navFloatingBackdrop) navFloatingBackdrop.hidden = true;
    if (navConsoleAnchor?.style) navConsoleAnchor.style.height = '';

    if (mainTopBefore !== null && mainEl?.getBoundingClientRect && typeof window.scrollTo === 'function') {
        const mainTopAfter = mainEl.getBoundingClientRect().top;
        const delta = mainTopAfter - mainTopBefore;
        if (Math.abs(delta) > 0.5) {
            window.scrollTo(0, Math.max(0, Math.round(prevScrollY + delta)));
        }
    }
    syncNavCollapseButtons();
    updateFloatingControls();
    return true;
}

function toggleInlineNavCollapsed() {
    if (!navConsole || !navConsoleBody) return;
    if (isFloatingNavOpen) {
        closeFloatingNavConsole();
        return;
    }
    const prevScrollY = typeof window.scrollY === 'number' ? window.scrollY : 0;
    let anchorCard = null;
    let anchorTopBefore = 0;
    if (prevScrollY > 40 && dom.papersContainer?.querySelectorAll) {
        const cards = Array.from(dom.papersContainer.querySelectorAll('.paper-card'));
        anchorCard = cards.find(c => {
            const r = c.getBoundingClientRect?.();
            return r && r.bottom > 40 && r.top < window.innerHeight;
        }) || null;
        if (anchorCard?.getBoundingClientRect) {
            anchorTopBefore = anchorCard.getBoundingClientRect().top;
        }
    }

    state.navCollapsed = !state.navCollapsed;
    navConsole.classList?.toggle?.('is-collapsed', state.navCollapsed);
    navConsoleBody.hidden = Boolean(state.navCollapsed);
    syncNavCollapseButtons();

    if (anchorCard?.getBoundingClientRect && typeof window.scrollTo === 'function') {
        const delta = anchorCard.getBoundingClientRect().top - anchorTopBefore;
        if (Math.abs(delta) > 0.5) {
            window.scrollTo(0, Math.max(0, Math.round(prevScrollY + delta)));
        }
    }
    updateFloatingControls();
}

navCollapseToggleBtn?.addEventListener?.('click', () => toggleInlineNavCollapsed());
floatingNavTriggerBtn?.addEventListener?.('click', () => {
    if (isFloatingNavOpen) closeFloatingNavConsole();
    else openFloatingNavConsole();
});
navFloatingBackdrop?.addEventListener?.('click', () => closeFloatingNavConsole());

let footerVisible = false;
const footerEl = document.querySelector?.('footer');
function updateFloatingControls() {
    if (floatingDock) {
        floatingDock.hidden = Boolean(isFloatingNavOpen);
    }
    const scrollY = typeof window.scrollY === 'number' ? window.scrollY : 0;
    if (topButton) {
        topButton.hidden = scrollY <= 600;
    }
    if (floatingNavTriggerBtn) {
        let pastNav = scrollY > 360;
        if (navConsoleAnchor?.getBoundingClientRect) {
            pastNav = navConsoleAnchor.getBoundingClientRect().bottom < 0;
        }
        if (!pastNav && isFloatingNavOpen) {
            closeFloatingNavConsole();
            return;
        }
        floatingNavTriggerBtn.hidden = !pastNav && !isFloatingNavOpen;
    }
    let overlap = 0;
    if (footerEl?.getBoundingClientRect) {
        const rect = footerEl.getBoundingClientRect();
        if (rect.top < window.innerHeight) {
            overlap = Math.max(0, window.innerHeight - rect.top);
        }
    } else if (footerVisible) {
        overlap = 88;
    }
    const above = overlap > 0 || footerVisible;
    const targetDock = floatingDock || topButton;
    targetDock?.classList?.toggle?.('above-footer', above);
    if (targetDock?.style) {
        targetDock.style.bottom = overlap > 0 ? `${Math.ceil(overlap + 14)}px` : '';
    }
}

if (topButton || floatingNavTriggerBtn) {
    if (footerEl && typeof IntersectionObserver !== 'undefined') {
        const io = new IntersectionObserver(entries => {
            footerVisible = Boolean(entries[0]?.isIntersecting);
            updateFloatingControls();
        }, { threshold: 0.01 });
        io.observe(footerEl);
    }
    window.addEventListener?.('scroll', updateFloatingControls, { passive: true });
    window.addEventListener?.('resize', updateFloatingControls, { passive: true });
    topButton?.addEventListener?.('click', () => {
        if (isFloatingNavOpen) closeFloatingNavConsole();
        window.scrollTo({ top: 0, behavior: 'smooth' });
    });
    updateFloatingControls();
}

// ===== 初始化 =====
debugLog('Initializing...');
let historyNavQueued = false;
function handleBrowserHistoryNavigation() {
    // A queued input callback would consume the next push on the restored page.
    clearTimeout(searchTimer);
    searchSessionPushed = false;
    if (historyNavQueued) return;
    historyNavQueued = true;
    Promise.resolve().then(() => {
        historyNavQueued = false;
        if (typeof applyLocationHashToState === 'function') {
            applyLocationHashToState();
        }
    });
}
window.addEventListener?.('hashchange', handleBrowserHistoryNavigation);
window.addEventListener?.('popstate', handleBrowserHistoryNavigation);
if (typeof initHeroGallery === 'function') {
    initHeroGallery({
        onSearchSite: async (query, itemTitle) => {
            clearTimeout(searchTimer);
            if (typeof cancelAbstractSearch === 'function') cancelAbstractSearch();
            state.lastAbstractSearchReport = null;
            searchSessionPushed = false;
            markHistoryPush();
            captureScopeBeforeEscalation();
            if (state.extraFilters) {
                delete state.extraFilters.window;
                delete state.extraFilters.seen_window;
            }
            state.currentDate = '';
            state.currentSeenDate = '';
            state.monthExplicit = false;
            state.currentMonth = 'all';
            const normQ = String(query || '').toLowerCase();
            const label = String(itemTitle || query || '').trim();
            state.gallerySearchOrigin = { title: label, query: normQ };
            state.searchTerm = normQ;
            if (dom.searchInput) dom.searchInput.value = query || '';
            if (clearSearchBtn) clearSearchBtn.hidden = !state.searchTerm;
            syncMonthControls();
            const targetAnchor = document.querySelector?.('.results-info') || dom.resultsCount || dom.papersContainer;
            targetAnchor?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
            await loadMonthData('all');
            if (state.filteredPapers.length < 5 && typeof ensureLoadedAbstractsForSearch === 'function' && globalThis.window?.LITE_MONTHS_ENABLED) {
                await ensureLoadedAbstractsForSearch(state.searchTerm, { auto: true });
            }
            const msg = `已检索「${label}」 | 共 ${state.filteredPapers.length} 篇相关论文`;
            setTimeout(() => showNotice(msg, 4800), 260);
        },
    });
}
function syncResponsiveSearchPlaceholder() {
    if (!dom.searchInput?.dataset) return;
    const isNarrow = typeof window?.innerWidth === 'number' && window.innerWidth <= 560;
    const next = isNarrow ? dom.searchInput.dataset.mobilePlaceholder : dom.searchInput.dataset.desktopPlaceholder;
    if (next && dom.searchInput.placeholder !== next) {
        dom.searchInput.placeholder = next;
    }
}
// Calendar totals can change without a new build or a user interaction.
// Recheck on resume as background tabs may miss the midnight timer.
function watchCalendarDay() {
    let previous = localToday();
    let timer;
    function checkDay() {
        const nextMidnight = new Date();
        nextMidnight.setHours(24, 0, 0, 50);
        window.clearTimeout(timer);
        timer = window.setTimeout(checkDay, Math.max(50, nextMidnight.getTime() - Date.now()));
        const today = localToday();
        if (document.hidden) return;
        const oldHome = state.defaultMonth;
        const home = state.monthsIndex ? defaultMonthForDate(state.monthsIndex, today) : oldHome;
        if (previous === today && home === oldHome) return;
        previous = today;
        if (home !== oldHome) {
            state.defaultMonth = home;
            // Clearing a search after midnight should return to the new default month.
            const saved = state.scopeEscalatedFrom;
            if (saved && !saved.monthExplicit && !saved.date && !saved.seenDate &&
                !saved.window && !saved.seenWindow && saved.month === oldHome) {
                saved.month = home;
            }
            const followsHome = state.currentMonth === oldHome && !state.focusPaperId
                && !hasFixedTimeScope() && !needsAllMonths();
            if (followsHome) {
                state.currentMonth = home;
                state.timeYear = '';
                syncMonthControls();
                if (state.loadedMonth !== 'frontier' && !isQuickFrontierCategory()) return loadMonthData(home);
            }
        }
        if (state.extraFilters?.window) {
            // The rolling range can now include an entirely new month.
            loadMonthData('all');
        } else {
            updateTodayCount();
            updateMonthCard();
        }
    }
    document.addEventListener('visibilitychange', checkDay);
    window.addEventListener?.('pageshow', checkDay);
    checkDay();
}

syncResponsiveSearchPlaceholder();
window.addEventListener?.('resize', syncResponsiveSearchPlaceholder, { passive: true });
if (dom.dailyDatePicker) dom.dailyDatePicker.value = localToday();
const bootPromise = loadMonthsIndex();
if (bootPromise?.then && dom.papersContainer) {
    bootPromise.then(watchCalendarDay);
    bootPromise.then(() => startRecentYearPreload());
}

// === trend-chart.js ===
{
/**
 * Smart CFD subcategory trend chart.
 *
 * Default view: selected year, month-by-month.
 * Quarter view: all available quarters.
 * Chart type can switch between line and grouped bar.
 */

function readTrendData() {
    if (window.SMART_CFD_TRENDS) return window.SMART_CFD_TRENDS;
    const dataEl = document.getElementById('smartCfdTrendsData');
    if (!dataEl) return null;
    try {
        return JSON.parse(dataEl.textContent || '{}');
    } catch (error) {
        console.warn('Failed to parse Smart CFD trend data', error);
        return null;
    }
}

const trends = readTrendData();
if (trends) {
    window.SMART_CFD_TRENDS = trends;
}

const canvas = document.getElementById('trendChart');
const modeButtons = Array.from(document.querySelectorAll('[data-trend-mode]'));
const typeButtons = Array.from(document.querySelectorAll('[data-chart-type]'));
const yearSelect = document.getElementById('trendYearSelect');
const yearSelectWrap = document.querySelector('.trend-year-select-wrap');
let trendChart = null;
let currentMode = 'year';
let currentChartType = 'line';
let optionYear;
let chosenYear = '';

const palette = [
    '#2563eb',
    '#db2777',
    '#16a34a',
    '#f97316',
    '#7c3aed',
    '#0891b2',
    '#ca8a04',
    '#475569',
];

function availableYears() {
    const raw = (trends?.years || []).filter(Boolean);
    if (raw.length <= 1) return raw;
    const nowYear = new Date().getFullYear();
    const filtered = raw.filter(year => {
        if (year === chosenYear || year === trends?.default_year || Number(year) >= nowYear - 4) return true;
        const yd = trends?.yearly?.[year]?.trends || {};
        return Object.values(yd).some(arr => Array.isArray(arr) && arr.some(v => Number(v) > 0));
    });
    return filtered.length ? filtered : raw;
}

function fillYearOptions() {
    if (!yearSelect) return;
    const nowYear = new Date().getFullYear();
    if (optionYear === nowYear) return;
    optionYear = nowYear;
    const years = availableYears();
    yearSelect.innerHTML = '';
    years.forEach(year => {
        const option = document.createElement('option');
        option.value = year;
        option.textContent = Number(year) > nowYear ? `${year}（预排期）` : year;
        yearSelect.appendChild(option);
    });
    const latest = years.filter(year => Number(year) <= nowYear).sort().at(-1);
    yearSelect.value = years.includes(chosenYear) ? chosenYear : latest || trends?.default_year || years[0] || '';
}

function datasetFor(subdir, values, index) {
    const color = palette[index % palette.length];
    const label = (trends?.short_names || {})[subdir] || subdir.split('/').pop().trim();
    return {
        label,
        data: values || [],
        borderColor: color,
        backgroundColor: currentChartType === 'bar' ? `${color}b8` : `${color}20`,
        borderWidth: currentChartType === 'bar' ? 1 : 2,
        borderRadius: currentChartType === 'bar' ? 5 : 0,
        pointRadius: currentChartType === 'bar' ? 0 : 3,
        pointHoverRadius: currentChartType === 'bar' ? 0 : 5,
        tension: 0.28,
        fill: false,
    };
}

function setActiveMode(mode) {
    currentMode = mode;
    modeButtons.forEach(button => {
        button.classList.toggle('active', button.dataset.trendMode === mode);
    });
    if (yearSelectWrap) {
        yearSelectWrap.classList.toggle('is-hidden', mode !== 'year');
    }
}

function setActiveChartType(type) {
    currentChartType = type === 'bar' ? 'bar' : 'line';
    typeButtons.forEach(button => {
        button.classList.toggle('active', button.dataset.chartType === currentChartType);
    });
}

function currentChartData() {
    const subdirs = trends?.subdirs || [];
    if (currentMode === 'quarter') {
        const quarterData = trends?.quarters || {};
        return {
            labels: quarterData.labels || [],
            xTitle: '季度',
            datasets: subdirs.map((subdir, index) => datasetFor(
                subdir,
                (quarterData.trends || {})[subdir],
                index,
            )),
        };
    }

    const selectedYear = yearSelect?.value || trends?.default_year;
    const yearData = trends?.yearly?.[selectedYear] || {};
    return {
        labels: yearData.display_labels || yearData.labels || [],
        xTitle: `${selectedYear || ''} 年月份`,
        datasets: subdirs.map((subdir, index) => datasetFor(
            subdir,
            (yearData.trends || {})[subdir],
            index,
        )),
    };
}

function renderTrendChart() {
    if (!canvas) return;
    const chartData = currentChartData();
    const unavailable = typeof Chart !== 'function' || !chartData.labels.length || !chartData.datasets.length;
    const notice = document.getElementById('trendNotice');
    if (notice) notice.textContent = unavailable ? '当前年份暂无趋势数据或图表未加载' : '';
    if (unavailable) {
        trendChart?.destroy();
        trendChart = null;
        return;
    }

    if (trendChart) {
        trendChart.destroy();
    }

    trendChart = new Chart(canvas, {
        type: currentChartType,
        data: {
            labels: chartData.labels,
            datasets: chartData.datasets,
        },
        options: {
            responsive: true,
            maintainAspectRatio: true,
            aspectRatio: 2.45,
            interaction: {
                mode: 'index',
                intersect: false,
            },
            plugins: {
                legend: {
                    position: 'top',
                    labels: {
                        boxWidth: 12,
                        padding: 12,
                        font: { size: 11 },
                    },
                },
                tooltip: {
                    callbacks: {
                        title(items) {
                            return items[0]?.label || '';
                        },
                    },
                },
            },
            scales: {
                y: {
                    beginAtZero: true,
                    ticks: {
                        stepSize: 1,
                        precision: 0,
                    },
                    title: {
                        display: true,
                        text: '论文数量',
                    },
                },
                x: {
                    title: {
                        display: true,
                        text: chartData.xTitle,
                    },
                },
            },
        },
    });
}

if (trends && canvas) {
    fillYearOptions();
    setActiveMode('year');
    setActiveChartType('line');
    const panel = document.querySelector('.trend-panel');
    const notice = document.getElementById('trendNotice');
    let pendingScript = null;
    let attempts = 0;

    function showRetry() {
        if (!notice) return;
        notice.textContent = '趋势图加载失败，';
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'inline-scope-btn';
        retry.dataset.trendRetry = '1';
        retry.textContent = '重试';
        retry.addEventListener('click', openChart);
        notice.appendChild(retry);
    }

    function openChart() {
        if ((panel && !panel.open) || pendingScript) return;
        fillYearOptions();
        if (typeof Chart === 'function') {
            renderTrendChart();
            return;
        }

        const script = document.createElement('script');
        pendingScript = script;
        if (notice) notice.textContent = '正在加载趋势图…';
        const version = window.CHART_VERSION;
        let url = 'js/chart-4.4.9.umd.js' + (version ? '?v=' + encodeURIComponent(version) : '');
        // A timed-out request might still be pending in the browser cache.
        if (attempts) url += (version ? '&' : '?') + 'retry=' + attempts;
        attempts++;
        script.src = url;
        const timer = setTimeout(() => finish(false), 15000);
        function finish(loaded) {
            if (pendingScript !== script) return;
            clearTimeout(timer);
            pendingScript = null;
            script.onload = script.onerror = null;
            if (!loaded || typeof Chart !== 'function') {
                script.remove();
                showRetry();
                return;
            }
            if (notice) notice.textContent = '';
            if (!panel || panel.open) renderTrendChart();
        }
        script.onload = () => finish(true);
        script.onerror = () => finish(false);
        document.head.appendChild(script);
    }

    modeButtons.forEach(button => {
        button.addEventListener('click', () => {
            setActiveMode(button.dataset.trendMode || 'year');
            openChart();
        });
    });

    typeButtons.forEach(button => {
        button.addEventListener('click', () => {
            setActiveChartType(button.dataset.chartType || 'line');
            openChart();
        });
    });

    yearSelect?.addEventListener('change', () => {
        chosenYear = yearSelect.value;
        openChart();
    });

    // A tab may remain open or suspended across New Year's Day. Keep manual choices.
    let midnightTimer;
    function refreshCalendar() {
        if (midnightTimer) clearTimeout(midnightTimer);
        const now = new Date();
        if (optionYear !== now.getFullYear()) {
            fillYearOptions();
            if (panel?.open && trendChart) renderTrendChart();
        }
        if (panel?.open && !document.hidden) {
            const midnight = new Date(now.getTime());
            midnight.setHours(24, 0, 0, 50);
            midnightTimer = setTimeout(refreshCalendar, midnight - now);
        }
    }
    panel?.addEventListener('toggle', () => {
        openChart();
        refreshCalendar();
    });
    document.addEventListener?.('visibilitychange', refreshCalendar);
    window.addEventListener?.('pageshow', refreshCalendar);
    openChart();
    refreshCalendar();
}

}
