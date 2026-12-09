#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LDS 用户模块 · MCP Server（FastMCP 版）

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
from tools_job import (lds_list_jobs, lds_get_job, lds_audit_jobs,
                       lds_set_job_status, lds_job_precheck as _job_precheck)
from tools_updown import (lds_list_updown_rules, lds_get_rule_detail,
                          lds_list_order_flows, lds_get_order_flow_process,
                          lds_audit_updown_rules)
from tools_updown_write import (lds_resolve_ref, lds_next_sequence_no,
                               lds_preview_create_rule, lds_apply_create_rule,
                               lds_preview_update_rule, lds_apply_update_rule)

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


# ==================== 上下料规则（U1~U5·全只读） ====================

@mcp.tool()
def list_updown_rules(ruleType: int = None, keyword: str = None) -> str:
    """列出 LDS 上下料规则（只返回主表元数据）。只读。

    ⚠️ 规则优先级 rulePriority 是「数字小的优先」（升序排序）。
    订单流程的 priority 则是「数字大的优先」，两者方向相反，别填反。

    【返回范围】只有主表字段（id/编码/名称/类型/优先级/启停）。
    它**不含**匹配条件和命中顺序，因此**看不出一条规则到底会不会命中**。

    【想看配置有没有问题】不要拿本工具的结果自己写脚本分析，
    直接调用 audit_updown_rules —— 它一次扫完全部检查，结果已分类。
    【想看单条详情】调用 get_updown_rule。
    【想按库区缩小范围】优先用 ruleType 或 keyword 过滤，避免一次拉 175 条。

    Args:
        ruleType: 0=上料 1=下料 2=空满交换，不传=全部
        keyword: 规则名称模糊匹配
    """
    return _wrap(lambda c: lds_list_updown_rules(c, rule_type=ruleType, keyword=keyword))


@mcp.tool()
def get_updown_rule(ruleId: int) -> str:
    """查一条上下料规则的完整配置：主表 + 匹配条件 + 命中顺序。只读。

    会自动检查并给出 warnings：
      - 匹配条件里是否用了「填了也不生效」的字段（物料分类/物料组/库龄等）
      - 是否有匹配条件被停用（停用无效，仍在生效）
      - 是否没有匹配条件 / 没有命中顺序
      - 命中顺序是否只有 1 条（无法自动换库区回退）
      - 命中顺序是否指定了订单流程（指定后起终点库区配置失效）
      - 命中顺序的 ruleSequence 是否有重复值或跳号

    【分段查询 —— 重要】
    全部 155 条一次返回约 20000 字符，会超过结果外置阈值，导致你只能看到摘要、
    看不到明细（然后就会漏报或编造）。所以本工具**默认只返回汇总计数**，
    要看明细必须指明范围，任何一次调用都保证在可读体积内：

      level="HIGH"    → 27 条高危，约 3800 字符
      level="MEDIUM"  → 6 条，约 1400 字符
      level="LOW"     → 110 条，约 14700 字符
      level="INFO"    → 12 条，约 2300 字符
      issueType="NO_MATCH_CONDITION" → 12 条，约 2000 字符（一次拿全）
      issueType="NO_SEQUENCE"        → 15 条，约 2400 字符（一次拿全）
      level="all"     → 全部 155 条，约 20000 字符，**会被外置，通常不要用**

    【正确用法】
      第一步：不带参数调用，拿到各级计数和类型清单。
      第二步：按需再调一次，指明 level 或 issueType 取明细。
      **不要为了看明细去写脚本读结果文件**，换参数再调一次即可。

    【何时用】已知具体是哪条规则、要看它的完整配置和隐患时。
    【若要检查全部规则】不要循环调用本工具，改用 audit_updown_rules（一次扫完）。

    Args:
        ruleId: 上下料规则 ID
    """
    return _wrap(lambda c: lds_get_rule_detail(c, ruleId))


