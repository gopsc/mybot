#!/usr/bin/env bash
# =============================================================================
# daemon-virt-sample.sh —— 立即演示「基于虚拟器件的后台采样线程（Daemon）」机制
#
# 机制回顾：
#   结构 SQL 里声明一张 Daemon 表后，引擎会为该传感器起一个【独立后台线程】，
#   按 interval 毫秒不停地 build/call 驱动、采样，并把最新样本发布到共享槽位
#   （v0、v1 … 外加 count）。动作脚本/消费者读到的只是“最新快照”；两次读取
#   之间后台线程从未停过。本脚本用 count 的跳变把这一点直观展示出来。
#
# 本演示全程 proto=virt（内存仿真器件），不接触任何真实硬件，无需 --allow-hardware。
# 复用仓库内置的 CHT8305 温湿度虚拟器件夹具：
#   tests/fixtures/virt/cht8305_virt.sql   (Daemon: th0, interval=50ms, 字段 T/H)
#
# 用法（Git Bash / WSL / Linux / macOS 均可）：
#   bash demos/daemon-virt-sample.sh
#   COUNT=8 INTERVAL_MS=500 bash demos/daemon-virt-sample.sh   # 自定义次数 / 间隔
#   可选环境变量：PYTHON=解释器路径  ROBOT=结构文件  NAME=采样变量名
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

# --- 选择 Python 解释器：PYTHON 环境变量 > .venv > python > python3 ---
if [ -n "${PYTHON:-}" ]; then
  PY="$PYTHON"
elif [ -x "$REPO_ROOT/.venv/bin/python" ]; then
  PY="$REPO_ROOT/.venv/bin/python"
elif [ -x "$REPO_ROOT/.venv/Scripts/python.exe" ]; then
  PY="$REPO_ROOT/.venv/Scripts/python.exe"
elif command -v python >/dev/null 2>&1; then
  PY="python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  echo "找不到 Python 解释器；请先安装 Python 3.11+，或用 PYTHON=... 指定。" >&2
  exit 1
fi

ROBOT="${ROBOT:-tests/fixtures/virt/cht8305_virt.sql}"
NAME="${NAME:-th0}"
COUNT="${COUNT:-5}"
INTERVAL_MS="${INTERVAL_MS:-800}"

if [ ! -f "$ROBOT" ]; then
  echo "找不到结构文件: $ROBOT （请在仓库根运行）" >&2
  exit 1
fi

echo "============================================================"
echo " 虚拟器件后台采样线程（Daemon）演示"
echo " 结构文件 : $ROBOT"
echo " 采样变量 : $NAME  (Daemon, interval=50ms, 字段 T/H)"
echo " 读取节奏 : 每 ${INTERVAL_MS}ms 读一次，共 ${COUNT} 次"
echo " 器件类型 : proto=virt —— 全内存仿真，无真实硬件"
echo "============================================================"
echo
echo ">>> daemon 每 50ms 采一拍；脚本每 ${INTERVAL_MS}ms 才读一次。"
echo ">>> 因此每次读到的 count 会跳变（读取间隙后台一直在采样），数值也在变化。"
echo

# sample 命令：在同一次激活内连续读 daemon 槽位。
# 注意这里只捕获 stdout（JSON）；stderr 上的 “VIRTUAL HARDWARE” 横幅会照常打印，
# 用来说明数据来自内存仿真模型。
OUT="$("$PY" -m pymybot sample --robot "$ROBOT" --name "$NAME" \
        --count "$COUNT" --interval-ms "$INTERVAL_MS" --timeout 60)"

echo
echo "------------------------------------------------------------"
printf '%3s  %8s  %12s  %12s  %s\n' "#" "count" "v0(T,degC)" "v1(H,%RH)" "dCount"
echo "------------------------------------------------------------"
printf '%s' "$OUT" | "$PY" -c '
import sys, json
d = json.load(sys.stdin)
rows = d.get("samples", [])
prev = None
def fmt(x):
    return "" if x is None else f"{x:.2f}"
for i, s in enumerate(rows, 1):
    c = s.get("count", 0)
    v0 = fmt(s.get("v0"))
    v1 = fmt(s.get("v1"))
    dc = "" if prev is None else f"+{(c - prev) % 0x7FFFFFFF}"
    prev = c
    print(f"{i:>3}  {c:>8}  {v0:>12}  {v1:>12}  {dc}")
'
echo "------------------------------------------------------------"
echo
echo "解读：count 列逐次大幅递增（约 = 读取间隔 / 50ms），而不是每次只 +1；"
echo "      这证明两次读取之间，daemon 后台线程一直在独立采样、持续发布新值。"
echo "      把 INTERVAL_MS 调到接近 50ms，count 就会每次约 +1（一拍一读）。"
echo
echo "本次演示未打开任何真实 I2C 设备——上表的 T/H 全部来自内存仿真模型。演示结束。"
