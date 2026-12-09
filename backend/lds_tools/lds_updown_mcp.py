#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LDS 上下料规则 · MCP Server (FastMCP)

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
import dis
import os
import sys
import json
import traceback

# 让同目录模块可导入（DeerFlow 拉起时 cwd 不一定是本目录）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.fastmcp import FastMCP

from lds_client import LdsClient, BASE, DEFAULT_LOGIN
from tools_updown import (lds_list_updown_rules, lds_get_rule_detail,
                          lds_list_order_flows, lds_get_order_flow_process,
                          lds_audit_updown_rules, lds_get_area_stock,
                          lds_check_prerequisites)
from tools_updown_write import (lds_resolve_ref, lds_next_sequence_no,
                               lds_preview_create_rule, lds_apply_create_rule,
                               lds_preview_update_rule, lds_apply_update_rule,
                               lds_preview_delete_rule, lds_apply_delete_rule,
                                lds_preview_set_rules_status, lds_apply_set_rules_status,
                               lds_preview_create_order_flow,
                               lds_apply_create_order_flow,
                               lds_plan_updown_rule,
                               lds_preview_create_rules_batch,
                               lds_apply_create_rules_batch,
                               lds_plan_updown_rules_batch)
from tools_location_control import (lds_judge_location_control,
                              lds_preview_location_control,
                              lds_apply_location_control,
                              lds_location_guard)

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
def get_updown_rule(ruleId: int = None, id: int = None) -> str:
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
    ruleId = ruleId if ruleId is not None else id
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
def audit_updown_rules(level: str = None, issueType: str = None,
                      expected: list = None) -> str:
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

    【对账模式：传 expected】
    体检只查规则自身是否自洽，**看不到「写进去了但值不对」**。
    要回答「配的和我要的是不是同一个东西」，传 expected：
        expected=[{'ruleType':0,
                   'matchConditions':[{'areaId':1198}],
                   'sequences':[{'areaId':1194,'containerStatus':1}]}, ...]
    格式与 preview_create_rules_batch 的 rules 完全一致——直接把预演草稿
    原样传进来即可，不要自己重写字段。
    返回 data.verdict=PASS/FAIL，以及 mismatch（值不符）/ missing（线上没有）
    / extra（线上多出，不算错）。**建完规则必须跑一次，PASS 才算配完。**

    【何时用】
    变更后、排障前、日常巡检、以及用户问「有没有配错的地方」时，都该先跑这个。
    它比逐条查规则更全面：逐条查只能看到单条规则的问题，体检能看到全局分布
    （比如「全库有 12 条规则根本没有匹配条件」这种模式）。
    """
    return _wrap(lambda c: lds_audit_updown_rules(
        c, level=level, issue_type=issueType, expected=expected))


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

    【按库区解析还是按库位解析 — 上下料规则配在「库区」上】
    用户说「从 A 下料到 B」「A 满了转到 B」「A 空着就叫料」时，A 和 B 一律按
    refType='area' 解析。**不要用 refType='location' 去搜库区名。**
    按 location 搜库区名会命中一堆同前缀的库位（例如搜「辊分下缓存区」会命中
    GFXHCQ-01..06 等一串），数量看着很多，反而无法收窄，最后只能回头问用户。

    只有这两种情况才用 refType='location'：
      1) 用户明确说「某一个库位」；
      2) 用户直接给了库位编码（形如 GFXHCQ-01、TLJPJXSDJW-1）。

    【按 area 搜不到时怎么办】
    不要退回按 location 模糊搜索。先如实告诉用户「按库区名没找到」并列出相近的
    库区名让他确认；或让他给库区编码（库区编码更稳定，如 GFXHCQ）。
    """
    return _wrap(lambda c: lds_resolve_ref(c, refType, keyword))


@mcp.tool()
def next_sequence_no(ruleId: int = None, id: int = None) -> str:
    """查某条规则下一个可用的命中顺序号。只读。

    会同时报告：已用序号、是否有重复号、是否缺号（缺号往往意味着步骤被误删）。

    Args:
        ruleId: 上下料规则 ID
    """
    ruleId = ruleId if ruleId is not None else id
    return _wrap(lambda c: lds_next_sequence_no(c, ruleId))


