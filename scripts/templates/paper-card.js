/**
 * 论文卡片渲染 + 论文属性辅助函数
 */

import { state } from './state.js';
import { highlightSearch, cleanScholarlyText, searchWords, compactSearchText, textMatchesTerm, escapeHTML, escapeAttribute, safeURL, formatDate, tagClass, parseDate, isCompleteDate, isDailyIngestedPaper } from './utils.js';

function isChineseText(text) {
    return /[\u3400-\u9fff]/.test(String(text || ''));
}

export function isPreprint(paper) {
    return paper.is_preprint === true;
}

export function publicationStatus(paper) {
    if (isPreprint(paper)) return 'preprint';
    if (String(paper?.publication_type || '').trim().toLowerCase() === 'unknown') return 'unknown';
    return 'published';
}

export function hasPDF(paper) {
    return Boolean(getPaperPDFUrl(paper));
}

export function sourceLabel(source, paper = {}) {
    if (source === 'semantic_scholar') return 'Semantic Scholar';
    if (source === 'openreview') return 'OpenReview';
    if (source === 'arxiv') return 'arXiv';
    if (source === 'cnki') return '知网';
    if (source === 'wanfang') return '万方';
    if (source === 'cqvip') return '维普';
    if (source === 'official_journal') return '期刊官网';
    if (String(source || '').startsWith('manual_')) return '人工导入';
    if (source === 'google_scholar') {
        return String(paper.paper_url || '').includes('nature.com') ? 'Nature' : 'Google Scholar';
    }
    if (String(paper.paper_url || '').includes('nature.com')) return 'Nature';
    if (paper.semantic_scholar_id || String(paper.paper_url || '').includes('semanticscholar.org')) return 'Semantic Scholar';
    if (paper.arxiv_id || String(paper.arxiv_url || paper.paper_url || '').includes('arxiv.org')) return 'arXiv';
    return source ? String(source) : 'Literature';
}

export function publicationTypeLabel(type, preprint) {
    if (preprint) return 'Preprint';
    if (type === 'journal') return 'Journal';
    if (type === 'conference') return 'Conference';
    if (String(type || '').trim().toLowerCase() === 'unknown') return 'Unverified';
    return 'Published';
}

export function sourceScore(paper) {
    const source = paper.source || '';
    if (source === 'semantic_scholar') return 10;
    if (source === 'openreview') return 9;
    if (source === 'arxiv') return 8;
    if (source === 'google_scholar' && paper.abstract_status === 'enriched') return 7;
    if (source === 'google_scholar') return 4;
    return 5;
}

export function daysSincePublished(paper) {
    if (!isCompleteDate(paper.published)) return 365;
    const date = parseDate(paper.published);
    if (Number.isNaN(date.getTime())) return 365;
    return Math.max(0, Math.floor((Date.now() - date.getTime()) / 86400000));
}

export function tagScore(paper) {
    const tags = paper.tags || [];
    let score = 0;
    if (tags.includes('流体力学 / 智能CFD')) score += 8;
    if (tags.includes('机器学习')) score += 3;
    if (tags.some(tag => tag.includes('流动控制与强化学习'))) score += 3;
    return score;
}

