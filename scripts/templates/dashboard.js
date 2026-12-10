/**
 * 仪表盘辅助函数 — 日期选择器同步、Summary 卡片状态管理
 */

import { state, dom } from './state.js';
import { localToday, shiftIsoDay, isDailyIngestedPaper, hasExactPublicationDay } from './utils.js';

let cachedSeenCounts = null;
let cachedSeenCountsRaw = null;
export function readSeenCounts() {
    const el = globalThis.document?.getElementById?.('seenCountsData');
    if (!el) return null;
    const raw = el.textContent || '{}';
    if (cachedSeenCounts && cachedSeenCountsRaw === raw) return cachedSeenCounts;
    try {
        cachedSeenCounts = JSON.parse(raw);
        cachedSeenCountsRaw = raw;
        return cachedSeenCounts;
    } catch (_) {
        return null;
    }
}

export function getLatestSeenDate() {
    const card = globalThis.document?.querySelector?.('.summary-action[data-summary-action="today"]');
    const dsDate = card?.dataset?.latestSeen;
    if (/^\d{4}-\d{2}-\d{2}$/.test(dsDate || '')) return dsDate;
    const counts = readSeenCounts();
    if (counts) {
        const today = localToday();
        const pos = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0 && d <= today).sort();
        if (pos.length) return pos[pos.length - 1];
        const allPos = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0).sort();
        if (allPos.length) return allPos[allPos.length - 1];
    }
    return localToday();
}

export function getPrevSeenDate() {
    const latest = getLatestSeenDate();
    const card = globalThis.document?.querySelector?.('.summary-action[data-summary-action="today"]');
    const dsPrev = card?.dataset?.prevSeen;
    if (/^\d{4}-\d{2}-\d{2}$/.test(dsPrev || '')) return dsPrev;
    const counts = readSeenCounts();
    if (counts) {
        const earlier = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0 && d < latest).sort();
        if (earlier.length) return earlier[earlier.length - 1];
    }
    return shiftIsoDay(latest, -1) || latest;
}

export function getMinSeenDate() {
    const card = globalThis.document?.querySelector?.('.summary-action[data-summary-action="today"]');
    const dsMin = card?.dataset?.minSeen;
    if (/^\d{4}-\d{2}-\d{2}$/.test(dsMin || '')) return dsMin;
    const counts = readSeenCounts();
    if (counts) {
        const keys = Object.keys(counts).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d) && Number(counts[d]) > 0).sort();
        if (keys.length) return keys[0];
    }
    return '';
}

/** Set the ingestion-day filter (#seen=YYYY-MM-DD). Clearing it restores the default month scope. */
export function navigateToSeenDate(seenDate) {
    const minSeen = getMinSeenDate();
    let next = seenDate || '';
    if (next && minSeen && next < minSeen) next = minSeen;
    state.currentSeenDate = next;
    state.currentDate = '';
    if (state.extraFilters) {
        delete state.extraFilters.window;
        delete state.extraFilters.seen_window;
    }
    state.monthExplicit = false;
    state.currentMonth = next ? 'all' : state.defaultMonth;
    syncMonthControls();
}

/** Set the advanced publication-day filter (#date=YYYY-MM-DD in Filter Drawer). Clearing it restores the default month scope. */
export function navigateToDate(dateStr) {
    state.currentDate = dateStr;
    state.currentSeenDate = '';
    if (state.extraFilters) {
        delete state.extraFilters.window;
        delete state.extraFilters.seen_window;
    }
    state.currentMonth = dateStr ? dateStr.slice(0, 7) : state.defaultMonth;
    state.monthExplicit = false;
    syncMonthControls();
}

export function isCalendarMonth(month) {
    return /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(month);
}

export function activeCardMonth() {
    const dateMonth = String(state.currentDate || '').slice(0, 7);
    if (/^\d{4}-\d{2}-\d{2}$/.test(state.currentDate || '') && isCalendarMonth(dateMonth)) return dateMonth;
    if (isCalendarMonth(state.currentMonth)) return state.currentMonth;
    return isCalendarMonth(state.defaultMonth) ? state.defaultMonth : localToday().slice(0, 7);
}

export function shiftMonth(month, delta) {
    const [year, monthNumber] = month.split('-').map(Number);
    const total = year * 12 + monthNumber - 1 + delta;
    const targetYear = Math.floor(total / 12);
    if (targetYear < 1 || targetYear > 9999) return null;
    return `${String(targetYear).padStart(4, '0')}-${String(total % 12 + 1).padStart(2, '0')}`;
}