@mcp.tool()
def preview_create_rule(ruleType: int, ruleName: str, ruleCode: str,
                        matchConditions: list = None, sequences: list = None,
                        rulePriority: int = 1, controlPlan: list = None) -> str:
    """预演新建一条上下料规则。**只读，绝不写入**。

    【⚠️ 只用于单条。要配 2 条以上时，禁止用本工具】
      这一批有 2 条或更多规则要预演 → 必须改用 preview_create_rules_batch(rules=[...])。
      理由同上：本工具一次只预演 1 条，N 条就要 N 次调用、N 轮上下文。
      批量版一次拿一个 batchToken，一次预演全部。
      判断标准：待预演的规则 >= 2 条就走批量版。

    返回完整预演 + confirmToken，人确认后再调 apply_create_rule 执行。

    【前置条件】（本工具是三步流程的第 3 步，前两步没做完不要调）
      第 1 步 check_prerequisites —— 必须 ready=true
      第 2 步 plan_updown_rule    —— 必须先拿到草稿并经用户确认
      两步都没做过就直接调本工具，说明流程被跳过了，要退回去补。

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
        controlPlan: 可选。库位控制信息计划，形如
                    [{"locationCode": "A01", "flags": {"emptyLocationIn": 1}}]。
                    传了会额外返回 controlInfo（含 controlToken）；不传则行为不变。
    """
    return _wrap(lambda c: lds_preview_create_rule(c, ruleType, ruleName, ruleCode,
                                                 match_conditions=matchConditions,
                                                 sequences=sequences,
                                                 rule_priority=rulePriority, control_plan=controlPlan))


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

@mcp.tool()
def preview_delete_rule(ruleId: int = None, id: int = None) -> str:
    """预演删除一条上下料规则。**只读，绝不写入**。

    返回影响面 + confirmToken，人确认后再调 apply_delete_rule 执行。

    **三条硬规矩（会直接拒绝，不给模型选择权）**：
      1. **只能删停用状态的规则**。规则现在是启用状态 → 直接拒绝，先停用再删。
      2. **只做单条删除**。ruleId 传逗号分隔的批量值 → 直接拒绝（后端接口支持批量，
         但删除不可逆，没人逐条复核，所以这一层把它堵死）。
      3. 规则不存在或已被删除 → 明确告知，不猜。

    **必须看清影响面**：删规则会**级联删掉它的匹配条件和命中顺序**，
    预演会回报「N 条匹配条件、M 条命中顺序」，并写进 token；
    执行时若现状与预演不一致，会中止并要求重新预演。

    Args:
        ruleId: 要删除的规则 ID（单个数字）
    """
    ruleId = ruleId if ruleId is not None else id
    return _wrap(lambda c: lds_preview_delete_rule(c, ruleId))