@mcp.tool()
def list_order_flows(startAreaId: int = None, endAreaId: int = None) -> str:
    """按起终点库区查订单流程，结果已按 priority 降序（与源码一致）。只读。

    返回里会直接告诉你「实际会选中哪一条」——就是优先级最高的那条。

    ⚠️ is_default（是否默认）字段在上下料链路里不参与匹配，勾了也无效。
    要固定走某条流程，请在命中顺序里指定 orderTypeId，而不是靠 is_default。

    Args:
        startAreaId: 起点库区 ID
        endAreaId: 终点库区 ID
    """
    return _wrap(lambda c: lds_list_order_flows(c, start_area_id=startAreaId,
                                                end_area_id=endAreaId))


@mcp.tool()
def get_order_flow_process(orderTypeId: int) -> str:
    """查一个订单流程下的全部步骤。只读。

    会自动检查并给出 warnings：
      - 流程步骤为空（创建订单会直接抛异常）
      - 有步骤被停用（停用无效，仍会执行）
      - 第 1 步用了「与上一流程相同」（switch 缺 break 会穿透到错误分支）
      - 非 AGV 类型的步骤勾了「全局校验」（该开关不生效）

    Args:
        orderTypeId: 订单流程 ID
    """
    return _wrap(lambda c: lds_get_order_flow_process(c, orderTypeId))


@mcp.tool()
def audit_updown_rules(level: str = None, issueType: str = None) -> str:
    """上下料规则体检。只读，不改任何东西。

    【一次调用 = 扫完全部规则】
    本工具内部会自己遍历全部规则并逐条查询匹配条件和命中顺序（实测 175 条规则
    约 6 秒返回）。**不要为了体检再去循环调用 get_updown_rule，也不要自己写脚本
    解析 list_updown_rules 的结果** —— 那样更慢、更贵，而且必然漏掉下面这些检查。

    【它一次查出 7 类问题】
      1. 规则没有匹配条件 —— 永远匹配不上，静默放弃
      2. 匹配条件填了不生效的字段（物料分类/物料组/物料id/库龄/库龄比较符）
      3. 匹配条件被停用但仍在生效（停用无效）
      4. 规则没有命中顺序 —— 触发即报错
      5. 命中顺序只有 1 条 —— 无法自动换库区回退
      6. 命中顺序指定了订单流程 —— 起终点库区配置对那一步失效
      7. 优先级方向提示

    【返回结构】
    data.issues 是一个已经分好类的列表，每项含 level(HIGH/MEDIUM/LOW/INFO)、
    ruleId、ruleName、type、message。
    **直接读 issues 输出结论即可，不需要自己重新归类。**

    【何时用】
    变更后、排障前、日常巡检、以及用户问「有没有配错的地方」时，都该先跑这个。
    它比逐条查规则更全面：逐条查只能看到单条规则的问题，体检能看到全局分布
    （比如「全库有 12 条规则根本没有匹配条件」这种模式）。
    """
    return _wrap(lambda c: lds_audit_updown_rules(c, level=level, issue_type=issueType))


# ==================== 上下料【写工具·第一阶段】（全只读）====================

@mcp.tool()
def resolve_ref(refType: str, keyword: str) -> str:
    """把一个名称或编码解析成 ID。只读。

    ⚠️ 命中多个时**拒绝执行**并返回候选列表，不会替你挑一个。
    这是刻意的：库区/库位编码大量互为前缀（A1 与 A10），猜错会把货配到错误库区。

    Args:
        refType: area(库区) / location(库位) / containertype(容器类型) /
                 material(物料) / materialsort(物料分类) / materialgroup(物料组) / agvtype(AGV类型)
        keyword: 名称或编码，支持部分匹配
    """
    return _wrap(lambda c: lds_resolve_ref(c, refType, keyword))


@mcp.tool()
def next_sequence_no(ruleId: int) -> str:
    """查某条规则下一个可用的命中顺序号。只读。

    会同时报告：已用序号、是否有重复号、是否缺号（缺号往往意味着步骤被误删）。

    Args:
        ruleId: 上下料规则 ID
    """
    return _wrap(lambda c: lds_next_sequence_no(c, ruleId))


