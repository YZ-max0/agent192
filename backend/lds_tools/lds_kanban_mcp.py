#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LDS 看板管理 · MCP Server (FastMCP)

与 lds_updown_mcp.py / lds_job_mcp.py 同构，由 DeerFlow 以 stdio 方式拉起。

跑法：
  /home/pc/deer-flow/backend/.venv/bin/python /home/pc/deer-flow/backend/lds_tools/lds_kanban_mcp.py

环境变量：
  LDS_BASE_URL     LDS 服务地址，默认 http://192.168.1.153:8270/ldsapi
  LDS_USERNAME     登录账号
  LDS_PASSWORD     登录密码
  LDS_FACTORY      工厂 ID
  LDS_ALLOW_WRITE  是否允许写操作，默认 false（本批全是只读工具）
"""
import os
import sys
import json
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.fastmcp import FastMCP

from lds_client import LdsClient, BASE, DEFAULT_LOGIN
from tools_kanban import (lds_list_kanban_boards, lds_get_kanban_overview,
                          lds_get_kanban_locations, lds_diagnose_kanban_location)

BASE_URL = os.environ.get('LDS_BASE_URL', 'http://192.168.1.153:8270/ldsapi')
USERNAME = os.environ.get('LDS_USERNAME', DEFAULT_LOGIN['userName'])
PASSWORD = os.environ.get('LDS_PASSWORD', DEFAULT_LOGIN['password'])
FACTORY = os.environ.get('LDS_FACTORY', DEFAULT_LOGIN['factory'])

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
            'message_for_user': '看板工具执行失败：%s' % e,
            'detail': traceback.format_exc(limit=3),
            '_client_error': _client_error,
        }, ensure_ascii=False)


# ==================== 只读工具 ====================

@mcp.tool()
def list_kanban_boards(keyword: str = None) -> str:
    """列出 LDS 库位看板。只读。

    【搜索关键词】list_kanban_boards / lds-kanban_list_kanban_boards
      board / 看板 / 看板列表 / 库位看板 / 有哪些看板

    【两个查询路径，后端行为不同，别混】
      不传 keyword → GET /dockSiteView/list
        固定只返回启用状态（op_status=1）的看板，按排序号升序，
        只带 id/name/svgData 三个字段，其它字段是 null。
      传 keyword   → GET /dockSiteView/page（name 包含匹配）
        能查出禁用的看板，返回完整字段（含分组、排序号）。

    【什么时候用它】
      用户问「有哪些看板」「XX 看板在不在」时先调这个拿 id。
      拿到 id 之后才能查看板详情、库位、做诊断。

    【它不会做的事】
      不改任何数据。看板的新增/修改/删除是后续批次的写工具，本工具没有。

    Args:
        keyword: 看板名称关键词（包含匹配）。不传则列出全部启用的看板。
    """
    return _wrap(lambda c: lds_list_kanban_boards(c, keyword=keyword))


@mcp.tool()
def get_kanban_overview(board: str = None) -> str:
    """看一块库位看板的实时概览。只读。

    【搜索关键词】get_kanban_overview / lds-kanban_get_kanban_overview
      overview / 看板概览 / 看板状态 / 满料 / 空闲 / 库存统计

    【返回什么】
      库位总数、满料数、空容器数、空闲数；
      本班次的出库/入库/上料/取消任务数；
      按物料的任务统计；看板上挂的备注与设备报警；同组看板 id。

    【班次口径】白班 08:30-20:30，其余时间算晚班。
      任务数只统计当前班次内创建的订单，跨班的查不到。

    【状态三态】空闲(0) / 满料(1) / 空容器(2)
      判定依据是「该库位有没有库存记录」+「material_code 是否为空」，
      不代表库存数量、也不代表能不能用。

    Args:
        board: 看板 id 或看板名称。名称会先精确匹配再唯一包含匹配，
               匹配到多个时会要求澄清。
    """
    return _wrap(lambda c: lds_get_kanban_overview(c, board))


@mcp.tool()
def get_kanban_locations(board: str = None, status: str = None,
                         limit: int = 50) -> str:
    """列出看板下每个库位节点的实时状态。只读。

    【搜索关键词】get_kanban_locations / lds-kanban_get_kanban_locations
      locations / 库位 / 库位状态 / 哪些库位空着 / 哪些满 / 节点

    【status 可选值】
      idle              空闲
      full              满料
      empty_container   空容器
      unbound           节点配了但没绑定库位（这类不参与统计）
      不传则返回全部（文字节点会自动排除）

    【limit】默认 50，最大 400。大看板（如一楼平库 350 个节点）建议配合 status 过滤。

    【注意】
      一个库位有多条库存记录时，看板只取第一条判定状态，其余不反映。
      所以状态和实际库存明细可能对不上，需要细查请用 diagnose_kanban_location。

    Args:
        board: 看板 id 或名称
        status: 状态过滤，见上
        limit: 最多返回多少条
    """
    return _wrap(lambda c: lds_get_kanban_locations(c, board, status=status,
                                                    limit=limit))


@mcp.tool()
def diagnose_kanban_location(board: str = None, nodeName: str = None,
                             locationId: int = None) -> str:
    """诊断看板上某个库位为什么显示成这个状态。只读。

    【搜索关键词】diagnose_kanban_location / lds-kanban_diagnose_kanban_location
      diagnose / 诊断 / 库位为什么 / 不显示 / 状态不对 / 异常

    【做四段对照】
      ① 节点配置：节点类型、绑没绑库位、当前状态
      ② 库存记录：该库位在 lds_material_inventory 里有几条、material_code 是否为空
      ③ 看板备注：locationsErrorList 里有没有挂这个节点的备注/报警
      ④ AGV 任务：本班次有没有以它为起点或终点的进行中任务

    【什么时候用它】
      用户说「这个库位怎么不显示货」「状态和实际不一样」「为什么是空闲」时。
      先调 get_kanban_locations 拿到节点名或库位 id，再调这个。

    【重要提醒】
      locationsErrorList 这个名字叫「异常库位」，但实际是
      【库位备注 + 看板配置的设备报警】的合集，不是系统判定的异常。
      别把它当故障列表念给用户。

    Args:
        board: 看板 id 或名称
        nodeName: 节点名（看板上显示的那个名字，如 2083）
        locationId: 或者直接给绑定的库位 id（lds_location_manage.id）
        nodeName 和 locationId 至少给一个；都给时优先 locationId。
    """
    return _wrap(lambda c: lds_diagnose_kanban_location(
        c, board, node_name=nodeName, location_id=locationId))


if __name__ == '__main__':
    mcp.run()
