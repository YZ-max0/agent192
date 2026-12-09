#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LDS 用户与权限 · MCP Server (FastMCP)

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
from tools_read import lds_get_user, lds_find_user, lds_list_refs, lds_diagnose_user
from tools_write import (lds_create_user, lds_update_user, lds_delete_user,
                         lds_manage_group)
from tools_guide import lds_check_factory, lds_suggest_next
from tools_rolearea import lds_get_role_areas, lds_set_role_areas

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


# ==================== 只读工具 ====================

@mcp.tool()
def get_user(userName: str = None, userId: int = None) -> str:
    """读取一个 LDS 用户的完整信息，包含基础字段、全部工厂绑定、菜单角色、数据角色，以及健康摘要。

    所有写操作的前置步骤。注意：LDS 详情接口对无角色用户会返回 500，本工具已容错并标记 detailApiFailed。

    Args:
        userName: 登录账号（与 userId 二选一）
        userId: 用户主键（与 userName 二选一）
    """
    return _wrap(lambda c: lds_get_user(c, user_id=userId, user_name=userName))


@mcp.tool()
def find_user(keyword: str = None, factoryId: int = None, groupId: int = None,
              status: int = None, limit: int = 20) -> str:
    """按条件查找 LDS 用户。

    三个筛选条件的底层接口不同（这是 LDS 的实现特点），本工具已封装：
    keyword 走用户列表接口，factoryId 走 getUsers，groupId 走用户组成员接口。
    无条件且结果过多时返回 truncated=true 而不是截断数据。

    Args:
        keyword: 账号或姓名，模糊匹配
        factoryId: 按工厂筛选
        groupId: 按用户组筛选
        status: 1=启用 0=禁用
        limit: 返回上限，默认 20，最大 100
    """
    return _wrap(lambda c: lds_find_user(c, keyword=keyword, factory_id=factoryId,
                                         group_id=groupId, status=status, limit=limit))


@mcp.tool()
def list_refs(refType: str, keyword: str = None) -> str:
    """查询 LDS 参照数据，用于配置前了解有哪些可选值。返回结果带中文名称。

    Args:
        refType: factory=工厂 menuRole=菜单角色 dataRole=数据角色 area=库区 group=用户组
        keyword: 名称或编码模糊过滤
    """
    return _wrap(lambda c: lds_list_refs(c, refType, keyword=keyword))


@mcp.tool()
def diagnose_user(userName: str = None, userId: int = None) -> str:
    """诊断一个 LDS 用户的权限配置问题。专治「能登录但进去什么都看不到」。

    返回 verdict（结论码）、severity（严重级别）、findings（逐条发现）、fix_plan（修复步骤）。
    这是排查登录后空白问题的首选工具，不要自己组合多个查询。

    Args:
        userName: 登录账号
        userId: 用户主键
    """
    return _wrap(lambda c: lds_diagnose_user(c, user_id=userId, user_name=userName))


# ==================== 写工具 ====================

@mcp.tool()
def create_user(userName: str, name: str, password: str, bindings: list,
                status: int = 1, position: str = None, contact: str = None,
                email: str = None, remark: str = None) -> str:
    """创建 LDS 用户并原子绑定工厂角色。写操作，需服务端开启 LDS_ALLOW_WRITE。

    工具内部会：校验密码>=6位、检查账号唯一、校验角色存在性、强制补全 idCard 空串
    （不补会导致整单失败）、创建后回读验证。

    Args:
        userName: 登录账号，全局唯一
        name: 姓名
        password: 明文密码，至少 6 位
        bindings: 工厂角色绑定列表，至少一条。每项含 factoryId(必填)、factoryName、menuRoleIds(数组)、dataRoleIds(数组)、idCard
        status: 1=启用（默认）0=禁用
        position: 职位
        contact: 联系方式
        email: 邮箱
        remark: 说明
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_create_user(c, userName, name, password, bindings,
                                           status=status, position=position,
                                           contact=contact, email=email, remark=remark))


@mcp.tool()
def update_user(userId: int, patch: dict = None, bindings: list = None) -> str:
    """安全地修改 LDS 用户。写操作，需服务端开启 LDS_ALLOW_WRITE。

    工具内部会：读取现状 → 合并变更 → 组装完整 factoryRoleList → 提交 → 回读比对。

    重要限制：patch 只接受 name 和 status 两个字段。传 password/userName/email/position/
    contact/remark 会被明确拒绝（LDS 原生接口会静默忽略这些字段但返回成功）。
    不传 bindings 表示保持现有绑定不变——这正是避免权限被清空的关键。

    Args:
        userId: 用户主键
        patch: 只允许 name 和 status
        bindings: 完整的新绑定列表（全量，不是增量）。不传则保持现有绑定。传空数组会被拒绝。
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_update_user(c, userId, patch=patch, bindings=bindings))


