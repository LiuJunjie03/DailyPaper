/**
 * 仪表盘辅助函数 — 日期选择器同步、Summary 卡片状态管理
 */

import { state, dom } from './state.js?v=64bd3b0a21d0';
import { localToday } from './utils.js?v=64bd3b0a21d0';

/** Set the publication-day filter. Clearing it restores the all-month scope. */
export function navigateToDate(dateStr) {
    state.currentDate = dateStr;
    state.currentMonth = dateStr ? dateStr.slice(0, 7) : state.defaultMonth;
    state.monthExplicit = false;
    syncMonthControls();
}

export function isCalendarMonth(month) {
    return /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(month);
}

export function activeCardMonth() {
    const dateMonth = state.currentDate.slice(0, 7);
    if (/^\d{4}-\d{2}-\d{2}$/.test(state.currentDate) && isCalendarMonth(dateMonth)) return dateMonth;
    return isCalendarMonth(state.currentMonth) ? state.currentMonth : localToday().slice(0, 7);
}

export function shiftMonth(month, delta) {
    const [year, monthNumber] = month.split('-').map(Number);
    const total = year * 12 + monthNumber - 1 + delta;
    const targetYear = Math.floor(total / 12);
    if (targetYear < 1 || targetYear > 9999) return null;
    return `${String(targetYear).padStart(4, '0')}-${String(total % 12 + 1).padStart(2, '0')}`;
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

/**
 * 判断某个 summary action 卡片当前是否处于激活状态
 */
export function summaryActionIsActive(action) {
    if (action === 'today') return state.currentDate !== '';
    if (action === 'month') return state.monthExplicit && isCalendarMonth(state.currentMonth) && !state.currentDate;
    if (action === 'pdf') return state.currentPdf === 'available';
    if (action === 'published') return state.currentStatus === 'published';
    if (action === 'smart-cfd') return state.currentCategory === '流体力学 / 智能CFD';
    if (action === 'early-access') return state.currentSpecial === 'early-access';
    return false;
}

/**
 * 动态更新今日新增计数 — 基于论文数据的本地日期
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
    const pickerVal = dom.dailyDatePicker?.value || '';
    const date = state.currentDate || (/^\d{4}-\d{2}-\d{2}$/.test(pickerVal) ? pickerVal : today);
    const month = date.slice(0, 7);
    const rows = state.monthsCache[month];
    const entry = state.monthsIndex?.find(item => item.month === month);
    const isToday = !state.currentDate && date === today;
    label.textContent = isToday ? '今日新增' : '当日新增';
    detail.textContent = isToday
        ? detail.dataset.week
        : `${date} · 所属 ${month} 共 ${entry?.count ?? rows?.length ?? 0} 篇`;
    if (rows) {
        value.textContent = rows.filter(paper => paper.published === date).length;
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
    const countFor = key => state.monthsIndex.find(entry => entry.month === key)?.count
        ?? state.monthsCache[key]?.length ?? 0;
    const count = countFor(month);
    const previousCount = countFor(shiftMonth(month, -1));
    const delta = count - previousCount;
    card.querySelector('.summary-value').textContent = count;
    card.querySelector('.summary-label').textContent =
        month === localToday().slice(0, 7) ? '本月新增' : '当月新增';
    card.querySelector('.summary-detail').textContent = `${month} · 上月 ${previousCount} 篇`;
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
        || state.searchTerm
        || state.currentStatus !== 'all'
        || state.currentPdf !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentSpecial
        || extra.tier || extra.source || extra.code || extra.window || extra.saved || extra.unread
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
            ? `当前聚焦：${shortName} · 当前范围 ${shownCount} 篇（全库 ${archiveCount} 篇）`
            : `当前聚焦：${shortName} · 全库共 ${archiveCount} 篇`;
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
        const scopeName = state.currentDate
            ? state.currentDate
            : (state.currentMonth && state.currentMonth !== 'all' ? state.currentMonth : '当前范围');
        detailEl.textContent = readyScoped
            ? `${scopeName} 智能 CFD ${shownCount} 篇（全库 ${defaultCount} 篇）`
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
    const bPdf = state.currentPdf === 'available' ? 1 : 0;
    const bPub = state.currentStatus === 'published' ? 1 : 0;
    const bEa = state.currentSpecial === 'early-access' ? 1 : 0;
    const bCode = extra.code ? 1 : 0;
    const mask = `${bPdf}${bPub}${bEa}${bCode}`;

    if (mask === '0000') {
        countEl.textContent = String(defaultCount);
        if (detailEl) detailEl.textContent = defaultDetail;
        return;
    }

    const combos = readQualityCombos();
    const archiveComboCount = (combos && Object.prototype.hasOwnProperty.call(combos, mask))
        ? Number(combos[mask])
        : defaultCount;

    const names = [];
    if (bPdf) names.push('有 PDF');
    if (bPub) names.push('已发表');
    if (bEa) names.push('预出版');
    if (bCode) names.push('开源代码');

    const hasExternalScope = Boolean(
        (state.monthExplicit && state.currentMonth !== 'all')
        || state.currentDate
        || state.searchTerm
        || state.currentCategory !== 'all'
        || state.currentLanguage !== 'all'
        || state.currentPdf === 'missing'
        || state.currentStatus === 'preprint'
        || extra.tier || extra.source || extra.window || extra.saved || extra.unread
    );
    const canUseScoped = hasExternalScope && state.dataLoadStatus === 'ready';
    const shownCount = canUseScoped ? state.filteredPapers.length : archiveComboCount;

    countEl.textContent = String(shownCount);
    if (detailEl) {
        detailEl.textContent = canUseScoped
            ? `已选：${names.join(' + ')} · 当前 ${shownCount} 篇（全库 ${archiveComboCount} 篇）`
            : `已选：${names.join(' + ')} · 全库共 ${archiveComboCount} 篇`;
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
    const yd = new Date(today + 'T00:00:00Z');
    yd.setUTCDate(yd.getUTCDate() - 1);
    const yesterday = yd.toISOString().slice(0, 10);
    const extra = state.extraFilters || {};

    document.querySelectorAll('[data-quick-day]').forEach(btn => {
        const mode = btn.dataset.quickDay;
        btn.classList.toggle('active', mode === 'today' ? state.currentDate === today : state.currentDate === yesterday);
    });
    document.querySelectorAll('[data-quick-month]').forEach(btn => {
        const mode = btn.dataset.quickMonth;
        const isCurr = mode === 'current' && state.monthExplicit && !state.currentDate && !extra.window && state.currentMonth === today.slice(0, 7);
        const isAll = mode === 'all' && state.monthExplicit && !state.currentDate && !extra.window && state.currentMonth === 'all';
        btn.classList.toggle('active', isCurr || isAll);
    });

    let anyRadarChipActive = false;
    document.querySelectorAll('[data-quick-cat]').forEach(btn => {
        if (state.currentCategory === btn.dataset.quickCat) anyRadarChipActive = true;
    });

    const bentoStates = {
        day: Boolean(state.currentDate) || extra.window === '7',
        month: (state.monthExplicit && !state.currentDate) || extra.window === '30',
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
