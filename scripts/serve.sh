#!/usr/bin/env bash
#
# serve.sh — Unified DeerFlow service launcher
#
# Usage:
#   ./scripts/serve.sh [--dev|--prod] [--daemon] [--stop|--restart]
#
# Modes:
#   --dev       Development mode with hot-reload (default)
#   --prod      Production mode, pre-built frontend, no hot-reload
#   --daemon    Run all services in background (nohup), exit after startup
#
# Actions:
#   --skip-install        Skip dependency installation (faster restart)
#   --skip-frontend-build With --prod, reuse the existing .next build via `next start`
#                         instead of `next build` (opt-in; fails if no build exists)
#   --stop                Stop all running services and exit
#   --restart             Stop all services, then start with the given mode flags
#
# Examples:
#   ./scripts/serve.sh --dev                 # Gateway dev, hot reload
#   ./scripts/serve.sh --prod                # Gateway prod
#   ./scripts/serve.sh --dev --daemon        # Gateway dev, background
#   ./scripts/serve.sh --stop                # Stop all services
#   ./scripts/serve.sh --restart --dev       # Restart dev services
#
# Must be run from the repo root directory.

set -e

REPO_ROOT="$(builtin cd "$(dirname "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd -P)"
cd "$REPO_ROOT"

_pick_python() {
    local candidate
    for candidate in python3 python py; do
        # Probe through `env` as well: the frontend is launched as
        # `env PORT=3000 "$DEERFLOW_PNPM_PYTHON" ...` (FRONTEND_CMD below), and on
        # Windows/Git Bash the Microsoft Store python aliases under WindowsApps
        # are skipped by Bash's own PATH lookup yet still resolved (and fail to
        # exec) inside /usr/bin/env. A bare "$candidate" probe passes while the
        # real launch dies with: env: 'python3': No such file or directory
        if command -v "$candidate" >/dev/null 2>&1 \
            && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info.major >= 3 else 1)' >/dev/null 2>&1 \
            && env "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info.major >= 3 else 1)' >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

# ── Load .env ────────────────────────────────────────────────────────────────

# .env is data, not a script: sourcing it turned `$$` into this shell's PID, ran
# backticks and `$(...)`, and ran the second word of an unquoted value with a
# space as a command. dotenv_exports.py parses it like python-dotenv, keeping the
# launcher's `$NAME` / `${NAME:-default}` / leading `~` expansion and its
# precedence over inherited variables, and prints shell-quoted exports.
if [ -f "$REPO_ROOT/.env" ]; then
    if ! DOTENV_PYTHON="$(_pick_python)"; then
        echo "✗ Python 3 is required to read .env." >&2
        exit 1
    fi
    DOTENV_EXPORTS="$("$DOTENV_PYTHON" "$REPO_ROOT/scripts/dotenv_exports.py" "$REPO_ROOT/.env")" || exit 1
    eval "$DOTENV_EXPORTS"
    unset DOTENV_PYTHON DOTENV_EXPORTS
fi

# ── Argument parsing ─────────────────────────────────────────────────────────

DEV_MODE=true
DAEMON_MODE=false
SKIP_INSTALL=false
SKIP_FRONTEND_BUILD=false
ACTION="start"   # start | stop | restart

for arg in "$@"; do
    case "$arg" in
        --dev)     DEV_MODE=true ;;
        --prod)    DEV_MODE=false ;;
        --daemon)  DAEMON_MODE=true ;;
        --skip-install) SKIP_INSTALL=true ;;
        --skip-frontend-build) SKIP_FRONTEND_BUILD=true ;;
        --stop)    ACTION="stop" ;;
        --restart) ACTION="restart" ;;
        *)
            echo "Unknown argument: $arg"
            echo "Usage: $0 [--dev|--prod] [--daemon] [--skip-install] [--skip-frontend-build] [--stop|--restart]"
            exit 1
            ;;
    esac
done