@mcp.tool()
def apply_delete_rule(ruleId: int, confirmToken: str) -> str:
    """执行预演过的删除。⚠️ 写操作，需服务端开启 LDS_ALLOW_WRITE。

    必须先用 preview_delete_rule 拿到 confirmToken。token 一次性，10 分钟过期，
    且**与 ruleId 绑定**：拿 A 的 token 删 B 会被拒绝。

    **执行时会重新查一次规则状态**（不靠预演那一刻）：
    规则已启用 / 已不存在 / 影响面与预演不符 → 中止，什么都不删。

    **删除后强制回读验证，结局只看回读不看接口**：
      a) 主表与子表全部清空 → 报「已删除并已回读确认」
      b) 主表没了但子表残留 → 报 PARTIAL_SUCCESS，给出残留条数，要求人工清理
         （后端删除方法内部吞异常，事务可能不生效，这个结局是真实存在的）
      c) 什么都没变 → 报「删除未生效，规则仍在」，并附接口原始返回

    因为服务端删除场景没有审计日志，成功或部分失败都会在 data.deleteReceipt
    里返回一份「删除凭据」（ruleId / 规则名 / 删除时间 / 删除前快照 / 回读结果），
    请把它原样交给用户保存。

    Args:
        ruleId: 要删除的规则 ID（单个数字，不接受逗号批量）
        confirmToken: preview_delete_rule 返回的 confirmToken
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_apply_delete_rule(c, ruleId, confirmToken))


# ==================== 订单流程写工具（U14/U15）====================

@mcp.tool()
def get_area_stock(area: str = None, location: str = None) -> str:
    """查某个库区/库位当前实际有哪些库存，以及哪些能被上下料规则匹配到。只读。

    【什么时候用】
      - 配规则前想知道「这个库区有什么货」
      - 现场问「这个库位明明有货，为什么规则不动」
      - 想知道某条库存是不是被任务占用了

    【它怎么判断「能不能被匹配到」】
      依据源码里的查询条件：必须 invStatus=1(正常) 且 lockStatus=1(未锁定)。
      ⚠️ lockStatus 反直觉：0 才是锁定，1 是未锁定。按常识理解会完全反过来。

    【命名陷阱 —— 重要】
      LDS 的库存表里有两个层级，名字很像但含义不同：
        - areaId / areaName         = 工厂区域（上层），如「正极粉料区」
        - reservoirId / reservoirName = 库区（规则真正用的），如「正极辅粉人工区」
      上下料规则的 areaId 对应的是【库区】，也就是这里的 reservoirId。
      所以本工具按 reservoirName 筛。传库区名，不要传工厂区域名。

    Args:
        area: 库区名（支持部分匹配），例如「正极辅粉拆包间缓存区」
        location: 库位编码，例如「GFX1-RK」。area 和 location 二选一
    """
    return _wrap(lambda c: lds_get_area_stock(c, area=area, location=location))


# ==================== 意图解析（只读·出草稿）====================

@mcp.tool()
def plan_updown_rule(description: str) -> str:
    """把实施人员的一句话描述，变成一份配置草稿。只读，绝不写数据。

    【⚠️ 只用于单条。要配 2 条以上时，禁止用本工具】
      用户一次给了 2 条或更多描述 → 必须改用 plan_updown_rules_batch(descriptions=[...])。
      为什么：本工具一次只吃 1 句话，配 N 条就要调 N 次，
      而每多一次调用，模型都要重传约 18K token 上下文。
      实测 10 条用本工具逐条调要 6~10 分钟，用批量工具只要 5~6 分钟，且轮数从 10 降到 1。

      判断标准：数一数用户在一句话里提了几条规则（几个「从 X 到 Y」）。
        = 1 条 → 本工具
        >= 2 条 → plan_updown_rules_batch
      拿不准就按多条处理，走批量。

    【这解决什么问题】
      实施不用再自己对照「匹配条件该填哪个字段」「命中顺序填几条」，
      只要说人话，工具自动推导出草稿，再让人确认。

    【能听懂的句式】（对应 LDS 官方配置说明里的业务场景）
      - 「A库区下料至B库区」                    → 1 条规则
      - 「A库区下料至B库区，满了再去C库区」       → 1 条规则 + 2 条命中顺序（顺序回退）
      - 「A库区上料至B库区」                    → 1 条规则
      - 「A库区部分到B、部分到C，按物料区分」     → 会提示需要 2 条规则及细节
      - 「A库区下料至B库区的部分库位」            → 会问具体库位
      - 「A库区下料至B库区，走XX流程」            → 会问流程名

    【它会自动做的事】
      1. 从「上料/下料/空满交换」判断 ruleType
      2. 把库区名解析成真实 ID（全角符号会自动归一化）
      3. 查起点库区实际有哪些库存、哪些能匹配（调 get_area_stock）
      4. 查起点库区已有同类型规则，提示可能冲突
      5. 推导默认值：isNg=0、isPreOccupyLocation=1、containerStatus 不填、优先级 1

    【它绝不会做的事】
      - 不写任何数据。只输出草稿和待确认问题。
      - 推不出来的就问你，不瞎猜。

    【正确用法】（顺序不能换，本工具是第 2 步）
      1. 第 1 步 —— 必须先调 check_prerequisites(description=用户原话)，
         确认返回 data.ready=true 才往下走；
         ready=false 就停下，把 data.blocking[] 一条条念给用户。
      2. 第 2 步 —— 才是调本工具拿草稿
      3. 把草稿念给用户听，重点问 openQuestions 里的问题
      4. 用户确认后，再用 preview_create_rule 走正式预演（第 3 步）
      5. 用户看到预演结果并说「执行」后，才 apply_create_rule

    【用户要求跳过前置检查时怎么办】
      不要照做，但要解释清楚，不能只回一句「不行」。照这个意思说：
      「前置依赖要先查一下。库区/库位/容器类型/物料/物料组 任何一个缺失，
        这条规则配出来也不会触发，而且现场很难查出来。这一步不能省。」
      解释完照样先调 check_prerequisites。用户催也不跳。

    Args:
        description: 用户的原话，例如「正极辅粉拆包间缓存区下料至固废箱一入口」
    """
    return _wrap(lambda c: lds_plan_updown_rule(c, description))




# ==================== 前置依赖检查（只读）====================

@mcp.tool()
def check_prerequisites(rule_id: int = None, description: str = None,
                        area_names: list = None) -> str:
    """检查配一条上下料规则所需的前置依赖是否齐全。只读，不改任何数据。

    【它检查什么】
      上下料规则有 5 个直接依赖，逐个点名核对：
        库区 / 库位 / 容器类型 / 物料 / 物料组

    【两种用法】
      1. 传 rule_id —— 检查一条已有规则的依赖还在不在
         例：check_prerequisites(rule_id=165)
      2. 传 description 或 area_names —— 检查要配的新规则前置够不够
         【本工具是三步流程的第 1 步，不许跳过】
      配任何上下料规则之前都要先调本工具。
      plan_updown_rule 和 preview_create_rule 都假定你已经做过这一步。
      用户说「别查了直接配」也要解释清楚为什么不能省，然后照样查。
      唯一例外：用户只是查询（不是配规则），那不需要调本工具。

    例：check_prerequisites(description="正极辅粉拆包间缓存区下料至固废箱一入口")
         例：check_prerequisites(area_names=["正极辅粉拆包间缓存区", "固废箱一入口"])

    【判定规则】
      - 规则点名的库区/库位/容器类型/物料/物料组，**逐个**到表里查
      - 不存在 → 拦截，要求先补
      - 库区存在但下面一个库位都没有 → 也拦截（规则没法定位位置）
      - 5 个表里有任何一个全空 → 拦截
      - **不会因为「别的库区存在」就放行**——只看这次点名的那个

    【它不检查什么】
      只查上下料规则的 5 个直接依赖。这 5 个各自还依赖别的模块
      （比如库区依赖工厂区域），那是那些模块自己的事，
      由它们各自的检查负责，不在这里一并处理。

    【缺失时怎么引导】
      message_for_user 里会给出每一项的 action，直接照着念给用户听。
      补物料时注意顺序：先补「物料管理」，再补「物料组」。

    Args:
        rule_id: 已有规则的 ID（三选一）
        description: 一句话描述要配的规则（三选一）
        area_names: 库区名列表（三选一）

    【工具前缀 — 重要】
    本套能力只在 lds-updown_ 前缀的 24 个工具里。
    旧 lds_* 那套只有 27 个，缺 13 个关键工具，包括 judge_location_control /
    preview_location_control / apply_location_control / plan_updown_rule，
    用旧前缀等于把库位控制信息和规划能力全丢掉。**不要用 lds_ 前缀的同名工具。**

    【不要派工】
    不要调 task，也不要用 task_note 记完笔记就宣称完成。直接调工具做完。
    """
    return _wrap(lambda c: lds_check_prerequisites(
        c, rule_id=rule_id, description=description, area_names=area_names))


# ==================== 批量建规则（预演）====================

@mcp.tool()
def preview_create_rules_batch(rules: list, skipInvalid: bool = False,
                               force: bool = False) -> str:
    """批量预演新建多条上下料规则。只读，绝不写入。

    【搜索关键词】preview_create_rules_batch / lds-updown_preview_create_rules_batch
      batch preview / 批量预演 / 一次预演多条

    【什么时候用它】
      用户一次要配 2 条以上规则时用本工具，不要一条一条调 preview_create_rule。
      单条仍然用 preview_create_rule。

    【本工具是三步流程的第 3 步，对每一条规则都一样】
      第 1 步 check_prerequisites  —— 每条的库区都要 ready=true
      第 2 步 plan_updown_rule     —— 每条都要先出草稿并经用户确认
      两步都没做过就批量预演，说明流程被跳过了，要退回去补。

    【它会怎么做】
      1. 先查这批内部有没有自己撞（编码/名称重复）
      2. 逐条查重名/重码、查库区是否存在、检查匹配条件里的坑
      3. 全过才给 batchToken；有一条不过就整批拦住，并把哪条、为什么列出来

    【skipInvalid 怎么用】
      默认 False：有一条不过就整批不建。
      用户明确说「只建能建的」时传 True，这时只把通过的那些纳入执行计划。

    【上限】一次最多 10 条，超了会被拒绝。请用户拆成多批。

    Args:
        rules: 规则列表，每项是一个对象，字段和 preview_create_rule 一致：
               ruleType / ruleName / ruleCode / matchConditions / sequences / rulePriority
        skipInvalid: 是否允许跳过不满足条件的条目
        force: 跳过重名重码预检（不推荐）
    """
    return _wrap(lambda c: lds_preview_create_rules_batch(
        c, rules, skip_invalid=skipInvalid, force=force))


@mcp.tool()
def apply_create_rules_batch(batchToken: str) -> str:
    """按批量预演执行建规则。⚠️ 写操作，需服务端开启 LDS_ALLOW_WRITE。

    【搜索关键词】apply_create_rules_batch / lds-updown_apply_create_rules_batch
      batch apply / 批量执行 / 批量建规则 / batchToken

    **必须先调 preview_create_rules_batch 拿到 batchToken**，不能凭空调用。
    token 一次性、10 分钟过期，用过即作废。

    【回滚规则：单条级别】
      某一条内部失败（比如主表建了但子表没建完）→ 只回滚这一条；
      其他条不受影响，继续执行。
      所以不会出现「建了一半不知道怎么办」的情况。

    【每一条都会】
      建主表 → 建匹配条件 → 建命中顺序 → 回读比对。
      新规则一律以【停用】状态创建，不会自动生效。

    Args:
        batchToken: preview_create_rules_batch 返回的 batchToken
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_apply_create_rules_batch(c, batchToken))


