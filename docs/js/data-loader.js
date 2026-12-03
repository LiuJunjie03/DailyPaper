/**
 * 数据加载与缓存 — 月份索引、月度 JSON 加载
 */

import { state, dom } from './state.js?v=0bf209efcc6f';
import { dataURL } from './utils.js?v=0bf209efcc6f';
import { filterAndSortPapers } from './filters.js?v=0bf209efcc6f';
import { syncTodayCardLabel, updateTodayCount, updateSummaryActionStates } from './dashboard.js?v=0bf209efcc6f';

let activeLoadGeneration = 0;

/**
 * 带状态检查的 fetch + JSON 解析
 */
async function fetchJSON(url) {
    for (const cache of ['default', 'reload']) {
        try {
            const response = await fetch(url, { cache, signal: AbortSignal.timeout(15000) });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const rows = await response.json();
            if (!Array.isArray(rows)) throw new Error('Unexpected JSON format');
            return rows;
        } catch (error) {
            if (cache === 'reload') throw error;
        }
    }
}

/**
 * 加载月份索引，解析 URL hash 恢复筛选状态，触发初始数据加载
 */
export async function loadMonthsIndex() {
    try {
        const monthsIndex = window.MONTHS_INDEX ?? await fetchJSON(dataURL('data/index.json'));
        state.monthsIndex = monthsIndex;
        if (!monthsIndex.length) return await loadMonthData('all');

        if (monthsIndex.length > 0) {
            const hash = window.location.hash.slice(1);
            const params = new URLSearchParams(hash);

            // 恢复 URL 中的筛选状态
            state.currentSpecial = params.get('special') || '';
            if (params.has('status')) {
                state.currentStatus = params.get('status');
                dom.statusBtns.forEach(btn => {
                    btn.classList.toggle('active', btn.dataset.status === state.currentStatus);
                });
            }
            if (params.has('pdf')) {
                state.currentPdf = params.get('pdf');
                dom.pdfBtns.forEach(btn => {
                    btn.classList.toggle('active', btn.dataset.pdf === state.currentPdf);
                });
            }
            if (params.has('language')) {
                state.currentLanguage = params.get('language');
                dom.languageBtns.forEach(btn => {
                    btn.classList.toggle('active', btn.dataset.language === state.currentLanguage);
                });
            }
            if (params.has('category')) {
                state.currentCategory = params.get('category');
            }
            if (params.has('sort')) {
                state.currentSort = params.get('sort');
                dom.sortBtns.forEach(btn => {
                    btn.classList.toggle('active', btn.dataset.sort === state.currentSort);
                });
            }
            if (params.has('date')) {
                state.currentDate = params.get('date');
                if (dom.dailyDatePicker) dom.dailyDatePicker.value = state.currentDate;
            }
            if (params.has('q')) {
                state.searchTerm = params.get('q').toLowerCase();
                const searchInput = document.getElementById('searchInput');
                if (searchInput) searchInput.value = params.get('q');
            }

            const initialMonth = state.currentDate ? state.currentDate.slice(0, 7) : (params.has('month') ? params.get('month') : (monthsIndex.find(m => m.count && /^\d{4}-\d{2}$/.test(m.month) && m.month <= new Date().toISOString().slice(0, 7))?.month || 'all'));
            state.currentMonth = initialMonth;
            // 高亮正确的月份按钮
            document.querySelectorAll('.month-btn').forEach(btn => {
                btn.classList.toggle('active', btn.dataset.month === initialMonth);
            });
            await loadMonthData(initialMonth);
        }
    } catch (e) {
        state.allPapersData = [];
        state.dataLoadStatus = 'failed';
        filterAndSortPapers();
        showStatus('月份索引加载失败', loadMonthsIndex);
    }
}

/**
 * 加载指定月份的数据（或全部月份）
 */
export async function loadMonthData(month) {
    const loadGeneration = ++activeLoadGeneration;
    state.loadedMonth = null;
    state.dataLoadStatus = 'loading';
    showStatus('');
    if (dom.resultsCount) dom.resultsCount.textContent = '加载中…';
    dom.papersContainer?.replaceChildren();
    syncTodayCardLabel();
    updateTodayCount([]);
    updateSummaryActionStates();

    const index = state.monthsIndex || await fetchJSON(dataURL('data/index.json')).catch(() => null);
    if (loadGeneration !== activeLoadGeneration) return;
    if (!index) {
        state.allPapersData = [];
        state.dataLoadStatus = 'failed';
        filterAndSortPapers();
        showStatus('月份索引加载失败', loadMonthsIndex);
        return;
    }
    state.monthsIndex = index;
    const months = index.map(entry => entry.month).filter(key => month === 'all' || key === month);
    const loaded = [];
    const failed = [];
    for (let i = 0; i < months.length; i += 6) {
        const batch = months.slice(i, i + 6);
        const results = await Promise.allSettled(batch.map(async key => {
            return state.monthsCache[key] ||= await fetchJSON(dataURL(`data/${key}.json`));
        }));
        if (loadGeneration !== activeLoadGeneration) return;
        results.forEach((result, j) => {
            if (result.status === 'fulfilled') loaded.push(...result.value);
            else failed.push(batch[j]);
        });
    }
    state.allPapersData = loaded;
    state.dataLoadStatus = failed.length && !loaded.length ? 'failed' : 'ready';
    if (!failed.length) state.loadedMonth = month;
    const ids = new Set(loaded.map(paper => String(paper.id || '')));
    for (const id of state.selectedPaperIds || []) {
        if (!ids.has(id)) state.selectedPaperIds.delete(id);
    }
    if (dom.selectedCount) dom.selectedCount.textContent = state.selectedPaperIds.size;
    filterAndSortPapers();
    const message = failed.length ? `已加载 ${months.length - failed.length}/${months.length} 个月，加载失败：${failed.join('、')}` : '';
    showStatus(months.length ? message : '该月暂无收录论文', failed.length ? () => loadMonthData(month) : null);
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
