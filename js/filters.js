/**
 * 筛选/排序/分类导航/URL状态管理
 */

import { state, dom } from './state.js?v=083ce5ed724a';
import { debugLog, escapeHTML, escapeAttribute, cleanScholarlyText, searchWords, ensureSearchBuffers, textMatchesTerm, suggestEnglishSynonyms, localToday, shiftIsoDay, isDailyIngestedPaper, hasExactPublicationDay } from './utils.js?v=083ce5ed724a';
import { isPreprint, publicationStatus, hasPDF, recommendationScore, influenceScore, sortTimestamp, createPaperHTML } from './paper-card.js?v=083ce5ed724a';
import { updateSummaryActionStates, updateTodayCount, updateMonthCard, updateRadarCard, updateQualityCard, getActiveQualityScope, isCalendarMonth, getLatestSeenDate } from './dashboard.js?v=083ce5ed724a';
import { hasUnloadedSearchAbstracts, getUnloadedSearchAbstractInfo, loadMonthData, ensureMonthAbstracts } from './data-loader.js?v=083ce5ed724a';
import { renderMathInCards } from './math.js?v=083ce5ed724a';

// ===== 分类辅助函数 =====

// 中文文献来源（知网、万方、维普）
const CN_SOURCES = ['cnki', 'wanfang', 'cqvip'];
export function isChinesePaper(paper) {
    return CN_SOURCES.includes(paper.source) || paper.source === "official_journal" || String(paper.source).startsWith("manual_") || /[\u3400-\u9fff]/.test(paper.title || "");
}

const SMART = '流体力学 / 智能CFD';
const TRADITIONAL = '传统流体与 CFD';
const FRONTIER = '前沿算法';
const ROOTS = ['all', SMART, TRADITIONAL, FRONTIER];

export function categoryLabel(category) {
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

export function renderCategoryNav() {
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

export function renderExtraFilters() {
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

export function updateStatusButtonCounts() {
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

export function updateLanguageButtonCounts() {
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

export function updateCategoryButtonCounts() {
    renderCategoryNav();
}

export function updatePDFButtonCounts() {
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

export function saveStateToURL({ push = false } = {}) {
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

export function filterAndSortPapers({ preserve = false } = {}) {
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

export function loadMorePapers() {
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

export function setupLoadTrigger() {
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
