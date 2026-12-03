/**
 * 仪表盘辅助函数 — 日期选择器同步、Summary 卡片状态管理
 */

import { state, dom } from './state.js?v=0bf209efcc6f';
import { localToday } from './utils.js?v=0bf209efcc6f';

/** Set the publication-day filter. Clearing it restores the all-month scope. */
export function navigateToDate(dateStr) {
    state.currentDate = dateStr;
    state.currentMonth = dateStr ? dateStr.slice(0, 7) : 'all';
    state.monthCardActive = false;
    if (dom.dailyDatePicker) dom.dailyDatePicker.value = dateStr;
    setSegmentedActive(dom.monthBtns, 'month', state.currentMonth);
}

/**
 * 在一组按钮中切换 active 状态（单选逻辑）
 */
export function setSegmentedActive(buttons, key, value) {
    buttons.forEach(btn => btn.classList.toggle('active', btn.dataset[key] === value));
}

/**
 * 判断某个 summary action 卡片当前是否处于激活状态
 */
export function summaryActionIsActive(action) {
    if (action === 'today') return state.currentDate !== '';
    if (action === 'month') return state.monthCardActive;
    if (action === 'pdf') return state.currentPdf === 'available';
    if (action === 'published') return state.currentStatus === 'published';
    if (action === 'smart-cfd') return state.currentCategory === '流体力学 / 智能CFD';
    if (action === 'early-access') return state.currentSpecial === 'early-access';
    return false;
}

/**
 * 动态更新今日新增计数 — 基于论文数据的本地日期
 */
export function updateTodayCount(allPapersData) {

    const today = state.currentDate || localToday();
    const count = allPapersData.filter(p => p.published === today).length;
    const card = document.querySelector('.summary-action[data-summary-action="today"] .summary-value');
    if (card) {
        card.dataset.todayCount ??= card.textContent;
        const coversToday = state.currentMonth === 'all' || state.currentMonth === localToday().slice(0, 7);
        if (state.currentDate || coversToday) {
            card.textContent = state.dataLoadStatus === 'loading' || state.dataLoadStatus === 'failed'
                ? '—' : count;
        } else {
            card.textContent = card.dataset.todayCount;
        }
    }
}

/**
 * 切换「今日新增」卡片的标签：激活时显示「当日新增」，取消时恢复
 */
export function syncTodayCardLabel() {
    const card = document.querySelector('.summary-action[data-summary-action="today"]');
    const labelEl = card?.querySelector('.summary-label');
    if (!labelEl) return;
    if (state.currentDate !== '') {
        labelEl.textContent = '当日新增';
    } else {
        labelEl.textContent = '今日新增';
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
