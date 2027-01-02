/**
 * Smart CFD subcategory trend chart.
 *
 * Default view: selected year, month-by-month.
 * Quarter view: all available quarters.
 * Chart type can switch between line and grouped bar.
 */

function readTrendData() {
    if (window.SMART_CFD_TRENDS) return window.SMART_CFD_TRENDS;
    const dataEl = document.getElementById('smartCfdTrendsData');
    if (!dataEl) return null;
    try {
        return JSON.parse(dataEl.textContent || '{}');
    } catch (error) {
        console.warn('Failed to parse Smart CFD trend data', error);
        return null;
    }
}

const trends = readTrendData();
if (trends) {
    window.SMART_CFD_TRENDS = trends;
}

const canvas = document.getElementById('trendChart');
const modeButtons = Array.from(document.querySelectorAll('[data-trend-mode]'));
const typeButtons = Array.from(document.querySelectorAll('[data-chart-type]'));
const yearSelect = document.getElementById('trendYearSelect');
const yearSelectWrap = document.querySelector('.trend-year-select-wrap');
let trendChart = null;
let currentMode = 'year';
let currentChartType = 'line';
let optionYear;
let chosenYear = '';

const palette = [
    '#2563eb',
    '#db2777',
    '#16a34a',
    '#f97316',
    '#7c3aed',
    '#0891b2',
    '#ca8a04',
    '#475569',
];

function availableYears() {
    const raw = (trends?.years || []).filter(Boolean);
    if (raw.length <= 1) return raw;
    const nowYear = new Date().getFullYear();
    const filtered = raw.filter(year => {
        if (year === chosenYear || year === trends?.default_year || Number(year) >= nowYear - 4) return true;
        const yd = trends?.yearly?.[year]?.trends || {};
        return Object.values(yd).some(arr => Array.isArray(arr) && arr.some(v => Number(v) > 0));
    });
    return filtered.length ? filtered : raw;
}

function fillYearOptions() {
    if (!yearSelect) return;
    const nowYear = new Date().getFullYear();
    if (optionYear === nowYear) return;
    optionYear = nowYear;
    const years = availableYears();
    yearSelect.innerHTML = '';
    years.forEach(year => {
        const option = document.createElement('option');
        option.value = year;
        option.textContent = Number(year) > nowYear ? `${year}（预排期）` : year;
        yearSelect.appendChild(option);
    });
    const latest = years.filter(year => Number(year) <= nowYear).sort().at(-1);
    yearSelect.value = years.includes(chosenYear) ? chosenYear : latest || trends?.default_year || years[0] || '';
}

function datasetFor(subdir, values, index) {
    const color = palette[index % palette.length];
    const label = (trends?.short_names || {})[subdir] || subdir.split('/').pop().trim();
    return {
        label,
        data: values || [],
        borderColor: color,
        backgroundColor: currentChartType === 'bar' ? `${color}b8` : `${color}20`,
        borderWidth: currentChartType === 'bar' ? 1 : 2,
        borderRadius: currentChartType === 'bar' ? 5 : 0,
        pointRadius: currentChartType === 'bar' ? 0 : 3,
        pointHoverRadius: currentChartType === 'bar' ? 0 : 5,
        tension: 0.28,
        fill: false,
    };
}

function setActiveMode(mode) {
    currentMode = mode;
    modeButtons.forEach(button => {
        button.classList.toggle('active', button.dataset.trendMode === mode);
    });
    if (yearSelectWrap) {
        yearSelectWrap.classList.toggle('is-hidden', mode !== 'year');
    }
}

function setActiveChartType(type) {
    currentChartType = type === 'bar' ? 'bar' : 'line';
    typeButtons.forEach(button => {
        button.classList.toggle('active', button.dataset.chartType === currentChartType);
    });
}

function currentChartData() {
    const subdirs = trends?.subdirs || [];
    if (currentMode === 'quarter') {
        const quarterData = trends?.quarters || {};
        return {
            labels: quarterData.labels || [],
            xTitle: '季度',
            datasets: subdirs.map((subdir, index) => datasetFor(
                subdir,
                (quarterData.trends || {})[subdir],
                index,
            )),
        };
    }

    const selectedYear = yearSelect?.value || trends?.default_year;
    const yearData = trends?.yearly?.[selectedYear] || {};
    return {
        labels: yearData.display_labels || yearData.labels || [],
        xTitle: `${selectedYear || ''} 年月份`,
        datasets: subdirs.map((subdir, index) => datasetFor(
            subdir,
            (yearData.trends || {})[subdir],
            index,
        )),
    };
}

