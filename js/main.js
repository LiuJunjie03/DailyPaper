/**
 * DailyPaper 前端入口 — ES module
 * 职责：DOM 查询、事件绑定、初始化调度
 */

import { state, dom } from './state.js?v=083ce5ed724a';
import { debugLog, sanitizeFilename, safeURL, localToday, localPaperIDs, makeBibTeX, makeRIS, searchWords, searchExpandsScope, defaultMonthForDate, shiftIsoDay } from './utils.js?v=083ce5ed724a';
import { hasPDF, getPaperPDFUrl, recommendationScore, renderReadBtnInner } from './paper-card.js?v=083ce5ed724a';
import { loadMonthsIndex, applyLocationHashToState, loadMonthData, loadFrontierData, startRecentYearPreload, ensureMonthAbstracts, ensureLoadedAbstractsForSearch, cancelAbstractSearch, hasMonthAbstractFailed } from './data-loader.js?v=083ce5ed724a';
import { filterAndSortPapers, renderExtraFilters, loadMorePapers } from './filters.js?v=083ce5ed724a';
import { setSegmentedActive, summaryActionIsActive, navigateToDate, navigateToSeenDate, syncMonthControls, activeCardMonth, shiftMonth, isCalendarMonth, getLatestSeenDate, getPrevSeenDate, getMinSeenDate, updateTodayCount, updateMonthCard } from './dashboard.js?v=083ce5ed724a';
import { renderMathInNode } from './math.js?v=083ce5ed724a';
import { initHeroGallery, closeGalleryOverlaysOnEscape } from './gallery.js?v=083ce5ed724a';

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
