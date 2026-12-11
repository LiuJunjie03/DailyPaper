/**
 * 数据加载与缓存 — 月份索引、月度 JSON 加载
 */

import { state, dom } from './state.js';
import { dataURL, localToday, cleanScholarlyText, highlightSearch, escapeAttribute, ensureSearchBuffers, shiftIsoDay } from './utils.js';
import { filterAndSortPapers } from './filters.js';
import { syncMonthControls, updateTodayCount, updateMonthCard, getLatestSeenDate, getMinSeenDate } from './dashboard.js';
import { renderMathInNode } from './math.js';

let activeLoad;
let activeAbstractSearch = null;
const inflightLite = new Map();
const inflightAbs = new Map();
let inflightLiteBundle = null;
let inflightAbsBundle = null;
let liteBundleLoaded = false;
let absBundleLoaded = false;
const absLoadedMonths = new Set();
const absMapCache = new Map();
const absFailedMonths = new Set();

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

function saveLiteMonthRows(month, rows) {
    if (!Array.isArray(rows)) return rows;
    const cachedAbs = absMapCache.get(month);
    if (cachedAbs) hydrateRowsFromAbsMap(rows, cachedAbs);
    if (typeof ensureSearchBuffers === 'function') rows.forEach(p => ensureSearchBuffers(p));
    state.monthsCache[month] = rows;
    return rows;
}

