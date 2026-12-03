/**
 * DailyPaper 前端入口 — ES module
 * 职责：DOM 查询、事件绑定、初始化调度
 */

import { state, dom } from './state.js?v=41f0c2f0264c';
import { debugLog, sanitizeFilename, safeURL, localToday, localPaperIDs, makeBibTeX, searchWords } from './utils.js?v=41f0c2f0264c';
import { hasPDF, getPaperPDFUrl } from './paper-card.js?v=41f0c2f0264c';
import { loadMonthsIndex, loadMonthData } from './data-loader.js?v=41f0c2f0264c';
import { filterAndSortPapers, renderExtraFilters } from './filters.js?v=41f0c2f0264c';
import { setSegmentedActive, summaryActionIsActive, navigateToDate, syncMonthControls, activeCardMonth, shiftMonth, isCalendarMonth } from './dashboard.js?v=41f0c2f0264c';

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
dom.monthlyPicker = document.getElementById('monthlyPicker');
dom.summaryActions = document.querySelectorAll('.summary-action');

// ===== 辅助函数（仅本模块使用） =====

function updateSelectedCount() {
    if (dom.selectedCount) {
        dom.selectedCount.textContent = state.selectedPaperIds.size;
    }
}

function downloadSelectedPDFs() {
    if (state.selectedPaperIds.size === 0) {
        alert('请至少选择一篇论文下载！');
        return;
    }

    const selectedPapers = state.allPapersData.filter(paper => state.selectedPaperIds.has(String(paper.id || '')));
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
        alert(`已尝试下载 ${downloadCount} 个 PDF；${missing.length} 篇没有可用 PDF 链接。`);
    }
}

function copySelectedDOIs() {
    if (state.selectedPaperIds.size === 0) {
        alert('请至少选择一篇论文！');
        return;
    }
    const selectedPapers = state.allPapersData.filter(p => state.selectedPaperIds.has(String(p.id || '')));

    // 提取 DOI
    const dois = selectedPapers
        .map(p => (p.doi || '').trim())
        .filter(d => d.length > 0);

    // 提取 arXiv URL
    const arxivUrls = selectedPapers
        .map(p => {
            const aid = (p.arxiv_id || '').trim();
            if (aid) return `https://arxiv.org/abs/${aid}`;
            const aurl = (p.arxiv_url || '').trim();
            if (aurl && aurl.includes('arxiv.org')) return aurl;
            const pid = String(p.id || '');
            const m = pid.match(/^(\d{4}\.\d{4,5})/);
            if (m) return `https://arxiv.org/abs/${m[1]}`;
            return '';
        })
        .filter(u => u.length > 0);

    const uniqueDois = [...new Set(dois)];
    const uniqueArxiv = [...new Set(arxivUrls)];
    const finalArxiv = uniqueArxiv;

    if (uniqueDois.length === 0 && finalArxiv.length === 0) {
        alert('选中论文中没有可用的 DOI 或 arXiv ID。');
        return;
    }

    let text = '';
    if (uniqueDois.length > 0) {
        text += '=== DOI ===\n';
        text += uniqueDois.join('\n');
    }
    if (finalArxiv.length > 0) {
        if (text) text += '\n\n';
        text += '=== arXiv URL ===\n';
        text += finalArxiv.join('\n');
    }

    const copying = window.isSecureContext && navigator.clipboard
        ? navigator.clipboard.writeText(text) : Promise.reject();
    copying.then(() => {
        const total = uniqueDois.length + finalArxiv.length;
        const msg = `已复制 ${total} 个标识符（${uniqueDois.length} DOI + ${finalArxiv.length} arXiv）。`;
        alert(msg);
    }).catch(() => {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
        alert(`已复制 ${uniqueDois.length} 个 DOI + ${finalArxiv.length} 个 arXiv 链接`);
    });
}

// ===== 事件绑定 =====

function selectMonth(month, explicit = true) {
    state.currentMonth = month;
    state.currentDate = '';
    state.timeYear = '';
    delete state.extraFilters.window;
    state.monthExplicit = explicit;
    syncMonthControls();
    return loadMonthData(month);
}

function selectDate(date) {
    state.timeYear = '';
    delete state.extraFilters.window;
    navigateToDate(date);
    return loadMonthData(state.currentMonth);
}

function applyFilters() {
    filterAndSortPapers();
}

document.addEventListener('click', async event => {
    const monthButton = event.target.closest('.month-btn');
    if (monthButton) await selectMonth(monthButton.dataset.month);
    if (event.target.closest('#show-month-results')) await selectMonth(state.currentMonth);
});

dom.dailyDatePicker?.addEventListener('change', function() {
    return selectDate(this.value);
});