let cachedRecentPubCounts = null;
let cachedRecentPubCountsRaw = null;
function readRecentPubCounts() {
    const el = globalThis.document?.getElementById?.('recentPubCountsData');
    if (!el) return null;
    const raw = el.textContent || '{}';
    if (cachedRecentPubCounts && cachedRecentPubCountsRaw === raw) return cachedRecentPubCounts;
    try {
        cachedRecentPubCounts = JSON.parse(raw);
        cachedRecentPubCountsRaw = raw;
        return cachedRecentPubCounts;
    } catch (_) {
        return null;
    }
}

export function syncMonthControls() {
    const today = localToday();
    const month = state.currentMonth;
    const otherMonth = isCalendarMonth(month) && month !== today.slice(0, 7);
    if (dom.dailyDatePicker) {
        dom.dailyDatePicker.value = state.currentDate || (otherMonth ? `${month}-01` : today);
    }
    setSegmentedActive(dom.monthBtns, 'month', month);
}

/**
 * 在一组按钮中切换 active 状态（单选逻辑）
 */
export function setSegmentedActive(buttons, key, value) {
    buttons?.forEach(btn => btn.classList.toggle('active', btn.dataset[key] === value));
}

export function computeWindowBounds(windowDays, today = localToday()) {
    const days = Math.max(1, Number(windowDays) || 1);
    const end = /^\d{4}-\d{2}-\d{2}$/.test(today) ? today : localToday();
    const startObj = new Date(end + 'T00:00:00Z');
    startObj.setUTCDate(startObj.getUTCDate() - days + 1);
    const start = startObj.toISOString().slice(0, 10);
    const prevEndObj = new Date(start + 'T00:00:00Z');
    prevEndObj.setUTCDate(prevEndObj.getUTCDate() - 1);
    const prevEnd = prevEndObj.toISOString().slice(0, 10);
    const prevStartObj = new Date(prevEnd + 'T00:00:00Z');
    prevStartObj.setUTCDate(prevStartObj.getUTCDate() - days + 1);
    const prevStart = prevStartObj.toISOString().slice(0, 10);
    return { days, start, end, prevStart, prevEnd };
}

function windowMonthsFromIndex(start, end) {
    const minM = start.slice(0, 7);
    const maxM = end.slice(0, 7);
    if (Array.isArray(state.monthsIndex) && state.monthsIndex.length) {
        return state.monthsIndex
            .map(entry => entry.month)
            .filter(m => /^\d{4}-\d{2}$/.test(m) && m >= minM && m <= maxM);
    }
    return minM === maxM ? [minM] : [minM, maxM];
}

function countCachedWindowPapers(start, end) {
    const months = windowMonthsFromIndex(start, end);
    if (!months.every(m => Array.isArray(state.monthsCache?.[m]))) {
        return null;
    }
    const seen = new Set();
    let total = 0;
    for (const m of months) {
        for (const paper of state.monthsCache[m]) {
            const pub = String(paper.published || '');
            if (hasExactPublicationDay(paper) && pub >= start && pub <= end) {
                const pid = String(paper.id || `${pub}-${total}`);
                if (!seen.has(pid)) {
                    seen.add(pid);
                    total += 1;
                }
            }
        }
    }
    return total;
}

function countCachedSeenPapers(seenStart, seenEnd) {
    const minPub = shiftIsoDay(seenStart, -30);
    if (!minPub) return null;
    const minM = minPub.slice(0, 7);
    let months = [];
    if (Array.isArray(state.monthsIndex) && state.monthsIndex.length) {
        months = state.monthsIndex
            .map(entry => entry.month)
            .filter(m => /^\d{4}-\d{2}$/.test(m) && m >= minM);
    } else {
        months = Object.keys(state.monthsCache || {}).filter(m => /^\d{4}-\d{2}$/.test(m) && m >= minM);
        if (!months.length) return null;
    }
    if (!months.every(m => Array.isArray(state.monthsCache?.[m]))) {
        return null;
    }
    const seen = new Set();
    let total = 0;
    for (const m of months) {
        for (const paper of state.monthsCache[m]) {
            const fs = String(paper.first_seen || '');
            if (fs >= seenStart && fs <= seenEnd && isDailyIngestedPaper(paper)) {
                const pid = String(paper.id || `${fs}-${total}`);
                if (!seen.has(pid)) {
                    seen.add(pid);
                    total += 1;
                }
            }
        }
    }
    return total;
}