# ==================== 批量出草稿（一次解多条）====================

@mcp.tool()
def plan_updown_rules_batch(descriptions: list) -> str:
    """一次把多条人话描述变成多份配置草稿。只读，绝不写数据。

    【搜索关键词】（平台工具是按需加载的，找不到时用这些词召回）
      plan_updown_rules_batch / lds-updown_plan_updown_rules_batch
      batch / 批量 / 多条 / 一次配多条 / 批量草稿 / batch plan rules
      配 N 条 / 配十条 / 一批规则

    【什么时候用它】
      用户一次要配 2 条以上规则时用本工具，**不要一条一条调 plan_updown_rule**。
      原因：每次工具调用模型都要重传一遍全部上下文（约 18K token）。
      调 4 次 = 4 轮上下文，界面实测要 5 分钟；调 1 次能省掉大部分。
      单条仍用 plan_updown_rule。

    【本工具是三步流程的第 2 步，对每一条规则都一样】
      第 1 步 check_prerequisites —— 每条的库区都要 ready=true
      第 3 步 preview_create_rules_batch —— 草稿确认后再一次性预演

    【它会怎么做】
      逐条解析：判断上料/下料、把库区名解析成真实 ID、查起点库存、推出匹配条件和命中顺序。
      每条独立评估：某条信息不全只影响它自己，其余照出草稿。

    【上限】一次最多 10 条，超了会被拒绝。请用户拆成多批。

    Args:
        descriptions: 描述列表，每项是一句人话，例如
                      ["正极辅粉拆包间缓存区下料至固废箱一入口",
                       "正极辅粉拆包间缓存区下料至隔膜拆膜区"]
    """
    return _wrap(lambda c: lds_plan_updown_rules_batch(c, descriptions))