# ── Guard: systemd 托管时拒绝 --daemon ──────────────────────────────────────
# 2026-10-29（本机事故）：另一个会话按「起服须 setsid 脱离会话」的老约定执行
#   setsid nohup ./scripts/serve.sh --dev --daemon --skip-install > logs/serve-*.log &
# 结果把 systemd 起的服务整批挤掉 —— 因为下面的 stop_all() 按「进程名 + 端口 +
# 仓库路径」灭进程，_is_deerflow_pid() 对 systemd 起的子进程同样成立（cwd 就在本
# 仓库），而执行者是 pc 身份，杀 pc 进程无需 root、也不报错。子进程死光后 serve.sh
# 末尾的 wait 立刻返回，make dev 以 0 退出，unit 记 "Deactivated successfully"
# （不是 failed，Restart=on-failure 救不了），服务于是脱离 systemd 监管。
#
# 因此：unit 处于 active 时不许再走 daemon 启动。要切换托管方式，先
#   systemctl stop deer-flow
# 确需绕过（例如排查 systemd 单元本身）：DEERFLOW_ALLOW_DAEMON_WITH_SYSTEMD=1
if $DAEMON_MODE && [ "$ACTION" != "stop" ] && [ "${DEERFLOW_ALLOW_DAEMON_WITH_SYSTEMD:-0}" != "1" ] \
   && command -v systemctl >/dev/null 2>&1; then
    _df_unit="${DEERFLOW_SYSTEMD_UNIT:-deer-flow.service}"
    if systemctl is-active --quiet "$_df_unit" 2>/dev/null; then
        echo ""
        echo "✗ 拒绝以 --daemon 启动：$_df_unit 正在运行并托管本工作区。"
        echo "  serve.sh 的 stop_all() 会连带杀掉 systemd 起的子进程，导致单元以"
        echo "  exit 0 悄悄退出、服务失去监管（这正是 2026-10-29 的故障形态）。"
        echo ""
        echo "  重启请用：  sudo systemctl restart deer-flow"
        echo "  改回手工托管：sudo systemctl stop deer-flow  然后重跑本命令"
        echo "  临时绕过：  DEERFLOW_ALLOW_DAEMON_WITH_SYSTEMD=1 $0 $*"
        echo ""
        exit 2
    fi
    unset _df_unit
fi

# ── Stop helper ──────────────────────────────────────────────────────────────

# Every deer-flow worktree (the main checkout + each linked worktree) hardcodes
# the same dev ports (8011/3000/2026), so a service started from ANY of them
# must be reclaimable from here — otherwise `make stop`/`make dev` in this
# worktree can neither kill nor take over a port held by a sibling worktree.
# DEERFLOW_ROOTS is that set of roots; processes living outside all of them
# (e.g. an unrelated project on port 3000) are still never touched.
# Sorted most-specific-first (longest path first): a linked worktree lives
# under the main checkout, so both roots are substrings of its files — checking
# the deeper root first attributes a reclaimed port to the right worktree.
DEERFLOW_ROOTS="$(
    {
        printf '%s\n' "$REPO_ROOT"
        git -C "$REPO_ROOT" worktree list --porcelain 2>/dev/null |
            awk '/^worktree /{sub(/^worktree /, ""); print}'  # whole line: paths are unquoted and may contain spaces
    } | awk 'NF && !seen[$0]++ {print length($0)"\t"$0}' | sort -rn | sed 's/^[0-9]*\t//'
)"

