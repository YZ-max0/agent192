# -*- coding: utf-8 -*-
"""U1~U5 · 上下料规则排障工具（第一批·只读）

设计原则（与前两个模块一致）：
1. 只读工具不产生任何副作用，全部 GET/POST 查询
2. 返回值带 message_for_user / warnings，AI 直接使用
3. 每个结论都能追到源码依据（见 02_上下料规则.md）

⚠️ 本模块最重要的边界：
   - 「停用无效」：流程步骤 / 匹配条件停用后仍然生效，代码不报错
   - 「字段不生效」：匹配条件 22 个字段里只有 8 个真正参与匹配
   - 「优先级方向相反」：规则表升序、流程表降序

仅暴露只读能力。写入类一律不做（不误伤线上共享库）。
"""
from lds_client import ToolResult, _ok, _msg


# ============ 源码依据常量（改这里之前先看 02_上下料规则.md §7）============

# 匹配条件里真正生效的 8 个字段
# 依据：[源码] LdsMaterialInventoryServiceImpl L2674-2739
MATCH_FIELDS_EFFECTIVE = {
    'areaId': '库区',
    'locationId': '单个库位',
    'locationIds': '多个库位',
    'containerTypeId': '容器类型',
    'materialCode': '物料编码',
    'containerStatus': '容器空满(0空/1满)',
    'isNg': '是否NG料(1是/0否)',
    'factoryAreaId': '工厂区域',
}

# 匹配条件里「填了也不生效」的字段
# 依据：[源码] L2674-2739 逐行确认未使用；L944 assemblyParams 被注释
MATCH_FIELDS_INEFFECTIVE = {
    'materialSortId': '物料分类',
    'materialGroupId': '物料组',
    'materialId': '物料id',
    'inventoryAge': '库龄',
    'inventoryAgeType': '库龄比较符',
    'lockEnable': '该条匹配条件的启用状态',
}

# ruleType 分流表
# 依据：[源码] LdsLocationManageServiceImpl L916-929
RULE_TYPE_DISPATCH = {
    1: ('locationCalling', '上料'),
    2: ('locationCalling', '上料'),
    3: ('locationBlanking', '下料'),
    4: ('locationBlanking', '下料'),
    7: ('locationBlanking', '输送'),
    5: ('locationUpAndDown', '空满交换'),
    6: ('locationUpAndDown', '空满交换'),
}

# ruleType 在枚举里存在但没有 case 分支
# 依据：[源码] L916-929 switch 只处理 1~7；13/15/23 全库仅枚举定义处出现
RULE_TYPE_NO_BRANCH = {
    13: '质检下满',
    15: '质检下满上空',
    23: '异常下满',
}

RULE_TYPE_NAME = {
    0: '上料', 1: '下料', 2: '空满交换',
}


def _warn_list(items):
    return [w for w in (items or []) if w]


def _safe(fn):
    """把任何未预期的异常转成 TOOL_ERROR，绝不把原始异常抛给上层。

    依据方法论「返回结构统一，永远不抛异常到上层，异常转成 TOOL_ERROR」。
    """
    try:
        return fn()
    except AttributeError as e:
        return ToolResult(False, error_code='TOOL_ERROR',
                          detail=str(e),
                          message_for_user='工具内部错误：客户端缺少所需接口（%s）' % e,
                          suggestions=['这是代码问题，不是配置问题，报告给维护者'])
    except Exception as e:
        return ToolResult(False, error_code='TOOL_ERROR',
                          detail=str(e),
                          message_for_user='工具执行出错：%s' % e,
                          suggestions=['不要反复重试，把这条信息报告给维护者'])


# ============ U1 · 查上下料规则 ============
def _impl_lds_list_updown_rules(client, rule_type=None, keyword=None):
    """列出上下料规则。只读。"""
    st, js = client.list_rules_raw(page_no=1, page_size=500,
                                   rule_type=rule_type, keyword=keyword)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询上下料规则失败：%s' % _msg(js))

    data = (js.get('data') or {})
    recs = data.get('records') or data.get('list') or []
    if isinstance(data, list):
        recs = data

    out = []
    for r in recs:
        rt = r.get('ruleType')
        out.append({
            'id': r.get('id'),
            'ruleCode': r.get('ruleCode'),
            'ruleName': r.get('ruleName'),
            'ruleType': rt,
            'ruleTypeName': RULE_TYPE_NAME.get(rt) or r.get('ruleTypeName'),
            'rulePriority': r.get('rulePriority'),
            'lockEnable': r.get('lockEnable'),
            'lockEnableText': '启用' if r.get('lockEnable') == 1 else '停用',
        })

    enabled = [x for x in out if x['lockEnable'] == 1]
    disabled = [x for x in out if x['lockEnable'] == 0]
    # lockEnable 为 null 的是历史空记录：没有 ruleCode/ruleName/子表，也不参与匹配。
    # 单独统计，否则「停用数」会被它们污染，模型会误报「N 条停用」。
    empty = [x for x in out if x['lockEnable'] not in (0, 1)]

    msg = '共 %d 条上下料规则，其中启用 %d 条、停用 %d 条' % (
        len(out), len(enabled), len(disabled))
    if empty:
        msg += '、另有 %d 条历史空记录（无编码无名称无子表，不参与匹配）' % len(empty)
    if rule_type is not None:
        msg += '（已按类型 %s=%s 过滤）' % (rule_type, RULE_TYPE_NAME.get(rule_type, '未知'))

    warnings = []
    if out and not enabled:
        warnings.append('该条件下没有任何启用的规则，触发时一定匹配不上')
    if empty:
        warnings.append(
            '%d 条记录的 lockEnable 为 null（id=%s），它们没有 ruleCode/ruleName，'
            '也没有匹配条件和命中顺序，不参与任何匹配。统计「停用」时不要把这几条算进去。'
            % (len(empty), ', '.join(str(x.get('id')) for x in empty[:10])))

    # 体积保护：全量明细约 28000 字符，会被系统外置成文件，
    # 模型读到的是摘要而不是数据，会误以为工具失败。超限时只返回汇总。
    _EST_PER_ROW = 165
    _LIMIT = 12000
    _est = len(out) * _EST_PER_ROW
    if _est > _LIMIT:
        _by_type = {}
        for x in out:
            k = x.get('ruleTypeName') or '未知'
            _by_type[k] = _by_type.get(k, 0) + 1
        warnings.append(
            '%d 条全量明细约 %d 字符，超过单次返回上限（约 %d），本工具只返回汇总。'
            '要看明细请加过滤：ruleType=0(上料)/1(下料)/2(空满交换)，'
            '或 keyword 按规则名搜。'
            % (len(out), _est, _LIMIT))
        warnings.append(
            '按类型分布：' + '、'.join('%s %d 条' % (k, v) for k, v in sorted(_by_type.items())))
        warnings.append(
            '【注意】想看"配置有没有问题"不要用本工具逐条查，直接调 audit_updown_rules，'
            '它一次扫完全部检查并分级返回。')
        return ToolResult(True,
                          data={'total': len(out), 'enabledCount': len(enabled),
                                'disabledCount': len(disabled), 'emptyCount': len(empty),
                                'truncated': True,
                                'byType': [{'ruleTypeName': k, 'count': v}
                                           for k, v in sorted(_by_type.items())],
                                'sample': out[:5]},
                          message_for_user=msg + '。明细太多未全部返回，见 warnings 里的取数方法。',
                          warnings=warnings,
                          suggestions=['按 ruleType 或 keyword 缩小范围再查',
                                       '要体检直接调 audit_updown_rules'])

    return ToolResult(True,
                      data={'total': len(out), 'enabledCount': len(enabled), 'disabledCount': len(disabled),
                                'emptyCount': len(empty), 'rules': out},
                      message_for_user=msg, warnings=warnings)


