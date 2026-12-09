#!/usr/bin/env bash
# 每小时刷新个人工作台的情报快照：TrackCompass 采集一轮 → 导出 insights.json
#
# 为什么两步都要做（只做一步等于没做）：
#   采集只写库（trackcompass.db），页面读的是静态文件 data/insights.json。
#   不导出，页面永远不会变新；只导出不采集，导出的还是同一份旧数据。
#
# 为什么采集要调 Windows 的 python：
#   库在 D:（Windows 盘）且 sqlite 处于 WAL 模式。WSL 侧直接读写 DrvFs 上的库
#   会 disk I/O error（已实测），所以采集交给 Windows 解释器执行，WSL 只当启动器。
#   导出则必须走 WSL 的 python3 —— 它已经内置了「拷 db+-wal+-shm 到临时目录
#   再读」的退路（见 export_assistant_insights.open_ro）。
#
# 用法：
#   bash scripts/refresh_assistant_insights.sh          # 手工跑一轮
#   tail -f /tmp/tc_refresh.log                         # 看日志
#   LOG=/tmp/x.log bash scripts/refresh_assistant_insights.sh
#
# 退出码：0 = 两步都成功；1 = 采集或导出至少一步失败（cron 会按此记失败）

set -uo pipefail   # 故意不用 -e：采集失败也要继续导出，别因为一个源挂了就整轮不做

export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# cron 的 LANG 常为空，WSL 侧 python3 会退回 ascii 编码，
# print 中文直接 UnicodeEncodeError（导出脚本满屏中文）。这里兜住。
export LANG="${LANG:-C.UTF-8}"
export LC_ALL="${LC_ALL:-C.UTF-8}"

LOG="${LOG:-/home/pc/logs/tc_refresh.log}"
LOCK="/tmp/tc_refresh.lock"
TC_ROOT="/mnt/d/01code/business/trackcompass"
PY_WIN="/mnt/c/Users/PC/.workbuddy/binaries/python/envs/trackcompass/Scripts/python.exe"
EXPORT="/home/pc/deer-flow/scripts/export_assistant_insights.py"
LIMIT="${LIMIT:-20}"

# 日志放 $HOME 而不是 /tmp：WSL 重启会清 /tmp，事后就没法查「昨晚那轮为什么失败」
mkdir -p "$(dirname "$LOG")"

stamp() { date '+%Y-%m-%d %H:%M:%S'; }
say()   { echo "[$(stamp)] $*" >> "$LOG"; }

# 防重入：上一轮没跑完就跳过，别让两个采集同时写库
exec 9>"$LOCK"
if ! flock -n 9; then
  say "上一轮还在跑，本轮跳过"
  exit 0
fi

say "===== 开始刷新（limit=$LIMIT）====="

if [ ! -x "$PY_WIN" ]; then
  say "✗ 找不到 Windows 解释器：$PY_WIN"
  exit 1
fi
if [ ! -d "$TC_ROOT" ]; then
  say "✗ 找不到 TrackCompass 目录：$TC_ROOT"
  exit 1
fi

# ── 1) 采集一轮 ────────────────────────────────────────────────────────
# 单源失败不阻断整轮（runner 内部按源隔离，失败会计入报告而不是抛异常）
COLLECT_WIN="$(/usr/bin/wslpath -w "$TC_ROOT/scripts/collect_signals.py")"
cd "$TC_ROOT" || exit 1
"$PY_WIN" "$COLLECT_WIN" --limit "$LIMIT" >> "$LOG" 2>&1
rc_collect=$?
say "采集退出码=$rc_collect"

# ── 2) 导出快照 ────────────────────────────────────────────────────────
# 哪怕采集失败也导一次：至少 generated_at 会刷新，
# 页面上的「快照 X 小时前」不会一直挂着昨天的（内容不变但时间诚实）
/usr/local/bin/python3 "$EXPORT" >> "$LOG" 2>&1
rc_export=$?
say "导出退出码=$rc_export"

# 日志只留最近 2000 行，避免 /tmp 无限长
tail -n 2000 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"

say "===== 结束（采集=$rc_collect 导出=$rc_export）====="

[ "$rc_collect" -eq 0 ] && [ "$rc_export" -eq 0 ] && exit 0
exit 1