# True if PID has an open file/cwd under any deer-flow worktree root. The
# trailing slash keeps a sibling dir like ".../deer-flow-notes" from matching
# the ".../deer-flow" root.
_is_deerflow_pid() {
    local pid=$1 files root

    # Daemon children inherit DEERFLOW_DAEMON_ROOT from run_service. Checking
    # it (Linux only — macOS has no /proc) identifies processes like
    # next-server that lsof misses, so the name/port reaps in stop_all can
    # claim them.
    if [ -r "/proc/$pid/environ" ] &&
        tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | grep -Fxq "DEERFLOW_DAEMON_ROOT=$REPO_ROOT"; then
        return 0
    fi

    files=$(lsof -b -w -p "$pid" 2>/dev/null) || return 1
    while IFS= read -r root; do
        [ -n "$root" ] || continue
        case "$files" in
            *"$root"/*) return 0 ;;
        esac
    done <<< "$DEERFLOW_ROOTS"
    return 1
}

# Report ports about to be reclaimed from a *different* worktree, so stopping
# (or starting, which stops first) isn't silently killing someone else's run.
_report_reclaimed_ports() {
    local port pid files root owner
    for port in 8011 3000 2026; do
        for pid in $(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null); do
            _is_deerflow_pid "$pid" || continue
            files=$(lsof -b -w -p "$pid" 2>/dev/null)
            case "$files" in *"$REPO_ROOT"/*) continue ;; esac  # this worktree — normal
            owner=""
            while IFS= read -r root; do
                [ -n "$root" ] || continue
                case "$files" in *"$root"/*) owner="$root"; break ;; esac
            done <<< "$DEERFLOW_ROOTS"
            echo "  ↻ Reclaiming port $port from another worktree: ${owner:-?}"
            break
        done
    done
}

_kill_repo_processes() {
    local pattern=$1
    local pid
    local pids=""

    while IFS= read -r pid; do
        if [ -n "$pid" ] && _is_deerflow_pid "$pid"; then
            case " $pids " in
                *" $pid "*) ;;
                *) pids="$pids $pid" ;;
            esac
        fi
    # 20261104: 本机 WSL 的 procps `pgrep -f` 会挂死（实测进程仅 133 个也跑不完，
    # 40s 超时；按进程名 pgrep 同样 12s+ 不返回）。不加超时会让 stop_all 永久卡住，
    # 服务再也起不来。超时即视为"无匹配"，残留进程由后续 _kill_repo_port 按端口兜底。
    done < <(timeout 5 pgrep -f "$pattern" 2>/dev/null || true)

    if [ -n "$pids" ]; then
        kill $pids 2>/dev/null || true
    fi
}

_kill_repo_port() {
    local port=$1
    local pid
    local pids=""

    while IFS= read -r pid; do
        if [ -n "$pid" ] && _is_deerflow_pid "$pid"; then
            case " $pids " in
                *" $pid "*) ;;
                *) pids="$pids $pid" ;;
            esac
        fi
    done < <(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true)

    if [ -n "$pids" ]; then
        kill -9 $pids 2>/dev/null || true
    fi
}

_is_port_listening() {
    local port=$1

    if command -v lsof >/dev/null 2>&1; then
        if lsof -nP -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1; then
            return 0
        fi
    fi

    if command -v ss >/dev/null 2>&1; then
        if ss -ltn "( sport = :$port )" 2>/dev/null | tail -n +2 | grep -q .; then
            return 0
        fi
    fi

    if command -v netstat >/dev/null 2>&1; then
        if netstat -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "(^|[.:])${port}$"; then
            return 0
        fi
    fi

    return 1
}

_is_repo_nginx_pid() {
    local pid=$1
    local command
    local args

    command=$(ps -p "$pid" -o comm= 2>/dev/null) || return 1
    # nginx rewrites argv[0] for master/worker processes. On macOS,
    # `ps -o comm=` can report that rewritten form instead of the binary name.
    case "$command" in
        nginx|*/nginx|nginx:*) ;;
        *) return 1 ;;
    esac

    args=$(ps -p "$pid" -o args= 2>/dev/null) || return 1
    local root
    while IFS= read -r root; do
        [ -n "$root" ] || continue
        case "$args" in
            *"$root"/docker/nginx/nginx.local.conf*|*"$root"/*) return 0 ;;
        esac
    done <<< "$DEERFLOW_ROOTS"

    _is_deerflow_pid "$pid"
}

_kill_repo_nginx() {
    local pid
    local pids=""

    if [ -f "$REPO_ROOT/logs/nginx.pid" ]; then
        read -r pid < "$REPO_ROOT/logs/nginx.pid" || true
        if [ -n "$pid" ] && _is_repo_nginx_pid "$pid"; then
            pids="$pids $pid"
        fi
    fi

    while IFS= read -r pid; do
        if [ -n "$pid" ] && _is_repo_nginx_pid "$pid"; then
            case " $pids " in
                *" $pid "*) ;;
                *) pids="$pids $pid" ;;
            esac
        fi
    # 20261104: 同 _kill_repo_processes —— pgrep 在本机会挂死，加超时兜底。
    done < <(timeout 5 pgrep -f nginx 2>/dev/null || true)

    if [ -n "$pids" ]; then
        kill -9 $pids 2>/dev/null || true
    fi
}

_ports_in_use() {
    local port
    for port in 8011 3000 2026; do
        if timeout 5 lsof -nP -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1; then
            return 0
        fi
    done
    return 1
}

stop_all() {
    echo "Stopping all services..."
    _report_reclaimed_ports
    # 20261104: 本机读取 /proc/*/cmdline 会挂死（pgrep -f 实测 40s 不返回，
    # 按进程名 pgrep 也 12s+；而 lsof 仅 0.04s，读 /proc/*/fd 不受影响）。
    # 三个服务端口全空闲时，进程清理毫无必要 —— 直接跳过，避免 serve.sh
    # 永久卡死导致服务再也起不来。仅在端口确有监听时才走 pgrep 清理路径。
    if _ports_in_use; then
        _kill_repo_processes "uvicorn app.gateway.app:app"
        _kill_repo_processes "next dev"
        _kill_repo_processes "next start"
        _kill_repo_processes "next-server"
        # -s quit finds the master through the config's pid directive. A BIND_HOST
        # copy rendered by nginx-local-conf.sh keeps the same one, and the tracked
        # config also works for --stop, which skips rendering.
        nginx -c "$REPO_ROOT/docker/nginx/nginx.local.conf" -p "$REPO_ROOT" -s quit 2>/dev/null || true
        sleep 1
        _kill_repo_nginx
        # Force-kill any survivors still holding the service ports. 2026 is included
        # so a lingering nginx (or any deer-flow process) that _kill_repo_nginx did
        # not match by name still gets reclaimed — otherwise `make dev` fails its
        # nginx port preflight.
        _kill_repo_port 8011
        _kill_repo_port 3000
        _kill_repo_port 2026
    else
        echo "  (8011/3000/2026 均空闲，跳过进程清理)"
    fi
    # 20261104: docker 检查在本机也会间歇性挂住（同一脚本曾 0.5s 正常返回，
    # 之后无响应）。容器清理并非启动必需，超时即跳过，避免整体卡死。
    timeout 20 bash ./scripts/cleanup-containers.sh deer-flow-sandbox 2>/dev/null || true
    echo "✓ All services stopped"
}

