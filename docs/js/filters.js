/**
 * 筛选/排序/分类导航/URL状态管理
 */

import { state, dom } from './state.js?v=42fd6ada5731';
import { debugLog, escapeHTML, escapeAttribute } from './utils.js?v=42fd6ada5731';
import { isPreprint, hasPDF, recommendationScore, influenceScore, sortTimestamp, createPaperHTML } from './paper-card.js?v=42fd6ada5731';
import { updateSummaryActionStates, updateTodayCount, updateMonthCard, isCalendarMonth } from './dashboard.js?v=42fd6ada5731';

// ===== 分类辅助函数 =====

// 中文文献来源（知网、万方、维普）
const CN_SOURCES = ['cnki', 'wanfang', 'cqvip'];
export function isChinesePaper(paper) {
    return CN_SOURCES.includes(paper.source) || paper.source === "official_journal" || String(paper.source).startsWith("manual_") || /[\u3400-\u9fff]/.test(paper.title || "");
}

function splitCategory(category) {
    return category.split('/').map(part => part.trim()).filter(Boolean);
}

function categoryDepth(category) {
    return category === 'all' ? 0 : splitCategory(category).length;
}

function categoryLabel(category) {
    if (category === 'all') return '全部';
    const parts = splitCategory(category);
    return parts[parts.length - 1] || category;
}

function parentCategory(category) {
    const parts = splitCategory(category);
    if (parts.length <= 1) return '';
    return parts.slice(0, -1).join(' / ');
}

function childCategories(parent) {
    parent = parent === 'all' ? '' : parent;
    const parentDepth = parent ? categoryDepth(parent) : 0;
    return window.CATEGORIES.filter(category => {
        if (!parent) return categoryDepth(category) === 1;
        return parentCategory(category) === parent && categoryDepth(category) === parentDepth + 1;
    });
}

function matchesFilters(paper, ignore) {
    const status = isPreprint(paper) ? 'preprint' : 'published';
    const tags = paper.tags || [];
    const text = `${paper.title || ""} ${paper.authors || ""} ${paper.abstract || ""}`.toLowerCase();

    const matchStatus = ignore === "Status" || state.currentStatus === 'all' || status === state.currentStatus;
    const matchPdf = ignore === "Pdf" || state.currentPdf === 'all' || (state.currentPdf === 'available' ? hasPDF(paper) : !hasPDF(paper));
    const matchLanguage = ignore === "Language" || state.currentLanguage === 'all' || (state.currentLanguage === 'zh' ? isChinesePaper(paper) : !isChinesePaper(paper));
    const matchCategory = ignore === "Category" || state.currentCategory === 'all' || tags.includes(state.currentCategory);
    const matchSearch = state.searchTerm === '' || text.includes(state.searchTerm);
    const matchDate = !state.currentDate || paper.published === state.currentDate;
    const matchSpecial = state.currentSpecial !== 'early-access' || paper.is_early_access === true;

    return matchStatus && matchPdf && matchLanguage && matchCategory && matchSearch && matchDate && matchSpecial;
}

function categoryCount(category) {
    return state.allPapersData.filter(p => matchesFilters(p, "Category") && (category === "all" || (p.tags || []).includes(category))).length;
}

// ===== 分类导航渲染 =====

export function renderCategoryNav() {
    if (!dom.categoryFilters) return;
    const visibleCategories = childCategories(state.currentCategory);
    const currentLabel = state.currentCategory === 'all' ? '全部领域' : categoryLabel(state.currentCategory);
    const backTarget = state.currentCategory === 'all' ? '' : parentCategory(state.currentCategory) || 'all';
    const currentCount = categoryCount(state.currentCategory);

    let html = `<div class="category-breadcrumb">`;
    if (state.currentCategory !== 'all') {
        html += `<button class="filter-btn category-back-btn" data-category-back="${escapeAttribute(backTarget)}">返回上一级</button>`;
    }
    html += `<button class="filter-btn category-btn active" data-category="${escapeAttribute(state.currentCategory)}">${escapeHTML(currentLabel)} (${currentCount})</button>`;
    html += `</div>`;

    if (visibleCategories.length > 0) {
        const depth = splitCategory(state.currentCategory).length;
        html += `<div class="category-children" data-depth="${depth}">`;
        visibleCategories.forEach(category => {
            html += `<button class="filter-btn category-btn" data-category="${escapeAttribute(category)}">${escapeHTML(categoryLabel(category))} (${categoryCount(category)})</button>`;
        });
        html += `</div>`;
    }

    dom.categoryFilters.innerHTML = html;
    dom.categoryBtns = document.querySelectorAll('.category-btn');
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
    const hash = params.toString();
    history.replaceState(null, '', hash ? '#' + hash : window.location.pathname + window.location.search);
}

// ===== 筛选和排序 =====

export function filterAndSortPapers({ preserve = false } = {}) {
    const rendered = preserve ? state.filteredPapers.slice(0, state.loadedCount) : [];
    debugLog('Filtering papers:', { currentStatus: state.currentStatus, currentPdf: state.currentPdf, currentCategory: state.currentCategory, searchTerm: state.searchTerm, currentSort: state.currentSort });

    // 筛选
    state.filteredPapers = state.allPapersData.filter(paper => matchesFilters(paper));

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
    updateSummaryActionStates();
    if (dom.resultsCount) {
        if (state.dataLoadStatus === 'failed') {
            dom.resultsCount.textContent = '暂时无法统计论文';
        } else if (state.dataLoadStatus === 'loading' && state.monthProgress) {
            const { loaded, total } = state.monthProgress;
            dom.resultsCount.textContent =
                `加载全部月份中 (${loaded}/${total}) · 当前匹配 ${state.filteredPapers.length} 篇`;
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