/**
 * 判断某个 summary action 卡片当前是否处于激活状态
 */
export function summaryActionIsActive(action) {
    if (action === 'today') {
        return state.currentDate !== ''
            || state.extraFilters?.window === '7'
            || Boolean(state.currentSeenDate)
            || state.extraFilters?.seen_window === '7';
    }
    if (action === 'month') return (state.monthExplicit && isCalendarMonth(state.currentMonth) && !state.currentDate && !state.currentSeenDate) || state.extraFilters?.window === '30';
    if (action === 'pdf') return state.currentPdf === 'available';
    if (action === 'published') return state.currentStatus === 'published';
    if (action === 'smart-cfd') return state.currentCategory === '流体力学 / 智能CFD';
    if (action === 'early-access') return state.currentSpecial === 'early-access';
    return false;
}

function hasNonWindowFilter() {
    const extra = state.extraFilters || {};
    return Boolean(
        state.searchTerm
        || state.currentCategory !== 'all'
        || state.currentStatus !== 'all'
        || state.currentPdf !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentSpecial
        || extra.tier || extra.source || extra.code || extra.saved || extra.unread || extra.kw
    );
}

/**
 * 动态更新左一卡片：默认展示「今日发表」，点击「近 7 天」展示近 7 天发表，点击「本期新抓获」展示本期新入库
 */