@mcp.tool()
def delete_user(userIds: list, confirm: bool = False) -> str:
    """删除 LDS 用户。写操作，需服务端开启 LDS_ALLOW_WRITE，且必须传 confirm=true。

    工具内部会：先读取并记录账号名（删除后查不到）、自动跳过 id=1（系统硬编码不可删）、
    报告遗留的用户组关联（LDS 不会自动清理）、删除后回读确认。

    Args:
        userIds: 要删除的用户 ID 列表
        confirm: 必须为 true 才执行
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_delete_user(c, userIds, confirm=confirm))


@mcp.tool()
def manage_group(action: str, groupId: int = None, groupCode: str = None,
                 groupName: str = None, status: int = None,
                 userIds: list = None) -> str:
    """LDS 用户组的全部操作。写操作，需服务端开启 LDS_ALLOW_WRITE。

    action 取值：create / rename / setMembers / addMembers / removeMember / delete / setStatus

    注意：groupCode 创建后不可修改（只能改 groupName）；
    所有修改操作都会自动带全现有成员，避免 LDS 的先删后建把成员清空。

    Args:
        action: create / rename / setMembers / addMembers / removeMember / delete / setStatus
        groupId: 用户组 ID（rename 及以后的操作必填）
        groupCode: 组编码，create 时必填，唯一
        groupName: 组名称，create/rename 时必填
        status: setStatus 时填 1 或 0
        userIds: setMembers/addMembers 传用户 ID 列表；removeMember 传要移除的用户 ID
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_manage_group(c, action, group_id=groupId,
                                            group_code=groupCode,
                                            group_name=groupName,
                                            status=status,
                                            user_ids=userIds))


@mcp.tool()
def check_factory(factoryId: int = None) -> str:
    """对某个工厂做整厂体检：把该工厂下的用户、角色、绑定全查一遍，给出问题清单。

    这是「主动引导」的基础——不知道现状就没法告诉人下一步做什么。
    建议在做任何配置前先调一次，了解当前状态。

    Args:
        factoryId: 工厂 ID。不传时若系统只有一个工厂会自动选中；多个工厂则返回列表让人选。
    """
    return _wrap(lambda c: lds_check_factory(c, factory_id=factoryId))


@mcp.tool()
def suggest_next(factoryId: int = None) -> str:
    """基于整厂体检结果，给出「下一步该做什么」，按优先级排序。

    返回 verdict（DONE / MINOR / HAS_WORK / URGENT）+ 有序待办清单。
    这是「正向引导」的核心——不等人问，主动告诉人该干什么。

    Args:
        factoryId: 工厂 ID。不传时自动处理。
    """
    return _wrap(lambda c: lds_suggest_next(c, factory_id=factoryId))

@mcp.tool()
def get_role_areas(roleId: int) -> str:
    """查询一个数据角色绑定了哪些库区。只读。

    返回该角色绑定的库区列表（含编码和名称）。用于：
    - 确认某个数据角色能管哪些库区
    - 在修改用户权限前，先弄清角色覆盖范围

    注意：「数据角色决定管哪些库区」——用户本身不直接绑库区，是通过角色的。

    Args:
        roleId: 数据角色的 ID
    """
    return _wrap(lambda c: lds_get_role_areas(c, roleId))


@mcp.tool()
def set_role_areas(roleId: int, areaIds: list, confirm: bool = False,
                   confirmAll: bool = False) -> str:
    """设置一个数据角色绑定的库区。⚠️ 高危写操作，全量覆盖。

    **这是全量覆盖，不是追加**：传什么库区就绑什么库区，没传的库区会被解除绑定。
    传空数组会拒绝执行（要传 confirmAll=True 才真清空）。

    源码依据 SysRoleServiceImpl.updateAreaRole 第 160-162 行：
    后端会先 remove 掉该角色的全部 sys_role_area，再 saveBatch 传入的列表，
    **不管 type 是 R(库区) 还是 A(区域)**。本工具会自动把原有的 A 型区域
    绑定原样带回去，并在回读后核对区域有没有丢。
    改完会同步刷新 Redis 缓存，立即生效。

    正确用法：
    1. 先调 get_role_areas 看现有绑定
    2. 把「原有的 + 要加的 - 要减的」组成完整库区列表
    3. 传 confirm=True 执行

    Args:
        roleId: 数据角色的 ID
        areaIds: 完整的库区 ID 列表（全量）
        confirm: 必须为 True 才执行
        confirmAll: 只有确实要把该角色的库区全部解绑时才传 True
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_set_role_areas(c, roleId, areaIds,
                                              confirm=confirm,
                                              confirm_all=confirmAll))

if __name__ == "__main__":
    sys.stderr.write("[lds-mcp] user base=%s user=%s allow_write=%s\n"
                     % (BASE_URL, USERNAME, ALLOW_WRITE))
    sys.stderr.flush()
    mcp.run()