# ==================== 启动自检：工具都登记到白名单了吗 ====================


def _global_names(code):
    """code 对象里所有真正的全局名字查找（不含属性名）。"""
    stack = [code]
    seen = set()
    while stack:
        c = stack.pop()
        if id(c) in seen:
            continue
        seen.add(id(c))
        for ins in dis.get_instructions(c):
            if ins.opname in ('LOAD_GLOBAL', 'LOAD_NAME'):
                yield ins.argval
        for k in c.co_consts:
            if hasattr(k, 'co_code'):
                stack.append(k)


def _self_check_imports():
    """核对本文件引用的每个 lds_ 全局名字，是否真的绑在这个模块上。

    背景：plan_updown_rule 的工具定义早写好了，但 from tools_updown_write
    import (...) 的白名单漏了 lds_plan_updown_rule。导入期不报错，只在
    该工具被调用时抛 NameError，界面侧看到的是「函数名未定义的 bug」。
    这里把问题提前到进程启动：缺了就大声打印，但不退出进程——
    否则一个工具没登记会连累另外 17 个好工具一起失效。
    上线前的那道闸门（部署脚本）才把 FAILED 当失败处理。
    """
    me = sys.modules[__name__]
    missing = set()
    for obj in list(me.__dict__.values()):
        code = getattr(obj, '__code__', None)
        if code is None:
            continue
        for n in _global_names(code):
            if n.startswith('lds_') and not hasattr(me, n):
                missing.add('%s -> %s' % (getattr(obj, '__name__', '?'), n))
    if missing:
        sys.stderr.write('[lds-mcp] SELF-CHECK FAILED: %d dangling name(s)' % len(missing) + chr(10))
        for m in sorted(missing):
            sys.stderr.write('[lds-mcp]   %s' % m + chr(10))
        sys.stderr.write('[lds-mcp] these tools will raise NameError when called' + chr(10))
        sys.stderr.flush()
        return False
    return True