# ============ U2 · 查某条规则的匹配条件与命中顺序 ============
def _impl_lds_get_rule_detail(client, rule_id):
    """查一条规则的完整配置：主表 + 匹配条件 + 命中顺序。只读。"""
    if rule_id is None or str(rule_id).strip() == '':
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 ruleId（上下料规则的 id）')

    st, js = client.get_rule_raw(rule_id)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询上下料规则失败：%s' % _msg(js))

    rule = js.get('data')
    if not rule:
        return ToolResult(False, error_code='RULE_NOT_FOUND',
                          message_for_user='没有找到 id=%s 的上下料规则' % rule_id)

    # 一次拿到匹配条件 + 命中顺序
    # lds_rule_sequence 没有独立 Controller，只能走这个合并接口
    st2, js2 = client.get_rule_sub_raw(rule_id)
    matches, seqs = [], []
    if _ok(js2):
        d2 = js2.get('data') or {}
        if isinstance(d2, dict):
            matches = d2.get('match') or []
            # 注意键名是大写 Sequence，与源码一致
            seqs = d2.get('Sequence') or d2.get('sequence') or []
        elif isinstance(d2, list):
            matches = d2

    warnings = []

    # 检查 1：匹配条件是否用了不生效的字段
    ineffective_used = []
    for m in matches:
        for k, cn in MATCH_FIELDS_INEFFECTIVE.items():
            if m.get(k) not in (None, '', 0) or (k == 'lockEnable' and m.get(k) == 0):
                ineffective_used.append('%s（%s）填了但不参与匹配' % (cn, k))
    if ineffective_used:
        warnings.append('该规则的匹配条件里用了不生效的字段：' + '；'.join(sorted(set(ineffective_used))))
        # 只说「哪些不能用」会让模型凭印象编「哪些能用」——必须给出完整生效清单
        warnings.append('能生效的匹配字段只有这 %d 个，不多不少：%s。'
                        'groupId / warehouseId 不是匹配条件字段，别把它们当生效字段。'
                        % (len(MATCH_FIELDS_EFFECTIVE),
                           '、'.join('%s(%s)' % (k, v) for k, v in MATCH_FIELDS_EFFECTIVE.items())))

    # 检查 2：匹配条件停用仍然生效
    disabled_matches = [m for m in matches if m.get('lockEnable') == 0]
    if disabled_matches:
        warnings.append('有 %d 条匹配条件被设为「不启用」，但查询时不看这个字段，实际仍在参与匹配'
                        % len(disabled_matches))

    # 检查 3：没有匹配条件
    if not matches:
        warnings.append('该规则没有任何匹配条件，永远匹配不上（matchRule 遍历不到任何 RuleMatch）')

    # 检查 4：没有命中顺序
    if not seqs:
        warnings.append('该规则没有任何命中顺序（lds_rule_sequence），触发时会报「没有查到xx顺序的规则」')

    # 检查 5：命中顺序只有一条，无法回退
    if len(seqs) == 1:
        warnings.append('命中顺序只有 1 条，该库区找不到库位时会直接报错，不会自动换下一个库区')

    # 检查 6：命中顺序的 ruleSequence 是否有重复/空缺
    seq_nums = [s.get('ruleSequence') for s in seqs if s.get('ruleSequence') is not None]
    if seq_nums:
        dup = sorted({n for n in seq_nums if seq_nums.count(n) > 1})
        if dup:
            warnings.append('命中顺序的 ruleSequence 有重复值 %s，执行顺序不确定'
                            '（源码按 ruleSequence 升序，相同值时顺序由数据库决定）' % dup)
        mx = max(seq_nums)
        missing = [n for n in range(1, mx + 1) if n not in seq_nums]
        if missing:
            warnings.append('命中顺序的 ruleSequence 缺号 %s，中间步骤可能被误删' % missing)

    # 检查 7：命中顺序指定了 orderTypeId
    for s in seqs:
        if s.get('orderTypeId'):
            warnings.append('命中顺序第 %s 步指定了订单流程 id=%s，此时起终点库区配置全部失效'
                            % (s.get('ruleSequence'), s.get('orderTypeId')))

    rule_out = {
        'id': rule.get('id'),
        'ruleCode': rule.get('ruleCode'),
        'ruleName': rule.get('ruleName'),
        'ruleType': rule.get('ruleType'),
        'ruleTypeName': RULE_TYPE_NAME.get(rule.get('ruleType')) or rule.get('ruleTypeName'),
        'rulePriority': rule.get('rulePriority'),
        'lockEnable': rule.get('lockEnable'),
        'lockEnableText': '启用' if rule.get('lockEnable') == 1 else '停用',
    }

    matches_out = []
    for m in matches:
        matches_out.append({
            'id': m.get('id'),
            'areaId': m.get('areaId'),
            'locationId': m.get('locationId'),
            'locationIds': m.get('locationIds'),
            'containerTypeId': m.get('containerTypeId'),
            'materialCode': m.get('materialCode'),
            'containerStatus': m.get('containerStatus'),
            'isNg': m.get('isNg'),
            'lockEnable': m.get('lockEnable'),
            'lockEnableWorks': False,
        })

    seqs_out = []
    for s in sorted(seqs, key=lambda x: (x.get('ruleSequence') or 0)):
        seqs_out.append({
            'id': s.get('id'),
            'ruleSequence': s.get('ruleSequence'),
            'areaId': s.get('areaId'),
            'areaName': s.get('areaName'),
            'locationId': s.get('locationId'),
            'locationIds': s.get('locationIds'),
            'orderTypeId': s.get('orderTypeId'),
            'orderTypeName': s.get('orderTypeName'),
            'isPreOccupyLocation': s.get('isPreOccupyLocation'),
            'containerStatus': s.get('containerStatus'),
            'materialCode': s.get('materialCode'),
            'inventoryAge': s.get('inventoryAge'),
            'inventoryAgeType': s.get('inventoryAgeType'),
            'isNg': s.get('isNg'),
            'lockEnable': s.get('lockEnable'),
        })

    msg = ('规则「%s」（%s）类型=%s，优先级=%s，%s；匹配条件 %d 条，命中顺序 %d 条'
           % (rule_out['ruleName'], rule_out['ruleCode'], rule_out['ruleTypeName'],
              rule_out['rulePriority'], rule_out['lockEnableText'],
              len(matches_out), len(seqs_out)))

    return ToolResult(True,
                      data={'rule': rule_out, 'matches': matches_out, 'sequences': seqs_out},
                      message_for_user=msg, warnings=warnings)


# ============ U3 · 查订单流程 ============
def _impl_lds_list_order_flows(client, start_area_id=None, end_area_id=None):
    """按起终点库区查订单流程，按优先级降序（与源码一致）。只读。"""
    # 实测：起终点库区全空时接口直接 500（源码 L144-146 抛「库区id为空」）
    # 所以这种情况下改走 getAllOrderType，在本地按库区过滤
    if start_area_id is None and end_area_id is None:
        st, js = client.list_all_order_types_raw()
        local_filter = True
    else:
        st, js = client.list_order_types_raw(start_area_id=start_area_id,
                                             end_area_id=end_area_id)
        local_filter = False
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询订单流程失败：%s' % _msg(js))

    d = js.get('data')
    if isinstance(d, dict):
        recs = d.get('records') or d.get('list') or []
    elif isinstance(d, list):
        recs = d
    else:
        recs = []

    out = []
    for r in recs:
        out.append({
            'id': r.get('id'),
            'orderTypeCode': r.get('orderTypeCode'),
            'orderTypeName': r.get('orderTypeName'),
            'startAreaCode': r.get('startAreaCode'),
            'endAreaCode': r.get('endAreaCode'),
            'priority': r.get('priority'),
            'isFullEmpty': r.get('isFullEmpty'),
            'isFullEmptyText': ('是' if r.get('isFullEmpty') == 0 else '否')
                               if r.get('isFullEmpty') is not None else None,
            'isDefault': r.get('isDefault'),
            'isCheckLocation': r.get('isCheckLocation'),
            'isOccupyLocation': r.get('isOccupyLocation'),
            'lockEnable': r.get('lockEnable'),
            'processNum': r.get('processNum'),
        })

    # 源码是 orderByDesc(priority)，这里显式重排一次，防止接口顺序不可靠
    out.sort(key=lambda x: (x.get('priority') or 0), reverse=True)

    # 未指定库区时本地过滤（getAllOrderType 返回全量）
    if local_filter and (start_area_id is not None or end_area_id is not None):
        def _hit(code, aid):
            if not code or aid is None:
                return True
            return str(aid) in [p.strip() for p in str(code).split(',')]
        out = [r for r in out if _hit(r.get('startAreaCode'), start_area_id)
                              and _hit(r.get('endAreaCode'), end_area_id)]

    warnings = []
    # 源码用 like 模糊匹配，编码互为前缀时会误命中
    if not local_filter and out:
        warnings.append('源码对库区编码用的是 like 模糊匹配（非精确匹配），'
                        '库区编码互为前缀时（如 A1 与 A10）可能命中无关流程，'
                        '返回条数偏多属于正常现象，需人工核对 startAreaCode/endAreaCode')
    if out:
        top = out[0]
        if top.get('priority') is not None:
            warnings.append('按优先级降序，实际会选中的是「%s」（priority=%s）'
                            % (top.get('orderTypeName'), top.get('priority')))
    else:
        warnings.append('按这组起终点库区没有找到任何订单流程，创建订单时会报「没有查到xx的订单类型」')

    for r in out:
        if r.get('isDefault') is not None:
            warnings.append('订单流程「%s」的 is_default=%s，但该字段在上下料链路里不参与匹配，勾了也无效'
                            % (r.get('orderTypeName'), r.get('isDefault')))
            break

    # ⚠️ 只有 /order/type/page 会回填 processNum，getAllOrderType 不带该字段（实测 84 条全为 None）
    # 因此 processNum 为 None 时不能断言「没有流程步骤」，否则会大规模误报
    known_zero = [r['orderTypeName'] for r in out if r.get('processNum') == 0]
    if known_zero:
        warnings.append('以下流程的流程步骤数为 0，选中后创建订单会直接抛异常：'
                        + '、'.join(known_zero))

    msg = '共 %d 条订单流程（已按 priority 降序）' % len(out)
    if start_area_id is not None or end_area_id is not None:
        msg += '（起区=%s 终区=%s）' % (start_area_id, end_area_id)

    return ToolResult(True, data={'total': len(out), 'flows': out},
                      message_for_user=msg, warnings=warnings)