# Validate the reusable frontend build before any stop_all runs, so start and
# restart never tear down a healthy stack only to fail here. --stop is exempt.
if [ "$ACTION" != "stop" ] && ! $DEV_MODE && $SKIP_FRONTEND_BUILD; then
    if [ ! -f "$REPO_ROOT/frontend/.next/BUILD_ID" ]; then
        echo "✗ --skip-frontend-build requires an existing frontend build."
        echo "  Run 'make start' once (full build), or: cd frontend && pnpm run build"
        exit 1
    fi
fi

# Resolve the nginx config before any stop_all too: an invalid BIND_HOST must
# not tear down a running stack. Gateway and frontend always bind loopback;
# nginx is the only entry point, as in the Docker stack.
if [ "$ACTION" != "stop" ]; then
    GATEWAY_STARTUP_TIMEOUT="${DEER_FLOW_GATEWAY_STARTUP_TIMEOUT-30}"
    if [[ ! "$GATEWAY_STARTUP_TIMEOUT" =~ ^[0-9]+$ ]] || ! [ "$GATEWAY_STARTUP_TIMEOUT" -gt 0 ] 2>/dev/null; then
        echo "✗ DEER_FLOW_GATEWAY_STARTUP_TIMEOUT must be a positive integer (seconds)." >&2
        exit 1
    fi
    NGINX_CONF="$(bash "$REPO_ROOT/scripts/nginx-local-conf.sh")" || exit 1
fi

# ── Action routing ───────────────────────────────────────────────────────────

if [ "$ACTION" = "stop" ]; then
    stop_all
    exit 0
fi

# The Gateway starts in backend/. Check an explicit selector there, and use
# that same directory for extras detection so a checkout file cannot shadow it.
CONFIG_LOOKUP_DIR="$REPO_ROOT"
if [ -n "$DEER_FLOW_CONFIG_PATH" ]; then
    CONFIG_LOOKUP_DIR="$REPO_ROOT/backend"
    if ! (cd "$CONFIG_LOOKUP_DIR" && [ -f "$DEER_FLOW_CONFIG_PATH" ]); then
        echo "✗ No DeerFlow config file found at DEER_FLOW_CONFIG_PATH=$DEER_FLOW_CONFIG_PATH (checked from $CONFIG_LOOKUP_DIR)."
        exit 1
    fi
elif [ ! -f "${DEER_FLOW_PROJECT_ROOT:-$REPO_ROOT}/config.yaml" ] && \
     [ ! -f backend/config.yaml ] && [ ! -f config.yaml ]; then
    echo "✗ No DeerFlow config file found."
    echo "  Run 'make setup' (recommended) or 'make config' to generate config.yaml."
    exit 1
fi

ALREADY_STOPPED=false
if [ "$ACTION" = "restart" ]; then
    stop_all
    sleep 1
    ALREADY_STOPPED=true
