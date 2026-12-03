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

export function formatDate(dateStr) {
    if (!dateStr) return '未知';
    if (/^\d{4}$/.test(dateStr)) return dateStr + '年';
    if (/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) {
        const [y, m, d] = dateStr.split('-');
        return y + '年' + parseInt(m) + '月' + parseInt(d) + '日';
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

export function sanitizeFilename(value) {
    return String(value || 'paper')
        .replace(/[\\/:*?"<>|]+/g, '_')
        .replace(/\s+/g, ' ')
        .trim()
        .slice(0, 120) || 'paper';
}

export function tagClass(tag) {
    if (tag.includes('智能CFD')) return 'tag-smart';
    if (tag.includes('机器学习')) return 'tag-ml';
    if (tag.includes('湍流')) return 'tag-turbulence';
    if (tag.includes('多相流')) return 'tag-multiphase';
    if (tag.includes('流动控制')) return 'tag-control';
    return 'tag-fluid';
}

export function dataURL(path) {
    const version = window.DATA_VERSION || 'dev';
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


export function searchWords(value) {
    return String(value || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
}

export function highlightSearch(value, query) {
    const words = [...new Set(searchWords(query))].sort((a, b) => b.length - a.length);
    const text = String(value || '');
    if (!words.length) return escapeHTML(text);
    const expression = new RegExp(words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'gi');
    let result = '';
    let offset = 0;
    for (const match of text.matchAll(expression)) {
        result += escapeHTML(text.slice(offset, match.index));
        result += '<mark class="search-hit">' + escapeHTML(match[0]) + '</mark>';
        offset = match.index + match[0].length;
    }
    return result + escapeHTML(text.slice(offset));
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