@mcp.tool()
def preview_create_rule(ruleType: int, ruleName: str, ruleCode: str,
                        matchConditions: list = None, sequences: list = None,
                        rulePriority: int = 1) -> str:
    """预演新建一条上下料规则。**只读，绝不写入**。

    返回完整预演 + confirmToken，人确认后再调 apply_create_rule 执行。

    **内置硬拦截（会直接拒绝）**：
      - 匹配条件里填物料分类/物料组/物料id/库龄 → 这些字段不生效
      - 规则编码或名称重复
      - 库区名匹配到多个候选 → 要求先明确

    **会自动给出警告**：
      - 命中顺序只有 1 条 → 无法回退到备选库区
      - 命中顺序指定了 orderTypeId → 该步库区配置失效
      - 没有匹配条件或没有命中顺序 → 配了不能用

    Args:
        ruleType: 0=上料 1=下料 2=空满交换
        ruleName: 规则名称
        ruleCode: 规则编码
        matchConditions: 匹配条件列表，如 [{"areaId": 123, "containerTypeId": 103}]
        sequences: 命中顺序列表，如 [{"areaName": "B库区"}, {"areaCode": "C"}]
                   没给 ruleSequence 会自动按顺序编号 1,2,3
        rulePriority: 规则优先级，数字小的优先，默认 1
    """
    return _wrap(lambda c: lds_preview_create_rule(c, ruleType, ruleName, ruleCode,
                                                 match_conditions=matchConditions,
                                                 sequences=sequences,
                                                 rule_priority=rulePriority))


@mcp.tool()
def apply_create_rule(confirmToken: str) -> str:
    """执行预演过的建规则方案。⚠️ 写操作，需服务端开启 LDS_ALLOW_WRITE。

    **必须先用 preview_create_rule 拿到 confirmToken**，不能凭空调用。
    token 一次性有效，有效期 10 分钟，用过即作废。

    执行顺序：建主表 → 建匹配条件 → 建命中顺序 → 回读逐项比对。
    任何一步失败都会反序删除已成功的部分，并逐条报告删了什么、哪些没删掉。

    **如果回滚不完整，会返回 PARTIAL_SUCCESS 并明确说「状态未知，需人工核对」**，
    绝不会说「应该已经清理干净了」。

    新规则一律以【停用】状态创建，不会自动生效。

    Args:
        confirmToken: preview_create_rule 返回的 confirmToken
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_apply_create_rule(c, confirmToken))


@mcp.tool()
def preview_update_rule(ruleId: int, newName: str = None, newCode: str = None,
                        newPriority: int = None, newRuleType: int = None,
                        matchConditions: list = None, sequences: list = None) -> str:
    """预演修改一条已有规则。**只读，绝不写入**。

    ⚠️ **修改已有规则属于高危操作**：后端更新匹配条件/命中顺序时，
    会把「没传的字段」显式置为 NULL。本工具已处理这个坑，但仍要人确认。

    返回 **before / after 对照表**，逐字段列出会改什么。
    确认后调 apply_update_rule(confirmToken) 执行。

    **注意**：传 matchConditions 或 sequences 是**全量替换**，不是追加。
    不传则保持原样不动。

    Args:
        ruleId: 要修改的规则 ID
        newName / newCode / newPriority / newRuleType: 主表字段，不传则不改
        matchConditions: 新的匹配条件列表（全量替换）；不传则不动
        sequences: 新的命中顺序列表（全量替换）；不传则不动
    """
    return _wrap(lambda c: lds_preview_update_rule(c, ruleId,
                                                 new_name=newName, new_code=newCode,
                                                 new_priority=newPriority,
                                                 new_rule_type=newRuleType,
                                                 match_conditions=matchConditions,
                                                 sequences=sequences))


@mcp.tool()
def apply_update_rule(confirmToken: str) -> str:
    """执行预演过的修改方案。⚠️ 写操作。

    必须先用 preview_update_rule 拿 token。一次性，10 分钟过期。

    执行后强制回读比对：主表逐字段比，子表比条数。
    **不一致返回 PARTIAL_SUCCESS 并明说「数据库可能处于半完成状态」**。

    Args:
        confirmToken: preview_update_rule 返回的 token
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_apply_update_rule(c, confirmToken))


if __name__ == "__main__":
    sys.stderr.write('[lds-mcp] base=%s user=%s allow_write=%s\n'
                     % (BASE_URL, USERNAME, ALLOW_WRITE))
    sys.stderr.flush()
    mcp.run()