fi

# Mode label for banner
if $DEV_MODE; then
    MODE_LABEL="DEV (Gateway runtime, hot-reload enabled)"
else
    MODE_LABEL="PROD (Gateway runtime, optimized)"
fi

if $DAEMON_MODE; then
    MODE_LABEL="$MODE_LABEL [daemon]"
fi

# Resolve pnpm through the same runner used by make check/install. Exporting
# these values keeps paths with spaces intact when run_service invokes sh -c.
if ! DEERFLOW_PNPM_PYTHON="$(_pick_python)"; then
    echo "Python 3 is required to run pnpm."
    exit 1
fi
DEERFLOW_PNPM_RUNNER="$REPO_ROOT/scripts/pnpm.py"
export DEERFLOW_PNPM_PYTHON DEERFLOW_PNPM_RUNNER

# ── Frontend → Gateway addressing ────────────────────────────────────────────
# The Gateway is pinned to port 8011 below, but the frontend falls back to the
# upstream default http://127.0.0.1:8001 when this is unset
# (frontend/src/core/auth/gateway-config.ts). docker-compose sets it explicitly;
# a bare serve.sh run has no such safety net, so an unset value silently aims
# SSR auth at whatever else happens to own 8001 and every server-rendered page
# bounces back to /login. Same class of bug for the Next dev-server origin
# allowlist: a host that is not listed gets the SSR HTML but never hydrates.
if [ -z "${DEER_FLOW_INTERNAL_GATEWAY_BASE_URL:-}" ]; then
    export DEER_FLOW_INTERNAL_GATEWAY_BASE_URL="http://127.0.0.1:8011"
    echo "  Frontend gateway URL: $DEER_FLOW_INTERNAL_GATEWAY_BASE_URL (auto-derived)"
fi
if [ -z "${DEER_FLOW_DEV_ALLOWED_ORIGINS:-}" ]; then
    _df_dev_origins="localhost,127.0.0.1,::1"
    _df_lan_ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
    if [ -n "$_df_lan_ip" ]; then
        _df_dev_origins="$_df_dev_origins,$_df_lan_ip"
    fi
    export DEER_FLOW_DEV_ALLOWED_ORIGINS="$_df_dev_origins"
    unset _df_lan_ip
fi

# Frontend command
if $DEV_MODE; then
    FRONTEND_CMD='env PORT=3000 "$DEERFLOW_PNPM_PYTHON" "$DEERFLOW_PNPM_RUNNER" run dev --hostname 127.0.0.1'
    if $SKIP_FRONTEND_BUILD; then
        echo "  Note: --skip-frontend-build is ignored in dev mode (next dev does not build)."
    fi
elif $SKIP_FRONTEND_BUILD; then
    # The BUILD_ID preflight above already guarantees a reusable build exists.
    FRONTEND_CMD="env PORT=3000 BETTER_AUTH_SECRET=$($DEERFLOW_PNPM_PYTHON -c 'import secrets; print(secrets.token_hex(16))') \"\$DEERFLOW_PNPM_PYTHON\" \"\$DEERFLOW_PNPM_RUNNER\" run start --hostname 127.0.0.1"
else
    FRONTEND_CMD="env PORT=3000 BETTER_AUTH_SECRET=$($DEERFLOW_PNPM_PYTHON -c 'import secrets; print(secrets.token_hex(16))') \"\$DEERFLOW_PNPM_PYTHON\" \"\$DEERFLOW_PNPM_RUNNER\" run preview --hostname 127.0.0.1"
fi

# Runtime path defaults. Local `make dev` launches Gateway from `backend/`,
# so pin DeerFlow-owned state to the expected backend runtime directory and
# create it before uvicorn builds its reload exclude filter.
if [ -z "$DEER_FLOW_PROJECT_ROOT" ]; then
    export DEER_FLOW_PROJECT_ROOT="$REPO_ROOT"
fi

BACKEND_RUNTIME_HOME="$REPO_ROOT/backend/.deer-flow"
if [ -z "$DEER_FLOW_HOME" ]; then
    export DEER_FLOW_HOME="$BACKEND_RUNTIME_HOME"
fi