export function recommendationDetails(paper) {
    const citation = Number(paper.citation_count || 0);
    const citationScore = citation > 0 ? Math.min(14, Math.log10(citation + 1) * 6) : 0;
    const recencyScore = Math.max(0, 12 - Math.min(daysSincePublished(paper), 180) / 15);
    const pubStatus = publicationStatus(paper);
    const publishedScore = pubStatus === 'published' ? 8 : 2;
    const pdfScore = hasPDF(paper) ? 6 : 0;
    const reliableAbstract = (Boolean(paper.abstract) || paper.has_abstract === true)
        && paper.abstract_status !== 'unreliable_google_scholar_snippet';
    const abstractScore = reliableAbstract ? 5 : 0;
    const keywordScore = Array.isArray(paper.keywords) && paper.keywords.length > 0 ? 3 : 0;
    const srcVal = sourceScore(paper);
    const domainVal = tagScore(paper);
    const score = srcVal + citationScore + recencyScore + publishedScore + pdfScore + abstractScore + keywordScore + domainVal;
    const reasons = [];
    if (pubStatus === 'published') reasons.push('已发表');
    if (hasPDF(paper)) reasons.push('有PDF');
    if (reliableAbstract) reasons.push('摘要可靠');
    if ((paper.tags || []).includes('流体力学 / 智能CFD')) reasons.push('智能CFD');
    if (citation > 0) reasons.push(`引用${citation}`);
    if (citation === 0 && !paper.impact_factor) reasons.push('数据不足按日期补偿');
    return {
        score,
        reasons,
        components: {
            source: srcVal,
            recency: recencyScore,
            publishedAndPdf: publishedScore + pdfScore,
            content: abstractScore + keywordScore,
            domain: domainVal,
            citation: citationScore,
        },
    };
}

export function recommendationScore(paper) {
    return recommendationDetails(paper).score;
}

export function influenceScore(paper) {
    const if_val = Number(paper.impact_factor || 0);
    const ifScore = if_val > 0 ? Math.min(45, Math.log10(if_val + 1) * 22) : 0;
    const citation = Number(paper.citation_count || 0);
    const citationScore = citation > 0 ? Math.min(35, Math.log10(citation + 1) * 14) : 0;
    const publishedScore = publicationStatus(paper) === 'published' ? 10 : 2;
    const source = paper.source || '';
    const srcBonus = (source === 'semantic_scholar' || source === 'openalex' || source === 'crossref') ? 5 : (source === 'google_scholar' ? 2 : 0);
    return ifScore + citationScore + publishedScore + srcBonus;
}

export function sortTimestamp(paper) {
    if (paper && typeof paper === 'object' && paper._tsPub === paper.published && typeof paper._ts === 'number') {
        return paper._ts;
    }
    const parsed = parseDate(paper?.published);
    const value = parsed.getTime();
    const ts = Number.isNaN(value) ? 0 : value;
    if (paper && typeof paper === 'object') {
        paper._tsPub = paper.published;
        paper._ts = ts;
    }
    return ts;
}