export function updateTodayCount() {
    const card = document.querySelector('.summary-action[data-summary-action="today"]');
    if (!card) return;
    const value = card.querySelector('.summary-value');
    const label = card.querySelector('.summary-label');
    const detail = card.querySelector('.summary-detail');
    value.dataset.todayCount ??= value.textContent;
    detail.dataset.week ??= detail.textContent;

    const today = localToday();
    const latestSeen = getLatestSeenDate();
    const seenCounts = readSeenCounts();
    const recentPubCounts = readRecentPubCounts();

    // 模式 1：按收录日查看（点击「本期新抓获」或 #seen= / #seen_window=7）
    if (state.extraFilters?.seen_window === '7') {
        const end = latestSeen;
        const start = shiftIsoDay(end, -6) || end;
        let precomputed = null;
        if (seenCounts) {
            precomputed = Object.entries(seenCounts).reduce(
                (acc, [d, cnt]) => (d >= start && d <= end ? acc + Number(cnt || 0) : acc),
                0
            );
        }
        const liveCount = countCachedSeenPapers(start, end);
        const baseCount = precomputed !== null ? precomputed : liveCount;
        const scopedReady = hasNonWindowFilter() && state.dataLoadStatus === 'ready' && Array.isArray(state.filteredPapers);
        label.textContent = '近 7 天新抓获';
        if (scopedReady) {
            value.textContent = String(state.filteredPapers.length);
            detail.textContent = baseCount !== null
                ? `${start.slice(5)} ~ ${end.slice(5)} | 窗口共 ${baseCount} 篇`
                : `${start.slice(5)} ~ ${end.slice(5)} | 当前筛选匹配`;
        } else {
            detail.textContent = `${start.slice(5)} ~ ${end.slice(5)} | 近 7 天新入库`;
            value.textContent = baseCount !== null
                ? String(baseCount)
                : (state.dataLoadStatus === 'failed' ? '—' : (state.dataLoadStatus === 'loading' ? '…' : '0'));
        }
        return;
    }

    if (state.currentSeenDate) {
        const target = state.currentSeenDate;
        const isLatest = target === latestSeen;
        let baseCount = null;
        if (seenCounts) {
            baseCount = Number(seenCounts[target] || 0);
        } else {
            baseCount = countCachedSeenPapers(target, target);
            if (baseCount === null && isLatest && card.dataset?.latestSeenCount !== undefined) {
                baseCount = Number(card.dataset.latestSeenCount);
            }
        }
        const scopedReady = hasNonWindowFilter() && state.dataLoadStatus === 'ready' && Array.isArray(state.filteredPapers);
        label.textContent = isLatest ? `本期新抓获（${target.slice(5)}）` : `当期新抓获（${target.slice(5)}）`;
        if (scopedReady) {
            value.textContent = String(state.filteredPapers.length);
            detail.textContent = baseCount !== null
                ? `${target} 新入库 | 本期共 ${baseCount} 篇`
                : `${target} 新入库 | 当前筛选匹配`;
        } else {
            detail.textContent = `${target} 新入库 | 跨日收录近 30 天文献`;
            value.textContent = baseCount !== null
                ? String(baseCount)
                : (state.dataLoadStatus === 'failed' ? '—' : (state.dataLoadStatus === 'loading' ? '…' : '0'));
        }
        return;
    }

    // 模式 2：点击「近 7 天」展示近 7 天发表数量
    if (state.extraFilters?.window === '7') {
        const { start, end } = computeWindowBounds(7, today);
        const liveCount = countCachedWindowPapers(start, end);
        let precomputedWin7 = null;
        if (liveCount === null && recentPubCounts && card.dataset?.buildToday && end <= card.dataset.buildToday) {
            precomputedWin7 = Object.entries(recentPubCounts).reduce(
                (acc, [d, cnt]) => (d >= start && d <= end ? acc + Number(cnt || 0) : acc),
                0
            );
        }
        const baseCount = liveCount !== null
            ? liveCount
            : (precomputedWin7 !== null
                ? precomputedWin7
                : (card.dataset?.buildToday === today && card.dataset?.win7Count !== undefined ? Number(card.dataset.win7Count) : null));
        const scopedReady = hasNonWindowFilter() && state.dataLoadStatus === 'ready' && state.loadedMonth === 'all' && Array.isArray(state.filteredPapers);
        label.textContent = '近 7 天发表';
        if (scopedReady) {
            value.textContent = String(state.filteredPapers.length);
            detail.textContent = baseCount !== null
                ? `${start.slice(5)} ~ ${end.slice(5)} | 窗口共 ${baseCount} 篇`
                : `${start.slice(5)} ~ ${end.slice(5)} | 当前筛选匹配`;
        } else {
            detail.textContent = `${start.slice(5)} ~ ${end.slice(5)} | 滚动 7 天发表`;
            if (baseCount !== null) {
                value.textContent = String(baseCount);
            } else if (state.dataLoadStatus === 'failed') {
                value.textContent = '—';
            } else {
                value.textContent = state.dataLoadStatus === 'loading' ? '…' : '0';
            }
        }
        return;
    }

    // 模式 3：默认「今日发表」或通过日历选择的特定发表日「当日发表」
    const pickerVal = dom.dailyDatePicker?.value || '';
    const date = state.currentDate || (/^\d{4}-\d{2}-\d{2}$/.test(pickerVal) ? pickerVal : today);
    const month = date.slice(0, 7);
    const rows = state.monthsCache[month];
    const entry = state.monthsIndex?.find(item => item.month === month);
    const isToday = !state.currentDate && date === today;
    label.textContent = isToday ? '今日发表' : '当日发表';
    detail.textContent = isToday
        ? detail.dataset.week
        : `${date} | 所属 ${month} 共 ${entry?.count ?? rows?.length ?? 0} 篇`;
    if (rows) {
        value.textContent = String(rows.filter(paper => hasExactPublicationDay(paper) && paper.published === date).length);
    } else if (recentPubCounts && card.dataset?.buildToday && date <= card.dataset.buildToday) {
        value.textContent = String(Number(recentPubCounts[date] || 0));
    } else if (isToday) {
        value.textContent = value.dataset.todayCount;
    } else if (state.failedMonths.includes(month) || state.dataLoadStatus === 'failed') {
        value.textContent = '—';
    } else {
        value.textContent = state.dataLoadStatus === 'loading' ? '…' : '0';
    }
}

