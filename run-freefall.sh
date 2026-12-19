#!/usr/bin/env bash
# Freefall + Token Plan 网关：在这台 Windows 机器上跑 computer-use 的实测脚本
# 用法：bash run-freefall.sh "你的任务描述" [dry-run|live]
# 默认 dry-run：只规划、只在屏幕上标注，不注入真实点击。live 需管理员权限注入输入。

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$ROOT/src-freefall"
PY="$SRC/.venv/Scripts/python.exe"

TASK="${1:-找到屏幕上的开始按钮并点击它}"
MODE="${2:-dry-run}"
PLANNER="${FREEFALL_PLANNER:-openai-compatible:qwen4-max}"
DECIDER="${FREEFALL_DECIDER:-local}"

# Token Plan 套餐专用：key 只走环境变量，不落盘；网关用专属域名（标准 dashscope 域名会 401）
export OPENAI_COMPATIBLE_API_KEY="${TOKEN_PLAN_API_KEY:?请先设置 TOKEN_PLAN_API_KEY 环境变量}"
export FREEFALL_OPENAI_COMPATIBLE_BASE_URL="${FREEFALL_BASE_URL:-https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1}"

# ROI 裁剪补丁（可选）：FREEFALL_ROI=on|off 时经 PYTHONPATH 注入 roi_hook（不改上游源码）
if [ -n "${FREEFALL_ROI:-}" ]; then
  export PYTHONPATH="$ROOT/roi_hook"
fi

MODE_FLAG="--dry-run"
[ "$MODE" = "live" ] && MODE_FLAG="--live --yes-live"

echo "planner=$PLANNER decider=$DECIDER mode=$MODE"
echo "task: $TASK"
cd "$SRC"
"$PY" -m freefall run "$MODE_FLAG" \
  --provider "$PLANNER" \
  --decider "$DECIDER" \
  --text "$TASK" \
  --max-turns 4 \
  --no-tap