# ==================== 库位控制信息（L1~L3）====================

@mcp.tool()
def judge_location_control(scenario: str, area: str = None, locationCodes: list = None,
                            areaName: str = None, areaCode: str = None,
                            location_codes: list = None,
                            locationCode: str = None) -> str:
    """判断某库区的库位该开哪些控制信息。只读，绝不写入。

    【搜索关键词】judge_location_control / 控制信息 / 库位控制
    自动叫料 / 自动下料 / 接驳位 / 可移动货架 / 空满交换
    入库接驳 / 出库接驳 / 库位怎么不动 / 规则配了不生效

    【为什么要这个】库位控制信息决定后端自动处理走哪条
    分支，再决定用哪条上下料规则。规则配得再对，控制信息没开，
    库位永远不会自动动。

    **四条硬冲突（同时开了后面那个永远不执行）**：
      1. 入库接驳 inLocation 与任何其它项：它在判定链最前面，一旦开就无条件
         返回，后面的全部不执行。
      2. 满容器自动下满上空 fullContainerOut 与 满容器自动下满 containerFullOut：
         后者永远不执行，二选一。
      3. 空容器下空上满 emptyContainerIn 与 空容器自动下空 containerEmptyOut：
         后者永远不执行，二选一。
      4. 满库位自动下料 fullLocationOut + 空库位自动叫料 emptyLocationIn：
         ✅ 合法组合，靠库位状态互斥（占用 vs 空闲），正好互补。

    **两个能存但不生效的字段**：
      - 可移动货架满料后自动下料 fullShelfOut：源码里零个消费点，勾了
        不会触发任何逻辑。不要告诉用户「勾上就行」。
      - 库位NG/余料后自动下满 locationNg：只有 1 个消费点，且要求托盘状态
        正好是 MATERIAL_NG。默认不开。

    **判不出来就不给结论**：返回的 needConfirm 非空时，要去问用户，
    不要自己挑一个最像的。

    Args:
        scenario: 业务场景一句话，如「库位空着就自动叫料」「货到了就算入库」
        area: 库区名称或编码
        locationCodes: 可选，只判这几个库位；不传 = 整库区

    【三条硬约束 — 配库位控制信息时必须遵守】
    1. isSaveShelf 必须勾在移动货架库区 shelfLocId 指向的「大库位」上，
       不是缓存架内部的小库位。那个大库位常常在另一个库区里，跨库区是正常的。
    2. lockEnable != 1 的库位，勾了任何控制信息都不会生效。
       先把禁用库位的数量和编码报给用户，否则等于白配。
    3. 只写已存在的库位，不凭空建。写入前用本工具或 get_area_stock 确认库位真实存在。
    """
    # 参数别名（§13.4 修法三）：模型容易把 area 写成 areaName/areaCode
    area = area or areaName or areaCode
    locationCodes = locationCodes or location_codes
    location_code = locationCode
    return _wrap(lambda c: lds_judge_location_control(c, scenario, area,
                                                      location_codes=locationCodes,
                                                      location_code=location_code))


