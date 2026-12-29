#!/bin/bash
set -euo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

APP_DIR="$(cd "$(dirname "$0")/../Resources/app" && pwd)"
DATA_ROOT="${HOME}/Library/Application Support/OnmyojiConsole"
WORK_DIR="${DATA_ROOT}/app"
VENV_DIR="${DATA_ROOT}/.venv"
LOG_DIR="${DATA_ROOT}/logs"
PORT="${ONMYOJI_GUI_PORT:-17890}"
HOST_LOCAL="127.0.0.1"
URL="http://${HOST_LOCAL}:${PORT}"

mkdir -p "${DATA_ROOT}" "${LOG_DIR}"

# 如果服务已经在运行，直接打开浏览器控制台
if curl -fsS --max-time 1 "${URL}/api/health" >/dev/null 2>&1; then
    open "${URL}"
    exit 0
fi

# 将应用文件同步到可写目录（升级时自动保留 configs/ 与 logs/）
BUNDLE_VER_FILE="${APP_DIR}/.bundle_version"
LOCAL_VER_FILE="${WORK_DIR}/.bundle_version"
NEED_SYNC=0
if [ ! -d "${WORK_DIR}" ] || [ ! -f "${LOCAL_VER_FILE}" ]; then
    NEED_SYNC=1
elif [ -f "${BUNDLE_VER_FILE}" ] && ! cmp -s "${BUNDLE_VER_FILE}" "${LOCAL_VER_FILE}"; then
    NEED_SYNC=1
fi

if [ "${NEED_SYNC}" -eq 1 ]; then
    mkdir -p "${WORK_DIR}"
    rsync -a --delete \
        --exclude 'configs/' \
        --exclude 'logs/' \
        --exclude 'captures/' \
        --exclude '.venv/' \
        "${APP_DIR}/" "${WORK_DIR}/"
    mkdir -p "${WORK_DIR}/configs" "${WORK_DIR}/logs"
fi

# 查找 Python 3.12+
find_python() {
    local candidates=(
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.13"
        "/usr/local/bin/python3.12"
        "/usr/local/bin/python3.13"
        "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
        "$(command -v python3.12 2>/dev/null || true)"
        "$(command -v python3.13 2>/dev/null || true)"
        "$(command -v python3 2>/dev/null || true)"
    )
    for py in "${candidates[@]}"; do
        if [ -n "${py}" ] && [ -x "${py}" ]; then
            if "${py}" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1; then
                echo "${py}"
                return 0
            fi
        fi
    done
    return 1
}

# 首次初始化或缺少依赖时，在终端中展示清晰安装进度
VENV_PY="${VENV_DIR}/bin/python"
ENV_READY=0
if [ -x "${VENV_PY}" ]; then
    if "${VENV_PY}" -c "import cv2, numpy, adbutils, rapidocr_onnxruntime, textual" >/dev/null 2>&1; then
        ENV_READY=1
    fi
fi

if [ "${ENV_READY}" -eq 0 ]; then
    SYS_PY="$(find_python || true)"
    if [ -z "${SYS_PY}" ]; then
        osascript -e 'display dialog "未检测到 Python 3.12 或更高版本。\n\n请先从 python.org 安装 Python 3.12（或使用 brew install python@3.12），安装完成后重新双击「Onmyoji Script」即可自动完成配置。" buttons {"知道了"} default button "知道了" with title "Onmyoji Script"' >/dev/null 2>&1 || true
        exit 1
    fi

    SETUP_SCRIPT="${DATA_ROOT}/first_run_setup.command"
    cat > "${SETUP_SCRIPT}" <<EOF
#!/bin/bash
set -e
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:\${PATH:-}"
echo "=========================================="
echo "  Onmyoji Script - 首次运行环境初始化"
echo "=========================================="
echo ""
echo "[1/3] 正在创建独立运行环境..."
"${SYS_PY}" -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true

echo "[2/3] 正在安装运行依赖（约需 1~2 分钟，请勿关闭窗口）..."
"${VENV_DIR}/bin/pip" install -e "${WORK_DIR}"

echo ""
echo "[3/3] 初始化完成！正在启动Onmyoji Script..."
nohup "${VENV_DIR}/bin/python" "${WORK_DIR}/scripts/gui.py" --remote --no-tunnel --port "${PORT}" > "${LOG_DIR}/gui.log" 2>&1 &
sleep 1.5
echo "已启动！您现在可以关闭此终端窗口，下次直接双击应用图标即可秒开。"
EOF
    chmod +x "${SETUP_SCRIPT}"
    open "${SETUP_SCRIPT}"
    exit 0
fi

# 后台启动 Web GUI 并自动打开浏览器
cd "${WORK_DIR}"
nohup "${VENV_PY}" "${WORK_DIR}/scripts/gui.py" --remote --no-tunnel --port "${PORT}" > "${LOG_DIR}/gui.log" 2>&1 &

for _ in $(seq 1 30); do
    if curl -fsS --max-time 1 "${URL}/api/health" >/dev/null 2>&1; then
        break
    fi
    sleep 0.25
done
open "${URL}"
