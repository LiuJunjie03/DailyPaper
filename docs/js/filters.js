/**
 * 筛选/排序/分类导航/URL状态管理
 */

import { state, dom } from './state.js?v=043979d97922';
import { debugLog, escapeHTML, escapeAttribute, searchWords, localToday } from './utils.js?v=043979d97922';
import { isPreprint, hasPDF, recommendationScore, influenceScore, sortTimestamp, createPaperHTML } from './paper-card.js?v=043979d97922';
import { updateSummaryActionStates, updateTodayCount, updateMonthCard, updateRadarCard, updateQualityCard, isCalendarMonth } from './dashboard.js?v=043979d97922';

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

function matchesFilters(paper, ignore, terms) {
    const status = isPreprint(paper) ? 'preprint' : 'published';
    const tags = paper.tags || [];
    terms ??= searchWords(state.searchTerm);
    const extra = state.extraFilters || {};
    const source = paper.source || '';
    const sourceMatch = !extra.source || (extra.source === 'international'
        ? ['crossref', 'openalex', 'semantic_scholar', 'webofscience', 'wos'].includes(source)
        : extra.source === 'zh' ? CN_SOURCES.includes(source) || source === 'official_journal' || source.startsWith('manual_')
        : source === 'arxiv');
    if (!sourceMatch || (extra.tier && extra.tier !== paper.venue_tier) ||
        (extra.code && !paper.code_link) || (extra.saved && !state.favorites?.has(String(paper.id))) ||
        (extra.unread && state.readPapers?.has(String(paper.id)))) return false;
    if (extra.window && (!/^\d{4}-\d{2}-\d{2}$/.test(paper.published) ||
        paper.published < state.windowStart || paper.published > state.windowEnd)) return false;
    const text = terms.length ? [paper.title, paper.authors, paper.abstract, paper.venue,
        paper.conference, ...(paper.keywords || []), paper.doi, paper.arxiv_id].join(' ').toLowerCase() : '';

    const matchStatus = ignore === "Status" || state.currentStatus === 'all' || status === state.currentStatus;
    const matchPdf = ignore === "Pdf" || state.currentPdf === 'all' || (state.currentPdf === 'available' ? hasPDF(paper) : !hasPDF(paper));
    const matchLanguage = ignore === "Language" || state.currentLanguage === 'all' || (state.currentLanguage === 'zh' ? isChinesePaper(paper) : !isChinesePaper(paper));
    const matchCategory = ignore === "Category" || state.currentCategory === 'all' || matchesCategory(tags, state.currentCategory);
    const matchSearch = terms.every(term => text.includes(term));
    const matchDate = !state.currentDate || paper.published === state.currentDate;
    const matchSpecial = state.currentSpecial !== 'early-access' || paper.is_early_access === true;

    return matchStatus && matchPdf && matchLanguage && matchCategory && matchSearch && matchDate && matchSpecial;
}

export function renderCategoryNav() {
    if (!dom.categoryFilters) return;
    const current = state.currentCategory;
    const group = groupFor(current);
    const scoped = state.allPapersData.filter(paper => matchesFilters(paper, "Category"));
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
    document.getElementById('hasCode').checked = Boolean(extra.code);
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
        btn.classList.toggle('active', state.currentCategory === btn.dataset.quickCat);
    });
    document.querySelectorAll('[data-quick-code]').forEach(btn => {
        btn.classList.toggle('active', Boolean(extra.code));
    });
    document.querySelectorAll('[data-quick-window]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.quickWindow === extra.window);
    });
    document.querySelector('.month-btn[data-month="all"]')?.classList.toggle(
        'active', state.currentMonth === 'all' && !extra.window);
    document.querySelectorAll('[data-window]').forEach(button =>
        button.classList.toggle('active', button.dataset.window === extra.window));
    const optionText = id => document.getElementById(id)?.selectedOptions?.[0]?.textContent;
    const chips = {
        month: !extra.window && !state.currentDate && state.monthExplicit && (state.currentMonth === 'all' ? '全部月份' : state.currentMonth),
        window: extra.window && `近${extra.window}天`,
        date: state.currentDate, category: state.currentCategory !== 'all' && categoryLabel(state.currentCategory),
        tier: extra.tier && optionText('venueTier'), source: extra.source && optionText('sourceGroup'),
        pdf: {available:'有 PDF', missing:'无 PDF'}[state.currentPdf],
        status: {published:'已发表', preprint:'预印本'}[state.currentStatus],
        language: {zh:'中文', en:'英文'}[state.currentLanguage],
        special: state.currentSpecial && '预出版', code: extra.code && '有开源代码',
        saved: extra.saved && '我的收藏', unread: extra.unread && '隐藏已读', q: state.searchTerm && `搜索：${state.searchTerm}`,
    };
    const buttons = Object.entries(chips).filter(([, label]) => label).map(([key, label]) =>
        `<button type="button" class="filter-btn" data-clear-filter="${key}">${escapeHTML(label)} ×</button>`);
    bar.hidden = !buttons.length;
    bar.innerHTML = buttons.length ? buttons.join('') + '<button type="button" class="filter-btn" data-clear-filter="all">清空全部筛选</button>' : '';
}