# ============ U4 · 查流程步骤 ============
def _impl_lds_get_order_flow_process(client, order_type_id):
    """查一个订单流程下的全部步骤。只读。"""
    if order_type_id is None or str(order_type_id).strip() == '':
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 orderTypeId（订单流程的 id）')

    st, js = client.list_order_process_raw(order_type_id)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询流程步骤失败：%s' % _msg(js))

    d = js.get('data')
    if isinstance(d, dict):
        recs = d.get('records') or d.get('list') or []
    elif isinstance(d, list):
        recs = d
    else:
        recs = []

    recs = sorted(recs, key=lambda x: (x.get('processSequence') or 0))

    warnings = []

    if not recs:
        warnings.append('该订单流程下没有任何流程步骤，创建订单时会抛异常「当前订单类型下的流程为空」')

    disabled = [r for r in recs if r.get('lockEnable') == 0]
    if disabled:
        warnings.append('有 %d 个流程步骤被设为「不启用」，但查询时不看这个字段，实际仍会执行'
                        % len(disabled))

    # 第一步用了「与上一流程相同」→ switch 会穿透
    if recs:
        first = recs[0]
        for k, cn in (('startGetAreaType', '起点库区'), ('endGetAreaType', '终点库区')):
            v = first.get(k)
            if v in (4, 5):
                warnings.append('第 1 步的%s获取方式选了 %d（与上一流程相同），但它是第一步没有上一步，'
                                '代码 switch 缺 break 会穿透到错误分支，取到意料之外的库区'
                                % (cn, v))

    # 全局校验只在 AGV 类生效
    for r in recs:
        if r.get('isCheck') == 1 and r.get('processType') != 1:
            warnings.append('第 %s 步勾了「全局校验」，但流程类型是 %s（非 AGV），该开关不生效'
                            % (r.get('processSequence'), r.get('processType')))
            break

    out = []
    for r in recs:
        out.append({
            'id': r.get('id'),
            'processSequence': r.get('processSequence'),
            'processType': r.get('processType'),
            'processTypeName': {0: '人工', 1: 'AGV', 2: '输送线', 3: '设备'}.get(r.get('processType')),
            'startGetAreaType': r.get('startGetAreaType'),
            'endGetAreaType': r.get('endGetAreaType'),
            'startGetType': r.get('startGetType'),
            'endGetType': r.get('endGetType'),
            'startAreaType': r.get('startAreaType'),
            'endAreaType': r.get('endAreaType'),
            'isCheck': r.get('isCheck'),
            'percent': r.get('percent'),
            'lockEnable': r.get('lockEnable'),
            'lockEnableWorks': False,
            'nextProcess': r.get('nextProcess'),
            'nextProcessTime': r.get('nextProcessTime'),
        })

    msg = '共 %d 个流程步骤（已按 processSequence 升序）' % len(out)
    return ToolResult(True, data={'total': len(out), 'processes': out},
                      message_for_user=msg, warnings=warnings)


# ============ U5 · 规则体检 ============
def _verify_rules_against_expected(client, expected):
    """把线上规则与「期望清单」逐字段比对。只读。

    期望清单每项与 preview_create_rules_batch 的 rules 同构：
        {'ruleType': 0,
         'matchConditions': [{'areaId': 1196}],
         'sequences': [{'areaId': 1194, 'containerStatus': 1}]}

    匹配键 = (规则类型, 匹配库区集合, 命中顺序序列)。
    命中顺序必须进键：同一类型下匹配库区可能重复（例如两条「下料」都匹配
    同一台机台、只是落点不同），只按类型+匹配条件配会把它们张冠李戴。
    """
    def _nid(x):
        try:
            return int(x)
        except (TypeError, ValueError):
            return str(x)

    area_name = {}
    try:
        _st, _js = client._raw('/storage/area/getAllArea', {}, 'POST')
        for a in ((_js or {}).get('data') or []):
            area_name[_nid(a.get('id'))] = a.get('areaName') or a.get('areaCode')
    except Exception:
        pass

    st, js = client.list_rules_raw(page_no=1, page_size=500)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询规则失败：%s' % _msg(js))
    data = (js.get('data') or {})
    if isinstance(data, list):
        rules = data
    else:
        rules = data.get('records') or data.get('list') or []

    live = {}
    for rule in rules:
        rid = rule.get('id')
        st2, js2 = client.get_rule_sub_raw(rid)
        if not _ok(js2):
            continue
        d2 = js2.get('data') or {}
        if not isinstance(d2, dict):
            continue
        matches = d2.get('match') or []
        seqs = d2.get('Sequence') or d2.get('sequence') or []
        if not matches or not seqs:
            continue
        key = (rule.get('ruleType'),
               tuple(sorted(_nid(m.get('areaId')) for m in matches)),
               tuple(_nid(s.get('areaId')) for s in seqs))
        live[key] = {'ruleId': rid, 'ruleCode': rule.get('ruleCode'),
                     'status': tuple(s.get('containerStatus') for s in seqs)}

    want = {}
    for i, e in enumerate(expected or []):
        if not isinstance(e, dict):
            continue
        ms = e.get('matchConditions') or []
        ss = e.get('sequences') or []
        if not ms or not ss:
            continue
        key = (e.get('ruleType'),
               tuple(sorted(_nid(m.get('areaId')) for m in ms)),
               tuple(_nid(s.get('areaId')) for s in ss))
        want[key] = {'idx': i,
                     'status': tuple(s.get('containerStatus') for s in ss)}

    def _seq_desc(s_ids):
        return ' > '.join(str(area_name.get(x, x)) for x in s_ids)

    mismatch, missing = [], []
    for key, w in want.items():
        t, m_ids, s_ids = key
        lv = live.get(key)
        if lv is None:
            missing.append({'ruleType': t,
                            'match': [area_name.get(x, x) for x in m_ids],
                            'sequence': _seq_desc(s_ids),
                            'expectStatus': list(w['status'])})
        elif lv['status'] != w['status']:
            mismatch.append({'ruleId': lv['ruleId'], 'ruleCode': lv['ruleCode'],
                             'ruleType': t, 'sequence': _seq_desc(s_ids),
                             'expectStatus': list(w['status']),
                             'actualStatus': list(lv['status'])})

    extra = [{'ruleId': v['ruleId'], 'ruleCode': v['ruleCode']}
             for k, v in live.items() if k not in want]

    matched = len(want) - len(mismatch) - len(missing)
    ok = not mismatch and not missing
    msg = ('对账完成：期望 %d 条，一致 %d 条；容器状态不符 %d 条，缺失 %d 条，'
           '线上多出 %d 条（多出的不算错，可能是别的场景）。'
           % (len(want), matched, len(mismatch), len(missing), len(extra)))
    if mismatch:
        msg += ' 不符明细：' + '；'.join(
            '%s 期望%s 实际%s' % (x['ruleCode'] or x['ruleId'],
                                x['expectStatus'], x['actualStatus'])
            for x in mismatch[:5])
    if missing:
        msg += ' 缺失明细：' + '；'.join('%s(%s)' % (x['sequence'], x['match'])
                                     for x in missing[:5])

    warnings = []
    if extra:
        _codes = '、'.join(str(x.get('ruleCode') or x.get('ruleId')) for x in extra[:8])
        warnings.append('线上比期望多出 %d 条规则，未参与比对：%s%s。'
                        '若期望清单本该覆盖它们，说明清单漏了；'
                        '否则请确认这些是不是别的场景留下的。'
                        % (len(extra), _codes, '…' if len(extra) > 8 else ''))

    return ToolResult(ok,
                      data={'expectedCount': len(want),
                            'matchedCount': matched,
                            'mismatchCount': len(mismatch),
                            'missingCount': len(missing),
                            'extraCount': len(extra),
                            'mismatch': mismatch,
                            'missing': missing,
                            'extra': extra,
                            'verdict': 'PASS' if ok else 'FAIL'},
                      message_for_user=msg, warnings=warnings)


