#!/usr/bin/env bash
# 快速启动脚本（Linux/macOS）
set -euo pipefail

echo "DailyPaper 快速启动"
echo ""

BASE_PYTHON="${DAILYPAPER_PYTHON:-python3}"
if ! command -v "$BASE_PYTHON" >/dev/null 2>&1; then
    echo "未找到可用的 Python ($BASE_PYTHON)，请先安装" >&2
    exit 1
fi
echo "Python 已就绪: $("$BASE_PYTHON" --version)"

if [[ -n "${DAILYPAPER_VENV_DIR:-}" ]]; then
    VENV_DIR="$DAILYPAPER_VENV_DIR"
elif [[ -x ".venv/bin/python" ]]; then
    VENV_DIR=".venv"
elif [[ -x "venv/bin/python" ]]; then
    VENV_DIR="venv"
else
    VENV_DIR=".venv"
fi

VENV_PYTHON="${DAILYPAPER_VENV_PYTHON:-$VENV_DIR/bin/python}"
if [[ ! -x "$VENV_PYTHON" ]]; then
    echo "创建虚拟环境 ($VENV_DIR)..."
    "$BASE_PYTHON" -m venv "$VENV_DIR"
fi

if [[ "${DAILYPAPER_SKIP_INSTALL:-0}" != "1" ]]; then
    echo "安装项目与开发依赖..."
    if [[ -n "${DAILYPAPER_PIP_ARGS:-}" ]]; then
        # shellcheck disable=SC2086
        "$VENV_PYTHON" -m pip install $DAILYPAPER_PIP_ARGS
    else
        "$VENV_PYTHON" -m pip install -e ".[dev]"
    fi
fi

echo ""
echo "运行回归测试..."
if [[ -n "${DAILYPAPER_PYTEST_ARGS:-}" ]]; then
    # shellcheck disable=SC2086
    "$VENV_PYTHON" -m pytest $DAILYPAPER_PYTEST_ARGS
else
    "$VENV_PYTHON" -m pytest -q
fi

if [[ "${DAILYPAPER_SKIP_BUILD:-0}" != "1" ]]; then
    echo "构建静态网页..."
    "$VENV_PYTHON" scripts/generate_html.py
fi

echo ""
echo "完成！在浏览器中打开 docs/index.html 查看效果"
