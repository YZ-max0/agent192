#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f proxy.pid ]; then echo "no pid file"; exit 0; fi
pid="$(cat proxy.pid)"
if kill -0 "$pid" 2>/dev/null; then kill "$pid"; echo "stopped: $pid"; else echo "not running: $pid"; fi
rm -f proxy.pid