export function updateMonthCard() {
    const month = activeCardMonth();
    if (dom.monthlyPicker) dom.monthlyPicker.value = month;
    const card = document.querySelector('.summary-action[data-summary-action="month"]');
    if (!card || !state.monthsIndex) return;
    if (state.extraFilters?.window === '30') {
        const today = localToday();
        const { start, end, prevStart, prevEnd } = computeWindowBounds(30, today);
        const liveCount = countCachedWindowPapers(start, end);
        const fallbackCount = card.dataset?.buildToday === today && card.dataset?.win30Count !== undefined
            ? Number(card.dataset.win30Count) : null;
        const count = liveCount ?? fallbackCount;
        const livePrev = countCachedWindowPapers(prevStart, prevEnd);
        const fallbackPrev = card.dataset?.buildToday === today && card.dataset?.prevWin30Count !== undefined
            ? Number(card.dataset.prevWin30Count) : null;
        const prevCount = livePrev ?? fallbackPrev;

        const scopedReady = hasNonWindowFilter() && state.dataLoadStatus === 'ready' && state.loadedMonth === 'all' && Array.isArray(state.filteredPapers);
        const displayCount = scopedReady ? state.filteredPapers.length : count;

        card.querySelector('.summary-label').textContent = '近 30 天新增';
        card.querySelector('.summary-detail').textContent = scopedReady && count !== null
            ? `${start.slice(5)} ~ ${end.slice(5)} | 窗口共 ${count} 篇`
            : `${start.slice(5)} ~ ${end.slice(5)} | 跨月滚动 30 天`;
        card.querySelector('.summary-value').textContent = displayCount !== null
            ? String(displayCount) : (state.dataLoadStatus === 'loading' ? '…' : '0');
        if (count !== null && prevCount !== null) {
            const delta = count - prevCount;
            card.querySelector('.summary-compare').textContent = delta
                ? `较前 30 天 ${delta > 0 ? '+' : '−'}${Math.abs(delta)} 篇` : '较前 30 天持平';
            const pct = Math.max(8, Math.min(100, Math.round((count * 100) / Math.max(count, prevCount, 1))));
            card.querySelector('.summary-spark > span').style.width = `${pct}%`;
        } else {
            card.querySelector('.summary-compare').textContent = '跨月按发表日排序';
            card.querySelector('.summary-spark > span').style.width = count !== null ? `${Math.min(count, 100)}%` : '50%';
        }
        return;
    }
    const countFor = key => state.monthsIndex.find(entry => entry.month === key)?.count
        ?? state.monthsCache[key]?.length ?? 0;
    const count = countFor(month);
    const previousCount = countFor(shiftMonth(month, -1));
    const delta = count - previousCount;
    card.querySelector('.summary-value').textContent = count;
    card.querySelector('.summary-label').textContent =
        month === localToday().slice(0, 7) ? '本月新增' : '当月新增';
    card.querySelector('.summary-detail').textContent = `${month} | 上月 ${previousCount} 篇`;
    card.querySelector('.summary-compare').textContent = delta
        ? `较上月 ${delta > 0 ? '+' : '−'}${Math.abs(delta)} 篇` : '较上月持平';
    card.querySelector('.summary-spark > span').style.width = `${Math.min(count, 100)}%`;
}

let cachedQualityCombos = null;
function readQualityCombos() {
    if (cachedQualityCombos) return cachedQualityCombos;
    const el = globalThis.document?.getElementById?.('qualityCombosData');
    if (!el) return null;
    try {
        cachedQualityCombos = JSON.parse(el.textContent || '{}');
        return cachedQualityCombos;
    } catch (_) {
        return null;
    }
}

/**
 * 更新智能 CFD 方向雷达卡片右上角计数与副标题联动（杜绝未完成加载时的部分计数跳变）
 */