function hydrateLazyAbstractNodes(month, absMap) {
    if (!month || !globalThis.document?.querySelectorAll) return;
    const query = state.searchTerm || '';
    const map = absMap && typeof absMap === 'object' ? absMap : {};
    globalThis.document.querySelectorAll('p[data-lazy-abstract]').forEach(el => {
        if (el.getAttribute?.('data-paper-month') !== month) return;
        const pid = el.getAttribute('data-lazy-abstract');
        const raw = pid ? map[pid] : '';
        if (raw) {
            const cleaned = typeof cleanScholarlyText === 'function' ? cleanScholarlyText(raw) : raw;
            el.innerHTML = typeof highlightSearch === 'function' ? highlightSearch(cleaned, query) : cleaned;
            el.removeAttribute('data-lazy-abstract');
            el.removeAttribute?.('data-abstract-error');
            if (el.closest?.('details')?.open && typeof renderMathInNode === 'function') {
                renderMathInNode(el);
            }
        } else {
            el.textContent = '出版商未开放该文献的公开摘要元数据，请点击下方 DOI 或来源链接查阅原文。';
            el.removeAttribute('data-lazy-abstract');
            el.removeAttribute?.('data-abstract-error');
        }
    });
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

export function hasMonthAbstractFailed(month) {
    return absFailedMonths.has(month);
}

export function resetAbstractLoaderState() {
    inflightLite.clear();
    inflightAbs.clear();
    inflightLiteBundle = null;
    inflightAbsBundle = null;
    liteBundleLoaded = false;
    absBundleLoaded = false;
    absLoadedMonths.clear();
    absMapCache.clear();
    absFailedMonths.clear();
}

export function cancelAbstractSearch() {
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

async function fetchJSON(url, { signal, allowObject = false } = {}) {
    const backoff = [0, 300, 900];
    const timeouts = [7000, 9000, 11000];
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
        const timer = setTimeout(() => controller.abort(), timeouts[attempt] || 11000);
        try {
            const response = await fetch(url, {
                cache: attempt >= 2 ? 'reload' : 'default',
                signal: controller.signal,
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const rows = await response.json();
            if (!allowObject && !Array.isArray(rows)) throw new Error('Unexpected JSON format');
            if (allowObject && (!rows || typeof rows !== 'object')) throw new Error('Unexpected JSON object');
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
    let cursor = 0;
    const width = Math.max(1, Math.min(concurrency || 8, items.length));
    const runners = Array.from({ length: width }, async () => {
        while (cursor < items.length) {
            if (signal?.aborted) return;
            const idx = cursor++;
            await worker(items[idx], idx);
        }
    });
    await Promise.all(runners);
}

function preloadLiteMonth(month) {
    if (state.monthsCache[month]) return Promise.resolve(state.monthsCache[month]);
    if (inflightLite.has(month)) return inflightLite.get(month);
    const req = fetchJSON(dataURL(`data/lite/${month}.json`)).then(rows => {
        if (inflightLite.get(month) === req) inflightLite.delete(month);
        return saveLiteMonthRows(month, rows);
    }).catch(err => {
        if (inflightLite.get(month) === req) inflightLite.delete(month);
        throw err;
    });
    inflightLite.set(month, req);
    return req;
}

async function fetchMonth(month, signal) {
    if (state.monthsCache[month]) return;
    if (useLiteMonths()) {
        if (inflightLite.has(month)) {
            await awaitWithSignal(inflightLite.get(month), signal);
            return;
        }
        const req = fetchJSON(dataURL(`data/lite/${month}.json`), { signal }).then(rows => {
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
    const rows = await fetchJSON(dataURL(`data/${month}.json`), { signal });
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
                if (Array.isArray(rows) && !state.monthsCache[m]) {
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

async function fetchSmallAbsBundle(signal) {
    if (absBundleLoaded) return true;
    if (!inflightAbsBundle) {
        const req = fetchJSON(dataURL('data/abs-bundle.json'), { allowObject: true }).then(bundle => {
            if (inflightAbsBundle === req) inflightAbsBundle = null;
            for (const [m, absMap] of Object.entries(bundle || {})) {
                if (absMap && typeof absMap === 'object') {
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
export async function ensureMonthAbstracts(month, signal) {
    if (!useLiteMonths() || !month || month === 'all' || month === 'frontier') return false;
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
    if (inflightAbs.has(month)) {
        const res = await awaitWithSignal(inflightAbs.get(month), signal).catch(() => false);
        if (!signal?.aborted && absLoadedMonths.has(month)) {
            hydrateLazyAbstractNodes(month, absMapCache.get(month) || {});
        }
        return res;
    }
    const req = fetchJSON(dataURL(`data/abs/${month}.json`), { allowObject: true, signal }).then(absMap => {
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
    inflightAbs.set(month, req);
    return req;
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
    return Object.keys(state.monthsCache || {}).filter(hasMissingAbs).sort((a, b) => b.localeCompare(a));
}

export function getUnloadedSearchAbstractInfo() {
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
    return { count: months.length, bytes: totalBytes, label };
}

export function hasUnloadedSearchAbstracts() {
    return getUnloadedSearchAbstractInfo().count > 0;
}

export async function ensureLoadedAbstractsForSearch(expectedQuery, { auto = false } = {}) {
    if (!useLiteMonths() || !expectedQuery) return;
    const targetMonths = getPendingAbstractMonths();
    if (!targetMonths.length) return;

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

        const tasks = [];
        if (useBundle) {
            tasks.push((async () => {
                const ok = await fetchSmallAbsBundle(signal);
                if (signal.aborted || state.searchTerm !== expectedQuery) return;
                if (ok) {
                    const loadedFromBundle = bundleMonths.filter(m => absLoadedMonths.has(m));
                    const remaining = bundleMonths.filter(m => !absLoadedMonths.has(m));
                    if (loadedFromBundle.length) advanceProgress(loadedFromBundle.length, true);
                    if (remaining.length) {
                        await runPool(remaining, 10, async m => {
                            const updated = await ensureMonthAbstracts(m, signal);
                            advanceProgress(1, updated);
                        }, signal);
                    }
                } else {
                    await runPool(bundleMonths, 10, async m => {
                        const updated = await ensureMonthAbstracts(m, signal);
                        advanceProgress(1, updated);
                    }, signal);
                }
            })());
        }
        if (regularMonths.length) {
            tasks.push(runPool(regularMonths, 10, async m => {
                const updated = await ensureMonthAbstracts(m, signal);
                advanceProgress(1, updated);
            }, signal));
        }
        await Promise.all(tasks);
    } finally {
        if (activeAbstractSearch === controller) {
            activeAbstractSearch = null;
            state.abstractSearchLoading = false;
            state.abstractSearchProgress = null;
            if (!signal.aborted && state.searchTerm === expectedQuery) {
                const failedMonths = targetMonths.filter(m => absFailedMonths.has(m));
                const failedCount = failedMonths.length;
                state.lastAbstractSearchReport = { query: expectedQuery, added: 0, auto: Boolean(auto), failedCount, failedMonths };
                filterAndSortPapers({ preserve: true });
                const added = Math.max(0, (state.filteredPapers?.length || 0) - beforeCount);
                state.lastAbstractSearchReport = { query: expectedQuery, added, auto: Boolean(auto), failedCount, failedMonths };
                if (dom.resultsCount && (failedCount > 0 || state.currentMonth === 'all')) {
                    const suffix = failedCount > 0
                        ? `（${failedCount}/${targetMonths.length} 个月摘要加载失败，结果可能不完整）`
                        : (auto
                            ? '（已自动包含摘要匹配）'
                            : (added > 0 ? `（含全文摘要新增 ${added} 篇，已包含全部匹配）` : '（已包含全部匹配）'));
                    dom.resultsCount.textContent = `显示 ${state.filteredPapers.length} 篇论文${suffix}`;
                    const navSummaryEl = globalThis.document?.getElementById?.('navCollapsedSummary');
                    if (navSummaryEl) navSummaryEl.textContent = dom.resultsCount.textContent || '';
                }
            }
        }
    }
}

export async function applyLocationHashToState() {
    const monthsIndex = state.monthsIndex;
    if (!monthsIndex) return loadMonthsIndex();

    const hash = (globalThis.window?.location?.hash || '').slice(1);
    const params = new URLSearchParams(hash);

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
        state.currentSpecial = params.get('special') || '';
        const rawStatus = params.get('status') || 'all';
        state.currentStatus = ['all', 'published', 'preprint', 'unknown'].includes(rawStatus) ? rawStatus : 'all';
        dom.statusBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.status === state.currentStatus);
        });
        state.currentPdf = params.get('pdf') || 'all';
        dom.pdfBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.pdf === state.currentPdf);
        });
        state.currentLanguage = params.get('language') || 'all';
        dom.languageBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.language === state.currentLanguage);
        });
        state.currentCategory = params.get('category') || 'all';
        state.currentSort = params.get('sort') || 'date-desc';
        dom.sortBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.sort === state.currentSort);
        });
        const rawSeen = params.get('seen') || '';
        let parsedSeen = /^\d{4}-\d{2}-\d{2}$/.test(rawSeen) ? rawSeen : '';
        const minSeen = typeof getMinSeenDate === 'function' ? getMinSeenDate() : '';
        if (parsedSeen && minSeen && parsedSeen < minSeen) parsedSeen = minSeen;
        state.currentSeenDate = parsedSeen;
        if (state.currentSeenDate) {
            delete state.extraFilters.window;
            delete state.extraFilters.seen_window;
        }
        state.currentDate = state.currentSeenDate ? '' : (params.get('date') || '');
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

        const isFrontierQuickCat = String(state.currentCategory || '').startsWith('前沿算法 / ');
        const canUseFastFrontier = isFrontierQuickCat
            && !params.has('month')
            && !state.currentDate
            && !state.currentSeenDate
            && !state.extraFilters.window
            && !state.extraFilters.seen_window
            && !state.extraFilters.saved
            && !state.extraFilters.kw
            && !state.searchTerm
            && !state.focusPaperId;

        if (canUseFastFrontier) {
            state.currentMonth = state.defaultMonth;
            syncMonthControls();
            await loadFrontierData();
            return;
        }

        let inferredPaperMonth = '';
        if (state.focusPaperId && !params.has('month') && !state.currentDate && !state.currentSeenDate && !state.extraFilters.window && !state.extraFilters.seen_window && !state.extraFilters.saved && !state.extraFilters.kw) {
            const m = String(state.focusPaperId).match(/^(\d{2})(0[1-9]|1[0-2])\.\d{4,5}/);
            const candidateMonth = m ? `20${m[1]}-${m[2]}` : '';
            inferredPaperMonth = monthsIndex.some(e => e.month === candidateMonth) ? candidateMonth : 'all';
        }
        state.currentMonth = state.currentDate
            ? state.currentDate.slice(0, 7)
            : params.get('month') || inferredPaperMonth || (state.currentSeenDate || state.extraFilters.seen_window || state.searchTerm || state.extraFilters.window || state.extraFilters.saved || state.extraFilters.kw ? 'all' : state.defaultMonth);
        syncMonthControls();
        await loadMonthData(state.currentMonth);
        if (state.searchTerm && useLiteMonths() && state.currentMonth !== 'all') {
            ensureMonthAbstracts(state.currentMonth).then(updated => {
                if (updated) filterAndSortPapers({ preserve: true });
            });
        }
    } finally {
        state.suppressHashChange = false;
    }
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
export async function loadMonthData(month) {
    cancelAbstractSearch();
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

        const tasks = [];
        if (useBundle) {
            tasks.push((async () => {
                const ok = await fetchSmallLiteBundle(signal);
                if (signal.aborted) return;
                if (ok) {
                    maybePublishProgress();
                    const remaining = bundleMonths.filter(k => !state.monthsCache[k]);
                    if (remaining.length) {
                        await runPool(remaining, 10, fetchOneMonth, signal);
                    }
                } else {
                    await runPool(bundleMonths, 10, fetchOneMonth, signal);
                }
            })());
        }
        if (regularMonths.length) {
            const concurrency = regularMonths.length > 6 ? 10 : 4;
            tasks.push(runPool(regularMonths, concurrency, fetchOneMonth, signal));
        }
        await Promise.all(tasks);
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

export function recentYearMonths() {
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

export function restoreDefaultScopeOrLoad(loadMonthDataFn) {
    state.currentMonth = state.defaultMonth;
    state.currentDate = '';
    state.currentSeenDate = '';
    if (state.extraFilters) delete state.extraFilters.seen_window;
    state.monthExplicit = false;
    syncMonthControls();
    return (loadMonthDataFn || loadMonthData)(state.defaultMonth);
}

/**
 * 极速加载前沿算法子集（轻量无摘要 ~25KB gzip），点击瞬间同步点亮按钮与计数（0ms 延迟）
 */
let inflightFrontier = null;
function fetchSharedFrontier() {
    if (state.frontierCache) {
        for (const [month, absMap] of absMapCache.entries()) {
            hydrateRowsFromAbsMap(
                state.frontierCache.filter(p => (p.month ? p.month === month : String(p.published || '').startsWith(month))),
                absMap
            );
        }
        return Promise.resolve(state.frontierCache);
    }
    if (inflightFrontier) return inflightFrontier;
    inflightFrontier = fetchJSON(dataURL('data/frontier.json')).then(rows => {
        for (const [month, absMap] of absMapCache.entries()) {
            hydrateRowsFromAbsMap(
                rows.filter(p => (p.month ? p.month === month : String(p.published || '').startsWith(month))),
                absMap
            );
        }
        if (typeof ensureSearchBuffers === 'function') rows.forEach(p => ensureSearchBuffers(p));
        state.frontierCache = rows;
        inflightFrontier = null;
        return rows;
    }).catch(err => {
        inflightFrontier = null;
        throw err;
    });
    return inflightFrontier;
}

export async function loadFrontierData() {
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

    try {
        const rows = await awaitWithSignal(fetchSharedFrontier(), signal);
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

/**
 * 首屏秒开后，优先预热前沿算法索引（~25KB gzip），随后后台纯静默预热近一年轻量月份缓存
 */
export async function startRecentYearPreload() {
    if (state.recentYearPreloading) return;
    const conn = globalThis.navigator?.connection;
    if (conn && (conn.saveData || ['slow-2g', '2g', '3g'].includes(conn.effectiveType))) {
        return;
    }
    state.recentYearPreloading = true;
    try {
        await new Promise(resolve => {
            if (typeof globalThis.requestIdleCallback === 'function') {
                globalThis.requestIdleCallback(() => setTimeout(resolve, 600), { timeout: 2500 });
            } else {
                setTimeout(resolve, 1800);
            }
        });
        while (state.dataLoadStatus === 'loading') {
            await new Promise(r => setTimeout(r, 150));
        }
        if (!state.frontierCache) {
            await fetchSharedFrontier().catch(() => {});
        }
        if (useLiteMonths() && state.defaultMonth && state.defaultMonth !== 'all' && !absLoadedMonths.has(state.defaultMonth)) {
            await ensureMonthAbstracts(state.defaultMonth).catch(() => {});
        }
        const recents = recentYearMonths();
        if (recents.length <= 1) return;
        const missing = recents.filter(m => !state.monthsCache[m]);
        for (let i = 0; i < missing.length; i += 3) {
            while (state.dataLoadStatus === 'loading') {
                await new Promise(r => setTimeout(r, 150));
            }
            const batch = missing.slice(i, i + 3).filter(m => !state.monthsCache[m]);
            if (!batch.length) continue;
            await Promise.all(batch.map(async key => {
                try {
                    if (useLiteMonths()) {
                        await preloadLiteMonth(key);
                    } else {
                        const rows = await fetchJSON(dataURL(`data/${key}.json`));
                        if (typeof ensureSearchBuffers === 'function') rows.forEach(p => ensureSearchBuffers(p));
                        state.monthsCache[key] = rows;
                    }
                } catch (_) {
                    // 静默容错：不打断用户当前浏览
                }
            }));
            updateTodayCount();
            updateMonthCard();
            await new Promise(r => setTimeout(r, 60));
        }
    } finally {
        state.recentYearPreloading = false;
    }
}