// ===== 按钮计数更新 =====

export function updateStatusButtonCounts() {
    const categoryFilteredPapers = state.allPapersData.filter(paper => matchesFilters(paper, "Status"));

    let publishedCount = 0;
    let preprintCount = 0;
    categoryFilteredPapers.forEach(paper => {
        if (!isPreprint(paper)) {
            publishedCount++;
        } else {
            preprintCount++;
        }
    });

    dom.statusBtns.forEach(btn => {
        const status = btn.dataset.status;
        if (status === 'all') {
            btn.textContent = `全部 (${categoryFilteredPapers.length})`;
        } else if (status === 'published') {
            btn.textContent = `已发表 (${publishedCount})`;
        } else if (status === 'preprint') {
            btn.textContent = `预印本 (${preprintCount})`;
        }
    });
}

export function updateLanguageButtonCounts() {
    // 在发表状态、全文状态、研究领域作用域内统计语言分布
    const scopedPapers = state.allPapersData.filter(paper => matchesFilters(paper, "Language"));

    const zhCount = scopedPapers.filter(isChinesePaper).length;
    const enCount = scopedPapers.length - zhCount;

    dom.languageBtns.forEach(btn => {
        const lang = btn.dataset.language;
        if (lang === 'all') {
            btn.textContent = `全部 (${scopedPapers.length})`;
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
    const statusCategoryFilteredPapers = state.allPapersData.filter(paper => matchesFilters(paper, "Pdf"));

    const availableCount = statusCategoryFilteredPapers.filter(hasPDF).length;
    const missingCount = statusCategoryFilteredPapers.length - availableCount;

    dom.pdfBtns.forEach(btn => {
        const pdf = btn.dataset.pdf;
        if (pdf === 'all') {
            btn.textContent = `全部 (${statusCategoryFilteredPapers.length})`;
        } else if (pdf === 'available') {
            btn.textContent = `有PDF (${availableCount})`;
        } else if (pdf === 'missing') {
            btn.textContent = `无PDF (${missingCount})`;
        }
    });
}

// ===== URL 状态管理 =====

export function saveStateToURL() {
    const params = new URLSearchParams();
    if (!state.currentDate && (state.monthExplicit || state.currentMonth !== state.defaultMonth)) {
        params.set('month', state.currentMonth);
    }
    if (state.currentStatus !== 'all') params.set('status', state.currentStatus);
    if (state.currentPdf !== 'all') params.set('pdf', state.currentPdf);
    if (state.currentLanguage !== 'all') params.set('language', state.currentLanguage);
    if (state.currentCategory !== 'all') params.set('category', state.currentCategory);
    if (state.currentSort !== 'date-desc') params.set('sort', state.currentSort);
    if (state.currentDate) params.set('date', state.currentDate);
    if (state.currentSpecial) params.set('special', state.currentSpecial);
    if (state.searchTerm) params.set('q', state.searchTerm);
    for (const [key, value] of Object.entries(state.extraFilters || {})) if (value) params.set(key, value);
    const hash = params.toString();
    history.replaceState(null, '', hash ? '#' + hash : window.location.pathname + window.location.search);
}

// ===== 筛选和排序 =====

export function filterAndSortPapers({ preserve = false } = {}) {
    const rendered = preserve ? state.filteredPapers.slice(0, state.loadedCount) : [];
    debugLog('Filtering papers:', { currentStatus: state.currentStatus, currentPdf: state.currentPdf, currentCategory: state.currentCategory, searchTerm: state.searchTerm, currentSort: state.currentSort });

    // 筛选
    const terms = searchWords(state.searchTerm);
    const now = localToday();
    const windowStart = new Date(now + 'T00:00:00Z');
    windowStart.setUTCDate(windowStart.getUTCDate() - (Number(state.extraFilters?.window) || 1) + 1);
    state.windowStart = windowStart.toISOString().slice(0, 10);
    state.windowEnd = now;
    state.filteredPapers = state.allPapersData.filter(paper => matchesFilters(paper, null, terms));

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
        if (state.dataLoadStatus === 'failed') {
            dom.resultsCount.textContent = '暂时无法统计论文';
        } else if (state.dataLoadStatus === 'loading' && state.monthProgress) {
            const { loaded, total } = state.monthProgress;
            const scopeLabel = state.extraFilters?.window ? `近 ${state.extraFilters.window} 天数据` : '全部月份';
            dom.resultsCount.textContent =
                `加载${scopeLabel}中 (${loaded}/${total}) · 当前匹配 ${state.filteredPapers.length} 篇`;
        } else if (state.dataLoadStatus === 'loading' && !state.allPapersData.length) {
            dom.resultsCount.textContent = '加载中…';
        } else if (state.currentDate) {
            const rows = state.allPapersData;
            const count = state.filteredPapers.length;
            const month = state.currentMonth;
            const emptyDay = !count && rows.length && !rows.some(paper => paper.published === state.currentDate);
            const context = emptyDay
                ? `（该月共收录 ${rows.length} 篇，部分仅标注到月的文献归入 ${month}-01）` : '';
            dom.resultsCount.textContent = `${state.currentDate} 发表 ${count} 篇论文${context}`;
        } else if (state.extraFilters?.window) {
            dom.resultsCount.textContent =
                `近 ${state.extraFilters.window} 天（${state.windowStart} ~ ${state.windowEnd}）共 ${state.filteredPapers.length} 篇论文`;
        } else {
            dom.resultsCount.textContent = `显示 ${state.filteredPapers.length} 篇论文`;
        }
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

    // 将筛选状态保存到 URL hash
    saveStateToURL();
}

function renderEmptyResults() {
    if (!dom.papersContainer) return;
    const empty = document.createElement('div');
    empty.className = 'no-results';
    const rows = state.allPapersData;
    const date = state.currentDate;
    if (state.dataLoadStatus === 'failed') {
        empty.textContent = '论文数据加载失败，请使用上方的重试按钮。';
    } else if (isCalendarMonth(state.currentMonth) && !rows.length) {
        empty.textContent = '该月暂无收录论文';
    } else if (date && rows.length && !rows.some(paper => paper.published === date)) {
        const month = state.currentMonth;
        empty.textContent = `该日期（${date}）暂无发表记录，所属月份 ${month} 共收录 ${rows.length} 篇（部分仅标注到月的文献归入 ${month}-01）`;
        const button = document.createElement('button');
        button.type = 'button';
        button.id = 'show-month-results';
        button.className = 'filter-btn';
        button.textContent = `查看该月全部 (${rows.length} 篇)`;
        empty.append(document.createElement('br'), button);
    } else {
        empty.textContent = '没有匹配的论文，可尝试放宽筛选条件。';
    }
    dom.papersContainer.appendChild(empty);
}

// ===== 懒加载 =====

function paperElement(paper) {
    const temp = document.createElement('div');
    temp.innerHTML = createPaperHTML(paper);
    return temp.firstElementChild;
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
