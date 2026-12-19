/**
 * 数据加载与缓存 — 月份索引、月度 JSON 加载
 */

import { state, dom } from './state.js?v=083ce5ed724a';
import { dataURL, localPaperIDs, localToday, cleanScholarlyText, abstractLanguage, highlightSearch, escapeAttribute, ensureSearchBuffers, shiftIsoDay, searchExpandsScope, defaultMonthForDate } from './utils.js?v=083ce5ed724a';
import { filterAndSortPapers } from './filters.js?v=083ce5ed724a';
import { syncMonthControls, updateTodayCount, updateMonthCard, getLatestSeenDate, getMinSeenDate } from './dashboard.js?v=083ce5ed724a';
import { renderMathInNode } from './math.js?v=083ce5ed724a';

let activeLoad;
let navigationSequence = 0;
let activeAbstractSearch = null;
let preloadAbortController = null;
let preloadTargetKey = '';
let lastForegroundActivityAt = 0;
let activeForegroundAbsCount = 0;
const inflightLite = new Map();
const inflightAbs = new Map();
const inflightAbsHead = new Map();
let inflightLiteBundle = null;
let inflightAbsBundle = null;
let inflightIdAliases = null;
let idAliasesLoaded = false;
let liteBundleLoaded = false;
let absBundleLoaded = false;
const absLoadedMonths = new Set();
const absHeadLoadedMonths = new Set();
const absMapCache = new Map();
const absHeadMapCache = new Map();
const absFailedMonths = new Set();

function markForegroundActivity(keepKey = '') {
    lastForegroundActivityAt = Date.now();
    if (preloadAbortController) {
        const normalizedKeep = keepKey
            ? ((keepKey.includes(':') || keepKey === 'frontier') ? keepKey : `lite:${keepKey}`)
            : '';
        if (normalizedKeep && preloadTargetKey === normalizedKeep) {
            return;
        }
        try {
            preloadAbortController.abort();
        } catch (_) {}
        preloadAbortController = null;
        preloadTargetKey = '';
    }
}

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

// A well-formed JSON array can still be an incomplete month. Check before
// persisting it or letting publish() discard selections missing from the data.
function isCompleteLiteMonth(month, rows) {
    if (!Array.isArray(rows)) return false;
    const entry = state.monthsIndex?.find(item => item.month === month);
    if (Number.isInteger(entry?.count) && rows.length !== entry.count) return false;
    const seen = new Set();
    for (const row of rows) {
        const id = String(row?.id || '').trim();
        if (!id || seen.has(id) || row.month !== month) return false;
        seen.add(id);
    }
    return true;
}

function saveLiteMonthRows(month, rows) {
    if (!Array.isArray(rows)) return rows;
    const cachedAbs = absMapCache.get(month);
    if (cachedAbs && !isCompleteAbstractMap(month, cachedAbs, rows)) {
        // The bundle may have arrived before the lite rows were available for validation.
        absMapCache.delete(month);
        absLoadedMonths.delete(month);
    } else if (cachedAbs) {
        hydrateRowsFromAbsMap(rows, cachedAbs);
    }
    const cachedHead = absHeadMapCache.get(month);
    if (cachedHead && !isCompleteHeadMap(month, cachedHead, rows)) {
        absHeadMapCache.delete(month);
        absHeadLoadedMonths.delete(month);
    } else if (cachedHead) {
        hydrateRowsFromAbsMap(rows, cachedHead);
    }
    if (typeof ensureSearchBuffers === 'function') rows.forEach(p => ensureSearchBuffers(p));
    state.monthsCache[month] = rows;
    return rows;
}

function hydrateLazyAbstractNodes(month, absMap, { partial = false } = {}) {
    if (!month || !globalThis.document?.querySelectorAll) return;
    const query = state.searchTerm || '';
    const map = absMap && typeof absMap === 'object' ? absMap : {};
    globalThis.document.querySelectorAll('p[data-lazy-abstract]').forEach(el => {
        if (el.getAttribute?.('data-paper-month') !== month) return;
        const pid = el.getAttribute('data-lazy-abstract');
        const raw = pid ? map[pid] : '';
        if (raw) {
            const cleaned = typeof cleanScholarlyText === 'function' ? cleanScholarlyText(raw) : raw;
            el.lang = abstractLanguage(cleaned);
            el.innerHTML = typeof highlightSearch === 'function' ? highlightSearch(cleaned, query) : cleaned;
            el.removeAttribute('data-lazy-abstract');
            el.removeAttribute?.('data-abstract-error');
            if (el.closest?.('details')?.open && typeof renderMathInNode === 'function') {
                renderMathInNode(el);
            }
        } else if (!partial) {
            el.textContent = '出版商未开放该文献的公开摘要元数据，请点击下方 DOI 或来源链接查阅原文。';
            el.removeAttribute('data-lazy-abstract');
            el.removeAttribute?.('data-abstract-error');
        }
    });
}