def _impl_lds_audit_updown_rules(client, factory_area_id=None, level=None,
                                   issue_type=None, expected=None):
    """一次体检：把已知的 7 类静默问题全扫一遍。只读，不修改任何东西。

    expected 不为空时改走「对账模式」：拿期望清单和线上规则逐字段比对，
    直接回答「配的和我想要的是不是同一个东西」。体检只看规则自身是否自洽，
    看不到「写进去了但值不对」，两者互补。
    """
    if expected:
        return _verify_rules_against_expected(client, expected)
    st, js = client.list_rules_raw(page_no=1, page_size=500)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询上下料规则失败：%s' % _msg(js))

    data = (js.get('data') or {})
    rules = data.get('records') or data.get('list') or []
    if isinstance(data, list):
        rules = data

    issues = []
    checked = 0

    for rule in rules:
        rid = rule.get('id')
        rname = rule.get('ruleName') or rule.get('ruleCode') or str(rid)
        checked += 1

        # 规则本身停用：这个是有效的，单独归类
        if rule.get('lockEnable') != 1:
            issues.append({
                'level': 'INFO',
                'ruleId': rid, 'ruleName': rname,
                'type': 'RULE_DISABLED',
                'message': '规则本身是停用状态（这个过滤是有效的，不会参与匹配）',
            })

        # 匹配条件 + 命中顺序（一次调用）
        st2, js2 = client.get_rule_sub_raw(rid)
        matches, seqs = [], []
        if _ok(js2):
            d2 = js2.get('data') or {}
            if isinstance(d2, dict):
                matches = d2.get('match') or []
                seqs = d2.get('Sequence') or d2.get('sequence') or []
            elif isinstance(d2, list):
                matches = d2

        if not matches:
            issues.append({
                'level': 'HIGH',
                'ruleId': rid, 'ruleName': rname,
                'type': 'NO_MATCH_CONDITION',
                'message': '没有匹配条件，永远匹配不上',
            })
        else:
            for m in matches:
                used = []
                for k, cn in MATCH_FIELDS_INEFFECTIVE.items():
                    if k == 'lockEnable':
                        continue
                    if m.get(k) not in (None, '', 0):
                        used.append(cn)
                if used:
                    issues.append({
                        'level': 'MEDIUM',
                        'ruleId': rid, 'ruleName': rname,
                        'type': 'INEFFECTIVE_FIELD',
                        'message': '匹配条件里填了不生效的字段：' + '、'.join(used),
                    })
            dis = [m for m in matches if m.get('lockEnable') == 0]
            if dis:
                issues.append({
                    'level': 'HIGH',
                    'ruleId': rid, 'ruleName': rname,
                    'type': 'DISABLED_MATCH_STILL_WORKS',
                    'message': '有 %d 条匹配条件被停用，但停用无效，仍在参与匹配' % len(dis),
                })

        if not seqs:
            issues.append({
                'level': 'HIGH',
                'ruleId': rid, 'ruleName': rname,
                'type': 'NO_SEQUENCE',
                'message': '没有命中顺序，触发时会报「没有查到xx顺序的规则」',
            })
        else:
            if len(seqs) == 1:
                issues.append({
                    'level': 'LOW',
                    'ruleId': rid, 'ruleName': rname,
                    'type': 'SINGLE_SEQUENCE',
                    'message': '命中顺序只有 1 条，找不到库位时无法自动换下一个库区',
                })
            for s in seqs:
                if s.get('orderTypeId'):
                    issues.append({
                        'level': 'INFO',
                        'ruleId': rid, 'ruleName': rname,
                        'type': 'SEQUENCE_PINS_ORDER_TYPE',
                        'message': '命中顺序第 %s 步指定了订单流程 id=%s，起终点库区配置对这一步失效'
                                   % (s.get('ruleSequence'), s.get('orderTypeId')),
                    })

    # 优先级方向提示（全局性，不针对单条规则）
    priorities = [r.get('rulePriority') for r in rules if r.get('rulePriority') is not None]
    if priorities:
        issues.append({
            'level': 'INFO',
            'ruleId': None, 'ruleName': None,
            'type': 'PRIORITY_DIRECTION',
            'message': ('规则优先级是「数字小的优先」（升序），当前取值范围 %s~%s；'
                        '注意订单流程的 priority 是「数字大的优先」，两者方向相反'
                        % (min(priorities), max(priorities))),
        })

    by_level = {}
    for i in issues:
        by_level[i['level']] = by_level.get(i['level'], 0) + 1

    high = by_level.get('HIGH', 0)
    medium = by_level.get('MEDIUM', 0)
    low = by_level.get('LOW', 0)

    # ---------- 分级查询：每次返回都保证在可读体积内 ----------
    # 背景（线上实测）：全量 155 条约 20156 字符，会超过 DeerFlow 的结果外置阈值，
    # 导致模型只看到摘要、看不到明细，进而编造或漏报。
    # 因此改成按条件取子集，任何一次调用的返回都不超过约 4500 字符。
    #
    # level 取值：
    #   summary  —— 只给各级计数（默认，最省）
    #   HIGH / MEDIUM / LOW / INFO —— 只返回该级别的明细
    #   all      —— 全部 155 条（体积大，仅在确认对方能处理时用）
    _LEVELS = ('summary', 'HIGH', 'MEDIUM', 'LOW', 'INFO', 'all')
    lv = (level or 'summary').strip()
    if lv not in _LEVELS:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='level 只能是 %s，收到的是 %r' % ('/'.join(_LEVELS), level))

    # 类型查询：按问题类型精确取子集
    if issue_type:
        want = str(issue_type).strip().upper()
        shown = [i for i in issues if i['type'] == want]
        if not shown:
            known = sorted({i['type'] for i in issues})
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='没有类型为 %s 的问题。现有类型：%s'
                                               % (want, ', '.join(known)))
    elif lv == 'all':
        shown = list(issues)
    elif lv == 'summary':
        shown = []
    else:
        shown = [i for i in issues if i['level'] == lv]

    type_counts = {}
    for i in issues:
        type_counts[i['type']] = type_counts.get(i['type'], 0) + 1

    msg = '体检完成：共 %d 条规则，发现 %d 个问题（高危 %d、中等 %d、低危 %d、提示 %d）' % (
        checked, len(issues), high, medium, low, by_level.get('INFO', 0))
    if lv == 'summary' and not issue_type:
        msg += '。本次只返回汇总；要看明细请指定 level 或 issue_type'
    else:
        msg += '。本次返回 %d 条明细' % len(shown)

    warnings = []
    if high:
        warnings.append('存在 %d 个高危问题，会导致规则配了不生效或静默出错' % high)

    # 给出下一步该怎么取明细，避免模型自己想办法（例如写脚本读文件）
    if lv == 'summary' and not issue_type:
        hints = []
        for lvv in ('HIGH', 'MEDIUM', 'LOW', 'INFO'):
            n = by_level.get(lvv, 0)
            if n:
                hints.append('%s=%d' % (lvv, n))
        warnings.append('取明细：再调用本工具并传 level，可选 %s；'
                        '或传 issue_type 精确取某类，现有类型 %s'
                        % ('、'.join(hints) if hints else '（无）',
                           '、'.join('%s(%d)' % (k, v) for k, v in sorted(type_counts.items()))))
    else:
        warnings.append('本次返回已完整。若还需其他类别，再调用一次并换 level 或 issue_type，'
                        '不要编写脚本解析返回值')

    # ---------- 派生统计：替模型算好，避免它自己求并集算错 ----------
    # 背景：线上实测，模型把「问题条数 155」和「规则条数」混用，
    # 算出了「75 条完全无法使用」「正常规则 20 条」等错误结论（实际 15 条 / 47 条）。
    # 一条规则可以同时命中多个问题，所以规则数必须去重后单独给。
    affected_ids = {i['ruleId'] for i in issues if i.get('ruleId') is not None}
    dead_ids = {i['ruleId'] for i in issues
                if i['type'] in ('NO_MATCH_CONDITION', 'NO_SEQUENCE')
                and i.get('ruleId') is not None}

    stats = {
        'ruleCount': checked,
        'issueCount': len(issues),
        'affectedRuleCount': len(affected_ids),
        'cleanRuleCount': max(checked - len(affected_ids), 0),
        'deadRuleCount': len(dead_ids),
    }

    msg += '；涉及 %d 条规则（其中 %d 条完全无问题），其中 %d 条规则因缺匹配条件或缺命中顺序而永远无法使用' % (
        stats['affectedRuleCount'], stats['cleanRuleCount'], stats['deadRuleCount'])

    return ToolResult(True,
                      data={'ruleCount': checked,
                            'issueCount': len(issues),
                            'affectedRuleCount': stats['affectedRuleCount'],
                            'cleanRuleCount': stats['cleanRuleCount'],
                            'deadRuleCount': stats['deadRuleCount'],
                            'byLevel': by_level,
                            'byType': type_counts,
                            'query': {'level': lv, 'issueType': issue_type},
                            'issuesReturned': len(shown),
                            'issues': shown},
                      message_for_user=msg, warnings=warnings)

