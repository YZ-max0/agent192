#!/usr/bin/env bash
# WorkBuddy 反代启动脚本（常驻由调用方保证；本机没有 systemd 单元，避免动 /etc）
set -euo pipefail
cd "$(dirname "$0")"

if [ -f proxy.pid ] && kill -0 "$(cat proxy.pid)" 2>/dev/null; then
  echo "already running: pid $(cat proxy.pid)"
  exit 0
fi

nohup setsid node src/proxy/cli.js start --config conf/config.json >> proxy.log 2>&1 &
echo $! > proxy.pid
sleep 1
if kill -0 "$(cat proxy.pid)" 2>/dev/null; then
  echo "started: pid $(cat proxy.pid), log: $(pwd)/proxy.log"
else
  echo "failed to start; tail of log:" >&2
  tail -20 proxy.log >&2
  exit 1
fi