function hasOpenLazyNodesForMonth(month) {
    if (!month || !globalThis.document?.querySelectorAll) return false;
    let remaining = false;
    globalThis.document.querySelectorAll('p[data-lazy-abstract]').forEach(el => {
        if (!remaining && el.getAttribute?.('data-paper-month') === month && el.closest?.('details')?.open) {
            remaining = true;
        }
    });
    return remaining;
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
    if (preloadAbortController) {
        try {
            preloadAbortController.abort();
        } catch (_) {}
        preloadAbortController = null;
        preloadTargetKey = '';
    }
    inflightLite.clear();
    inflightAbs.clear();
    inflightAbsHead.clear();
    inflightLiteBundle = null;
    inflightAbsBundle = null;
    inflightIdAliases = null;
    idAliasesLoaded = false;
    liteBundleLoaded = false;
    absBundleLoaded = false;
    absLoadedMonths.clear();
    absHeadLoadedMonths.clear();
    absMapCache.clear();
    absHeadMapCache.clear();
    absFailedMonths.clear();
    activeForegroundAbsCount = 0;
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

function awaitWithTimeout(promise, timeoutMs, signal, onTimeout) {
    const guarded = awaitWithSignal(promise, signal);
    if (!timeoutMs || timeoutMs <= 0) return guarded;
    return new Promise((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
            if (settled) return;
            settled = true;
            try { if (typeof onTimeout === 'function') onTimeout(); } catch (_) {}
            reject(new Error('Prefetch timeout'));
        }, timeoutMs);
        guarded.then(
            val => { if (!settled) { settled = true; clearTimeout(timer); resolve(val); } },
            err => { if (!settled) { settled = true; clearTimeout(timer); reject(err); } },
        );
    });
}

const DATA_CACHE_NAME = 'dailypaper-data-v1';
// Cache Storage is optional. Never let a blocked storage backend hold up the network.
const CACHE_TIMEOUT_MS = 350;
const cacheOperation = promise => awaitWithTimeout(promise, CACHE_TIMEOUT_MS);

function isValidPayload(rows, allowObject) {
    if (!allowObject) return Array.isArray(rows);
    return Boolean(rows && typeof rows === 'object' && !Array.isArray(rows));
}

function canonicalCacheUrl(url) {
    try {
        const base = globalThis.window?.location?.href || 'https://example.org/';
        return new URL(String(url), base).href;
    } catch (_) {
        return String(url);
    }
}

function cachePathname(url) {
    try {
        const base = globalThis.window?.location?.href || 'https://example.org/';
        return new URL(String(url), base).pathname;
    } catch (_) {
        return String(url).split('?')[0];
    }
}

async function deletePersistentDataCache(url) {
    if (!String(url).includes('?v=')) return;
    try {
        if (!globalThis.caches?.open) return;
        const cache = await cacheOperation(globalThis.caches.open(DATA_CACHE_NAME));
        await cacheOperation(cache.delete(canonicalCacheUrl(url)));
    } catch (_) {}
}

async function readPersistentDataCache(url, allowObject, validate) {
    if (!String(url).includes('?v=')) return null;
    let match;
    try {
        if (!globalThis.caches?.open) return null;
        const cache = await cacheOperation(globalThis.caches.open(DATA_CACHE_NAME));
        match = await cacheOperation(cache.match(canonicalCacheUrl(url)));
        if (!match) return null;
        const rows = await cacheOperation(match.json());
        if (isValidPayload(rows, allowObject) && (!validate || validate(rows))) return rows;
    } catch (_) {
        if (!match) return null;
    }
    await deletePersistentDataCache(url);
    return null;
}

async function writePersistentDataCache(url, response) {
    if (!String(url).includes('?v=') || typeof response?.clone !== 'function') return;
    try {
        if (!globalThis.caches?.open) return;
        const cloned = response.clone();
        const cache = await cacheOperation(globalThis.caches.open(DATA_CACHE_NAME));
        const fullUrl = canonicalCacheUrl(url);
        await cache.put(fullUrl, cloned);
        const targetPath = cachePathname(fullUrl);
        if (typeof cache.keys === 'function') {
            const keys = await cache.keys();
            for (const req of keys) {
                const reqFull = canonicalCacheUrl(req?.url || req);
                if (reqFull !== fullUrl && cachePathname(reqFull) === targetPath) {
                    await cache.delete(req);
                }
            }
        }
    } catch (_) {}
}

