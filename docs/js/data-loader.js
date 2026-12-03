/**
 * 数据加载与缓存 — 月份索引、月度 JSON 加载
 */

import { state, dom } from './state.js?v=143a9725e189';
import { dataURL, localToday } from './utils.js?v=143a9725e189';
import { filterAndSortPapers } from './filters.js?v=143a9725e189';
import { syncMonthControls } from './dashboard.js?v=143a9725e189';

let activeLoad;

async function fetchJSON(url, { signal } = {}) {
    const backoff = [0, 400, 1200];
    let badPayload = false;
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
            if (signal?.aborted || attempt === 2) throw error;
        } finally {
            clearTimeout(timer);
            signal?.removeEventListener('abort', onAbort);
        }
    }
}

async function fetchMonth(month, signal) {
    const rows = await fetchJSON(dataURL(`data/${month}.json`), { signal });
    if (!signal.aborted) state.monthsCache[month] = rows;
}

/**
 * 加载月份索引，解析 URL hash 恢复筛选状态，触发初始数据加载
 */
export async function loadMonthsIndex() {
    const previousLoad = activeLoad;
    try {
        const monthsIndex = window.MONTHS_INDEX ?? await fetchJSON(dataURL('data/index.json'));
        if (activeLoad !== previousLoad) return;
        state.monthsIndex = monthsIndex;
        const currentMonth = localToday().slice(0, 7);
        state.defaultMonth = monthsIndex.filter(entry =>
            entry.count > 0 && /^\d{4}-\d{2}$/.test(entry.month) && entry.month <= currentMonth
        ).map(entry => entry.month).sort().pop() || 'all';

        const hash = window.location.hash.slice(1);
        const params = new URLSearchParams(hash);

        // 恢复 URL 中的筛选状态
        state.extraFilters = {};
        const options = {tier:['cfd','ai','zh'], source:['arxiv','international','zh'],
            code:['1'], saved:['1'], window:['7','30']};
        for (const [key, values] of Object.entries(options)) {
            const value = params.get(key);
            if (values.includes(value)) state.extraFilters[key] = value;
        }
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

        state.monthExplicit = params.has('month');
        state.currentMonth = state.currentDate
            ? state.currentDate.slice(0, 7) : params.get('month') || (state.extraFilters.window || state.extraFilters.saved ? 'all' : state.defaultMonth);
        syncMonthControls();
        await loadMonthData(state.currentMonth);
    } catch (e) {
        if (activeLoad !== previousLoad) return;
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
    activeLoad?.abort();
    activeLoad = new AbortController();
    const { signal } = activeLoad;
    const all = month === 'all';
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
            if (!state.failedMonths.length) state.loadedMonth = month;
            const ids = new Set(state.allPapersData.map(paper => String(paper.id || '')));
            for (const id of state.selectedPaperIds || []) {
                if (!ids.has(id)) state.selectedPaperIds.delete(id);
            }
            if (dom.selectedCount) dom.selectedCount.textContent = state.selectedPaperIds.size;
        }
        if (preserve) filterAndSortPapers({ preserve: true });
        else filterAndSortPapers();
        const failures = state.failedMonths.length
            ? `已加载 ${loaded.length}/${months.length} 个月，加载失败：${state.failedMonths.join('、')}` : '';
        showStatus(failures || (done && !months.length ? '所选范围暂无收录论文' : ''),
            done && failures ? () => loadMonthData(month) : null);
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
        if (state.extraFilters?.window) return key >= state.windowStart.slice(0, 7) && key <= state.windowEnd.slice(0, 7);
        return true;
    });
    const currentMonth = localToday().slice(0, 7);
    const missing = months.filter(key => !state.monthsCache[key]).sort((left, right) => {
        const past = key => /^\d{4}-\d{2}$/.test(key) && key <= currentMonth;
        return Number(past(right)) - Number(past(left)) || right.localeCompare(left);
    });

    publish(months, !missing.length);
    for (let offset = 0; offset < missing.length; offset += 4) {
        const batch = missing.slice(offset, offset + 4);
        let firstVisible = !state.allPapersData.length;
        await Promise.all(batch.map(async key => {
            try {
                await fetchMonth(key, signal);
                if (all && !signal.aborted && firstVisible) {
                    firstVisible = false;
                    publish(months, false, true);
                }
            } catch (error) {
                if (!signal.aborted) {
                    state.failedMonths.push(key);
                    console.warn(`月份 ${key} 加载失败`, error);
                }
            }
        }));
        if (signal.aborted) return;
        publish(months, offset + batch.length === missing.length, all);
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