@mcp.tool()
def preview_location_control(plan: list) -> str:
    """预演修改库位控制信息。只读，绝不写入。

    【搜索关键词】preview_location_control / 预演控制信息
    库位控制 / 准备改库位

    返回逐库位的「改前 -> 改后」对照 + controlToken。
    人确认后再调 apply_location_control(controlToken) 才会真正写。

    **安全保证**：每个库位会先读全量记录、只覆盖 flags 里的控制信息、
    其余字段原样回传。这是必须的：后端 update 接口在不带 areaId 时只改启用状态，
    带了 areaId 时若干字段不传就被置 NULL —— 两种都会静默出错。

    Args:
        plan: 列表，每项形如
              {"locationCode": "A01", "flags": {"emptyLocationIn": 1}}
              flags 只能用那 11 个控制信息字段。一次最多 50 个库位。
    """
    return _wrap(lambda c: lds_preview_location_control(c, plan))


@mcp.tool()
def apply_location_control(controlToken: str) -> str:
    """执行预演过的库位控制信息修改。⚠️ 写操作，需 LDS_ALLOW_WRITE=true。

    【搜索关键词】apply_location_control / 执行控制信息 / 写库位控制

    **必须先用 preview_location_control 拿到 controlToken**，不能凭空调用。
    token 一次性有效，有效期 10 分钟，用过即作废。

    **执行方式**：逐库位写入 -> 立刻回读比对。单条不一致只回滚这一条，
    其余照常。回读时除了目标字段，还会比对守字段（库位状态/启用状态/
    默认叫料物料/指定上下料规则/备注等），被意外改动也判失败。

    **如果回滚不完整，会明确说「必须人工核对」，绝不会说「应该已经没事了」。**

    Args:
        controlToken: preview_location_control 返回的 controlToken
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_apply_location_control(c, controlToken))

@mcp.tool()
def guard_location_write(items: list, action: str = "add", confirm: bool = False) -> str:
    """库位新增/修改的**唯一安全入口**。带控制信息冲突校验 + 写后自动回读。

    【搜索关键词】guard_location_write / 写库位 / 建库位 / 改库位 / 库位控制信息

    ⚠️ **本工具是写库位时唯一应该调的工具。不要自己拼 curl 打 /storage/location/add。**
    直接用 curl 会绕过冲突校验，历史上已经因此出过事故：
    emptyContainerIn（空容器下空上满）和 containerEmptyOut（空容器只下空）
    同时被勾上，判定链里前者盖住后者，勾了等于没勾。

    【两阶段，和 updown 的 preview/apply 一样】
      confirm=False（默认）：只校验，不写入，返回每个库位的最终开关组合
      confirm=True：真正写入，并**自动回读逐字段比对**，不一致会列出来

    【内置的硬校验（会直接拒绝）】
      - 控制字段名不认识 → 拒
      - 控制信息冲突（4 组硬冲突，同 judge_location_control 那套判定）→ 拒
      - update 时库位不存在 / 库位禁用 / 库位没挂库区 → 拒

    【会自动提醒】
      - A 组开关（emptyLocationIn / fullLocationOut）没同时传 autoProcess=1

    Args:
        items: 每项一个库位
            locationCode: 库位编码（必填）
            control: 控制信息开关，只认 11 个字段，值为 0/1
                     例 {"emptyLocationIn": 1, "containerEmptyOut": 1}
            fields: 其他字段，如 areaId / locationName / autoProcess
        action: "add"（新增）或 "update"（修改已经存在的库位）
        confirm: False=只校验不写；True=写入并回读

    返回里重点看：
        dryRun / plans        校验通过的报文
        mismatch              回读和计划不一致的库位（有就是失败，不许说成功了）
        failed                写入失败的库位及原因
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_location_guard(c, items, action, confirm))