async function fetchJSON(url, { signal, allowObject = false, priority = '', bypassCache = false, validate } = {}) {
    if (!bypassCache) {
        const cached = await readPersistentDataCache(url, allowObject, validate);
        if (signal?.aborted) throw signal.reason;
        if (cached !== null) return cached;
    }
    const backoff = [0, 600, 1800];
    const headerTimeouts = [15000, 20000, 25000];
    const bodyTimeout = 45000;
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
        let timer = setTimeout(() => controller.abort(), headerTimeouts[attempt] || 25000);
        try {
            const fetchOpts = {
                cache: (bypassCache || attempt >= 2) ? 'reload' : 'default',
                signal: controller.signal,
            };
            if (priority === 'high' || priority === 'low') {
                fetchOpts.priority = priority;
            }
            const response = await fetch(url, fetchOpts);
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            clearTimeout(timer);
            timer = setTimeout(() => controller.abort(), bodyTimeout);
            const cacheCopy = typeof response.clone === 'function' ? response.clone() : null;
            const rows = await response.json();
            if (!isValidPayload(rows, allowObject) || (validate && !validate(rows))) {
                throw new Error(allowObject ? 'Unexpected JSON object' : 'Unexpected JSON format');
            }
            if (cacheCopy) writePersistentDataCache(url, cacheCopy);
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
    const queue = [...items];
    const width = Math.max(1, Math.min(concurrency || 4, queue.length));
    const runners = Array.from({ length: width }, async () => {
        while (queue.length) {
            if (signal?.aborted) return;
            const next = queue.shift();
            await worker(next, item => queue.push(item));
        }
    });
    await Promise.all(runners);
}

function preloadLiteMonth(month, signal) {
    if (state.monthsCache[month]) return Promise.resolve(state.monthsCache[month]);
    if (inflightLite.has(month)) return inflightLite.get(month);
    const req = fetchJSON(dataURL(`data/lite/${month}.json`), {
        signal, priority: 'low', validate: rows => isCompleteLiteMonth(month, rows),
    }).then(rows => {
        if (inflightLite.get(month) === req) inflightLite.delete(month);
        return saveLiteMonthRows(month, rows);
    }).catch(err => {
        if (inflightLite.get(month) === req) inflightLite.delete(month);
        throw err;
    });
    inflightLite.set(month, req);
    return req;
}

async function fetchMonth(month, signal, priority = 'high') {
    if (state.monthsCache[month]) return;
    if (useLiteMonths()) {
        const relUrl = dataURL(`data/lite/${month}.json`);
        const pref = globalThis.window?.__INITIAL_LITE_PREFETCH__;
        if (pref && pref.month === month && pref.url === relUrl && pref.promise) {
            globalThis.window.__INITIAL_LITE_PREFETCH__ = null;
            const timeouts = globalThis.window?.__PREFETCH_TIMEOUTS__ || {};
            const headerMs = Number.isFinite(timeouts.headerMs) ? timeouts.headerMs : 15000;
            const bodyMs = Number.isFinite(timeouts.bodyMs) ? timeouts.bodyMs : 45000;
            const abortPrefetch = () => {
                try { if (typeof pref.abort === 'function') pref.abort(); } catch (_) {}
            };
            let fromCache = false;
            try {
                const prefVal = await awaitWithTimeout(pref.promise, headerMs, signal, abortPrefetch);
                const resp = prefVal && typeof prefVal === 'object' && 'resp' in prefVal ? prefVal.resp : prefVal;
                fromCache = Boolean(prefVal && typeof prefVal === 'object' && prefVal.fromCache);
                if (resp && resp.ok) {
                    const cacheCopy = !fromCache && typeof resp.clone === 'function' ? resp.clone() : null;
                    const rows = await awaitWithTimeout(resp.json(), fromCache ? CACHE_TIMEOUT_MS : bodyMs, signal, abortPrefetch);
                    if (isCompleteLiteMonth(month, rows) && !signal?.aborted) {
                        if (cacheCopy) writePersistentDataCache(relUrl, cacheCopy);
                        saveLiteMonthRows(month, rows);
                        return;
                    }
                    if (fromCache) await deletePersistentDataCache(relUrl);
                }
            } catch (err) {
                if (signal?.aborted) throw err;
                abortPrefetch();
                if (fromCache) await deletePersistentDataCache(relUrl);
            }
        }
        if (inflightLite.has(month)) {
            try {
                await awaitWithSignal(inflightLite.get(month), signal);
                if (state.monthsCache[month]) return;
            } catch (err) {
                if (signal?.aborted) throw err;
            }
        }
        const req = fetchJSON(relUrl, {
            signal, priority, validate: rows => isCompleteLiteMonth(month, rows),
        }).then(rows => {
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
    const rows = await fetchJSON(dataURL(`data/${month}.json`), { signal, priority });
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
                if (!state.monthsCache[m] && isCompleteLiteMonth(m, rows)) {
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

function applyMonthHeadAbstractMap(month, headMap) {
    const frontierForMonth = (state.frontierCache || []).filter(
        p => (p.month ? p.month === month : String(p.published || '').startsWith(month))
    );
    absHeadMapCache.set(month, headMap || {});
    absHeadLoadedMonths.add(month);
    const uMonth = hydrateRowsFromAbsMap(state.monthsCache[month], headMap);
    const uFrontier = hydrateRowsFromAbsMap(frontierForMonth, headMap);
    hydrateLazyAbstractNodes(month, headMap, { partial: true });
    return uMonth || uFrontier;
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

async function ensureMonthHeadAbstracts(month, signal, { priority = 'high', bypassCache = false } = {}) {
    if (!useLiteMonths() || !month || month === 'all' || month === 'frontier') return false;
    if (absLoadedMonths.has(month)) {
        const cachedAbs = absMapCache.get(month) || {};
        hydrateRowsFromAbsMap(state.monthsCache[month], cachedAbs);
        hydrateLazyAbstractNodes(month, cachedAbs);
        return true;
    }
    if (!bypassCache && absHeadLoadedMonths.has(month)) {
        const cachedHead = absHeadMapCache.get(month) || {};
        applyMonthHeadAbstractMap(month, cachedHead);
        return true;
    }
    const idxEntry = getMonthsIndexMap()?.get(month);
    if (idxEntry && !idxEntry.abs_head_hash) return false;
    if (!idxEntry && !globalThis.document?.querySelector?.(`p[data-lazy-abstract][data-paper-month="${month}"][data-abs-head="1"]`)) {
        return false;
    }
    if (inflightAbsHead.has(month)) {
        const ok = await awaitWithSignal(inflightAbsHead.get(month), signal).catch(() => false);
        if (!signal?.aborted && absHeadLoadedMonths.has(month)) {
            hydrateLazyAbstractNodes(month, absHeadMapCache.get(month) || {}, { partial: true });
        }
        return ok;
    }
    const req = fetchJSON(dataURL(`data/abs-head/${month}.json`), {
        allowObject: true,
        validate: map => isCompleteHeadMap(month, map),
        signal,
        priority,
        bypassCache,
    }).then(headMap => {
        if (inflightAbsHead.get(month) === req) inflightAbsHead.delete(month);
        if (signal?.aborted) return false;
        applyMonthHeadAbstractMap(month, headMap);
        return true;
    }).catch(() => {
        if (inflightAbsHead.get(month) === req) inflightAbsHead.delete(month);
        return false;
    });
    if (!signal) inflightAbsHead.set(month, req);
    return req;
}

function hasValidAbstracts(map) {
    return isValidPayload(map, true) && Object.values(map).every(text => typeof text === 'string' && text.trim());
}

function isCompleteHeadMap(month, map, rows = state.monthsCache?.[month]) {
    if (!hasValidAbstracts(map) || !Object.keys(map).length) return false;
    return !rows || rows.every(p => !p.abs_head || Object.hasOwn(map, p.id));
}

function isCompleteAbstractMap(month, map, rows = state.monthsCache?.[month]) {
    if (!hasValidAbstracts(map)) return false;
    if (getMonthsIndexMap()?.get(month)?.abs_bytes > 0 && !Object.keys(map).length) return false;
    const covered = p => !p.has_abstract || (typeof map[p.id] === 'string' && map[p.id].trim().length > 0);
    if (rows && !rows.every(covered)) return false;
    return (state.frontierCache || []).every(p =>
        (p.month || String(p.published || '').slice(0, 7)) !== month || covered(p)
    );
}

async function fetchSmallAbsBundle(signal) {
    if (absBundleLoaded) return true;
    if (!inflightAbsBundle) {
        const req = fetchJSON(dataURL('data/abs-bundle.json'), { allowObject: true }).then(bundle => {
            if (inflightAbsBundle === req) inflightAbsBundle = null;
            for (const [m, absMap] of Object.entries(bundle || {})) {
                if (isCompleteAbstractMap(m, absMap)) {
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
export async function ensureMonthAbstracts(month, signal, { preferHead = false, bypassCache = false, priority = '' } = {}) {
    if (!useLiteMonths() || !month || month === 'all' || month === 'frontier') return false;
    const isForeground = !signal && priority !== 'low';
    if (isForeground) {
        markForegroundActivity();
        activeForegroundAbsCount += 1;
    }
    try {
        if (bypassCache) {
            absLoadedMonths.delete(month);
            absFailedMonths.delete(month);
            absMapCache.delete(month);
            if (preferHead) {
                absHeadLoadedMonths.delete(month);
                absHeadMapCache.delete(month);
            }
        }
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
        if (preferHead) {
            const headOk = await ensureMonthHeadAbstracts(month, signal, {
                priority: priority || 'high',
                bypassCache,
            });
            if (signal?.aborted) return false;
            if (headOk && !hasOpenLazyNodesForMonth(month)) {
                return true;
            }
        }
        if (!bypassCache && inflightAbs.has(month)) {
            const res = await awaitWithSignal(inflightAbs.get(month), signal).catch(() => false);
            if (!signal?.aborted && absLoadedMonths.has(month)) {
                hydrateLazyAbstractNodes(month, absMapCache.get(month) || {});
            }
            return res;
        }
        const effectivePriority = priority || (signal ? '' : 'high');
        const req = fetchJSON(dataURL(`data/abs/${month}.json`), {
            validate: map => isCompleteAbstractMap(month, map),
            allowObject: true,
            signal,
            priority: effectivePriority,
            bypassCache,
        }).then(absMap => {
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
        if (!signal) inflightAbs.set(month, req);
        return await req;
    } finally {
        if (isForeground) {
            activeForegroundAbsCount = Math.max(0, activeForegroundAbsCount - 1);
            lastForegroundActivityAt = Date.now();
        }
    }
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
    // Other months can remain cached after leaving an all-library search.
    const scoped = state.extraFilters?.window || state.extraFilters?.seen_window || state.currentSeenDate;
    const months = scoped
        ? [...new Set(state.allPapersData.map(p => p.month).filter(Boolean))]
        : Object.keys(state.monthsCache || {});
    return months.filter(hasMissingAbs).sort((a, b) => b.localeCompare(a));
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
    return { count: months.length, bytes: totalBytes, label, failedCount: months.filter(hasMonthAbstractFailed).length };
}

export function hasUnloadedSearchAbstracts() {
    return getUnloadedSearchAbstractInfo().count > 0;
}

export async function ensureLoadedAbstractsForSearch(expectedQuery, { auto = false } = {}) {
    if (!useLiteMonths() || !expectedQuery) return;
    const targetMonths = getPendingAbstractMonths();
    if (!targetMonths.length) return;

    markForegroundActivity();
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

        const workItems = useBundle ? ['__ABS_BUNDLE__', ...regularMonths] : regularMonths;
        await runPool(workItems, 4, async (item, enqueue) => {
            if (item === '__ABS_BUNDLE__') {
                const ok = await fetchSmallAbsBundle(signal);
                if (signal.aborted || state.searchTerm !== expectedQuery) return;
                if (ok) {
                    const loadedFromBundle = bundleMonths.filter(m => absLoadedMonths.has(m));
                    const remaining = bundleMonths.filter(m => !absLoadedMonths.has(m));
                    if (loadedFromBundle.length) advanceProgress(loadedFromBundle.length, true);
                    remaining.forEach(m => enqueue(m));
                } else {
                    bundleMonths.forEach(m => enqueue(m));
                }
                return;
            }
            const updated = await ensureMonthAbstracts(item, signal, { bypassCache: absFailedMonths.has(item) });
            advanceProgress(1, updated);
        }, signal);
    } finally {
        if (activeAbstractSearch === controller) {
            activeAbstractSearch = null;
            state.abstractSearchLoading = false;
            state.abstractSearchProgress = null;
            if (!signal.aborted && state.searchTerm === expectedQuery) {
                const failedMonths = targetMonths.filter(m => absFailedMonths.has(m));
                const failedCount = failedMonths.length;
                // Only the renderer can decide whether lite data and abstracts are both complete.
                const report = { query: expectedQuery, beforeCount, auto: Boolean(auto), failedCount, failedMonths, total: targetMonths.length };
                state.lastAbstractSearchReport = report;
                filterAndSortPapers({ preserve: true });
                report.added = Math.max(0, (state.filteredPapers?.length || 0) - beforeCount);
            }
        }
    }
}

function resolvePaperAlias(id) {
    const aliases = globalThis.window?.ID_ALIASES;
    const seen = new Set();
    let current = id;
    while (aliases && Object.prototype.hasOwnProperty.call(aliases, current)) {
        if (seen.has(current)) return id;
        seen.add(current);
        const next = aliases[current];
        if (typeof next !== 'string' || !next.trim()) return id;
        current = next.trim();
    }
    return current;
}

function migrateLocalPaperIDs() {
    let changed = false;
    for (const [key, ids] of [['favorites', state.favorites], ['read', state.readPapers]]) {
        if (!ids?.size) continue;
        const migrated = new Set([...ids].map(resolvePaperAlias));
        if (migrated.size === ids.size && [...ids].every(id => migrated.has(id))) continue;
        ids.clear();
        for (const id of migrated) ids.add(id);
        localPaperIDs(key, ids);
        changed = true;
    }
    return changed;
}

async function ensureIdAliasesLoaded() {
    if (idAliasesLoaded) return;
    if (!inflightIdAliases) {
        const expected = globalThis.window?.ID_ALIASES_COUNT;
        const req = fetchJSON(dataURL('data/id-aliases.json'), {
            allowObject: true,
            validate: aliases => (!Number.isInteger(expected) || Object.keys(aliases).length === expected)
                && Object.entries(aliases).every(([key, value]) =>
                    key.trim() && typeof value === 'string' && value.trim() && value !== key),
        }).then(aliases => {
            if (inflightIdAliases === req) inflightIdAliases = null;
            idAliasesLoaded = true;
            if (globalThis.window && aliases && typeof aliases === 'object') {
                globalThis.window.ID_ALIASES = { ...(globalThis.window.ID_ALIASES || {}), ...aliases };
            }
        }).catch(() => {
            if (inflightIdAliases === req) inflightIdAliases = null;
        });
        inflightIdAliases = req;
    }
    await inflightIdAliases;
}

export async function applyLocationHashToState() {
    const monthsIndex = state.monthsIndex;
    if (!monthsIndex) return loadMonthsIndex();

    const navigation = ++navigationSequence;
    activeLoad?.abort();
    cancelAbstractSearch();
    const hash = (globalThis.window?.location?.hash || '').slice(1);
    const isCurrent = () => navigation === navigationSequence
        && (globalThis.window?.location?.hash || '').slice(1) === hash;
    const params = new URLSearchParams(hash);
    // Outdated links must not silently enable an unlabelled exclusion filter.
    function choice(name, allowed, fallback) {
        const value = params.get(name);
        return allowed.includes(value) ? value : fallback;
    }
    const requestedMonth = params.get('month');
    if (requestedMonth !== null && requestedMonth !== 'all'
        && !/^\d{4}-(?:0[1-9]|1[0-2])$/.test(requestedMonth)
        && !monthsIndex.some(entry => entry.month === requestedMonth)) {
        params.delete('month');
    }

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
        state.currentSpecial = choice('special', ['early-access'], '');
        state.currentStatus = choice('status', ['published', 'preprint', 'unknown'], 'all');
        dom.statusBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.status === state.currentStatus);
        });
        state.currentPdf = choice('pdf', ['available', 'missing'], 'all');
        dom.pdfBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.pdf === state.currentPdf);
        });
        state.currentLanguage = choice('language', ['zh', 'en'], 'all');
        dom.languageBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.language === state.currentLanguage);
        });
        state.currentCategory = params.get('category') || 'all';
        state.currentSort = choice('sort', ['date-asc', 'importance-desc', 'influence-desc'], 'date-desc');
        dom.sortBtns?.forEach?.(btn => {
            btn.classList.toggle('active', btn.dataset.sort === state.currentSort);
        });
        const rawSeen = params.get('seen') || '';
        let parsedSeen = shiftIsoDay(rawSeen, 0);
        const minSeen = typeof getMinSeenDate === 'function' ? getMinSeenDate() : '';
        if (parsedSeen && minSeen && parsedSeen < minSeen) parsedSeen = minSeen;
        state.currentSeenDate = parsedSeen;
        if (state.currentSeenDate) {
            delete state.extraFilters.window;
            delete state.extraFilters.seen_window;
        }
        state.currentDate = state.currentSeenDate ? '' : shiftIsoDay(params.get('date'), 0);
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

        const hasLocalIDs = state.favorites?.size || state.readPapers?.size;
        if (state.focusPaperId || hasLocalIDs) {
            const aliases = ensureIdAliasesLoaded();
            if (state.focusPaperId || state.extraFilters.saved || state.extraFilters.unread) {
                await aliases;
                if (!isCurrent()) return;
                migrateLocalPaperIDs();
            } else {
                // Keep the normal first render independent of the alias request.
                aliases.then(() => {
                    if (navigation === navigationSequence && migrateLocalPaperIDs() && state.dataLoadStatus === 'ready') {
                        filterAndSortPapers({ preserve: true });
                    }
                });
            }
        }

        const isFrontierQuickCat = String(state.currentCategory || '').startsWith('前沿算法 / ');
        const expandSearch = state.searchTerm && searchExpandsScope(state.searchTerm);
        const canUseFastFrontier = isFrontierQuickCat
            && !params.has('month')
            && !state.currentDate
            && !state.currentSeenDate
            && !state.extraFilters.window
            && !state.extraFilters.seen_window
            && !state.extraFilters.saved
            && !state.extraFilters.kw
            && !expandSearch
            && !state.focusPaperId;

        if (canUseFastFrontier) {
            state.currentMonth = state.defaultMonth;
            syncMonthControls();
            await loadFrontierData();
            return;
        }

        let inferredPaperMonth = '';
        if (state.focusPaperId && !params.has('month') && !state.currentDate && !state.currentSeenDate && !state.extraFilters.window && !state.extraFilters.seen_window && !state.extraFilters.saved && !state.extraFilters.kw) {
            const rawFocus = String(state.focusPaperId).trim();
            const resolvedFocus = resolvePaperAlias(rawFocus);
            state.focusPaperId = resolvedFocus;
            const m = resolvedFocus.match(/^(\d{2})(0[1-9]|1[0-2])\.\d{4,5}/)
                || rawFocus.match(/^(\d{2})(0[1-9]|1[0-2])\.\d{4,5}/);
            const candidateMonth = m ? `20${m[1]}-${m[2]}` : '';
            inferredPaperMonth = monthsIndex.some(e => e.month === candidateMonth) ? candidateMonth : 'all';
        }
        state.currentMonth = state.currentDate
            ? state.currentDate.slice(0, 7)
            : params.get('month') || inferredPaperMonth || (state.currentSeenDate || state.extraFilters.seen_window || expandSearch || state.extraFilters.window || state.extraFilters.saved || state.extraFilters.kw ? 'all' : state.defaultMonth);
        syncMonthControls();
        await loadMonthData(state.currentMonth);
    } finally {
        if (navigation === navigationSequence) state.suppressHashChange = false;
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
        state.defaultMonth = defaultMonthForDate(monthsIndex, localToday());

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
    markForegroundActivity(month && month !== 'all' ? month : '');
    cancelAbstractSearch();
    state.lastAbstractSearchReport = null;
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
            if (!state.failedMonths.length) {
                state.loadedMonth = month;
                // A month or window can only prove which papers it contains, not which have been removed.
                if (all && loaded.length === state.monthsIndex?.length && state.selectedPaperIds?.size) {
                    const ids = new Set(state.allPapersData.map(paper => String(paper.id || '')));
                    for (const id of state.selectedPaperIds) {
                        if (!ids.has(id)) state.selectedPaperIds.delete(id);
                    }
                }
                if (dom.selectedCount) dom.selectedCount.textContent = state.selectedPaperIds.size;
            }
        }
        if (preserve) filterAndSortPapers({ preserve: true });
        else filterAndSortPapers();
        const failures = state.failedMonths.length
            ? `已加载 ${loaded.length}/${months.length} 个月，加载失败：${state.failedMonths.join('、')}` : '';
        showStatus(failures || (done && !months.length ? '所选范围暂无收录论文' : ''),
            done && failures ? () => loadMonthData(month) : null);
        // Direct links, month switches and retries must search the same fields.
        if (done && !all && loaded.length && !signal.aborted && state.currentMonth === month && state.searchTerm) {
            void ensureLoadedAbstractsForSearch(state.searchTerm, { auto: true });
        }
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

        const workItems = useBundle ? ['__LITE_BUNDLE__', ...regularMonths] : regularMonths;
        const concurrency = missing.length > 6 ? 5 : 4;
        await runPool(workItems, concurrency, async (item, enqueue) => {
            if (item === '__LITE_BUNDLE__') {
                const ok = await fetchSmallLiteBundle(signal);
                if (signal.aborted) return;
                if (ok) {
                    maybePublishProgress();
                    bundleMonths.filter(k => !state.monthsCache[k]).forEach(k => enqueue(k));
                } else {
                    bundleMonths.forEach(k => enqueue(k));
                }
                return;
            }
            await fetchOneMonth(item);
        }, signal);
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

function isCompleteFrontier(rows) {
    const expected = globalThis.window?.FRONTIER_COUNT;
    if (Number.isInteger(expected) && rows.length !== expected) return false;
    const months = getMonthsIndexMap();
    const ids = new Set();
    for (const paper of rows) {
        const id = String(paper?.id || '').trim();
        if (!id || ids.has(id) || (months && !months.has(paper.month))) return false;
        if (!Array.isArray(paper.tags) || !paper.tags.some(tag =>
            tag === '前沿算法' || String(tag).startsWith('前沿算法 / '))) return false;
        ids.add(id);
    }
    return true;
}

let inflightFrontier = null;
let inflightFrontierSignal = null;
function fetchSharedFrontier(signal, priority = '') {
    if (state.frontierCache) {
        for (const [month, absMap] of absMapCache.entries()) {
            hydrateRowsFromAbsMap(
                state.frontierCache.filter(p => (p.month ? p.month === month : String(p.published || '').startsWith(month))),
                absMap
            );
        }
        return Promise.resolve(state.frontierCache);
    }
    if (inflightFrontier && !inflightFrontierSignal?.aborted) {
        return awaitWithSignal(inflightFrontier, signal);
    }
    const req = fetchJSON(dataURL('data/frontier.json'), { signal, priority, validate: isCompleteFrontier }).then(rows => {
        if (inflightFrontier === req) {
            inflightFrontier = null;
            inflightFrontierSignal = null;
        }
        if (signal?.aborted) return rows;
        for (const [month, absMap] of absMapCache.entries()) {
            hydrateRowsFromAbsMap(
                rows.filter(p => (p.month ? p.month === month : String(p.published || '').startsWith(month))),
                absMap
            );
        }
        if (typeof ensureSearchBuffers === 'function') rows.forEach(p => ensureSearchBuffers(p));
        state.frontierCache = rows;
        return rows;
    }).catch(err => {
        if (inflightFrontier === req) {
            inflightFrontier = null;
            inflightFrontierSignal = null;
        }
        throw err;
    });
    inflightFrontier = req;
    inflightFrontierSignal = signal || null;
    return req;
}

export async function loadFrontierData() {
    markForegroundActivity('frontier');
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

    const isAbortErr = err => Boolean(
        err && (err.name === 'AbortError' || String(err.message || err).toLowerCase().includes('abort'))
    );
    try {
        let rows;
        try {
            rows = await awaitWithSignal(fetchSharedFrontier(signal, 'high'), signal);
        } catch (err) {
            if (signal.aborted) return;
            if (isAbortErr(err)) {
                inflightFrontier = null;
                inflightFrontierSignal = null;
                rows = await awaitWithSignal(fetchSharedFrontier(signal, 'high'), signal);
            } else {
                throw err;
            }
        }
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

async function waitUntilPreloadQuiet() {
    while (true) {
        const busy = state.dataLoadStatus === 'loading'
            || activeForegroundAbsCount > 0
            || state.abstractSearchLoading;
        const quietFor = Date.now() - lastForegroundActivityAt;
        if (!busy && quietFor >= 1500) return;
        const waitMs = busy ? 250 : Math.max(150, 1500 - quietFor);
        await new Promise(r => setTimeout(r, waitMs));
    }
}

/**
 * 首屏秒开后，串行、低优先级且随时礼让前台地预热：
 * 1) 前沿算法索引；2) 默认月首屏摘要；3) 相邻上月轻量索引；4) 相邻上月首屏摘要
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
                globalThis.requestIdleCallback(() => setTimeout(resolve, 400), { timeout: 2200 });
            } else {
                setTimeout(resolve, 1500);
            }
        });
        const runPoliteStep = async (key, fn) => {
            await waitUntilPreloadQuiet();
            const controller = new AbortController();
            preloadAbortController = controller;
            preloadTargetKey = key;
            try {
                await fn(controller.signal);
            } catch (_) {
                // 静默容错或被前台操作主动中止：绝不抢占用户交互带宽
            } finally {
                if (preloadAbortController === controller) {
                    preloadAbortController = null;
                    preloadTargetKey = '';
                }
            }
        };

        if (!state.frontierCache) {
            await runPoliteStep('frontier', sig => fetchSharedFrontier(sig, 'low'));
        }

        const idxMap = getMonthsIndexMap();
        if (useLiteMonths() && state.defaultMonth && state.defaultMonth !== 'all'
            && state.currentMonth === state.defaultMonth && !state.monthExplicit) {
            const defEntry = idxMap?.get(state.defaultMonth);
            if (defEntry?.abs_head_hash) {
                if (!absHeadLoadedMonths.has(state.defaultMonth) && !absLoadedMonths.has(state.defaultMonth)) {
                    await runPoliteStep(`abs-head:${state.defaultMonth}`, sig =>
                        ensureMonthHeadAbstracts(state.defaultMonth, sig, { priority: 'low' })
                    );
                }
            } else if (!absLoadedMonths.has(state.defaultMonth)) {
                await runPoliteStep(`abs:${state.defaultMonth}`, sig =>
                    ensureMonthAbstracts(state.defaultMonth, sig, { priority: 'low' })
                );
            }
        }

        const recents = recentYearMonths();
        const prevMonth = recents.find(m => m !== state.defaultMonth) || '';
        if (prevMonth) {
            if (!state.monthsCache[prevMonth]) {
                await runPoliteStep(`lite:${prevMonth}`, async sig => {
                    if (useLiteMonths()) {
                        await preloadLiteMonth(prevMonth, sig);
                    } else {
                        const rows = await fetchJSON(dataURL(`data/${prevMonth}.json`), { signal: sig, priority: 'low' });
                        saveLiteMonthRows(prevMonth, rows);
                    }
                    updateTodayCount();
                    updateMonthCard();
                });
            }
            const prevEntry = idxMap?.get(prevMonth);
            if (useLiteMonths() && prevEntry?.abs_head_hash
                && !absHeadLoadedMonths.has(prevMonth) && !absLoadedMonths.has(prevMonth)) {
                await runPoliteStep(`abs-head:${prevMonth}`, sig =>
                    ensureMonthHeadAbstracts(prevMonth, sig, { priority: 'low' })
                );
            }
        }
    } finally {
        state.recentYearPreloading = false;
    }
}