// 日期切换按钮 — ◀ ▶ 加减一天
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
    return selectDate(_dateOffset(days));
}
if (document.getElementById('datePrevBtn')) {
    document.getElementById('datePrevBtn').addEventListener('click', () => _shiftDate(-1));
    document.getElementById('dateNextBtn').addEventListener('click', () => _shiftDate(1));
}

function selectCalendarMonth(month) {
    if (isCalendarMonth(month)) return selectMonth(month);
    if (dom.monthlyPicker) dom.monthlyPicker.value = activeCardMonth();
}

document.getElementById('monthPrevBtn')?.addEventListener('click', () =>
    selectCalendarMonth(shiftMonth(activeCardMonth(), -1)));
document.getElementById('monthNextBtn')?.addEventListener('click', () =>
    selectCalendarMonth(shiftMonth(activeCardMonth(), 1)));
dom.monthlyPicker?.addEventListener('change', function() {
    return selectCalendarMonth(this.value);
});

// Summary action 卡片
dom.summaryActions.forEach(card => {
    card.addEventListener('click', async function(event) {
        const action = this.dataset.summaryAction;
        const wasActive = summaryActionIsActive(action);
        if (action === 'today') {
            if (!event.target.closest('.today-date-controls')) {
                await selectDate(wasActive ? '' : localToday());
            }
            return;
        }

        if (action === 'month') {
            if (!event.target.closest('.month-date-controls')) {
                await selectMonth(wasActive ? state.defaultMonth : activeCardMonth(), !wasActive);
            }
            return;
        }

        if (action === 'pdf') {
            state.currentPdf = wasActive ? 'all' : 'available';
            setSegmentedActive(dom.pdfBtns, 'pdf', state.currentPdf);
        } else if (action === 'published') {
            state.currentStatus = wasActive ? 'all' : 'published';
            setSegmentedActive(dom.statusBtns, 'status', state.currentStatus);
        } else if (action === 'smart-cfd') {
            state.currentCategory = wasActive ? 'all' : '流体力学 / 智能CFD';
        } else if (action === 'early-access') {
            state.currentSpecial = wasActive ? '' : 'early-access';
        }

        applyFilters();
    });
});

// 发表状态按钮
dom.statusBtns.forEach(btn => {
    btn.addEventListener('click', function() {
        dom.statusBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
        state.currentStatus = this.dataset.status;
        applyFilters();
    });
});

// PDF 按钮
dom.pdfBtns.forEach(btn => {
    btn.addEventListener('click', function() {
        dom.pdfBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
        state.currentPdf = this.dataset.pdf;
        applyFilters();
    });
});

// 语言按钮
dom.languageBtns.forEach(btn => {
    btn.addEventListener('click', function() {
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

        if (backButton) {
            state.currentCategory = backButton.dataset.categoryBack || 'all';
            applyFilters();
            return;
        }

        if (categoryButton) {
            state.currentCategory = categoryButton.dataset.category || 'all';
            applyFilters();
        }
    });
}

// 排序按钮
dom.sortBtns.forEach(btn => {
    btn.addEventListener('click', function(e) {
        e.preventDefault();
        dom.sortBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
        state.currentSort = this.dataset.sort;
        applyFilters();
    });
});

// 搜索输入
let searchTimer;
if (dom.searchInput) {
    dom.searchInput.addEventListener('input', function() {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
            state.searchTerm = this.value.toLowerCase();
            applyFilters();
        }, 180);
    });
}

// 论文复选框 — 事件委托
if (dom.papersContainer) {
    dom.papersContainer.addEventListener('change', function(e) {
        if (e.target.classList.contains('paper-checkbox')) {
            if (e.target.checked) {
                state.selectedPaperIds.add(e.target.dataset.paperId);
            } else {
                state.selectedPaperIds.delete(e.target.dataset.paperId);
            }
            updateSelectedCount();
        }
    });
}

// 全选/清空按钮
if (dom.selectAllBtn) {
    dom.selectAllBtn.addEventListener('click', function() {
        state.filteredPapers.slice(0, state.loadedCount).forEach(paper => state.selectedPaperIds.add(String(paper.id || '')));
        document.querySelectorAll('.paper-checkbox').forEach(cb => cb.checked = true);
        updateSelectedCount();
    });
}

