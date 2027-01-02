/**
 * 本地化 KaTeX 公式渲染 — 采用原生 ES Module 加载，彻底免疫浏览器插件 (define.amd) 劫持
 */

import { splitMathText } from './utils.js?v=083ce5ed724a';

let katexBundlePromise = null;

export function hasMathSyntax(text) {
    if (!text) return false;
    return splitMathText(text).length > 1;
}

export function ensureKatexLoaded() {
    if (globalThis.__dailypaperKatexBundle) {
        return Promise.resolve(globalThis.__dailypaperKatexBundle);
    }
    if (globalThis.katex && typeof globalThis.renderMathInElement === 'function') {
        const fallback = { katex: globalThis.katex, renderMathInElement: globalThis.renderMathInElement };
        globalThis.__dailypaperKatexBundle = fallback;
        return Promise.resolve(fallback);
    }
    if (!katexBundlePromise) {
        const doc = globalThis.document;
        if (doc?.head?.appendChild && !doc.querySelector?.('link[data-katex-css], link[href*="katex.min.css"]')) {
            const link = doc.createElement('link');
            link.rel = 'stylesheet';
            const version = globalThis.window?.KATEX_CSS_VERSION;
            link.href = 'vendor/katex/katex.min.css' + (version ? '?v=' + encodeURIComponent(version) : '');
            link.dataset.katexCss = '1';
            doc.head.appendChild(link);
        }
        const version = globalThis.window?.KATEX_VERSION;
        katexBundlePromise = import('../vendor/katex/katex-esm.js' + (version ? '?v=' + encodeURIComponent(version) : ''))
            .then(mod => {
                const bundle = {
                    katex: mod.katex || mod.default,
                    renderMathInElement: mod.renderMathInElement,
                };
                if (bundle.katex && typeof bundle.renderMathInElement === 'function') {
                    globalThis.__dailypaperKatexBundle = bundle;
                    return bundle;
                }
                katexBundlePromise = null;
                return null;
            })
            .catch(() => {
                katexBundlePromise = null;
                return null;
            });
    }
    return katexBundlePromise;
}

// KaTeX 的自动渲染会将同段中的价格也配对。只为已识别的公式转换美元定界符。
function normalizeDollarMath(text) {
    return splitMathText(text).map((part, index) => {
        if (index % 2 === 0 || !part.startsWith('$')) return part;
        return part.startsWith('$$')
            ? '\\[' + part.slice(2, -2) + '\\]'
            : '\\(' + part.slice(1, -1) + '\\)';
    }).join('');
}

export async function renderMathInNode(el) {
    if (!el || el.dataset?.mathRendered === '1') return false;
    const raw = el.textContent || '';
    if (!hasMathSyntax(raw)) return false;
    const bundle = await ensureKatexLoaded();
    if (!bundle || typeof bundle.renderMathInElement !== 'function' || el.dataset?.mathRendered === '1') return false;
    try {
        const ignoredTags = ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'mark'];
        if (raw.includes('$')) {
            const walker = el.ownerDocument.createTreeWalker(el, 4 /* SHOW_TEXT */);
            const skip = ignoredTags.join(',') + ',.katex';
            for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                if (node.data.includes('$') && !node.parentElement?.closest(skip)) {
                    node.data = normalizeDollarMath(node.data);
                }
            }
        }
        bundle.renderMathInElement(el, {
            delimiters: [
                { left: '\\[', right: '\\]', display: true },
                { left: '\\(', right: '\\)', display: false },
            ],
            throwOnError: false,
            strict: 'ignore',
            ignoredTags,
            ignoredClasses: ['katex'],
        });
        if (el.dataset) el.dataset.mathRendered = '1';
        return true;
    } catch (_) {
        return false;
    }
}

export async function renderLatexToElement(el, latex, displayMode = false) {
    if (!el) return false;
    const raw = String(latex || '').trim();
    if (!raw) {
        el.textContent = '';
        return false;
    }
    const bundle = await ensureKatexLoaded();
    if (bundle?.katex && typeof bundle.katex.render === 'function') {
        try {
            bundle.katex.render(raw, el, {
                displayMode: Boolean(displayMode),
                throwOnError: false,
                strict: 'ignore',
            });
            if (el.dataset) el.dataset.mathRendered = '1';
            return true;
        } catch (_) {
            // Fall through to plain text fallback
        }
    }
    el.textContent = raw;
    return false;
}

export function renderMathInCards(container) {
    if (!container?.querySelectorAll) return;
    const targets = container.querySelectorAll(
        '.paper-title > :is(a, span:not(.read-badge)):not([data-math-rendered="1"]), .paper-abstract details[open] p:not([data-lazy-abstract]):not([data-math-rendered="1"])'
    );
    targets.forEach(node => {
        if (hasMathSyntax(node.textContent || '')) {
            renderMathInNode(node);
        }
    });
}