# `backend/sandbox` is excluded from uvicorn's reload watcher below. uvicorn only
# excludes an absolute path directly when it already exists as a directory;
# otherwise it globs the pattern, and Python 3.12's pathlib rejects absolute glob
# patterns with NotImplementedError, crashing `make dev` on a fresh checkout
# (#3459 / #3454). Creating it here keeps every absolute exclude on the is_dir path.
mkdir -p "$DEER_FLOW_HOME" "$BACKEND_RUNTIME_HOME" "$REPO_ROOT/backend/sandbox"
DEER_FLOW_HOME="$(cd "$DEER_FLOW_HOME" && pwd -P)"
BACKEND_RUNTIME_HOME="$(cd "$BACKEND_RUNTIME_HOME" && pwd -P)"
export DEER_FLOW_HOME

# Extra flags for uvicorn
if $DEV_MODE && ! $DAEMON_MODE; then
    GATEWAY_EXTRA_FLAGS="--reload --reload-include='*.yaml' --reload-include='.env' --reload-exclude='*.pyc' --reload-exclude='__pycache__' --reload-exclude='$REPO_ROOT/backend/sandbox' --reload-exclude='$DEER_FLOW_HOME' --reload-exclude='$BACKEND_RUNTIME_HOME'"
else
    GATEWAY_EXTRA_FLAGS=""
fi

# ── Stop existing services (skip if restart already did it) ──────────────────

if ! $ALREADY_STOPPED; then
    stop_all
    sleep 1
fi

bash "$REPO_ROOT/scripts/config-upgrade.sh"

# ── Install dependencies ────────────────────────────────────────────────────

# Resolve uv extras (postgres, etc.) from UV_EXTRAS or config.yaml so that
# `uv sync` does not wipe out optional dependencies on every restart. See
# scripts/detect_uv_extras.py and Issue #2754 for context. The detector
# whitelists extra names against `^[A-Za-z][A-Za-z0-9_-]*$`, so the unquoted
# splat below only sees valid uv argument tokens.
#
# Stderr is intentionally NOT redirected so the user sees:
#   - whitelist warnings (e.g. "ignoring invalid UV_EXTRAS entry ';'");
#   - detector crashes (e.g. unexpected Python error).
# If the detector fails, startup continues without extras.
UV_EXTRAS_FLAGS=""
# Resolve the probed Python before changing directories so a relative PATH
# entry still points to the executable we probed at the checkout root.
if DETECT_PYTHON="$(_pick_python)" && DETECT_PYTHON="$(command -v "$DETECT_PYTHON")"; then
    case "$DETECT_PYTHON" in
        /*|[A-Za-z]:/*) ;;
        */*) DETECT_PYTHON="$REPO_ROOT/$DETECT_PYTHON" ;;
    esac
    UV_EXTRAS_FLAGS=$(
        cd "$CONFIG_LOOKUP_DIR" && "$DETECT_PYTHON" "$REPO_ROOT/scripts/detect_uv_extras.py" || {
            echo "[serve.sh] detect_uv_extras.py failed (exit $?) — proceeding without extras" >&2
            echo ""
        }
    )
fi

if ! $SKIP_INSTALL; then
    echo "Syncing dependencies..."
    if [ -n "$UV_EXTRAS_FLAGS" ]; then
        echo "  • uv extras: $UV_EXTRAS_FLAGS"
    fi
    # `--all-packages` propagates extras into workspace members (deerflow-harness
    # in particular). Required for postgres extras — see PR #2584.
    # Intentionally unquoted to splat multiple `--extra X` pairs.
    (cd backend && uv sync --locked --quiet --all-packages $UV_EXTRAS_FLAGS) || { echo "✗ Backend dependency install failed"; exit 1; }
    (cd frontend && "$DEERFLOW_PNPM_PYTHON" "$DEERFLOW_PNPM_RUNNER" install --silent) || { echo "✗ Frontend dependency install failed"; exit 1; }
    echo "✓ Dependencies synced"
else
    echo "⏩ Skipping dependency install (--skip-install)"
fi

# ── Banner ───────────────────────────────────────────────────────────────────

echo ""
echo "=========================================="
echo "  Starting DeerFlow"
echo "=========================================="
echo ""
echo "  Mode: $MODE_LABEL"
if ! $DEV_MODE && $SKIP_FRONTEND_BUILD; then
    echo "  (frontend: reusing existing build)"
fi
echo ""
echo "  Services:"
echo "    Gateway     → localhost:8011  (REST API + agent runtime)"
echo "    Frontend    → localhost:3000  (Next.js)"
echo "    Nginx       → localhost:2026  (reverse proxy)"
echo ""