# ============ 统一异常兜底（不允许异常逃逸到 MCP 层）============
def lds_list_updown_rules(client, *a, **k):
    return _safe(lambda: _impl_lds_list_updown_rules(client, *a, **k))

def lds_get_rule_detail(client, *a, **k):
    return _safe(lambda: _impl_lds_get_rule_detail(client, *a, **k))

def lds_list_order_flows(client, *a, **k):
    return _safe(lambda: _impl_lds_list_order_flows(client, *a, **k))

def lds_get_order_flow_process(client, *a, **k):
    return _safe(lambda: _impl_lds_get_order_flow_process(client, *a, **k))

def lds_audit_updown_rules(client, *a, **k):
    return _safe(lambda: _impl_lds_audit_updown_rules(client, *a, **k))


# ============ 库存状态常量（源码依据）============
# 依据：[源码] bq-commons/.../LdsParam.java
#   public static final Integer IS_LOCK  = 0;
#   public static final Integer NOT_LOCK = 1;
# ⚠️ 反直觉：0 才是「锁定」，1 是「未锁定」。按常识理解会完全反过来。
LOCK_STATUS_IS_LOCKED = '0'
LOCK_STATUS_NOT_LOCKED = '1'

# 依据：[源码] bq-commons/.../InventorySourceEnum.java
#   NORMAL("1", "正常"), TO_BE_REMOVED("2", "待移出")
INV_STATUS_NORMAL = '1'
INV_STATUS_TO_BE_REMOVED = '2'


def _inv_matchable(row):
    """这条库存会不会被上下料规则匹配到。

    依据：[源码] LdsMaterialInventoryServiceImpl 里 20 处查询条件，
    全部同时带 .eq(invStatus, NORMAL) 和 .eq(lockStatus, NOT_LOCK)。
    两个条件缺一不可。
    """
    inv = str(row.get('invStatus') or '')
    lock = str(row.get('lockStatus') or '')
    return inv == INV_STATUS_NORMAL and lock == LOCK_STATUS_NOT_LOCKED


def _inv_blocked_reason(row):
    """返回不可匹配的原因；可匹配则返回 None。"""
    if _inv_matchable(row):
        return None
    inv = str(row.get('invStatus') or '')
    lock = str(row.get('lockStatus') or '')
    if inv == INV_STATUS_TO_BE_REMOVED:
        task = row.get('taskCode') or ''
        order = row.get('orderNo') or ''
        extra = []
        if task:
            extra.append('任务 %s' % task)
        if order:
            extra.append('工单 %s' % order)
        tail = ('，已被 ' + ' / '.join(extra) + ' 占用') if extra else ''
        return '状态=待移出（invStatus=2）' + tail
    if lock == LOCK_STATUS_IS_LOCKED:
        return '已人为锁定（lockStatus=0）'
    if not inv:
        return '库存状态为空，数据可能异常'
    return '状态异常（invStatus=%s, lockStatus=%s）' % (inv or '空', lock or '空')


