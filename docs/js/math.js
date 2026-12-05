/**
 * 本地化 KaTeX 按需公式渲染 — 仅在标题或已展开摘要含 LaTeX 语法时动态加载一次
 */

let katexReadyPromise = null;

export function hasMathSyntax(text) {
    if (!text) return false;
    return /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^\s$][^$\n]*?\$)/.test(String(text));
}

function loadScriptOnce(src) {
    return new Promise((resolve, reject) => {
        const doc = globalThis.document;
        if (!doc?.head?.appendChild) return resolve(false);
        const existing = doc.querySelector?.(`script[data-katex-src="${src}"]`);
        if (existing) {
            if (existing.dataset.loaded === '1') return resolve(true);
            existing.addEventListener('load', () => resolve(true), { once: true });
            existing.addEventListener('error', () => reject(new Error(`Failed to load ${src}`)), { once: true });
            return;
        }
        const script = doc.createElement('script');
        script.src = src;
        script.dataset.katexSrc = src;
        script.onload = () => {
            script.dataset.loaded = '1';
            resolve(true);
        };
        script.onerror = () => reject(new Error(`Failed to load ${src}`));
        doc.head.appendChild(script);
    });
}

export function ensureKatexLoaded() {
    if (typeof globalThis.renderMathInElement === 'function') {
        return Promise.resolve(true);
    }
    const doc = globalThis.document;
    if (!doc?.head?.appendChild || !doc?.createElement) {
        return Promise.resolve(false);
    }
    if (!katexReadyPromise) {
        if (!doc.querySelector?.('link[data-katex-css]')) {
            const link = doc.createElement('link');
            link.rel = 'stylesheet';
            link.href = 'vendor/katex/katex.min.css';
            link.dataset.katexCss = '1';
            doc.head.appendChild(link);
        }
        katexReadyPromise = loadScriptOnce('vendor/katex/katex.min.js')
            .then(() => loadScriptOnce('vendor/katex/auto-render.min.js'))
            .then(() => typeof globalThis.renderMathInElement === 'function')
            .catch(() => {
                katexReadyPromise = null;
                return false;
            });
    }
    return katexReadyPromise;
}

export async function renderMathInNode(el) {
    if (!el || el.dataset?.mathRendered === '1') return false;
    const raw = el.textContent || '';
    if (!hasMathSyntax(raw)) return false;
    const ok = await ensureKatexLoaded();
    if (!ok || typeof globalThis.renderMathInElement !== 'function') return false;
    try {
        globalThis.renderMathInElement(el, {
            delimiters: [
                { left: '$$', right: '$$', display: true },
                { left: '\\[', right: '\\]', display: true },
                { left: '\\(', right: '\\)', display: false },
                { left: '$', right: '$', display: false },
            ],
            throwOnError: false,
            strict: 'ignore',
            ignoredTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'mark'],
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
    const ok = await ensureKatexLoaded();
    if (ok && globalThis.katex && typeof globalThis.katex.render === 'function') {
        try {
            globalThis.katex.render(raw, el, {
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
        '.paper-title a:not([data-math-rendered="1"]), .paper-abstract details[open] p:not([data-lazy-abstract]):not([data-math-rendered="1"])'
    );
    targets.forEach(node => {
        if (hasMathSyntax(node.textContent || '')) {
            renderMathInNode(node);
        }
    });
}