# ── Cleanup handler ──────────────────────────────────────────────────────────

cleanup() {
    local status="${1:-0}"
    trap - INT TERM
    echo ""
    stop_all
    exit "$status"
}

trap 'cleanup 130' INT
trap 'cleanup 143' TERM

# ── Helper: start a service ──────────────────────────────────────────────────

# run_service NAME COMMAND PORT TIMEOUT
# In daemon mode, wraps with nohup. Waits for port to be ready.
run_service() {
    local name="$1" cmd="$2" port="$3" timeout="$4"

    if _is_port_listening "$port"; then
        echo "✗ $name cannot start because port $port is already in use."
        echo "  If it belongs to this worktree, run 'make stop'; otherwise free the port manually."
        cleanup 1
    fi

    echo "Starting $name..."
    if $DAEMON_MODE; then
        # Tag the daemon so every descendant (pnpm → next → next-server)
        # carries DEERFLOW_DAEMON_ROOT in its environment, letting
        # _is_deerflow_pid recognize it at stop time.
        # setsid + `< /dev/null`: detach from the launching session so the
        # daemon survives terminal teardown. `next dev` exits(1) once its
        # controlling pty disappears; plain `nohup` is not enough because the
        # child still shares the session. setsid is Linux-only (util-linux),
        # so fall back to bare nohup where it is missing (e.g. macOS).
        local _setsid=""
        command -v setsid >/dev/null 2>&1 && _setsid="setsid"
        $_setsid nohup env DEERFLOW_DAEMON_ROOT="$REPO_ROOT" sh -c "$cmd" < /dev/null > /dev/null 2>&1 &
    else
        sh -c "$cmd" &
    fi

    bash ./scripts/wait-for-port.sh "$port" "$timeout" "$name" || {
        local logfile="logs/$(echo "$name" | tr '[:upper:]' '[:lower:]' | tr ' ' '-').log"
        echo "✗ $name failed to start."
        [ -f "$logfile" ] && tail -20 "$logfile"
        if [ "$name" = "Gateway" ]; then
            echo "  Check logs/gateway.log for startup errors. If Gateway is still initializing,"
            echo "  increase DEER_FLOW_GATEWAY_STARTUP_TIMEOUT (seconds; current: $GATEWAY_STARTUP_TIMEOUT)."
        fi
        cleanup 1
    }
    echo "✓ $name started on localhost:$port"
}

# ── Start services ───────────────────────────────────────────────────────────

mkdir -p logs
mkdir -p temp/client_body_temp temp/proxy_temp temp/fastcgi_temp temp/uwsgi_temp temp/scgi_temp

# 1. Gateway API
run_service "Gateway" \
    "cd backend && PYTHONPATH=. uv run --no-sync uvicorn app.gateway.app:app --host 127.0.0.1 --port 8011 $GATEWAY_EXTRA_FLAGS > ../logs/gateway.log 2>&1" \
    8011 "$GATEWAY_STARTUP_TIMEOUT"

# 2. Frontend
run_service "Frontend" \
    "cd frontend && $FRONTEND_CMD > ../logs/frontend.log 2>&1" \
    3000 300

# 3. Nginx
run_service "Nginx" \
    "nginx -g 'daemon off;' -c '$NGINX_CONF' -p '$REPO_ROOT' > logs/nginx.log 2>&1" \
    2026 10

# ── Ready ────────────────────────────────────────────────────────────────────

echo ""
echo "=========================================="
echo "  ✓ DeerFlow is running!  [$MODE_LABEL]"
echo "=========================================="
echo ""
echo "  🌐 http://localhost:2026"
if [ "${BIND_HOST:-127.0.0.1}" != "127.0.0.1" ]; then
    echo "  ⚠ Nginx also accepts connections on BIND_HOST=$BIND_HOST."
    echo "    Complete first-run setup at /setup before other machines can reach it."
fi
echo ""
echo "  Routing: Frontend → Nginx → Gateway"
echo "  API:     /api/langgraph/*  →  Gateway agent runtime"
echo "           /api/*              →  Gateway REST API (8011)"
echo ""
echo "  📋 Logs: logs/{gateway,frontend,nginx}.log"
echo ""

if $DAEMON_MODE; then
    echo "  🛑 Stop: make stop"
    # Detach — trap is no longer needed
    trap - INT TERM
else
    echo "  Press Ctrl+C to stop all services"
    wait
fi