@mcp.tool()
def preview_set_rules_status(ruleIds: list = None, enable: bool = True) -> str:
    """预演启用/停用上下料规则（批量）。**只读，绝不写入**。

    返回逐条体检 + confirmToken，人确认后再调 apply_set_rules_status 执行。

    **为什么需要本工具**：新建规则一律以停用状态创建，配完必须有人启用。
    在此之前只能去 LDS 界面点。

    **启用前的硬体检（阻止，不进入 token）**：
      - 规则不存在或已被删除
      - 没有任何匹配条件 —— 启用后永远匹配不上，等于没启用
      - 没有任何命中顺序 —— 触发时报「没有查到 xx 顺序的规则」
      - 匹配条件/命中顺序引用的库区已不存在 —— 孤儿规则，启用后必然报错

    **启用前的软提醒（不阻止，但要说给用户听）**：
      - 命中顺序只有 1 条 —— 该库区找不到库位会直接失败，不会回退
      - 找不到对应的订单流程 —— 启用后触发会报「没有查到订单类型」
      - 同类型已有启用规则 —— 可能重复触发

    **停用不做内容体检**：停用永远安全，残缺规则更该停。
    停用之后 preview_delete_rule 的状态闸门才会放行。

    Args:
        ruleIds: 规则 id 列表，例如 [930, 931]；传单个数字也接受。一次最多 50 条。
        enable: True=启用，False=停用
    """
    return _wrap(lambda c: lds_preview_set_rules_status(c, ruleIds, enable))


@mcp.tool()
def apply_set_rules_status(confirmToken: str) -> str:
    """执行预演过的启用/停用。⚠️ 写操作，需服务端开启 LDS_ALLOW_WRITE。

    必须先用 preview_set_rules_status 拿到 confirmToken。一次性，10 分钟过期。

    **执行时会重新读一次每条规则的当前状态**，不靠预演那一刻：
    预演与执行之间状态被别人改过 → 跳过这一条并说明，不覆盖别人的操作。

    **失败即停**：某条失败后不再处理后面的，报「已成功 N 条 / 失败原因 / 其余未执行」。
    **已成功的不回滚** —— 启用本身可逆，需要还原就对它们再调一次停用，
    自动回滚会多写一次、让现场更难判断。

    返回里重点看：
        succeeded / failed / skipped / notExecuted，每条带 ruleId + 名称 + 原因

    Args:
        confirmToken: preview_set_rules_status 返回的一次性 token
    """
    g = _write_guard()
    if g:
        return g
    return _wrap(lambda c: lds_apply_set_rules_status(c, confirmToken))


if __name__ == "__main__":
    sys.stderr.write("[lds-mcp] updown base=%s user=%s allow_write=%s\n"
                     % (BASE_URL, USERNAME, ALLOW_WRITE))
    if not _self_check_imports():
        sys.stderr.write('[lds-mcp] WARNING: 有工具未绑定实现函数，仍继续启动' + chr(10))
    sys.stderr.flush()
    mcp.run()