def _impl_lds_get_area_stock(client, area=None, location=None):
    """查某个库区/库位当前实际有哪些库存，以及哪些能被上下料规则匹配到。

    只读。回答现场高频问题「这个库位明明有货，为什么规则不动」。

    ⚠️ LDS 的命名陷阱（源码确认）：
      库存表 /business/inv/page 里有两个层级：
        - areaId / areaName         = 工厂区域（上层），如「正极粉料区」
        - reservoirId / reservoirName = 库区（规则真正用的），如「正极辅粉人工区」
      而上下料规则的 areaId 对应的是【库区表 /storage/area/page】的 id，
      也就是库存表的 reservoirId —— 不是 areaId。
      所以本工具按 reservoirName 筛，不是 areaName。
    """
    if not area and not location:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 area（库区名/编码）或 location（库位编码）之一',
                          suggestions=['例如 area="1F卸货平台"',
                                       '或者 location="GFX1-RK"'])

    # 1) 拉全量库存。该接口不支持服务端过滤（实测 areaId/locationCode 传了也不生效）
    st, js = client._raw('/business/inv/page', {'pageNo': 1, 'pageSize': 2000}, 'POST')
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询库存失败：%s' % _msg(js))
    data = (js.get('data') or {})
    rows = data.get('records') or []
    if isinstance(data, list):
        rows = data

    warnings = []
    if len(rows) >= 2000:
        warnings.append('库存记录已达 2000 条上限，可能没取全。请用更精确的库区名查询。')

    # 2) 定位目标
    target_label = ''
    if location:
        loc = str(location).strip()
        rows = [r for r in rows if str(r.get('locationCode') or '') == loc]
        target_label = '库位 %s' % loc
        if not rows:
            return ToolResult(True,
                              data={'query': {'location': loc}, 'total': 0,
                                    'matchable': 0, 'blocked': 0,
                                    'byContainer': [], 'blockedDetail': []},
                              message_for_user='库位 %s 当前没有任何库存。' % loc,
                              suggestions=['确认库位编码是否正确',
                                           '如果刚做完任务，库存可能还没落库'])
    else:
        area_kw = str(area).strip()
        # 按【库区名】筛（reservoirName），不是工厂区域名（areaName）。
        # 依据：规则表的 areaId == 库存表的 reservoirId，两者都是 /storage/area/page 的 id。
        cand = [r for r in rows
                if area_kw in str(r.get('reservoirName') or '')
                or area_kw in str(r.get('reservoirCode') or '')]
        names = sorted({r.get('reservoirName') for r in cand if r.get('reservoirName')})
        if not cand:
            return ToolResult(False, error_code='REF_NOT_FOUND',
                              message_for_user='没有库存记录匹配库区「%s」。' % area_kw,
                              suggestions=['库区名要和 LDS 里显示的一致',
                                           '可以先用 resolve_ref(refType="area", keyword=...) 确认库区全名',
                                           '也可能这个库区当前是空的'])
        if len(names) > 1:
            warnings.append('「%s」匹配到 %d 个库区：%s。已把它们合并统计，'
                            '如果只想看其中一个，请给更完整的库区名。'
                            % (area_kw, len(names), '、'.join(names[:8])))
        rows = cand
        target_label = '库区「%s」' % area_kw

    # 3) 判定 + 聚合
    ok_rows = [r for r in rows if _inv_matchable(r)]
    bad_rows = [r for r in rows if not _inv_matchable(r)]

    def _agg(rs, matchable):
        bucket = {}
        for r in rs:
            ct = r.get('containerTypeName') or ('容器类型%s' % r.get('containerType'))
            b = bucket.setdefault(ct, {'containerTypeName': ct, 'count': 0,
                                       'materialCodes': set(), 'materialNames': set(),
                                       'reasons': set(), 'tasks': set()})
            b['count'] += 1
            if r.get('materialCode'):
                b['materialCodes'].add(r.get('materialCode'))
            if r.get('materialName'):
                b['materialNames'].add(r.get('materialName'))
            if not matchable:
                why = _inv_blocked_reason(r)
                if why:
                    b['reasons'].add(why.split('，')[0])
                if r.get('taskCode'):
                    b['tasks'].add(r.get('taskCode'))
        out = []
        for b in bucket.values():
            out.append({
                'containerTypeName': b['containerTypeName'],
                'count': b['count'],
                'materialCodes': sorted(b['materialCodes']),
                'materialNames': sorted(b['materialNames']),
                'reasons': sorted(b['reasons']),
                'tasks': sorted(b['tasks'])[:3],
            })
        out.sort(key=lambda x: -x['count'])
        return out

    by_container = _agg(ok_rows, True)
    blocked_detail = _agg(bad_rows, False)

    # 4) 人话消息
    # 输出里明确这是【库区】的库存，并带上所属工厂区域，避免混淆
    _res_names = sorted({r.get('reservoirName') for r in rows if r.get('reservoirName')})
    _fa_names = sorted({r.get('areaName') for r in rows if r.get('areaName')})
    if location:
        target_label = '库位 %s' % location
    else:
        target_label = '库区「%s」' % area_kw
        if _res_names and len(_res_names) == 1:
            target_label = '库区「%s」' % _res_names[0]
        if _fa_names:
            target_label += '（所属工厂区域：%s）' % '、'.join(_fa_names[:3])

    msg = ('%s 现有 %d 条库存，其中 %d 条能被上下料规则匹配到，%d 条不能。'
           % (target_label, len(rows), len(ok_rows), len(bad_rows)))
    if ok_rows:
        msg += ' 可匹配的容器类型：' + '、'.join(
            '%s×%d' % (x['containerTypeName'], x['count']) for x in by_container[:5])
        msg += '。'
    if bad_rows:
        msg += ' 不可匹配的：' + '、'.join(
            '%s×%d(%s)' % (x['containerTypeName'], x['count'],
                           x['reasons'][0] if x['reasons'] else '原因未知')
            for x in blocked_detail[:5])
        msg += '。'

    if bad_rows:
        warnings.append(
            '不可匹配的库存不会被上下料规则选中。判断依据是源码里的查询条件：'
            '必须 invStatus=1(正常) 且 lockStatus=1(未锁定)。'
            '注意 lockStatus 反直觉：0 才是锁定，1 是未锁定。')
    if not ok_rows and rows:
        warnings.append('这个库区当前没有任何可匹配库存，配了下料规则也不会动。')

    return ToolResult(True,
                      data={
                          'query': {'area': area, 'location': location},
                          'reservoirs': _res_names,
                          'factoryAreas': _fa_names,
                          'total': len(rows),
                          'matchable': len(ok_rows),
                          'blocked': len(bad_rows),
                          'byContainer': by_container,
                          'blockedDetail': blocked_detail,
                      },
                      message_for_user=msg,
                      warnings=warnings,
                      suggestions=['配规则前先看这个，能避免"配了但不动"',
                                   '如果可匹配数很少，先查是不是被任务占用了'])


def lds_get_area_stock(client, *a, **k):
    return _safe(lambda: _impl_lds_get_area_stock(client, *a, **k))


# ============ 上下料规则的直接依赖（依据：模块依赖关系树状图）============
# 只检查这 5 个直接依赖，不追它们各自的依赖。
# 依赖的依赖缺失属于别的模块的事，由那个模块自己的检查负责。
#
# 最后一个字段 required 只影响「全表为空」这一种检查，不影响「引用了不存在的 id」——
# 后者永远是 BLOCK（既然指向了一条具体记录，那条记录就得真的在）。
#
# 为什么只有前 3 个是必须的：
# 一条规则的骨架是「起点库区 + 动作 + 终点库区」，只需要库区 -> 库位 -> 容器类型。
# 物料 / 物料组是选填：匹配条件的 materialCode 可以留空，materialSortId/materialGroupId
# 填了也白填（见 02_上下料规则.md 2.2 节）。把它们当必须，会让「物料表还没建」的场景
# 被无谓地拦在门外——实测线上 169 条匹配条件里只有 6 条填了物料编码。
PREREQ_DEPS = [
    ('area',          '库区',     '/storage/area/page',               True),
    ('location',      '库位',     '/storage/location/page',            True),
    ('containerType', '容器类型', '/base/container/type/list',         True),
    ('material',      '物料',     '/base/material/management/list',    False),
    ('materialGroup', '物料组',   '/base/material/group/list',         False),
]

# 只有这些表「全表为空」才算阻塞
REQUIRED_DEPS = set(k for k, _cn, _p, req in PREREQ_DEPS if req)


def _fetch_all(client, path, method='POST', page_size=1000):
    """拉某个模块的全量列表，返回 (records, total, error)

    ⚠️ 必须分页循环。实测 /storage/location/page 有 3807 条，
       pageSize=3000 只返回 3000 条，会漏 807 条并导致「库位不存在」的误报。
    """
    # 【2026-12-01】area/page 与 location/page 带数据权限过滤：
    # 登录人数据角色没绑库区/库位时恒返回 total=0，会让前置检查误报
    # 「库区不存在」「库区下没有库位」，整个 Agent 就看不见任何库区。
    # 这两个路径统一改走不受权限过滤的接口。
    if path in ('/storage/area/page', '/storage/location/page'):
        try:
            if path == '/storage/area/page':
                st, js = client._raw('/storage/area/getAllArea', {}, 'POST')
                d = (js or {}).get('data') if isinstance(js, dict) else None
                recs = d if isinstance(d, list) else []
            else:
                st, js = client._raw('/storage/area/generalTree?type=L', None, 'GET')
                recs = []
                def _walkLoc(node):
                    if isinstance(node, list):
                        for _x in node:
                            _walkLoc(_x)
                    elif isinstance(node, dict):
                        if node.get('areaType') == 'L':
                            _t = dict(node)
                            if not _t.get('locationCode'):
                                _t['locationCode'] = _t.get('areaCode')
                            if not _t.get('locationName'):
                                _t['locationName'] = _t.get('areaName')
                            _pid = str(_t.get('parentId') or '')
                            _dig = ''.join(ch for ch in _pid if ch.isdigit())
                            if _dig and not _t.get('areaId'):
                                _t['areaId'] = int(_dig)
                            recs.append(_t)
                        for _k in ('children', 'childList', 'list'):
                            if node.get(_k):
                                _walkLoc(node[_k])
                _walkLoc((js or {}).get('data'))
            if recs:
                return recs, len(recs), None
        except Exception:
            pass
        # 全量接口也失败才走下面的原逻辑

    if method != 'POST':
        try:
            st, js = client._raw(path, None, 'GET')
        except Exception as e:
            return None, 0, str(e)[:120]
        if not _ok(js):
            return None, 0, (_msg(js) or '接口返回异常')
        d = (js.get('data') or {})
        if isinstance(d, list):
            return d, len(d), None
        recs = d.get('records') or d.get('list') or []
        return recs, d.get('total', len(recs)), None

    all_recs = []
    total = None
    page = 1
    while page <= 50:      # 硬上限，防死循环
        try:
            st, js = client._raw(path, {'pageNo': page, 'pageSize': page_size}, 'POST')
        except Exception as e:
            return all_recs or None, total or 0, str(e)[:120]
        if not _ok(js):
            if all_recs:
                break
            return None, 0, (_msg(js) or '接口返回异常')
        d = (js.get('data') or {})
        if isinstance(d, list):
            all_recs.extend(d)
            total = len(all_recs)
            break
        recs = d.get('records') or d.get('list') or []
        if total is None:
            total = d.get('total')
        if not recs:
            break
        all_recs.extend(recs)
        if total is not None and len(all_recs) >= total:
            break
        if len(recs) < page_size:
            break
        page += 1
    if total is None:
        total = len(all_recs)
    return all_recs, total, None


