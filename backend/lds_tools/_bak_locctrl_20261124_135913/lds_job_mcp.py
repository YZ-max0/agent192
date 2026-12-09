#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LDS 定时任务 · MCP Server (FastMCP)

与 team_agent_mcp.py 同构，由 DeerFlow 以 stdio 方式拉起。

跑法：
  /home/pc/deer-flow/backend/.venv/bin/python /home/pc/deer-flow/backend/lds_tools/lds_mcp_server.py

环境变量：
  LDS_BASE_URL     LDS 服务地址，默认 http://192.168.1.153:8270/ldsapi
  LDS_USERNAME     登录账号
  LDS_PASSWORD     登录密码
  LDS_FACTORY      工厂 ID
  LDS_ALLOW_WRITE  是否允许写操作，默认 false
"""
import os
import sys
import json
import traceback

# 让同目录模块可导入（DeerFlow 拉起时 cwd 不一定是本目录）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.fastmcp import FastMCP

from lds_client import LdsClient, BASE, DEFAULT_LOGIN
from tools_job import (lds_list_jobs, lds_get_job, lds_audit_jobs,
                       lds_set_job_status, lds_job_precheck as _job_precheck)

BASE_URL = os.environ.get('LDS_BASE_URL', 'http://192.168.1.153:8270/ldsapi')
USERNAME = os.environ.get('LDS_USERNAME', DEFAULT_LOGIN['userName'])
PASSWORD = os.environ.get('LDS_PASSWORD', DEFAULT_LOGIN['password'])
FACTORY = os.environ.get('LDS_FACTORY', DEFAULT_LOGIN['factory'])
ALLOW_WRITE = os.environ.get('LDS_ALLOW_WRITE', 'false').lower() in ('1', 'true', 'yes')

mcp = FastMCP("lds")

_client = None
_client_error = None


def get_client():
    """惰性登录。失败时记录错误，由各工具返回可读信息，不让 server 崩掉。"""
    global _client, _client_error
    if _client is not None:
        return _client
    try:
        _client = LdsClient(base=BASE_URL,
                            login={'userName': USERNAME, 'password': PASSWORD,
                                   'factory': FACTORY})
        _client_error = None
        return _client
    except Exception as e:
        _client_error = str(e)
        raise


def _wrap(fn):
    """统一异常处理：任何异常都转成 ok=false 的 JSON，不抛给 MCP 层。"""
    try:
        c = get_client()
        out = fn(c)
        return json.dumps(out.to_dict(), ensure_ascii=False)
    except Exception as e:
        return json.dumps({
            'ok': False,
            'error_code': 'TOOL_ERROR',
            'message_for_user': '工具执行失败：%s' % e,
            'detail': traceback.format_exc(limit=3),
            '_client_error': _client_error,
        }, ensure_ascii=False)


def _write_guard():
    if not ALLOW_WRITE:
        return json.dumps({
            'ok': False,
            'error_code': 'WRITE_DISABLED',
            'message_for_user': '当前 MCP Server 运行在只读模式（LDS_ALLOW_WRITE=false），'
                                '写操作已被禁用。如需写操作，请设置环境变量 LDS_ALLOW_WRITE=true。',
            'suggestions': [],
        }, ensure_ascii=False)
    return None


# ==================== 定时任务（J1~J4） ====================

@mcp.tool()
def list_jobs(status: int = None, keyword: str = None) -> str:
    """列出 LDS 定时任务。只读。

    返回全部任务及启用/停用状态，并标出类名是否合法。
    注意：cronExpression 与实际执行频率无关；只能看到数据库状态，看不到运行时的 Redis 开关。

    Args:
        status: 1=只查启用，0=只查停用，不传=全部
        keyword: 任务类名模糊匹配，如 Plc
    """
    return _wrap(lambda c: lds_list_jobs(c, status=status, keyword=keyword))


@mcp.tool()
def get_job(jobId: int) -> str:
    """查单个定时任务的详情。只读。

    返回状态、描述、类名是否合法，以及它是不是核心任务/危险任务。
    查每个任务前必须先调这个，再决定要不要启停。

    Args:
        jobId: 任务 ID
    """
    return _wrap(lambda c: lds_get_job(c, jobId))


@mcp.tool()
def audit_jobs() -> str:
    """定时任务体检。只读。

    检查四类问题：
      1. 类名非法（空 / 含 $ / 不在 com.bq.lds.job 下）—— 任务永远不执行
      2. 核心任务被停用 —— 生产线相关动作停摆
      3. 会删数据的任务正在启用
      4. 没有描述的任务（无法判断用途）

    发版后、系统异常时、日常巡检时都该先跑这个。
    """
    return _wrap(lambda c: lds_audit_jobs(c))


@mcp.tool()
def set_job_status(jobId: int, action: str, confirm: bool = False,
                   reason: str = None) -> str:
    """启用或停止一个定时任务。⚠️ 高危写操作。

    **这会真实改变生产线状态**：启用核心任务会让设备开始动作，停止会让业务停摆。

    六道防线（任一不满足直接拒绝）：
      1. 必须 confirm=True
      2. action 只能是 start 或 stop
      3. 已经是目标状态则拒绝（避免无意义写）
      4. 类名非法则拒绝（启用了也不会执行）
      5. 核心任务 / 删数据任务必须提供 reason
      6. 写入后回读核对，不一致返回 PARTIAL_SUCCESS

    源码依据 LdsQuartzJobServiceImpl：resume/pause 同时改数据库 status 和 Redis 开关。
    **直接改数据库不生效，必须走这个工具。**

    Args:
        jobId: 任务 ID
        action: 'start' 启用 或 'stop' 停止
        confirm: 必须为 True 才执行
        reason: 启停核心任务或删数据任务时必须说明原因
    """
    # 只读模式下也要做预检：先跑一遍防线的只读部分，把风险和目标状态说清楚
    # 这样 AI 拿到的不是一句「只读模式」，而是「这是核心任务，需要 reason」
    # 注意：precheck 返回 str 或 None，不能走 _wrap（_wrap 期望 ToolResult 对象）
    try:
        pre = _job_precheck(get_client(), jobId, action, reason)
        if pre is not None:
            return pre
    except Exception as e:
        return json.dumps({'ok': False, 'error_code': 'TOOL_ERROR',
                           'message_for_user': '预检失败：%s' % e,
                           'suggestions': ['不要重试，报告给用户']}, ensure_ascii=False)

    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_set_job_status(c, jobId, action,
                                              confirm=confirm, reason=reason))

if __name__ == "__main__":
    sys.stderr.write("[lds-mcp] job base=%s user=%s allow_write=%s\n"
                     % (BASE_URL, USERNAME, ALLOW_WRITE))
    sys.stderr.flush()
    mcp.run()