export function updateRadarCard() {
    const countEl = globalThis.document?.getElementById?.('radarCountValue');
    const detailEl = globalThis.document?.getElementById?.('radarSubDetail');
    const sparkBar = globalThis.document?.querySelector?.('#radarSpark > span');
    if (!countEl || !detailEl) return;

    const defaultCount = Number(countEl.dataset.defaultCount || countEl.textContent || 0);
    const defaultDetail = detailEl.dataset.defaultDetail || detailEl.textContent || '';
    const defaultRate = Number(sparkBar?.dataset?.defaultRate || 0);

    const extra = state.extraFilters || {};
    const hasScopedConstraint = Boolean(
        (state.monthExplicit && state.currentMonth !== 'all')
        || state.currentDate
        || state.currentSeenDate
        || state.searchTerm
        || state.currentStatus !== 'all'
        || state.currentPdf !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentSpecial
        || extra.tier || extra.source || extra.code || extra.window || extra.seen_window || extra.saved || extra.unread || extra.kw
    );
    const canUseScoped = hasScopedConstraint && state.dataLoadStatus === 'ready';

    let activeChip = null;
    globalThis.document?.querySelectorAll?.('[data-quick-cat]')?.forEach(btn => {
        if (state.currentCategory === btn.dataset.quickCat) activeChip = btn;
    });

    if (activeChip) {
        const archiveCount = Number(activeChip.dataset.catCount || 0);
        const readyFrontierOrScoped = state.dataLoadStatus === 'ready' && (
            state.loadedMonth === 'frontier' || canUseScoped
        );
        const shownCount = readyFrontierOrScoped ? state.filteredPapers.length : archiveCount;
        const shortName = activeChip.dataset.catShort || activeChip.textContent || state.currentCategory;
        countEl.textContent = String(shownCount);
        detailEl.textContent = canUseScoped && archiveCount > 0
            ? `聚焦：${shortName} | 全库 ${archiveCount} 篇`
            : `聚焦：${shortName} | 全库共 ${archiveCount} 篇`;
        if (sparkBar) {
            const pct = defaultCount > 0 ? Math.max(6, Math.min(100, Math.round((shownCount * 100) / defaultCount))) : 0;
            sparkBar.style.width = `${pct}%`;
        }
        return;
    }

    if (state.currentCategory === '流体力学 / 智能CFD') {
        const isSingleMonthScope = state.currentMonth !== 'all' || hasScopedConstraint;
        const readyScoped = state.dataLoadStatus === 'ready' && (isSingleMonthScope || state.loadedMonth === 'all');
        const shownCount = readyScoped ? state.filteredPapers.length : defaultCount;
        countEl.textContent = String(shownCount);
        const scopeName = state.currentSeenDate
            ? `收录 ${state.currentSeenDate}`
            : (extra.seen_window
                ? `近 ${extra.seen_window} 天收录`
                : (state.currentDate
                    ? state.currentDate
                    : (extra.window ? `近 ${extra.window} 天` : (state.currentMonth && state.currentMonth !== 'all' ? state.currentMonth : '当前范围'))));
        detailEl.textContent = readyScoped
            ? `${scopeName}匹配 | 全库 ${defaultCount} 篇`
            : defaultDetail;
        if (sparkBar) {
            const pct = defaultCount > 0 ? Math.max(6, Math.min(100, Math.round((shownCount * 100) / defaultCount))) : defaultRate;
            sparkBar.style.width = `${pct}%`;
        }
        return;
    }

    countEl.textContent = String(defaultCount);
    detailEl.textContent = defaultDetail;
    if (sparkBar) sparkBar.style.width = `${defaultRate}%`;
}

export function getActiveQualityScope() {
    const extra = state.extraFilters || {};
    const bPdf = state.currentPdf === 'available' ? 1 : 0;
    const bPub = state.currentStatus === 'published' ? 1 : 0;
    const bEa = state.currentSpecial === 'early-access' ? 1 : 0;
    const bCode = extra.code ? 1 : 0;
    const mask = `${bPdf}${bPub}${bEa}${bCode}`;
    if (mask === '0000') return null;
    const combos = readQualityCombos();
    const archiveCount = (combos && Object.prototype.hasOwnProperty.call(combos, mask))
        ? Number(combos[mask])
        : null;
    const names = [];
    if (bPdf) names.push('有 PDF');
    if (bPub) names.push('已发表');
    if (bEa) names.push('预出版');
    if (bCode) names.push('开源代码');
    return { mask, archiveCount, label: names.join(' + ') };
}

/**
 * 更新卡片 4（全文与出版质量）右上角动态计数与副标题联动（基于预计算 16 组合全库交集，零部分加载误差）
 */