if (dom.clearAllBtn) {
    dom.clearAllBtn.addEventListener('click', function() {
        state.selectedPaperIds.clear();
        document.querySelectorAll('.paper-checkbox').forEach(cb => cb.checked = false);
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

function changeExtra(key, value) {
    if (value) state.extraFilters[key] = value;
    else delete state.extraFilters[key];
    applyFilters();
}

document.getElementById('venueTier')?.addEventListener('change', event => changeExtra('tier', event.target.value));
document.getElementById('sourceGroup')?.addEventListener('change', event => changeExtra('source', event.target.value));
document.getElementById('hasCode')?.addEventListener('change', event => changeExtra('code', event.target.checked ? '1' : ''));
document.getElementById('myFavorites')?.addEventListener('click', () => {
    if (state.extraFilters.saved) {
        delete state.extraFilters.saved;
        if (state.currentMonth === 'all' && !state.monthExplicit) return selectMonth(state.defaultMonth, false);
        return applyFilters();
    }
    state.extraFilters.saved = '1';
    if (!state.currentDate && !state.extraFilters.window && !state.monthExplicit && state.currentMonth !== 'all') {
        return selectMonth('all', false);
    }
    applyFilters();
});

document.getElementById('timeWindows')?.addEventListener('click', event => {
    const button = event.target.closest('[data-window], [data-year]');
    if (!button) return;
    if (button.dataset.year) {
        state.timeYear = button.dataset.year;
        return renderExtraFilters();
    }
    state.extraFilters.window = button.dataset.window;
    state.currentMonth = 'all';
    state.currentDate = '';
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
document.getElementById('activeFilters')?.addEventListener('click', event => {
    const key = event.target.closest('[data-clear-filter]')?.dataset.clearFilter;
    if (!key) return;
    if (key === 'all' || segmentedFilters[key]) {
        for (const [name, [field, buttons]] of Object.entries(segmentedFilters)) {
            if (key !== 'all' && key !== name) continue;
            state[field] = name === 'sort' ? 'date-desc' : 'all';
            setSegmentedActive(buttons, name, state[field]);
        }
    }
    if (key === 'all' || key === 'category') state.currentCategory = 'all';
    if (key === 'all' || key === 'special') state.currentSpecial = '';
    if (key === 'all' || key === 'q') {
        clearTimeout(searchTimer);
        state.searchTerm = '';
        if (dom.searchInput) dom.searchInput.value = '';
    }
    if (key === 'all') state.extraFilters = {};
    else delete state.extraFilters[key];
    if (['all', 'month', 'date', 'window'].includes(key) ||
        (key === 'saved' && state.currentMonth === 'all' && !state.monthExplicit)) {
        return selectMonth(state.defaultMonth, false);
    }
    applyFilters();
});

dom.papersContainer?.addEventListener('click', event => {
    const card = event.target.closest('.paper-card');
    if (!card) return;
    const identifier = card.dataset.paperId;
    const category = event.target.closest('[data-card-category]');
    const keyword = event.target.closest('[data-card-keyword]');
    if (category) {
        state.currentCategory = category.dataset.cardCategory;
        applyFilters();
    } else if (keyword) {
        clearTimeout(searchTimer);
        const terms = new Set([...searchWords(state.searchTerm), ...searchWords(keyword.dataset.cardKeyword)]);
        state.searchTerm = [...terms].join(' ');
        if (dom.searchInput) dom.searchInput.value = state.searchTerm;
        applyFilters();
    } else if (event.target.closest('.favorite-paper') && identifier) {
        if (state.favorites.has(identifier)) state.favorites.delete(identifier);
        else state.favorites.add(identifier);
        localPaperIDs('favorites', state.favorites);
        if (state.extraFilters.saved) applyFilters();
        else {
            const favorite = card.querySelector('.favorite-paper');
            const saved = state.favorites.has(identifier);
            favorite.textContent = saved ? '★ 已收藏' : '☆ 收藏';
            favorite.setAttribute('aria-pressed', String(saved));
            renderExtraFilters();
        }
    } else if (event.target.closest('.paper-title a, [data-paper-pdf]') && identifier) {
        state.readPapers.add(identifier);
        localPaperIDs('read', state.readPapers);
        card.classList.add('paper-read');
        card.querySelector('.read-badge').hidden = false;
    }
});

document.getElementById('exportBib')?.addEventListener('click', () => {
    const papers = state.allPapersData.filter(paper => state.selectedPaperIds.has(String(paper.id || '')));
    if (!papers.length) return alert('请先勾选要导出的论文。');
    const url = URL.createObjectURL(new Blob([makeBibTeX(papers)], {type: 'application/x-bibtex;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'dailypaper-export.bib';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
});

const topButton = document.getElementById('backToTop');
if (topButton) {
    const update = () => { topButton.hidden = window.scrollY <= 600; };
    window.addEventListener('scroll', update, {passive: true});
    topButton.addEventListener('click', () => window.scrollTo({top: 0, behavior: 'smooth'}));
    update();
}

// ===== 初始化 =====
debugLog('Initializing...');
if (dom.dailyDatePicker) dom.dailyDatePicker.value = localToday();
loadMonthsIndex();
