/**
 * 仪表盘辅助函数 — 日期选择器同步、Summary 卡片状态管理
 */

import { state, dom } from './state.js?v=cc72db108077';
import { localToday } from './utils.js?v=cc72db108077';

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

    const date = state.currentDate || localToday();
    const month = date.slice(0, 7);
    const rows = state.monthsCache[month];
    const entry = state.monthsIndex?.find(item => item.month === month);
    label.textContent = state.currentDate ? '当日新增' : '今日新增';
    detail.textContent = state.currentDate
        ? `所属月份 ${month} 共 ${entry?.count ?? rows?.length ?? 0} 篇`
        : detail.dataset.week;
    if (rows) {
        value.textContent = rows.filter(paper => paper.published === date).length;
    } else if (!state.currentDate) {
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

/**
 * 更新所有 summary action 卡片的激活状态样式
 */
export function updateSummaryActionStates() {
    if (!dom.summaryActions) return;
    dom.summaryActions.forEach(card => {
        const action = card.dataset.summaryAction;
        const active = summaryActionIsActive(action);
        card.classList.toggle('active', active);
        card.querySelector('button.today-filter, button.month-filter')?.setAttribute('aria-pressed', String(active));
        if (card.tagName === 'BUTTON') card.setAttribute('aria-pressed', String(active));
    });
}