export function isDirectPdfUrl(rawUrl) {
    const safe = safeURL(rawUrl, '');
    if (!safe) return false;
    try {
        const u = new URL(safe);
        const host = u.hostname.toLowerCase().replace(/^www\./, '');
        if (host === 'doi.org' || host === 'dx.doi.org' || host === 'hdl.handle.net') return false;
        const path = u.pathname || '';
        const pathClean = path.replace(/\/+$/, '');
        if (/\.(?:jpe?g|png|gif|webp|svg|bmp|html?|xml|json|zip|tar|gz)$/i.test(pathClean)) return false;
        if ((u.search || '').toLowerCase().includes('needaccess=true')) return false;
        if (/\.pdf$/i.test(pathClean)) return true;
        if ((host === 'arxiv.org' || host === 'export.arxiv.org') && /^\/pdf\//i.test(pathClean)) return true;
        if ((host === 'hal.science' || host === 'theses.hal.science' || host === 'hal.archives-ouvertes.fr' || host === 'theses.fr') && /\/document$/i.test(pathClean)) return true;
        if (host === 'osti.gov' && /^\/servlets\/purl\//i.test(pathClean)) return true;
        if (/\/(?:pdf(?:\/|$)|_pdf(?:\/|$)|pdfdirect\/|articlepdf\/|article-pdf\/|pdfft(?:\/|$)|epdf\/|citation-pdf-url\/)/i.test(path)) return true;
        if (/\/(?:article\/download\/|download\/article-file\/|bitstreams\/[^/]+\/download(?:\/|$)|manuscript\/[^/]+\/v\d+\/download(?:\/|$)|preprint\/download\/)/i.test(path)) return true;
        return false;
    } catch (_) {
        return false;
    }
}

export function getPaperPDFUrl(paper) {
    for (const value of [paper.pdf_url, paper.preprint_pdf_url]) {
        if (/^https?:\/\//i.test(String(value || '').trim())) {
            const url = safeURL(value, '');
            if (url && isDirectPdfUrl(url)) return url;
        }
    }
    if (paper.arxiv_id) return safeURL(`https://arxiv.org/pdf/${paper.arxiv_id}`, '');
    return '';
}

export function cleanDoiValue(rawDoi) {
    return String(rawDoi || '')
        .trim()
        .replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '')
        .replace(/^doi:\s*/i, '')
        .trim();
}

export function normalizeActionUrlKey(rawUrl, kind = 'page') {
    const safe = safeURL(rawUrl, '');
    if (!safe) return '';
    try {
        const u = new URL(safe);
        const host = u.hostname.toLowerCase().replace(/^www\./, '');
        const pathClean = u.pathname.replace(/\/+$/, '');
        if (host === 'doi.org' || host === 'dx.doi.org') {
            const doi = decodeURIComponent(pathClean.replace(/^\/+/, '')).toLowerCase();
            return doi ? `${kind}:doi:${doi}` : '';
        }
        if (host === 'arxiv.org' || host === 'export.arxiv.org') {
            const m = pathClean.match(/^\/(?:abs|pdf|html)\/([0-9]{4}\.[0-9]{4,5}|[a-z-]+\/[0-9]{7})(?:v\d+)?(?:\.pdf)?$/i);
            if (m) return `${kind}:arxiv:${m[1].toLowerCase()}`;
        }
        return `${kind}:${host}${pathClean}${u.search}`;
    } catch (_) {
        return `${kind}:${safe}`;
    }
}

export function buildPaperActionLinks(paper) {
    const seenPdfs = new Set();
    const seenPages = new Set();
    const links = [];

    const addPdf = (rawUrl, label) => {
        const href = safeURL(rawUrl, '');
        if (!href) return;
        const key = normalizeActionUrlKey(href, 'pdf');
        if (!key || seenPdfs.has(key)) return;
        seenPdfs.add(key);
        links.push(`<a data-paper-pdf href="${escapeAttribute(href)}" target="_blank" rel="noopener noreferrer" class="code-link action-chip action-chip-pdf">${escapeHTML(label)}</a>`);
    };

    const addPage = (rawUrl, label, extraClass = '', titleAttr = '') => {
        const href = safeURL(rawUrl, '');
        if (!href) return;
        const pageKey = normalizeActionUrlKey(href, 'page');
        if (!pageKey || seenPages.has(pageKey) || (isDirectPdfUrl(href) && seenPdfs.has(normalizeActionUrlKey(href, 'pdf')))) return;
        seenPages.add(pageKey);
        const cls = extraClass ? `code-link action-chip ${extraClass}` : 'code-link action-chip';
        const ttl = titleAttr ? ` title="${escapeAttribute(titleAttr)}"` : '';
        links.push(`<a href="${escapeAttribute(href)}" target="_blank" rel="noopener noreferrer" class="${cls}"${ttl}>${escapeHTML(label)}</a>`);
    };

    const demotedPages = [];
    if (paper.pdf_url) {
        if (isDirectPdfUrl(paper.pdf_url)) {
            addPdf(paper.pdf_url, 'PDF 全文');
        } else if (!/\.(?:jpe?g|png|gif|webp|svg|bmp)$/i.test(paper.pdf_url)) {
            demotedPages.push(paper.pdf_url);
        }
    }
    if (paper.preprint_pdf_url) {
        if (isDirectPdfUrl(paper.preprint_pdf_url)) {
            addPdf(paper.preprint_pdf_url, seenPdfs.size ? 'Preprint PDF' : 'PDF 全文');
        } else if (!/\.(?:jpe?g|png|gif|webp|svg|bmp)$/i.test(paper.preprint_pdf_url)) {
            demotedPages.push(paper.preprint_pdf_url);
        }
    }
    if (!seenPdfs.size && paper.arxiv_id) {
        addPdf(`https://arxiv.org/pdf/${paper.arxiv_id}`, 'PDF 全文');
    }

    if (paper.arxiv_url) {
        addPage(paper.arxiv_url, 'arXiv');
    } else if (paper.arxiv_id) {
        addPage(`https://arxiv.org/abs/${paper.arxiv_id}`, 'arXiv');
    }

    const cleanDoi = cleanDoiValue(paper.doi);
    if (cleanDoi) {
        addPage(`https://doi.org/${cleanDoi}`, 'DOI');
    }

    if (paper.paper_url) {
        addPage(paper.paper_url, sourceLabel(paper.source, paper));
    }

    for (const demoted of demotedPages) {
        addPage(demoted, '全文入口');
    }

    if (paper.access_url && paper.access_url !== paper.pdf_url) {
        addPage(paper.access_url, '全文入口');
    }

    if (paper.zotero_lookup_url) {
        addPage(paper.zotero_lookup_url, 'Zotero 入口', '', '用 Zotero Connector 在来源页识别并保存');
    }

    if (paper.code_link) {
        addPage(paper.code_link, 'Code / Project', 'action-chip-code');
    }

    return links.join('');
}

export function renderReadBtnInner(isRead) {
    return isRead
        ? '<svg class="ui-icon read-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="8" cy="8" r="6"/><path d="M5.2 8.2l1.9 1.9 3.8-4"/></svg><span>已读</span>'
        : '<svg class="ui-icon read-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><circle cx="8" cy="8" r="5.75"/></svg><span>标已读</span>';
}

export function getVenueBadge(conference) {
    if (!conference) return null;
    const conferenceUpper = conference.toUpperCase();
    let badgeClass = 'badge-published';
    if (conferenceUpper.includes('NEURIPS')) badgeClass = 'badge-neurips';
    else if (conferenceUpper.includes('ICLR')) badgeClass = 'badge-iclr';
    else if (conferenceUpper.includes('ICML')) badgeClass = 'badge-icml';
    else if (conferenceUpper.includes('CVPR')) badgeClass = 'badge-cvpr';
    else if (conferenceUpper.includes('ICCV')) badgeClass = 'badge-iccv';
    else if (conferenceUpper.includes('ECCV')) badgeClass = 'badge-eccv';
    else if (conferenceUpper.includes('ACL')) badgeClass = 'badge-acl';
    else if (conferenceUpper.includes('EMNLP')) badgeClass = 'badge-emnlp';
    else if (conferenceUpper.includes('NAACL')) badgeClass = 'badge-naacl';
    else if (conferenceUpper.includes('AAAI')) badgeClass = 'badge-aaai';
    else if (conferenceUpper.includes('IJCAI')) badgeClass = 'badge-ijcai';
    return { class: badgeClass, text: conference };
}

function cardCategoryLabel(category) {
    if (category === 'all') return '全部';
    const parts = category.split('/').map(p => p.trim()).filter(Boolean);
    return parts[parts.length - 1] || category;
}

export function createPaperHTML(paper) {
    const paperId = String(paper.id || '');
    const escapedId = escapeAttribute(paperId);
    const query = state.searchTerm || '';
    const terms = searchWords(query);
    const hasTermHit = text => {
        if (!terms.length || !text) return false;
        const lower = String(text).toLowerCase();
        const compact = typeof compactSearchText === 'function' ? compactSearchText(lower) : lower;
        return terms.some(w => typeof textMatchesTerm === 'function' ? textMatchesTerm(lower, compact, w) : lower.includes(w));
    };

    const rawTitle = cleanScholarlyText(paper.title);
    const rawAuthors = cleanScholarlyText(paper.authors);
    const rawVenue = cleanScholarlyText(paper.venue || paper.conference || '');
    const hasLoadedAbstract = Boolean(String(paper.abstract || '').trim());
    const hasReliableAbstract = (hasLoadedAbstract || paper.has_abstract === true)
        && paper.abstract_status !== 'unreliable_google_scholar_snippet';
    const rawAbstract = (hasReliableAbstract && hasLoadedAbstract) ? cleanScholarlyText(paper.abstract) : '';

    const hitTitle = hasTermHit(rawTitle);
    const hitAuthor = hasTermHit(rawAuthors);
    const hitVenue = hasTermHit(rawVenue);
    const hitKeyword = hasTermHit((paper.keywords || []).join(' ') + ' ' + (paper.tags || []).join(' '));
    const hitAbstract = hasReliableAbstract && hasTermHit(rawAbstract);
    const idBlob = [paper.doi, paper.arxiv_id].filter(Boolean).join(' / ');
    const hitId = hasTermHit(idBlob);

    const matchChips = [];
    if (terms.length) {
        if (hitTitle) matchChips.push('<span class="sm-chip sm-title">标题</span>');
        if (hitAuthor) matchChips.push('<span class="sm-chip sm-author">作者</span>');
        if (hitVenue) matchChips.push('<span class="sm-chip sm-venue">期刊/会议</span>');
        if (hitKeyword) matchChips.push('<span class="sm-chip sm-kw">关键词/领域</span>');
        if (hitAbstract) matchChips.push('<span class="sm-chip sm-abs">摘要</span>');
        if (hitId) matchChips.push('<span class="sm-chip sm-id">DOI / arXiv</span>');
    }
    const searchMatchBar = matchChips.length
        ? `<div class="search-match-bar"><span class="sm-prefix">搜索命中字段：</span>${matchChips.join('')}</div>`
        : '';

    const title = highlightSearch(rawTitle, query);
    const authors = highlightSearch(rawAuthors, query);
    const paperMonthKey = paper.month || (/^\d{4}-\d{2}/.test(String(paper.published || ''))
        ? String(paper.published).slice(0, 7)
        : (/^\d{4}$/.test(String(paper.published || ''))
            ? `${paper.published}-unk`
            : (String(paper.published || '') === 'unknown' ? 'unknown' : '')));
    const lazyAbsAttrs = (hasReliableAbstract && !hasLoadedAbstract)
        ? ` data-lazy-abstract="${escapedId}" data-paper-month="${escapeAttribute(paperMonthKey)}"${paper.abs_head ? ' data-abs-head="1"' : ''}`
        : '';
    const isGsUnreliable = paper.abstract_status === 'unreliable_google_scholar_snippet';
    const abstract = hasReliableAbstract
        ? (hasLoadedAbstract ? highlightSearch(rawAbstract, query) : '正在加载摘要全文…')
        : (isGsUnreliable
            ? '暂无可靠摘要。Google Scholar 仅提供搜索片段，已隐藏原始片段以避免误读。'
            : '出版商未开放该文献的公开摘要元数据，请点击下方 DOI 或来源链接查阅原文。');
    const abstractSummary = hasReliableAbstract
        ? (hitAbstract ? '查看摘要（命中搜索词）' : '查看摘要')
        : (isGsUnreliable ? '摘要待补全' : '暂无公开摘要');
    const published = escapeHTML(paper.published);
    const publishedFormatted = escapeHTML(formatDate(paper.published_raw || paper.published, paper.date_precision));
    const dateStatusLow = String(paper.date_status || '').trim().toLowerCase();
    const isMetaTimestamp = dateStatusLow === 'metadata_created' || dateStatusLow === 'metadata_deposited';
    const dateFlag = isMetaTimestamp
        ? '<span class="date-flag" title="元数据建档日期，非正式发表日">⚠</span>'
        : ((dateStatusLow === 'year_only' || dateStatusLow === 'unreliable')
            ? '<span class="date-flag" title="日期待核实">⚠</span>' : '');
    const earlyAccessBadge = paper.is_early_access
        ? '<span class="early-access-badge" title="预出版 / Ahead of Print">预出版</span>' : '';
    const rawFirstSeen = String(paper.first_seen || '');
    const latestSeenGlobal = String(globalThis.window?.LATEST_SEEN_DATE || '');
    const showIngestBadge = /^\d{4}-\d{2}-\d{2}$/.test(rawFirstSeen)
        && (typeof isDailyIngestedPaper === 'function' ? isDailyIngestedPaper(paper) : true)
        && Boolean(state.currentSeenDate || state.extraFilters?.seen_window || (latestSeenGlobal && rawFirstSeen === latestSeenGlobal));
    const ingestBadgeHTML = showIngestBadge
        ? `<span class="meta-item ingest-badge" title="系统首次抓获入库日期：${escapeAttribute(rawFirstSeen)}">${escapeHTML(rawFirstSeen.slice(5))} 新入库</span>`
        : '';
    const tags = paper.tags ? paper.tags.map(tag => `<button type="button" class="tag ${tagClass(tag)}" data-card-category="${escapeAttribute(tag)}">${highlightSearch(cardCategoryLabel(tag), query)}</button>`).join('') : '';
    const keywords = paper.keywords ? paper.keywords.map(kw => `<button type="button" class="tag keyword" data-card-keyword="${escapeAttribute(kw)}">${highlightSearch(cleanScholarlyText(kw), query)}</button>`).join('') : '';
    const isSelected = Boolean(state.selectedPaperIds?.has(paperId));
    const checked = isSelected ? 'checked' : '';
    const isRead = Boolean(state.readPapers?.has(paperId));
    const isSaved = Boolean(state.favorites?.has(paperId));
    const paperURL = safeURL(paper.paper_url || paper.arxiv_url, paperId ? `https://arxiv.org/abs/${encodeURIComponent(paperId)}` : '#');
    const keywordsSection = keywords ? `<div class="paper-keywords"><span class="keyword-label">关键词</span>${keywords}</div>` : '';
    const preprint = isPreprint(paper);
    const status = publicationStatus(paper);
    const venue = rawVenue;
    const publicationType = publicationTypeLabel(paper.publication_type, preprint);
    const sourceBadge = `<span class="meta-item meta-pill">${escapeHTML(sourceLabel(paper.source, paper))}</span>`;
    const typeBadge = `<span class="meta-item meta-pill">${escapeHTML(publicationType)}</span>`;

    const actionLinksHTML = buildPaperActionLinks(paper);
    const absLang = isChineseText(rawTitle + ' ' + rawAbstract) ? 'zh-CN' : 'en';

    let venueBadge = '';
    if (venue) {
        const badgeInfo = getVenueBadge(venue);
        if (badgeInfo) {
            venueBadge = `<span class="venue-badge ${badgeInfo.class}">${highlightSearch(badgeInfo.text, query)}</span>`;
        }
    }
    const idHitPill = hitId && idBlob
        ? `<span class="meta-item meta-pill meta-id-hit">${highlightSearch(idBlob, query)}</span>`
        : '';
    const safeCitationText = paper.citation_count ? `引用 ${escapeHTML(paper.citation_count)}` : '';
    const ifText = paper.impact_factor ? `IF ${escapeHTML(Number(paper.impact_factor).toFixed(1))}` : '';
    const recommendation = recommendationDetails(paper);
    const safeScoreText = recommendation.score.toFixed(1);
    const infScoreText = influenceScore(paper).toFixed(1);
    const scoreReasons = recommendation.reasons.length ? recommendation.reasons.join(' / ') : '数据不足时按日期补偿';
    const comp = recommendation.components;
    const tierClass = recommendation.score >= 38
        ? ' tier-high'
        : ((paper.tags || []).includes('流体力学 / 智能CFD') ? ' tier-smart' : '');
    const openAbstractAttr = (state.abstractsExpanded || hitAbstract) ? ' open' : '';

    return `
    <article class="paper-card${isRead ? ' paper-read' : ''}${isSelected ? ' is-selected' : ''}${tierClass}" data-date="${published}" data-status="${status}" data-tags="${paper.tags ? escapeAttribute(paper.tags.join(',')) : ''}" data-paper-id="${escapedId}">
        <div class="paper-select">
            <label title="勾选加入批量操作"><input type="checkbox" class="paper-checkbox" data-paper-id="${escapedId}" ${checked}></label>
        </div>
        <div class="paper-content">
            <div class="paper-header-row">
                <h2 class="paper-title">
                    <span class="read-badge" ${isRead ? '' : 'hidden'}>已读</span><a href="${escapeAttribute(paperURL)}" target="_blank" rel="noopener noreferrer">${title}</a>
                </h2>
                <div class="paper-quick-actions">
                    <button type="button" class="card-tool-btn toggle-read-btn${isRead ? ' is-active' : ''}" data-toggle-read="${escapedId}" aria-pressed="${isRead}" title="切换已读/未读状态 (快捷键 e)">${renderReadBtnInner(isRead)}</button>
                    <button type="button" class="card-tool-btn copy-bib-btn" data-copy-bib="${escapedId}" title="一键复制本篇 BibTeX 引用">复制引用</button>
                    <button type="button" class="card-tool-btn share-paper-btn" data-share-paper="${escapedId}" data-share-month="${escapeAttribute(paperMonthKey)}" title="复制本篇论文直达链接">分享</button>
                    <button type="button" class="filter-btn favorite-paper${isSaved ? ' is-active' : ''}" aria-pressed="${isSaved}" title="收藏论文 (快捷键 f)">${isSaved ? '★ 已收藏' : '☆ 收藏'}</button>
                </div>
            </div>
            ${searchMatchBar}
            <div class="paper-meta">
                ${paper.is_early_access
                    ? `${earlyAccessBadge}<span class="early-access-date">暂未出版</span>`
                    : `<span class="meta-item meta-date" title="${published}">${publishedFormatted}</span>${dateFlag}`
                }
                ${ingestBadgeHTML}
                ${sourceBadge}
                ${typeBadge}
                ${venueBadge}
                ${idHitPill}
                ${ifText ? `<span class="meta-item meta-pill meta-if">${ifText}</span>` : ''}
                ${safeCitationText ? `<span class="meta-item meta-pill">${safeCitationText}</span>` : ''}
                <button type="button" class="score-pill" data-toggle-score="${escapedId}" aria-expanded="false" title="点击展开评分拆解 (${escapeAttribute(scoreReasons)})">推荐分 ${safeScoreText}</button>
            </div>
            <div class="score-breakdown" hidden>
                <span class="sb-chip">来源可信 <strong>+${comp.source.toFixed(0)}</strong></span>
                <span class="sb-chip">时效新颖 <strong>+${comp.recency.toFixed(1)}</strong></span>
                <span class="sb-chip">发表与PDF <strong>+${comp.publishedAndPdf.toFixed(0)}</strong></span>
                <span class="sb-chip">领域契合 <strong>+${comp.domain.toFixed(0)}</strong></span>
                <span class="sb-chip">信息完整 <strong>+${comp.content.toFixed(0)}</strong></span>
                <span class="sb-chip sb-influence">影响力指数 <strong>${infScoreText}</strong></span>
            </div>
            ${authors ? `<div class="paper-authors">作者：${authors}</div>` : '<div class="paper-authors paper-authors-muted">作者：机构或团体署名（详见原文）</div>'}
            ${tags ? `<div class="paper-tags">${tags}</div>` : ''}
            ${keywordsSection}
            <div class="paper-abstract">
                <details${openAbstractAttr}>
                    <summary>${abstractSummary}</summary>
                    <p lang="${absLang}"${lazyAbsAttrs}>${abstract}</p>
                </details>
            </div>
            ${actionLinksHTML ? `<div class="paper-action-bar">${actionLinksHTML}</div>` : ''}
        </div>
    </article>
`;
}