function renderTrendChart() {
    if (!canvas) return;
    const chartData = currentChartData();
    const unavailable = typeof Chart !== 'function' || !chartData.labels.length || !chartData.datasets.length;
    const notice = document.getElementById('trendNotice');
    if (notice) notice.textContent = unavailable ? '当前年份暂无趋势数据或图表未加载' : '';
    if (unavailable) {
        trendChart?.destroy();
        trendChart = null;
        return;
    }

    if (trendChart) {
        trendChart.destroy();
    }

    trendChart = new Chart(canvas, {
        type: currentChartType,
        data: {
            labels: chartData.labels,
            datasets: chartData.datasets,
        },
        options: {
            responsive: true,
            maintainAspectRatio: true,
            aspectRatio: 2.45,
            interaction: {
                mode: 'index',
                intersect: false,
            },
            plugins: {
                legend: {
                    position: 'top',
                    labels: {
                        boxWidth: 12,
                        padding: 12,
                        font: { size: 11 },
                    },
                },
                tooltip: {
                    callbacks: {
                        title(items) {
                            return items[0]?.label || '';
                        },
                    },
                },
            },
            scales: {
                y: {
                    beginAtZero: true,
                    ticks: {
                        stepSize: 1,
                        precision: 0,
                    },
                    title: {
                        display: true,
                        text: '论文数量',
                    },
                },
                x: {
                    title: {
                        display: true,
                        text: chartData.xTitle,
                    },
                },
            },
        },
    });
}

if (trends && canvas) {
    fillYearOptions();
    setActiveMode('year');
    setActiveChartType('line');
    const panel = document.querySelector('.trend-panel');
    const notice = document.getElementById('trendNotice');
    let pendingScript = null;
    let attempts = 0;

    function showRetry() {
        if (!notice) return;
        notice.textContent = '趋势图加载失败，';
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'inline-scope-btn';
        retry.dataset.trendRetry = '1';
        retry.textContent = '重试';
        retry.addEventListener('click', openChart);
        notice.appendChild(retry);
    }

    function openChart() {
        if ((panel && !panel.open) || pendingScript) return;
        fillYearOptions();
        if (typeof Chart === 'function') {
            renderTrendChart();
            return;
        }

        const script = document.createElement('script');
        pendingScript = script;
        if (notice) notice.textContent = '正在加载趋势图…';
        const version = window.CHART_VERSION;
        let url = 'js/chart-4.4.9.umd.js' + (version ? '?v=' + encodeURIComponent(version) : '');
        // A timed-out request might still be pending in the browser cache.
        if (attempts) url += (version ? '&' : '?') + 'retry=' + attempts;
        attempts++;
        script.src = url;
        const timer = setTimeout(() => finish(false), 15000);
        function finish(loaded) {
            if (pendingScript !== script) return;
            clearTimeout(timer);
            pendingScript = null;
            script.onload = script.onerror = null;
            if (!loaded || typeof Chart !== 'function') {
                script.remove();
                showRetry();
                return;
            }
            if (notice) notice.textContent = '';
            if (!panel || panel.open) renderTrendChart();
        }
        script.onload = () => finish(true);
        script.onerror = () => finish(false);
        document.head.appendChild(script);
    }

    modeButtons.forEach(button => {
        button.addEventListener('click', () => {
            setActiveMode(button.dataset.trendMode || 'year');
            openChart();
        });
    });

    typeButtons.forEach(button => {
        button.addEventListener('click', () => {
            setActiveChartType(button.dataset.chartType || 'line');
            openChart();
        });
    });

    yearSelect?.addEventListener('change', () => {
        chosenYear = yearSelect.value;
        openChart();
    });

    // A tab may remain open or suspended across New Year's Day. Keep manual choices.
    let midnightTimer;
    function refreshCalendar() {
        if (midnightTimer) clearTimeout(midnightTimer);
        const now = new Date();
        if (optionYear !== now.getFullYear()) {
            fillYearOptions();
            if (panel?.open && trendChart) renderTrendChart();
        }
        if (panel?.open && !document.hidden) {
            const midnight = new Date(now.getTime());
            midnight.setHours(24, 0, 0, 50);
            midnightTimer = setTimeout(refreshCalendar, midnight - now);
        }
    }
    panel?.addEventListener('toggle', () => {
        openChart();
        refreshCalendar();
    });
    document.addEventListener?.('visibilitychange', refreshCalendar);
    window.addEventListener?.('pageshow', refreshCalendar);
    openChart();
    refreshCalendar();
}