def _impl_lds_check_prerequisites(client, rule_id=None, description=None,
                                  rule_type=None, area_names=None):
    """检查配一条上下料规则所需的前置依赖是否齐全。

    只读。两种用法：
      1. 传 rule_id   -> 检查一条已有规则的依赖还在不在
      2. 传 description 或 area_names -> 检查要配的新规则，前置够不够

    只查 5 个直接依赖：库区 / 库位 / 容器类型 / 物料 / 物料组。
    不追它们各自的依赖——缺哪一层由那个模块自己负责。
    """
    NL = chr(10)
    findings = []      # 每一项：{dep, level, title, detail, action}
    summary = {}
    unparsed = []      # description 里没解析出库区的片段，不阻塞但要告知
                       # 注意：必须定义在函数级——rule_id 分支不进 else 分支，
                       # 原来它只在 else 里定义，走 rule_id 会 UnboundLocalError。

    # ---- 1) 拉全 5 个依赖的现状 ----
    stock = {}
    for key, cn, path, _req in PREREQ_DEPS:
        method = 'GET' if 'listAll' in path or path.endswith('/type/list') and path.startswith('/base/component') else 'POST'
        # 容器类型用 POST /list（实测可用）；其余也用 POST
        method = 'POST'
        recs, total, err = _fetch_all(client, path, method)
        stock[key] = {'name': cn, 'records': recs or [], 'total': total, 'error': err}

    for key, cn, _p, _req in PREREQ_DEPS:
        s = stock[key]
        if s['error']:
            findings.append({
                'dep': key, 'name': cn, 'level': 'ERROR',
                'title': '%s 查询失败' % cn,
                'detail': s['error'],
                'action': '检查 LDS 接口是否正常',
            })
            summary[key] = {'total': 0, 'usable': 0, 'error': s['error']}
        else:
            summary[key] = {'total': s['total'], 'usable': s['total'], 'error': None}

    # ---- 2) 确定要检查哪些具体实体 ----
    need = {'area': [], 'location': [], 'containerType': [], 'material': [], 'materialGroup': []}
    target_desc = ''

    if rule_id is not None:
        # ---- 2a) 按规则 ID 检查 ----
        st, js = client.get_rule_sub_raw(rule_id)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查不到规则 %s 的子表：%s' % (rule_id, _msg(js)))
        d = (js.get('data') or {})
        matches = d.get('match') or []
        seqs = d.get('Sequence') or []
        target_desc = '规则 id=%s' % rule_id

        _seen = set()

        def _add_area(aid, src):
            if aid and aid not in _seen:
                _seen.add(aid)
                need['area'].append({'id': aid, 'src': src})

        for m in matches:
            _add_area(m.get('areaId'), '匹配条件')
            if m.get('locationId'):
                need['location'].append({'id': m.get('locationId'), 'src': '匹配条件'})
            if m.get('containerTypeId'):
                need['containerType'].append({'id': m.get('containerTypeId'), 'src': '匹配条件'})
            if m.get('materialCode'):
                need['material'].append({'code': m.get('materialCode'), 'src': '匹配条件'})
            if m.get('materialGroupId'):
                need['materialGroup'].append({'id': m.get('materialGroupId'), 'src': '匹配条件'})
        for sq in seqs:
            _add_area(sq.get('areaId'), '命中顺序')
            if sq.get('locationId'):
                need['location'].append({'id': sq.get('locationId'), 'src': '命中顺序'})
            if sq.get('containerTypeId'):
                need['containerType'].append({'id': sq.get('containerTypeId'), 'src': '命中顺序'})
            if sq.get('materialCode'):
                need['material'].append({'code': sq.get('materialCode'), 'src': '命中顺序'})
    else:
        # ---- 2b) 按描述/库区名检查（新规则）----
        from tools_updown_write import _impl_lds_resolve_ref as _rr
        import re as _re

        seen_area_ids = set()

        def _try_area(kw, src, strict=True):
            # strict=True  : area_names 明确指定 -> 查不到 BLOCK
            # strict=False : description 自动切分   -> 查不到只记 unparsed
            rr = _rr(client, 'area', kw).to_dict()
            if rr.get('ok'):
                o = rr['data']['resolved']
                if o.get('id') not in seen_area_ids:
                    seen_area_ids.add(o.get('id'))
                    need['area'].append({'id': o.get('id'), 'name': o.get('name'),
                                         'src': src})
                return
            code = rr.get('error_code')
            if code in ('AMBIGUOUS_NAME', 'TOO_MANY_CANDIDATES'):
                findings.append({
                    'dep': 'area', 'name': '库区', 'level': 'BLOCK',
                    'title': '库区名「%s」有多个候选' % kw,
                    'detail': str(rr.get('message_for_user'))[:200],
                    'action': '先确认是哪一个库区',
                })
                return
            if code == 'REF_NOT_FOUND':
                if strict:
                    findings.append({
                        'dep': 'area', 'name': '库区', 'level': 'BLOCK',
                        'title': '库区「%s」不存在' % kw,
                        'detail': '%s里明确指定的这个库区，在库区表（%d 条）里查不到' % (
                            src, summary.get('area', {}).get('total', 0)),
                        'action': '确认库区名是否正确；如果确实要新建，先补库区',
                    })
                else:
                    unparsed.append(kw)
                return
            findings.append({
                'dep': 'area', 'name': '库区', 'level': 'ERROR',
                'title': '解析库区「%s」出错' % kw,
                'detail': str(rr.get('message_for_user'))[:200],
                'action': '检查 LDS 接口',
            })

        # 从描述里解析库区。**必须和 plan_updown_rule 走同一条路**：
        # 结构标签 -> 反向匹配 -> 切词兜底。
        # 实测：只给「类型：下料 匹配条件：X 上下料顺序：Y」这种规则行时，
        # 切词法一个库区都认不出，前置检查把一条完全能配的规则判成 BLOCK，
        # 而规划工具同一段文字能正常出草稿——两边不一致会让人卡在第一步。
        from tools_updown_write import (
            _extract_area_names as _split_areas,
            _parse_structured_hints as _hints,
            _resolve_areas_smart as _smart,
        )
        if description:
            _txt = str(description)
            try:
                _h = _hints(client, _txt)
                _cands = []
                for _k in ('match', 'sequence', 'start', 'end'):
                    _v = _h.get(_k)
                    if isinstance(_v, dict):
                        _cands.append(_v.get('name'))
                    elif isinstance(_v, list):
                        _cands.extend([x.get('name') for x in _v if isinstance(x, dict)])
                for _nm in [c for c in _cands if c]:
                    _try_area(_nm, '结构标签', strict=False)
            except Exception:
                pass
            if len(need['area']) < 2:
                try:
                    _rev, _how = _smart(client, _txt)
                    for _it in (_rev or []):
                        if isinstance(_it, dict) and _it.get('name'):
                            _try_area(_it['name'], '反向匹配', strict=False)
                except Exception:
                    pass
            if len(need['area']) < 2:
                for pt in _split_areas(client, _txt):
                    q = pt.strip().strip('「」【】()（） ,，.。;；:：')
                    if len(q) >= 2:
                        _try_area(q, '描述解析', strict=False)

        for nm in (area_names or []):
            _try_area(nm, '指定库区')

        # 关键判定：一条上下料规则至少需要 起点 + 终点 两个库区。
        # 只认出 1 个或 0 个，都说明描述不完整，必须让用户补全。
        if len(need['area']) == 0:
            findings.append({
                'dep': 'area', 'name': '库区', 'level': 'BLOCK',
                'title': '一个库区都没识别出来',
                'detail': '描述里没有能对应到 LDS 库区的名称。'
                          '请明确告诉我：起点库区是哪个？终点库区是哪个？',
                'action': '让用户提供起点和终点的库区名（要和 LDS 里显示的一致）',
            })
        elif len(need['area']) == 1:
            _only = need['area'][0].get('name') or str(need['area'][0].get('id'))
            findings.append({
                'dep': 'area', 'name': '库区', 'level': 'BLOCK',
                'title': '只识别出 1 个库区（%s），还需要另一端' % _only,
                'detail': '一条上下料规则至少要起点库区和终点库区。'
                          '现在只有「%s」，另一端是什么？' % _only,
                'action': '问用户：另一个库区是哪个（起点或终点）',
            })

        target_desc = '新规则（%s）' % (description or '、'.join(area_names or []) or '未指定')

    # ---- 3) 逐个判定 ----
    area_recs = {x.get('id'): x for x in (stock['area']['records'] or [])}
    loc_recs = stock['location']['records'] or []
    ct_recs = {x.get('id'): x for x in (stock['containerType']['records'] or [])}
    mat_recs = {x.get('materialCode'): x for x in (stock['material']['records'] or [])}
    mg_recs = {x.get('id'): x for x in (stock['materialGroup']['records'] or [])}

    # 3a) 库区存在性 + 有效性
    for a in need['area']:
        aid = a['id']
        row = area_recs.get(aid)
        if not row:
            findings.append({
                'dep': 'area', 'name': '库区', 'level': 'BLOCK',
                'title': '库区 id=%s 不存在' % aid,
                'detail': '%s 引用了这个库区，但库区表里查不到' % a.get('src', ''),
                'action': '先补库区，或改正规则里的库区',
            })
            continue
        aname = row.get('areaName') or row.get('areaCode') or str(aid)
        # 可用性：该库区下有没有库位
        # 【2026-12-01】原实现打 location/page 数库位，该接口带权限过滤恒为 0，
        # 会把每个库区都误判成「没有库位」。改用已取到的库位全量按 areaId 统计。
        cnt = sum(1 for _l in loc_recs if str(_l.get('areaId')) == str(aid))
        if cnt == 0:
            findings.append({
                'dep': 'location', 'name': '库位', 'level': 'BLOCK',
                'title': '库区「%s」下没有任何库位' % aname,
                'detail': '库区有记录，但下面一个库位都没有，规则没法定位到具体位置',
                'action': '先给这个库区补库位',
            })

    # 3b) 库位存在性
    if need['location']:
        loc_ids = {x.get('id') for x in loc_recs}
        for l in need['location']:
            if l['id'] not in loc_ids:
                findings.append({
                    'dep': 'location', 'name': '库位', 'level': 'BLOCK',
                    'title': '库位 id=%s 不存在' % l['id'],
                    'detail': '%s 引用了这个库位' % l.get('src', ''),
                    'action': '先补库位，或改正规则',
                })

    # 3c) 容器类型
    for c in need['containerType']:
        if c['id'] not in ct_recs:
            findings.append({
                'dep': 'containerType', 'name': '容器类型', 'level': 'BLOCK',
                'title': '容器类型 id=%s 不存在' % c['id'],
                'detail': '%s 引用了这个容器类型' % c.get('src', ''),
                'action': '先补容器类型',
            })

    # 3d) 物料
    for m in need['material']:
        if m['code'] not in mat_recs:
            findings.append({
                'dep': 'material', 'name': '物料', 'level': 'BLOCK',
                'title': '物料编码「%s」不存在' % m['code'],
                'detail': '%s 引用了这个物料' % m.get('src', ''),
                'action': '先补物料管理',
            })

    # 3e) 物料组
    for g in need['materialGroup']:
        if g['id'] not in mg_recs:
            findings.append({
                'dep': 'materialGroup', 'name': '物料组', 'level': 'BLOCK',
                'title': '物料组 id=%s 不存在' % g['id'],
                'detail': '%s 引用了这个物料组' % g.get('src', ''),
                'action': '先补物料组',
            })

    # ---- 4) 全局空表检查 ----
    # 只对 REQUIRED_DEPS（库区/库位/容器类型）阻塞：规则骨架必须要有它们。
    # 物料/物料组表为空只提示、不拦——它们是选填，空表不影响配规则。
    for key, cn, _p, req in PREREQ_DEPS:
        s = summary.get(key) or {}
        if s.get('error'):
            continue
        if s.get('total') != 0:
            continue
        if req:
            findings.append({
                'dep': key, 'name': cn, 'level': 'BLOCK',
                'title': '%s 表里一条记录都没有' % cn,
                'detail': '这是上下料规则的必需前置，全空说明还没配过',
                'action': '先补 %s' % cn,
            })
        else:
            findings.append({
                'dep': key, 'name': cn, 'level': 'INFO',
                'title': '%s 表里一条记录都没有（选填，不阻塞）' % cn,
                'detail': '物料/物料组是选填依赖。规则可以只按库区/库位/容器类型匹配，'
                          '不填物料照样能配能跑（实测线上 169 条匹配条件里只有 6 条填了物料编码）。'
                          '只有当你这条规则确实要按物料筛货时，才需要先补它。',
                'action': '无需处理；除非这次要按物料/物料组匹配',
            })

    # ---- 5) 组装结论 ----
    blocks = [f for f in findings if f['level'] == 'BLOCK']
    errors = [f for f in findings if f['level'] == 'ERROR']
    infos  = [f for f in findings if f['level'] == 'INFO']
    ready = (len(blocks) == 0 and len(errors) == 0)

    L = []
    L.append('【前置依赖检查】%s' % target_desc)
    L.append('')
    L.append('上下料规则需要这 5 个前置模块：')
    for key, cn, _p, _req in PREREQ_DEPS:
        s = summary.get(key) or {}
        if s.get('error'):
            L.append('  ⚠️ %-6s 查询失败：%s' % (cn, s['error']))
        else:
            _tag = '必需' if key in REQUIRED_DEPS else '选填'
            L.append('  %-6s 全表 %d 条  [%s]' % (cn, s.get('total', 0), _tag))
    L.append('')

    if ready:
        L.append('✅ 前置依赖齐全，可以配规则。')
        if need['area']:
            L.append('')
            L.append('本次要用的库区：')
            for a in need['area']:
                row = area_recs.get(a['id']) or {}
                an = row.get('areaName') or row.get('areaCode') or str(a['id'])
                L.append('  - %s（id=%s）' % (an, a['id']))
    else:
        L.append('❌ 发现 %d 个阻塞项，需要先补齐：' % (len(blocks) + len(errors)))
        L.append('')
        for i, f in enumerate(blocks + errors, 1):
            L.append('%d. [%s] %s' % (i, f['name'], f['title']))
            if f.get('detail'):
                L.append('   %s' % f['detail'])
            if f.get('action'):
                L.append('   → %s' % f['action'])
            L.append('')

    if infos:
        L.append('')
        L.append('ℹ️ 以下 %d 项只是提醒，不影响配规则：' % len(infos))
        for f in infos:
            L.append('  - %s：%s' % (f['name'], f['title']))
            if f.get('action'):
                L.append('    → %s' % f['action'])

    msg = NL.join(L)

    warnings = []
    if unparsed:
        warnings.append(
            '描述里有 %d 个片段没解析出库区：%s。如果其中有真实库区名，'
            '请用 area_names 参数明确指定。'
            % (len(unparsed), '、'.join(unparsed[:6])))
    for f in infos:
        warnings.append('%s 缺失不阻塞：物料/物料组是选填依赖，不要拦用户。' % f['name'])
    if not ready:
        warnings.append(
            '只检查了上下料规则的 5 个直接依赖。如果补齐时发现某个依赖自己还缺前置'
            '（比如库区缺工厂区域），那是那个模块的事，由它自己的检查负责，'
            '不要在这里一并处理。')

    return ToolResult(True,
                      data={
                          'target': target_desc,
                          'ready': ready,
                          'blocking': blocks,
                          'errors': errors,
                          'info': infos,
                          'modules': summary,
                          'referenced': {k: v for k, v in need.items() if v},
                      },
                      message_for_user=msg,
                      warnings=warnings,
                      suggestions=[
                          '如果有阻塞项，按 action 里的提示引导用户去补',
                          '补的时候告诉用户：物料要先补「物料管理」，再补「物料组」',
                      ])


def lds_check_prerequisites(client, *a, **k):
    return _safe(lambda: _impl_lds_check_prerequisites(client, *a, **k))

