/**
 * Hero 区「每日模型与方程图鉴」
 * - 按北京时间 (UTC+8) 轮次随机排列轮换，走完一轮才重复
 * - 支持本地「换一组」与「回到今日」（不写存储，刷新归位）
 * - 点击展开下方详情面板，支持一键在本站检索相关论文 + 时间线全部图鉴
 */

import { escapeHTML, escapeAttribute } from './utils.js?v=083ce5ed724a';
import { renderLatexToElement } from './math.js?v=083ce5ed724a';

const POOL_SALTS = {
    flow: 0x13579BDF,
    model: 0x2468ACE1,
    equation: 0x5A5A3C3C,
};

const POOL_LABELS = {
    flow: '经典流动',
    model: '神经网络与数据驱动',
    equation: '核心控制与离散方程',
};

const SHORT_POOL_LABELS = {
    flow: '经典流动',
    model: '网络模型',
    equation: '方程',
};

export function beijingToday() {
    try {
        const fmt = new Intl.DateTimeFormat('en-CA', {
            timeZone: 'Asia/Shanghai',
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
        });
        const formatted = fmt.format(new Date());
        if (/^\d{4}-\d{2}-\d{2}$/.test(formatted)) return formatted;
    } catch (_) {}
    const bjMs = Date.now() + 8 * 3600 * 1000;
    return new Date(bjMs).toISOString().slice(0, 10);
}

export function daysSinceEpoch(dateStr) {
    const clean = /^\d{4}-\d{2}-\d{2}$/.test(String(dateStr || '')) ? String(dateStr) : '2026-01-01';
    const [y, m, d] = clean.split('-').map(Number);
    const targetUtc = Date.UTC(y, m - 1, d);
    const epochUtc = Date.UTC(2026, 0, 1);
    return Math.floor((targetUtc - epochUtc) / 86400000);
}

export function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
        a = (a + 0x6D2B79F5) >>> 0;
        let t = Math.imul(a ^ (a >>> 15), 1 | a);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) >>> 0;
        t = (t ^ (t >>> 14)) >>> 0;
        return t / 4294967296;
    };
}

export function seededShuffle(items, seed) {
    const arr = Array.from(items || []);
    const rand = mulberry32(seed >>> 0);
    for (let i = arr.length - 1; i > 0; i -= 1) {
        const j = Math.floor(rand() * (i + 1));
        const tmp = arr[i];
        arr[i] = arr[j];
        arr[j] = tmp;
    }
    return arr;
}

function pickFromPool(poolItems, salt, effectiveDay) {
    if (!poolItems.length) return null;
    const n = poolItems.length;
    const cycle = Math.floor(effectiveDay / n);
    const pos = ((effectiveDay % n) + n) % n;
    const cycleSeed = ((salt >>> 0) + Math.imul(cycle, 2654435761)) >>> 0;
    const arr = seededShuffle(poolItems, cycleSeed);
    if (n > 1 && cycle !== 0) {
        const prevSeed = ((salt >>> 0) + Math.imul(cycle - 1, 2654435761)) >>> 0;
        const prevLast = seededShuffle(poolItems, prevSeed)[n - 1];
        if (prevLast && arr[0]?.id === prevLast.id) {
            const tmp = arr[0];
            arr[0] = arr[1];
            arr[1] = tmp;
        }
    }
    return arr[pos];
}

export function pickDailyGalleryTrio(items, dateStr = beijingToday(), offset = 0) {
    const all = Array.isArray(items) ? items : [];
    const effectiveDay = daysSinceEpoch(dateStr) + (Number(offset) || 0);
    const flows = all.filter(it => it.pool === 'flow');
    const models = all.filter(it => it.pool === 'model');
    const equations = all.filter(it => it.pool === 'equation');
    return {
        dateStr,
        offset: Number(offset) || 0,
        flow: pickFromPool(flows, POOL_SALTS.flow, effectiveDay),
        model: pickFromPool(models, POOL_SALTS.model, effectiveDay),
        equation: pickFromPool(equations, POOL_SALTS.equation, effectiveDay),
    };
}

