/**
 * 数据加载与缓存 — 月份索引、月度 JSON 加载
 */

import { state, dom } from './state.js?v=5cb39fa1151e';
import { dataURL, localToday } from './utils.js?v=5cb39fa1151e';
import { filterAndSortPapers } from './filters.js?v=5cb39fa1151e';

let activeLoadGeneration = 0;

/**
 * 带状态检查的 fetch + JSON 解析
 */
async function fetchJSON(url) {
    const backoff = [0, 400, 1200];
    let badPayload = false;
    for (const [attempt, delay] of backoff.entries()) {
        if (delay) await new Promise(resolve => setTimeout(resolve, delay));
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 45000);
        try {
            const response = await fetch(url, {
                cache: attempt === 2 && badPayload ? 'no-cache' : 'default',
                signal: controller.signal,
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            try {
                const rows = await response.json();
                if (!Array.isArray(rows)) throw new Error('Unexpected JSON format');
                return rows;
            } catch (error) {
                if (!controller.signal.aborted) badPayload = true;
                throw error;
            }
        } catch (error) {
            if (attempt === 2) throw error;
        } finally {
            clearTimeout(timer);
        }
    }
}

const pendingMonths = new Map();

function fetchMonth(month) {
    if (state.monthsCache[month]) return Promise.resolve(state.monthsCache[month]);
    if (!pendingMonths.has(month)) {
        const loading = fetchJSON(dataURL(`data/${month}.json`)).then(rows => {
            state.monthsCache[month] = rows;
            return rows;
        }).finally(() => pendingMonths.delete(month));
        pendingMonths.set(month, loading);
    }
    return pendingMonths.get(month);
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

            const initialMonth = state.currentDate
                ? state.currentDate.slice(0, 7) : params.get('month') || 'all';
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
export async function loadMonthData(month, retry = false) {
    const generation = ++activeLoadGeneration;
    state.loadedMonth = null;
    state.dataLoadStatus = 'loading';
    state.failedMonths = [];
    const cached = scope => scope.flatMap(key => state.monthsCache[key] || []);
    const scopeFor = index => index.map(entry => entry.month).filter(key => month === 'all' || key === month);
    state.allPapersData = cached(scopeFor(state.monthsIndex || []));
    filterAndSortPapers({ preserve: retry });
    showStatus('正在加载月份…');

    const index = state.monthsIndex || await fetchJSON(dataURL('data/index.json')).catch(() => null);
    if (generation !== activeLoadGeneration) return;
    if (!index) {
        state.dataLoadStatus = 'failed';
        filterAndSortPapers();
        showStatus('月份索引加载失败', () => loadMonthData(month, true));
        return;
    }
    state.monthsIndex = index;
    const months = scopeFor(index);
    const currentMonth = localToday().slice(0, 7);
    const missing = months.filter(key => !state.monthsCache[key]).sort((left, right) => {
        const past = key => /^\d{4}-\d{2}$/.test(key) && key <= currentMonth;
        return Number(past(right)) - Number(past(left)) || right.localeCompare(left);
    });

    function publish(done) {
        state.allPapersData = cached(months);
        const loadedCount = months.filter(key => state.monthsCache[key]).length;
        if (done) {
            state.dataLoadStatus = state.failedMonths.length && !loadedCount ? 'failed' : 'ready';
            if (!state.failedMonths.length) state.loadedMonth = month;
            const ids = new Set(state.allPapersData.map(paper => String(paper.id || '')));
            for (const id of state.selectedPaperIds || []) {
                if (!ids.has(id)) state.selectedPaperIds.delete(id);
            }
            if (dom.selectedCount) dom.selectedCount.textContent = state.selectedPaperIds.size;
        }
        filterAndSortPapers({ preserve: true });
        const failures = state.failedMonths.length ? `，加载失败：${state.failedMonths.join('、')}` : '';
        const message = `已加载 ${loadedCount}/${months.length} 个月${failures}`;
        showStatus(!months.length ? '该月暂无收录论文' : (!done || failures ? message : ''),
            done && failures ? () => loadMonthData(month, true) : null);
    }

    let offset = 0;
    while (offset < missing.length) {
        const firstBatch = offset === 0;
        const batch = missing.slice(offset, offset + (firstBatch && month === 'all' ? 2 : 6));
        await Promise.all(batch.map(async key => {
            try {
                await fetchMonth(key);
                if (firstBatch && month === 'all' && generation === activeLoadGeneration
                    && !state.allPapersData.length) publish(false);
            } catch (error) {
                if (generation === activeLoadGeneration) {
                    state.failedMonths.push(key);
                    console.warn(`月份 ${key} 加载失败`, error);
                }
            }
        }));
        if (generation !== activeLoadGeneration) return;
        offset += batch.length;
        publish(offset === missing.length);
    }
    if (!missing.length) publish(true);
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
