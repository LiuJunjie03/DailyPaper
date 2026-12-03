/**
 * 仪表盘辅助函数 — 日期选择器同步、Summary 卡片状态管理
 */

import { state, dom } from './state.js?v=fe268fde797c';
import { localToday } from './utils.js?v=fe268fde797c';

/** Set the publication-day filter. Clearing it restores the all-month scope. */
export function navigateToDate(dateStr) {
    state.currentDate = dateStr;
    state.currentMonth = dateStr ? dateStr.slice(0, 7) : state.defaultMonth;
    state.monthExplicit = false;
    syncMonthControls();
}

export function syncMonthControls() {
    const today = localToday();
    const month = state.currentMonth;
    const historical = /^\d{4}-\d{2}$/.test(month) && month < today.slice(0, 7);
    if (dom.dailyDatePicker) {
        dom.dailyDatePicker.value = state.currentDate || (historical ? `${month}-01` : today);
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
    if (action === 'month') return state.monthExplicit && state.currentMonth === localToday().slice(0, 7) && !state.currentDate;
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

/**
 * 更新所有 summary action 卡片的激活状态样式
 */
export function updateSummaryActionStates() {
    if (!dom.summaryActions) return;
    dom.summaryActions.forEach(card => {
        const action = card.dataset.summaryAction;
        const active = summaryActionIsActive(action);
        card.classList.toggle('active', active);
        card.querySelector('button.today-filter')?.setAttribute('aria-pressed', String(active));
        if (card.tagName === 'BUTTON') card.setAttribute('aria-pressed', String(active));
    });
}