export function updateQualityCard() {
    const countEl = globalThis.document?.getElementById?.('qualityCountValue');
    if (!countEl) return;
    const detailEl = globalThis.document?.getElementById?.('qualitySubDetail');
    const defaultCount = Number(countEl.dataset.defaultCount || countEl.textContent || 0);
    const defaultDetail = detailEl?.dataset?.defaultDetail || detailEl?.textContent || '';

    const extra = state.extraFilters || {};
    const qScope = getActiveQualityScope();
    if (!qScope) {
        countEl.textContent = String(defaultCount);
        if (detailEl) detailEl.textContent = defaultDetail;
        return;
    }

    const archiveComboCount = qScope.archiveCount !== null ? qScope.archiveCount : defaultCount;

    const hasExternalScope = Boolean(
        (state.monthExplicit && state.currentMonth !== 'all')
        || state.currentDate
        || state.currentSeenDate
        || state.searchTerm
        || state.currentCategory !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentPdf === 'missing'
        || (state.currentStatus !== 'all' && state.currentStatus !== 'published')
        || extra.tier || extra.source || extra.window || extra.seen_window || extra.saved || extra.unread || extra.kw
    );
    const canUseScoped = hasExternalScope && state.dataLoadStatus === 'ready';
    const shownCount = canUseScoped ? state.filteredPapers.length : archiveComboCount;

    countEl.textContent = String(shownCount);
    if (detailEl) {
        if (canUseScoped) {
            detailEl.textContent = `已选：${qScope.label} | 当前 ${shownCount} 篇 / 全库 ${archiveComboCount} 篇`;
        } else if (state.dataLoadStatus === 'ready' && state.currentMonth !== 'all') {
            detailEl.textContent = `本月 ${state.filteredPapers.length} 篇 | 全库共 ${archiveComboCount} 篇`;
        } else {
            detailEl.textContent = `已选：${qScope.label} | 全库共 ${archiveComboCount} 篇`;
        }
    }
}

/**
 * 更新所有 summary action 卡片及四大 Bento 卡片顶部中央「再次点击恢复默认」徽章状态
 */
export function updateSummaryActionStates() {
    if (dom.summaryActions) {
        dom.summaryActions.forEach(card => {
            const action = card.dataset.summaryAction;
            const active = summaryActionIsActive(action);
            card.classList.toggle('active', active);
            card.querySelector?.('button.today-filter, button.month-filter')?.setAttribute('aria-pressed', String(active));
            if (card.tagName === 'BUTTON') card.setAttribute('aria-pressed', String(active));
        });
    }

    const today = localToday();
    const yesterday = shiftIsoDay(today, -1);
    const latestSeen = getLatestSeenDate();
    const prevSeen = getPrevSeenDate();
    const extra = state.extraFilters || {};

    document.querySelectorAll('[data-quick-day]').forEach(btn => {
        const mode = btn.dataset.quickDay;
        btn.classList.toggle('active', mode === 'today' ? state.currentDate === today : state.currentDate === yesterday);
    });
    document.querySelectorAll('[data-quick-seen]').forEach(btn => {
        const mode = btn.dataset.quickSeen;
        btn.classList.toggle('active', mode === 'prev' ? state.currentSeenDate === prevSeen : state.currentSeenDate === latestSeen);
    });
    document.querySelectorAll('[data-quick-seen-window]').forEach(btn => {
        const isActive = btn.dataset.quickSeenWindow === extra.seen_window;
        btn.classList.toggle('active', isActive);
        btn.setAttribute?.('aria-pressed', String(isActive));
    });
    document.querySelectorAll('[data-quick-month]').forEach(btn => {
        const mode = btn.dataset.quickMonth;
        const homeMonth = isCalendarMonth(state.defaultMonth) ? state.defaultMonth : today.slice(0, 7);
        const isCurr = mode === 'current' && state.monthExplicit && !state.currentDate && !state.currentSeenDate && !extra.window && !extra.seen_window && state.currentMonth === homeMonth;
        const isAll = mode === 'all' && state.monthExplicit && !state.currentDate && !state.currentSeenDate && !extra.window && !extra.seen_window && state.currentMonth === 'all';
        btn.classList.toggle('active', isCurr || isAll);
    });

    let anyRadarChipActive = false;
    document.querySelectorAll('[data-quick-cat]').forEach(btn => {
        if (state.currentCategory === btn.dataset.quickCat) anyRadarChipActive = true;
    });

    const bentoStates = {
        day: Boolean(state.currentDate) || extra.window === '7' || Boolean(state.currentSeenDate) || extra.seen_window === '7',
        month: (state.monthExplicit && !state.currentDate && !state.currentSeenDate) || extra.window === '30',
        radar: state.currentCategory === '流体力学 / 智能CFD' || anyRadarChipActive,
        quality: state.currentPdf === 'available' || state.currentStatus === 'published'
            || state.currentSpecial === 'early-access' || Boolean(extra.code),
    };

    document.querySelectorAll('[data-bento-card]').forEach(card => {
        const key = card.dataset.bentoCard;
        const active = Boolean(bentoStates[key]);
        card.classList.toggle('has-active-filter', active);
        const badge = card.querySelector?.('.card-reset-badge');
        if (badge) badge.hidden = !active;
    });
}