export function shortOriginLabel(origin) {
    const raw = String(origin || '').replace(/\([^)]*\)/g, '').trim();
    if (!raw) return '';
    const parts = raw.split(/\s*(?:,|&)\s*/).map(s => s.trim()).filter(Boolean);
    const surnameOf = name => {
        let cleaned = name.replace(/^Lord\s+/i, '').trim();
        if (parts.length >= 2) {
            cleaned = cleaned.replace(/^(?:.*\s+)?(?:von|van|de|d')\s*/i, '');
        }
        const m = cleaned.match(/((?:von|van|de|d')\s*\S+|\S+)$/i);
        return m ? m[1] : cleaned;
    };
    if (parts.length === 1) return surnameOf(parts[0]);
    if (parts.length === 2) return `${surnameOf(parts[0])} & ${surnameOf(parts[1])}`;
    return `${surnameOf(parts[0])} et al.`;
}

let closeCallbacks = {
    closeModal: () => false,
    closeDrawer: () => false,
};

export function closeGalleryOverlaysOnEscape() {
    if (closeCallbacks.closeModal()) return true;
    if (closeCallbacks.closeDrawer()) return true;
    return false;
}

export function initHeroGallery({ onSearchSite } = {}) {
    const doc = globalThis.document;
    if (!doc?.getElementById) return null;

    const dataEl = doc.getElementById('heroGalleryData');
    if (!dataEl?.textContent) return null;

    let items = [];
    try {
        items = JSON.parse(dataEl.textContent);
    } catch (_) {
        return null;
    }
    if (!Array.isArray(items) || !items.length) return null;

    const svgCache = new Map();
    const inlineSvgEl = doc.getElementById('heroGalleryInlineSvgs');
    if (inlineSvgEl?.textContent) {
        try {
            const parsed = JSON.parse(inlineSvgEl.textContent);
            for (const [k, v] of Object.entries(parsed || {})) {
                if (typeof v === 'string' && v.trim().startsWith('<svg')) {
                    svgCache.set(k, v);
                }
            }
        } catch (_) {}
    }

    const flowCard = doc.getElementById('heroFlowCard');
    const modelCard = doc.getElementById('heroModelCard');
    const eqBar = doc.getElementById('heroEquationBar');
    const flowSvgWrap = doc.getElementById('heroFlowSvgWrap');
    const modelSvgWrap = doc.getElementById('heroModelSvgWrap');
    const flowCaption = doc.getElementById('heroFlowCaption');
    const modelCaption = doc.getElementById('heroModelCaption');
    const eqLatexEl = doc.getElementById('heroEqLatex');
    const eqCaptionEl = doc.getElementById('heroEqCaption');

    const mobileFlowChip = doc.getElementById('heroMobileFlowChip');
    const mobileModelChip = doc.getElementById('heroMobileModelChip');
    const mobileEqChip = doc.getElementById('heroMobileEqChip');

    const shuffleBtn = doc.getElementById('galleryShuffleBtn');
    const resetTodayBtn = doc.getElementById('galleryResetTodayBtn');
    const openAllBtn = doc.getElementById('galleryOpenAllBtn');

    const drawer = doc.getElementById('heroGalleryDrawer');
    const drawerBody = doc.getElementById('heroGalleryDrawerBody');
    const timelineModal = doc.getElementById('galleryTimelineModal');
    const timelineGrid = doc.getElementById('galleryTimelineGrid');
    const timelineTabs = doc.getElementById('galleryTimelineTabs');
    const closeTimelineBtn = doc.getElementById('closeGalleryTimeline');

    let localOffset = 0;
    let currentTrio = pickDailyGalleryTrio(items, beijingToday(), 0);
    let activeDrawerItemId = '';
    let activeTimelineFilter = 'all';
    let lastModalTrigger = null;
    let fullGalleryPromise = null;
    let triedFullGallery = false;
    const hasDetails = it => [it?.source, it?.purpose, it?.significance, it?.latex_html, it?.reference?.text]
        .every(value => typeof value === 'string' && value.trim());
    let fullGalleryLoaded = items.every(hasDetails);

    async function fetchGalleryAsset(url, format, cache = 'default') {
        const controller = new AbortController();
        let timer;
        try {
            // Bound both response headers and body, even if a stalled reader ignores abort.
            return await Promise.race([
                globalThis.fetch(url, { signal: controller.signal, cache })
                    .then(res => res.ok ? res[format]() : null),
                new Promise(resolve => {
                    timer = setTimeout(() => {
                        controller.abort();
                        resolve(null);
                    }, 15000);
                }),
            ]);
        } catch (_) {
            return null;
        } finally {
            clearTimeout(timer);
        }
    }

    async function ensureFullGalleryItems() {
        if (fullGalleryLoaded) return items;
        if (fullGalleryPromise) return fullGalleryPromise;
        if (typeof globalThis.fetch !== 'function') return items;
        const ver = globalThis.window?.GALLERY_VERSION || globalThis.window?.DATA_VERSION || '2';
        const cache = triedFullGallery ? 'reload' : 'default';
        triedFullGallery = true;
        fullGalleryPromise = fetchGalleryAsset(`data/gallery-full.json?v=${encodeURIComponent(ver)}`, 'json', cache)
            .then(fullList => {
                // Validate the entire pack before mutating any already-visible entry.
                if (!Array.isArray(fullList) || fullList.length !== items.length) return items;
                const byId = new Map(fullList.map(it => [it?.id, it]));
                if (!items.every(it => byId.get(it.id)?.pool === it.pool && hasDetails(byId.get(it.id)))) return items;
                for (const item of items) {
                    const rich = byId.get(item.id);
                    if (typeof rich.svg_markup === 'string' && rich.svg_markup.trim().startsWith('<svg')) {
                        svgCache.set(rich.id, rich.svg_markup);
                    }
                    Object.assign(item, rich);
                }
                fullGalleryLoaded = true;
                // A retry from the drawer or timeline also repairs an empty hero preview.
                if (cache === 'reload') renderHeroTrio();
                return items;
            })
            .finally(() => { fullGalleryPromise = null; });
        return fullGalleryPromise;
    }

    function fitHeroEquationScale() {
        if (!eqLatexEl || !eqLatexEl.clientWidth) return;
        const inner = eqLatexEl.querySelector?.('.hero-eq-scale-inner');
        if (!inner?.style) return;
        inner.style.transform = '';
        inner.style.transformOrigin = '';
        const availW = eqLatexEl.clientWidth - 6;
        const naturalW = inner.scrollWidth || 0;
        if (availW > 0 && naturalW > availW + 1) {
            const s = Math.max(0.46, availW / naturalW);
            inner.style.transformOrigin = 'left center';
            inner.style.transform = `scale(${s.toFixed(4)})`;
        }
    }

    function getCachedSvgSync(item) {
        if (!item?.id) return '';
        if (svgCache.has(item.id)) return svgCache.get(item.id);
        if (typeof item.svg_markup === 'string' && item.svg_markup.trim().startsWith('<svg')) {
            svgCache.set(item.id, item.svg_markup);
            return item.svg_markup;
        }
        return '';
    }

    async function loadItemSvg(item) {
        if (fullGalleryPromise) await fullGalleryPromise;
        const cached = getCachedSvgSync(item);
        if (cached) return cached;
        if (!item?.id || !item.svg || typeof globalThis.fetch !== 'function') return '';
        try {
            const ver = globalThis.window?.GALLERY_VERSION || globalThis.window?.DATA_VERSION || '2';
            const sep = item.svg.includes('?') ? '&' : '?';
            const raw = await fetchGalleryAsset(`${item.svg}${sep}v=${encodeURIComponent(ver)}`, 'text');
            let txt = (raw || '').trim();
            if (txt.startsWith('<svg')) {
                if (!txt.slice(0, 120).includes('aria-hidden=')) {
                    txt = txt.replace(/^<svg\b/, '<svg aria-hidden="true"');
                }
                svgCache.set(item.id, txt);
                return txt;
            }
        } catch (_) {}
        return '';
    }

    function syncAriaExpanded() {
        const fActive = Boolean(activeDrawerItemId && currentTrio.flow?.id === activeDrawerItemId);
        const mActive = Boolean(activeDrawerItemId && currentTrio.model?.id === activeDrawerItemId);
        const eActive = Boolean(activeDrawerItemId && currentTrio.equation?.id === activeDrawerItemId);
        flowCard?.setAttribute('aria-expanded', String(fActive));
        flowCard?.classList?.toggle('is-open', fActive);
        modelCard?.setAttribute('aria-expanded', String(mActive));
        modelCard?.classList?.toggle('is-open', mActive);
        eqBar?.setAttribute('aria-expanded', String(eActive));
        eqBar?.classList?.toggle('is-open', eActive);
        mobileFlowChip?.setAttribute('aria-expanded', String(fActive));
        mobileModelChip?.setAttribute('aria-expanded', String(mActive));
        mobileEqChip?.setAttribute('aria-expanded', String(eActive));
    }

    async function renderHeroTrio() {
        currentTrio = pickDailyGalleryTrio(items, beijingToday(), localOffset);
        if (resetTodayBtn) resetTodayBtn.hidden = localOffset === 0;

        const { flow, model, equation } = currentTrio;
        if (flow) {
            const fCap = `Fig. a  ${flow.title_zh}（${shortOriginLabel(flow.origin)}, ${flow.year}）`;
            if (flowCaption) {
                flowCaption.textContent = fCap;
                flowCaption.title = `${flow.title_zh} — ${flow.origin} (${flow.year})`;
            }
            if (mobileFlowChip) mobileFlowChip.textContent = `流动：${flow.title_zh}`;
            if (!(flowCard?.dataset?.renderedId === flow.id && flowSvgWrap?.innerHTML?.trim())) {
                const syncSvg = getCachedSvgSync(flow);
                if (syncSvg && flowSvgWrap) {
                    flowSvgWrap.innerHTML = syncSvg;
                    if (flowCard?.dataset) flowCard.dataset.renderedId = flow.id;
                } else {
                    if (flowSvgWrap) flowSvgWrap.innerHTML = '';
                    if (flowCard?.dataset) delete flowCard.dataset.renderedId;
                    loadItemSvg(flow).then(svg => {
                        if (svg && flowSvgWrap && currentTrio.flow?.id === flow.id) {
                            flowSvgWrap.innerHTML = svg;
                            if (flowCard?.dataset) flowCard.dataset.renderedId = flow.id;
                        }
                    });
                }
            }
        }
        if (model) {
            const mCap = `Fig. b  ${model.title_zh}（${shortOriginLabel(model.origin)}, ${model.year}）`;
            if (modelCaption) {
                modelCaption.textContent = mCap;
                modelCaption.title = `${model.title_zh} — ${model.origin} (${model.year})`;
            }
            if (mobileModelChip) mobileModelChip.textContent = `模型：${model.title_zh}`;
            if (!(modelCard?.dataset?.renderedId === model.id && modelSvgWrap?.innerHTML?.trim())) {
                const syncSvg = getCachedSvgSync(model);
                if (syncSvg && modelSvgWrap) {
                    modelSvgWrap.innerHTML = syncSvg;
                    if (modelCard?.dataset) modelCard.dataset.renderedId = model.id;
                } else {
                    if (modelSvgWrap) modelSvgWrap.innerHTML = '';
                    if (modelCard?.dataset) delete modelCard.dataset.renderedId;
                    loadItemSvg(model).then(svg => {
                        if (svg && modelSvgWrap && currentTrio.model?.id === model.id) {
                            modelSvgWrap.innerHTML = svg;
                            if (modelCard?.dataset) modelCard.dataset.renderedId = model.id;
                        }
                    });
                }
            }
        }
        if (equation) {
            const eCap = `${equation.title_zh}（${shortOriginLabel(equation.origin)}, ${equation.year}）`;
            if (eqCaptionEl) {
                eqCaptionEl.textContent = eCap;
                eqCaptionEl.title = `${equation.title_zh} — ${equation.origin} (${equation.year})`;
            }
            if (mobileEqChip) mobileEqChip.textContent = `方程：${equation.title_zh}`;
            if (eqLatexEl) {
                const alreadyRendered = eqBar?.dataset?.renderedId === equation.id
                    && Boolean(eqLatexEl.querySelector?.('.katex-html'));
                if (alreadyRendered) {
                    fitHeroEquationScale();
                } else if (equation.latex_html) {
                    eqLatexEl.innerHTML = `<span class="hero-eq-scale-inner">${equation.latex_html}</span>`;
                    if (eqBar?.dataset) eqBar.dataset.renderedId = equation.id;
                    fitHeroEquationScale();
                } else {
                    eqLatexEl.innerHTML = '';
                    if (eqBar?.dataset) delete eqBar.dataset.renderedId;
                    ensureFullGalleryItems().then(() => {
                        if (currentTrio.equation?.id !== equation.id) return;
                        if (equation.latex_html) {
                            eqLatexEl.innerHTML = `<span class="hero-eq-scale-inner">${equation.latex_html}</span>`;
                            if (eqBar?.dataset) eqBar.dataset.renderedId = equation.id;
                            fitHeroEquationScale();
                        } else {
                            eqLatexEl.innerHTML = '<span class="hero-eq-scale-inner"></span>';
                            const inner = eqLatexEl.querySelector?.('.hero-eq-scale-inner') || eqLatexEl;
                            renderLatexToElement(inner, equation.latex, true).then?.(() => fitHeroEquationScale());
                        }
                    });
                }
            }
        }
        syncAriaExpanded();
    }

    async function openDrawerForItem(item) {
        if (!item || !drawer || !drawerBody) return;
        activeDrawerItemId = item.id;
        drawer.hidden = false;
        syncAriaExpanded();
        if (!hasDetails(item)) {
            drawerBody.innerHTML = '<div class="gallery-drawer-actions" role="status">正在加载图鉴详情…'
                + '<button type="button" class="gallery-close-text-btn" id="closeGalleryDrawerBtn">收起</button></div>';
            await ensureFullGalleryItems();
            if (activeDrawerItemId !== item.id) return;
            if (!hasDetails(item)) {
                drawerBody.innerHTML = '<div class="gallery-drawer-actions" role="status">图鉴详情加载失败。'
                    + '<button type="button" class="gallery-all-btn" data-gallery-retry>重试</button>'
                    + '<button type="button" class="gallery-close-text-btn" id="closeGalleryDrawerBtn">收起</button></div>';
                return;
            }
        }

        const poolLabel = POOL_LABELS[item.pool] || item.pool;
        const refHtml = item.reference?.url
            ? `<a href="${escapeAttribute(item.reference.url)}" target="_blank" rel="noopener noreferrer" class="gallery-ref-link">${escapeHTML(item.reference.text)}</a>`
            : `<span>${escapeHTML(item.reference?.text || '')}</span>`;

        drawerBody.innerHTML = `
            <div class="gallery-drawer-layout">
                <div class="gallery-drawer-visual" id="galleryDrawerSvgBox" aria-hidden="true"></div>
                <div class="gallery-drawer-content">
                    <div class="gallery-drawer-top">
                        <div>
                            <div class="gallery-drawer-meta">
                                <span class="gal-meta-pill">${escapeHTML(poolLabel)}</span>
                                <span class="gal-meta-pill">${escapeHTML(String(item.year))} 年</span>
                                <span class="gal-meta-pill">${escapeHTML(item.origin)}</span>
                            </div>
                            <h3 class="gallery-drawer-title">${escapeHTML(item.title_zh)} <span class="gallery-drawer-en">${escapeHTML(item.title_en)}</span></h3>
                        </div>
                        <button type="button" class="gallery-close-text-btn" id="closeGalleryDrawerBtn" aria-label="收起图鉴详情">收起</button>
                    </div>
                    <div class="gallery-drawer-formula" id="galleryDrawerFormula"></div>
                    <dl class="gallery-drawer-grid">
                        <div><dt>提出背景</dt><dd>${escapeHTML(item.source)}</dd></div>
                        <div><dt>物理/算法作用</dt><dd>${escapeHTML(item.purpose)}</dd></div>
                        <div><dt>学科意义</dt><dd>${escapeHTML(item.significance)}</dd></div>
                        ${item.cfd_nn_link ? `<div><dt>与 CFD+NN 的联系</dt><dd>${escapeHTML(item.cfd_nn_link)}</dd></div>` : ''}
                    </dl>
                    <div class="gallery-drawer-ref"><strong>原始文献：</strong>${refHtml}</div>
                    <div class="gallery-drawer-actions">
                        <button type="button" class="gallery-search-btn" data-gallery-search="${escapeAttribute(item.search_query)}">在本站检索相关论文 → ${escapeHTML(item.search_query)}</button>
                        <button type="button" class="gallery-all-btn" id="galleryViewAllFromDrawerBtn">查看全部图鉴 (${items.length})</button>
                        <span class="gallery-disclaimer">简介仅作入门参考，以原始文献为准</span>
                    </div>
                </div>
            </div>
        `;

        const fEl = doc.getElementById('galleryDrawerFormula');
        if (fEl) {
            if (item.latex_html) {
                fEl.innerHTML = item.latex_html;
                if (fEl.dataset) fEl.dataset.mathRendered = '1';
            } else if (item.latex) {
                renderLatexToElement(fEl, item.latex, true);
            }
        }
        const svgBox = doc.getElementById('galleryDrawerSvgBox');
        const syncDrawerSvg = getCachedSvgSync(item);
        if (syncDrawerSvg && svgBox) {
            svgBox.innerHTML = syncDrawerSvg;
        } else {
            loadItemSvg(item).then(svg => {
                if (svg && svgBox && activeDrawerItemId === item.id) {
                    svgBox.innerHTML = svg;
                }
            });
        }
    }

    function closeDrawer() {
        if (!drawer || drawer.hidden) return false;
        drawer.hidden = true;
        activeDrawerItemId = '';
        syncAriaExpanded();
        return true;
    }

    function toggleSlot(slotKey) {
        const target = currentTrio[slotKey];
        if (!target) return;
        if (activeDrawerItemId === target.id && drawer && !drawer.hidden) {
            closeDrawer();
        } else {
            openDrawerForItem(target);
        }
    }

    function renderTimelineModal() {
        if (!timelineGrid) return;
        const filtered = items
            .filter(it => activeTimelineFilter === 'all' || it.pool === activeTimelineFilter)
            .slice()
            .sort((a, b) => (a.year - b.year) || a.id.localeCompare(b.id));

        timelineTabs?.querySelectorAll?.('[data-gallery-pool]')?.forEach(btn => {
            const active = btn.dataset.galleryPool === activeTimelineFilter;
            btn.classList?.toggle('active', active);
            btn.setAttribute('aria-selected', String(active));
        });

        timelineGrid.innerHTML = filtered.map(it => `
            <button type="button" class="gallery-timeline-card" data-gallery-pick="${escapeAttribute(it.id)}">
                <div class="gallery-tl-top">
                    <span class="gallery-tl-year">${escapeHTML(String(it.year))}</span>
                    <span class="gallery-tl-badge gallery-tl-${escapeAttribute(it.pool)}">${escapeHTML(SHORT_POOL_LABELS[it.pool] || POOL_LABELS[it.pool] || it.pool)}</span>
                </div>
                <div class="gallery-tl-svg" data-tl-svg="${escapeAttribute(it.id)}"></div>
                <div class="gallery-tl-title">${escapeHTML(it.title_zh)}</div>
                <div class="gallery-tl-origin">${escapeHTML(shortOriginLabel(it.origin))}</div>
            </button>
        `).join('');

        function paintThumbnails() {
            for (const it of filtered) {
                const svg = getCachedSvgSync(it);
                if (!svg) continue;
                const box = timelineGrid.querySelector?.(`[data-tl-svg="${it.id}"]`);
                if (box) box.innerHTML = svg;
            }
        }
        paintThumbnails();
        if (!fullGalleryLoaded) {
            const tab = activeTimelineFilter;
            ensureFullGalleryItems().then(() => {
                if (timelineModal?.hidden || activeTimelineFilter !== tab) return;
                if (fullGalleryLoaded) paintThumbnails();
                else if (!timelineGrid.querySelector?.('[data-gallery-retry]')) {
                    timelineGrid.insertAdjacentHTML?.('afterbegin',
                        '<button type="button" class="gallery-all-btn" data-gallery-retry>图鉴加载失败，点击重试</button>');
                }
            });
        }
    }

    function openTimelineModal(triggerEl) {
        if (!timelineModal) return;
        lastModalTrigger = triggerEl || doc.activeElement || openAllBtn || null;
        timelineModal.hidden = false;
        renderTimelineModal();
        closeTimelineBtn?.focus?.();
    }

    function closeTimelineModal() {
        if (!timelineModal || timelineModal.hidden) return false;
        timelineModal.hidden = true;
        const restoreEl = lastModalTrigger;
        lastModalTrigger = null;
        if (restoreEl && typeof restoreEl.focus === 'function') {
            restoreEl.focus();
        }
        return true;
    }

    closeCallbacks = {
        closeModal: closeTimelineModal,
        closeDrawer,
    };

    flowCard?.addEventListener('click', () => toggleSlot('flow'));
    modelCard?.addEventListener('click', () => toggleSlot('model'));
    eqBar?.addEventListener('click', () => toggleSlot('equation'));
    mobileFlowChip?.addEventListener('click', () => toggleSlot('flow'));
    mobileModelChip?.addEventListener('click', () => toggleSlot('model'));
    mobileEqChip?.addEventListener('click', () => toggleSlot('equation'));

    shuffleBtn?.addEventListener('click', () => {
        const prevPool = items.find(x => x.id === activeDrawerItemId)?.pool || '';
        localOffset += 1;
        ensureFullGalleryItems();
        renderHeroTrio();
        if (prevPool && drawer && !drawer.hidden && currentTrio[prevPool]) {
            openDrawerForItem(currentTrio[prevPool]);
        }
    });

    resetTodayBtn?.addEventListener('click', () => {
        const prevPool = items.find(x => x.id === activeDrawerItemId)?.pool || '';
        localOffset = 0;
        renderHeroTrio();
        if (prevPool && drawer && !drawer.hidden && currentTrio[prevPool]) {
            openDrawerForItem(currentTrio[prevPool]);
        }
    });

    openAllBtn?.addEventListener('click', () => openTimelineModal(openAllBtn));

    drawer?.addEventListener('click', event => {
        if (event.target.closest?.('[data-gallery-retry]')) {
            openDrawerForItem(items.find(it => it.id === activeDrawerItemId));
            return;
        }
        if (event.target.closest?.('#closeGalleryDrawerBtn')) {
            closeDrawer();
            return;
        }
        const viewAllBtn = event.target.closest?.('#galleryViewAllFromDrawerBtn');
        if (viewAllBtn) {
            openTimelineModal(viewAllBtn);
            return;
        }
        const searchBtn = event.target.closest?.('[data-gallery-search]');
        if (searchBtn && typeof onSearchSite === 'function') {
            const q = searchBtn.dataset.gallerySearch || '';
            const activeItem = items.find(x => x.id === activeDrawerItemId) || null;
            if (q) {
                closeDrawer();
                onSearchSite(q, activeItem?.title_zh || '');
            }
        }
    });

    closeTimelineBtn?.addEventListener('click', () => closeTimelineModal());
    timelineModal?.addEventListener?.('keydown', event => {
        if (event.key !== 'Tab' || timelineModal.hidden) return;
        const focusables = Array.from(
            timelineModal.querySelectorAll?.('button:not([hidden]):not([disabled]), [href], [tabindex]:not([tabindex="-1"])') || []
        );
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (event.shiftKey && doc.activeElement === first) {
            event.preventDefault();
            last.focus?.();
        } else if (!event.shiftKey && doc.activeElement === last) {
            event.preventDefault();
            first.focus?.();
        }
    });
    timelineModal?.addEventListener('click', event => {
        if (event.target === timelineModal) {
            closeTimelineModal();
            return;
        }
        if (event.target.closest?.('[data-gallery-retry]')) {
            renderTimelineModal();
            return;
        }
        const tabBtn = event.target.closest?.('[data-gallery-pool]');
        if (tabBtn) {
            activeTimelineFilter = tabBtn.dataset.galleryPool || 'all';
            renderTimelineModal();
            return;
        }
        const cardBtn = event.target.closest?.('[data-gallery-pick]');
        if (cardBtn) {
            const chosen = items.find(x => x.id === cardBtn.dataset.galleryPick);
            if (chosen) {
                timelineModal.hidden = true;
                lastModalTrigger = null;
                openDrawerForItem(chosen);
                drawer?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
            }
        }
    });

    globalThis.window?.addEventListener?.('resize', fitHeroEquationScale, { passive: true });
    doc.fonts?.ready?.then?.(() => fitHeroEquationScale())?.catch?.(() => {});

    function isSaveDataActive() {
        const conn = globalThis.navigator?.connection;
        return Boolean(conn && (conn.saveData || ['slow-2g', '2g'].includes(conn.effectiveType)));
    }

    function maybePrefetchOnIntent() {
        if (fullGalleryLoaded || fullGalleryPromise || isSaveDataActive()) return;
        ensureFullGalleryItems();
    }

    [flowCard, modelCard, eqBar, shuffleBtn, openAllBtn, mobileFlowChip, mobileModelChip, mobileEqChip].forEach(el => {
        el?.addEventListener?.('pointerenter', maybePrefetchOnIntent, { once: true, passive: true });
        el?.addEventListener?.('focusin', maybePrefetchOnIntent, { once: true, passive: true });
        el?.addEventListener?.('touchstart', maybePrefetchOnIntent, { once: true, passive: true });
    });

    renderHeroTrio();
    return { items, getCurrentTrio: () => currentTrio, closeDrawer, fitHeroEquationScale, ensureFullGalleryItems };
}
