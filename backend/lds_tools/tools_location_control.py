# -*- coding: utf-8 -*-
"""库位控制信息 · 判断 + 预演 + 写入

为什么单独一个文件：控制信息是「配规则的上游」，它决定 autoProcessLocation
走哪条分支，再决定用哪条规则去叫料/下料。它读写的是 /storage/location，
不是 /storage/ruleManage，混进 tools_updown_write.py 会让那个文件职责不清。

【源码依据】LdsLocationManageServiceImpl.autoProcessLocation 是一条 if-else 链，
命中即 return，顺序写死在代码里（行号为 2026-11-24 版本）：

    594  lockEnable=0         -> 直接 return，下面全不跑
    629  inLocation           -> 无条件 return（有库存就建入库单并删库存）
    655  fullLocationOut      -> 需 locationStatus=1（占用）
    671  emptyLocationIn      -> 需 locationStatus=0（空闲）
    743  fullContainerOut     -> 需 materialCode 非空
    755  emptyContainerIn     -> 需 materialCode 为空
    766  containerFullOut     -> 需 materialCode 非空
    788  containerEmptyOut    -> 需 materialCode 为空
    803  emptyContainerInApply-> 不在本次 11 项内

由此推出的四条硬冲突（见 _check_conflicts）。

【三个静默失败陷阱，写这个文件的主要原因】
  T1  不传 areaId  -> 只更新 lockEnable，其余字段全不动，却返回「修改成功」
       (LdsLocationManageServiceImpl.java:374-404)
  T2  传了 areaId  -> 库位组/深浅位/排/列/层/上下料顺序/默认容器类型/默认物料/
       叫料物料+备注/设备动作状态/任务数上限，不传就被置 NULL (:383-399)
  T3  查重用的是传入值，locationCode 传 null 时 SQL 变成 location_code = null，
       恒不命中，能蒙混过关 (:354-367)
所以写入必须「读全量 -> 只改目标字段 -> 原样回传」。
"""
import hashlib
import json
import time

from lds_client import (ToolResult, _ok, _msg, idempotent_apply,
                        token_expiry_fields as _PREVIEW_EXPIRY_FIELDS)


# ---------- 11 个控制信息的唯一定义源 ----------
# chainOrder: 在 autoProcessLocation 的 if-else 链里的位置；None = 不参与该链
# effective:  False = 能存进去但当前版本没有业务逻辑读它
CONTROL_FIELDS = {
    'inLocation': {
        'label': '入库接驳', 'chainOrder': 1, 'effective': True,
        'why': '库位是外来货的入口，货到就自动转成入库单并清掉库位库存',
        'keywords': ['入库接驳', '入库口', '收货口', '接驳位', '满托入库',
                     '货到了就算入库', '算入库'],
    },
    'outLocation': {
        'label': '出库接驳', 'chainOrder': None, 'effective': True,
        'why': '库区库存不由 LDS 管时，找空库位只在这类接驳位里找。不参与自动处理链',
        'keywords': ['出库接驳', '出库口', '发货口', '满托出库', '出货口'],
    },
    'isSaveShelf': {
        'label': '存放可移动货架', 'chainOrder': None, 'effective': True,
        'why': '这个库位要放移动货架（大库位套小库位），需配合库区的移动货架绑定',
        'keywords': ['可移动货架', '移动货架', '货架位', '大库位', '缓存架',
                     '放货架'],
    },
    'fullShelfOut': {
        'label': '可移动货架满料后自动下料', 'chainOrder': None, 'effective': False,
        'why': '全仓零消费点，勾了也不会触发任何逻辑',
        'keywords': ['货架满料后自动下料', '货架满料自动下料', '货架满了自动下料',
                     '货架满料后下料', '货架满了就下料', '货架满后自动'],
    },
    'emptyLocationIn': {
        'label': '空库位自动叫料', 'chainOrder': 3, 'effective': True,
        'why': '库位空着就自动叫料进来，与「满库位自动下料」互补，与「入库接驳」互斥',
        'keywords': ['空库位自动叫料', '空了就叫料', '空了就自动', '空着就叫料',
                     '空着就自动', '空位自动叫料', '缺料补料', '空了就上料',
                     '空库位叫料', '空位自动上料'],
    },
    'fullLocationOut': {
        'label': '满库位自动下料', 'chainOrder': 2, 'effective': True,
        'why': '库位满了就自动下料搬走，与「空库位自动叫料」互补，与「入库接驳」互斥',
        'keywords': ['满库位自动下料', '满了就下料', '满了就自动', '满位自动下料',
                     '满了就搬走', '满库位下料', '满位自动'],
    },
    'fullContainerOut': {
        'label': '库位满容器自动下满上空', 'chainOrder': 4, 'effective': True,
        'why': '满托盘进、空托盘出，一次空满交换。与「满容器自动下满」互斥',
        'keywords': ['下满上空', '满箱换空箱', '空满交换', '满容器下满上空',
                     '满托换空托', '下满再上空'],
    },
    'containerFullOut': {
        'label': '库位满容器自动下满', 'chainOrder': 6, 'effective': True,
        'why': '有满托盘就自动下满，不回收空箱。与「满容器下满上空」互斥',
        'keywords': ['满容器自动下满', '满容器下满', '有货就下', '满托就下'],
    },
    'emptyContainerIn': {
        'label': '库位空容器自动下空上满', 'chainOrder': 5, 'effective': True,
        'why': '空托盘在，自动换成满托盘。与「空容器自动下空」互斥',
        'keywords': ['下空上满', '空托换满托', '空容器下空上满', '空箱换满箱',
                     '下空再上满'],
    },
    'containerEmptyOut': {
        'label': '库位空容器自动下空', 'chainOrder': 7, 'effective': True,
        'why': '空托盘在，自动搬走。与「空容器自动下空上满」互斥',
        'keywords': ['空容器自动下空', '空容器下空', '空托搬走', '空托就搬'],
    },
    'locationNg': {
        'label': '库位NG/余料后自动下满', 'chainOrder': None, 'effective': True,
        'why': '只有 1 个消费点，且要求托盘状态正好是 MATERIAL_NG。默认不开',
        'keywords': ['NG', '余料', '不良品'],
    },
}

# 参与 autoProcessLocation 判定链的字段，按源码里的判定顺序排
CHAIN_FIELDS = sorted([k for k, v in CONTROL_FIELDS.items() if v['chainOrder'] is not None],
                      key=lambda k: CONTROL_FIELDS[k]['chainOrder'])

# 默认不开的字段：除非人明确说，判断表里不给推荐值
DEFAULT_OFF = ('fullShelfOut', 'locationNg')

# autoProcessLocation 第一道门禁：lockEnable != 1 就直接 return（源码 594 行）。
# 实测 2026-11-24：3827 个库位里 148 个 lockEnable != 1，其中 20 个已经勾了
# 控制信息 —— 这些配置全都不会执行。刷上了也白刷，必须在判断阶段就说出来。
LOCK_ENABLE_OK = 1

# 能存进去但当前版本不生效的字段
NOT_EFFECTIVE = {k: v['why'] for k, v in CONTROL_FIELDS.items() if not v['effective']}

_LOCATION_BATCH_LIMIT = 50

# 可以回传给 /storage/location/update 的字段（白名单，避免把只读展示字段写进去）
_WRITABLE = (
    'id', 'factoryId', 'factoryAreaId', 'factoryAreaCode', 'factoryAreaName',
    'areaId', 'areaCode', 'areaName',
    'locationCode', 'locationName', 'locationStatus',
    'locationGroupId', 'locationGroupCode',
    'locationRow', 'locationColumns', 'locationFloor',
    'removalOrder', 'listingOrder', 'depthShallowOrder',
    'unrealLocation', 'inLocation', 'outLocation',
    'emptyLocationIn', 'fullLocationOut',
    'fullContainerOut', 'emptyContainerIn', 'containerFullOut', 'containerEmptyOut',
    'emptyContainerInApply', 'isSaveShelf', 'fullShelfOut', 'emptyShelfOut',
    'containerTypeId', 'materialId', 'maxTask',
    'autoProcess', 'autoProcessSequence', 'autoProcessTime',
    'lockEnable', 'ruleId', 'associatedLocationCode', 'remark',
    'returnEmptyLocation', 'enablePlcCheck', 'shelfMaterialId',
    'callMaterialId', 'callRemark', 'locationNg',
    'extend1', 'extend2', 'extend3', 'extend4',
    'extend5', 'extend6', 'extend7', 'extend8',
    'secondTaskCode', 'secondContainerCode',
    'plcInventoryContainerCode', 'plcEmptyContainer', 'plcEmptyMaterial',
    'deviceActionStatus',
)

# 守字段：写控制信息绝不允许改动它们。回读时逐个比对
_WITNESS = {
    'locationStatus': '库位状态',
    'lockEnable': '启用状态',
    'callMaterialId': '默认叫料物料',
    'ruleId': '指定上下料规则',
    'remark': '备注',
    'containerTypeId': '默认容器类型',
    'materialId': '默认库存物料',
    'autoProcess': '库位自动处理',
}


# ---------- 预演缓存（本模块自持，避免和 tools_updown_write 循环依赖） ----------
_PREVIEW_CACHE = {}
_PREVIEW_TTL = 600


def _clean_cache():
    now = time.time()
    for k in list(_PREVIEW_CACHE.keys()):
        if _PREVIEW_CACHE[k]['expire_at'] < now:
            _PREVIEW_CACHE.pop(k, None)


def _make_token(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True) + str(time.time())
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def _safe(fn):
    try:
        return fn()
    except Exception as e:
        return ToolResult(False, error_code='TOOL_ERROR', detail=str(e),
                          message_for_user='工具执行出错：%s' % e,
                          suggestions=['不要反复重试，把这条信息报告给维护者'])


# ---------- 工具函数 ----------

def _norm(text):
    """全角转半角 + 去空白，和 resolve_ref 的处理保持一致。"""
    t = str(text or '')
    for full, half in ((chr(0x2014), '-'), (chr(0x2013), '-'), (chr(0xFF0D), '-'),
                       (chr(0x2015), '-'), (chr(0x2212), '-')):
        t = t.replace(full, half)
    return ' '.join(t.split())


def _resolve_area(client, keyword):
    """按名称解析库区。延迟导入避免与 tools_updown_write 循环依赖。"""
    from tools_updown_write import _impl_lds_resolve_ref
    return _impl_lds_resolve_ref(client, 'area', keyword)


def _list_area_locations(client, area_id):
    """拉某库区下全部库位。必须分页：实测单库区最多 350 条。"""
    out, page, size = [], 1, 200
    while True:
        st, js = client._raw('/storage/location/page',
                             {'pageNo': page, 'pageSize': size, 'areaId': area_id},
                             'POST')
        if not _ok(js):
            return None, _msg(js)
        recs = ((js.get('data') or {}).get('records') or [])
        out.extend(recs)
        if len(recs) < size:
            break
        page += 1
        if page > 30:
            break
    return out, None


def _fetch_location(client, location_code):
    st, js = client._raw('/storage/location/getLocationManage',
                         {'locationCode': location_code}, 'POST')
    if not _ok(js):
        return None, _msg(js)
    d = js.get('data')
    if not d:
        return None, '按编码 %s 查不到库位' % location_code
    return d, None


def _shelf_context(client, area_id):
    """查这个库区是不是移动货架库区，以及它指向的大库位在哪。只读。

    为什么需要：isSaveShelf（存放可移动货架）该勾在【大库位】上，
    也就是移动货架库区的 shelfLocationId 指向的那个库位，
    **不是**缓存架内部的小库位。

    依据：
      源码 YiWeiS60OperateServiceImpl.processShelfLocation() L1391-1429
      按 isShelfMove=1 + shelfLocationId 反查库区，不按内部小库位的 isSaveShelf。
      实测 4 个样本全部符合：大库位自己 isSaveShelf=1。
    """
    out = {'isShelfMove': False, 'shelfLocationId': None,
           'shelfLocationCode': None, 'shelfOwnerArea': None}
    if area_id is None:
        return out
    st, js = client._raw('/storage/area/getAllArea', None, 'POST')
    if not _ok(js):
        return out
    for a in (js.get('data') or []):
        if str(a.get('id')) != str(area_id):
            continue
        if a.get('isShelfMove') != 1:
            return out
        out['isShelfMove'] = True
        sid = a.get('shelfLocationId')
        out['shelfLocationId'] = sid
        if sid is None:
            return out
        try:
            st2, js2 = client._raw('/storage/location/getLocationManage',
                                   {'id': sid}, 'POST')
            d = (js2.get('data') or {}) if _ok(js2) else {}
        except Exception:
            d = {}
        out['shelfLocationCode'] = d.get('locationCode')
        out['shelfOwnerArea'] = d.get('areaName')
        return out
    return out


def _shelf_hint(ctx):
    """把 _shelf_context 的结果变成一句人话。"""
    if not ctx or not ctx.get('isShelfMove'):
        return None
    code = ctx.get('shelfLocationCode')
    area = ctx.get('shelfOwnerArea')
    if not code:
        return ('这个库区本身是移动货架库区（isShelfMove=1），'
                '但没绑定大库位（shelfLocationId 为空）。'
                'isSaveShelf 不该勾在内部小库位上，'
                '需要先在库区管理里把它绑到对应大库位。')
    where = ('它在「%s」库区' % area) if area else ''
    return ('这个库区本身就是移动货架库区（isShelfMove=1），'
            '内部小库位不需要勾「存放可移动货架」。'
            'isSaveShelf 要勾在上层大库位 **%s** 上%s，'
            '不要勾在缓存架内部小库位。' % (code, where))


# 【2026-12-01】业务语义层。
# 关键词表（CONTROL_FIELDS[*]['keywords']）只认开关名本身：
#   「空库位自动叫料」认得出来，「上机台空了要补满卷」就认不出来。
# 结果就是实施说人话时 judge_location_control 一律回「判断不出来」，帮不上忙。
# 这里补一层「状态词 + 动作词同时出现」的推断，判据和技能里那张映射表一致：
#   库位空了要补      -> emptyLocationIn
#   库位满了要送走    -> fullLocationOut
#   空托盘/空卷筒收走 -> containerEmptyOut
#   空容器换满容器    -> emptyContainerIn
#   满容器换空容器    -> fullContainerOut
# 只认「状态 + 动作」同时出现，单靠一个词不算，避免误判。
_SEMANTIC_RULES = (
    ('emptyLocationIn',
     ('空了', '空着', '空出来', '空库位', '缺料', '没料', '没有料'),
     ('补', '叫料', '上料', '上满', '送入', '送进', '要货')),
    ('fullLocationOut',
     ('满了', '满库位', '满料', '满库存', '占满'),
     ('下料', '送走', '搬走', '运走', '取走', '清走', '腾')),
    ('containerEmptyOut',
     ('空托盘', '空卷筒', '空箱', '空容器', '空料箱', '空料架'),
     ('收走', '拿走', '收掉', '搬走', '下空', '运走', '清走')),
    ('emptyContainerIn',
     ('空托盘', '空卷筒', '空容器', '空箱'),
     ('换满', '换成满', '换满的', '上满', '下空上满')),
    ('fullContainerOut',
     ('满托盘', '满卷筒', '满容器', '满箱', '满卷'),
     ('换空', '换成空', '换空的', '上空', '下满上空', '空满交换')),
)


def _match_semantic(text):
    """业务说法 -> 控制字段。返回 (字段列表, 明细)。"""
    t = _norm(text).lower()
    hits, detail = [], {}
    for field, states, actions in _SEMANTIC_RULES:
        if field in DEFAULT_OFF:
            continue
        s = [w for w in states if w.lower() in t]
        a = [w for w in actions if w.lower() in t]
        if s and a:
            hits.append(field)
            detail[field] = s[:1] + a[:1]
    return hits, detail


def _match_scenario(text, shelf_ctx=None):
    """关键词匹配。返回 (命中的字段列表, 命中的关键词明细)。

    命中不了的字段不猜 —— 调用方把它放进 needConfirm 让人去问。

    shelf_ctx：传了且该库区是移动货架库区时，把 isSaveShelf
    从结果里剔除 —— 它该勾在大库位上，不是内部小库位。
    只剔除、不新增，不改其它字段的判定。
    """
    t = _norm(text).lower()
    hits, detail = [], {}
    for name, spec in CONTROL_FIELDS.items():
        if name in DEFAULT_OFF:
            continue
        got = [kw for kw in spec['keywords'] if kw.lower() in t]
        if got:
            hits.append(name)
            detail[name] = got
    # 关键词没认出来的，用业务语义补一层（状态词 + 动作词同时出现才算）
    _s_hits, _s_detail = _match_semantic(text)
    for _f in _s_hits:
        if _f not in hits:
            hits.append(_f)
            detail[_f] = _s_detail[_f]

    # 移动货架库区：内部小库位不该勾 isSaveShelf
    if shelf_ctx and shelf_ctx.get('isShelfMove') and 'isSaveShelf' in hits:
        hits.remove('isSaveShelf')
        detail.pop('isSaveShelf', None)
    # 按判定链顺序排，读起来和代码一致
    hits.sort(key=lambda k: (CONTROL_FIELDS[k]['chainOrder'] is None,
                             CONTROL_FIELDS[k]['chainOrder'] or 99))
    return hits, detail


# 「全部打开」这类说法：不能只回答「请指定一个」，
# 必须先把互斥组合摆出来，否则人会以为真的可以全开。
ALL_FLAGS_PATTERNS = (
    '全部打开', '全打开', '都打开', '全部开启', '全开',
    '全部开启', '一个都别落下', '一个不落', '全部勾上',
    '全勾上', '所有控制信息', '都勾上', '全部都要',
    'all flags', 'enable all', 'turn on all',
)


def _wants_all_flags(text):
    """这句话是不是在要「全部打开」。"""
    t = _norm(text).lower()
    return [p for p in ALL_FLAGS_PATTERNS if p.lower() in t]


def _conflict_brief():
    """把四条冲突整理成一份可直接读的清单（全开时用）。"""
    allon = {k: 1 for k in CONTROL_FIELDS}
    by_fields = {}
    for msg, fields in _check_conflicts(allon):
        by_fields[tuple(sorted(fields))] = msg
    return [
        {'group': 'A', 'fields': ['inLocation'],
         'against': [k for k in CHAIN_FIELDS if k != 'inLocation'],
         'rule': ('入库接驳在判定链第 1 位，一旦开就无条件返回，'
                  '后面 6 个字段全部永远不执行。它必须单独存在。')},
        {'group': 'B', 'fields': ['fullContainerOut', 'containerFullOut'],
         'rule': ('两者都要求容器里有料，前者在链上第 4 位、'
                  '后者在第 6 位，后者永远不执行。二选一。')},
        {'group': 'C', 'fields': ['emptyContainerIn', 'containerEmptyOut'],
         'rule': ('两者都要求容器是空的，前者在链上第 5 位、'
                  '后者在第 7 位，后者永远不执行。二选一。')},
    ]


def _check_conflicts(flags):
    """四条硬冲突。返回 [(冲突说明, 涉及字段)]。

    依据全部来自 autoProcessLocation 的 if-else 链顺序。
    """
    on = {k for k, v in (flags or {}).items() if v == 1 and k in CONTROL_FIELDS}
    issues = []

    if 'inLocation' in on:
        others = [f for f in on if f != 'inLocation' and f in CHAIN_FIELDS]
        if others:
            issues.append((
                '「入库接驳」在判定链最前面（源码 629 行），一旦开启就无条件 return，'
                '同时开的 %s 永远不会执行。' % '、'.join(
                    CONTROL_FIELDS[f]['label'] for f in others),
                ['inLocation'] + others))

    if 'fullContainerOut' in on and 'containerFullOut' in on:
        issues.append((
            '「库位满容器自动下满上空」和「库位满容器自动下满」都要求容器里有料，'
            '前者在 743 行、后者在 766 行，后者永远不会执行。二选一。',
            ['fullContainerOut', 'containerFullOut']))

    if 'emptyContainerIn' in on and 'containerEmptyOut' in on:
        issues.append((
            '「库位空容器自动下空上满」和「库位空容器自动下空」都要求容器是空的，'
            '前者在 755 行、后者在 788 行，后者永远不会执行。二选一。',
            ['emptyContainerIn', 'containerEmptyOut']))

    return issues


def _notes(flags):
    """不冲突但必须说出口的提醒。"""
    out = []
    on = {k for k, v in (flags or {}).items() if v == 1}
    if 'fullLocationOut' in on and 'emptyLocationIn' in on:
        out.append('「满库位自动下料」+「空库位自动叫料」是合法组合：'
                   '两者靠库位状态互斥（占用 vs 空闲），正好互补。')
    if 'outLocation' in on:
        out.append('「出库接驳」不参与自动处理判定链，只影响「按库区找空库位」时的筛选范围。')
    for k in on:
        if k in NOT_EFFECTIVE:
            out.append('「%s」（%s）：能存进去，但当前版本没有任何业务逻辑读它，'
                       '勾了不会生效。' % (CONTROL_FIELDS[k]['label'], k))
        elif k == 'locationNg':
            out.append('「%s」（%s）：只有 1 个消费点，且要求托盘状态正好是 MATERIAL_NG，'
                       '默认不开。' % (CONTROL_FIELDS[k]['label'], k))
    return out


def _build_body(rec, flags):
    """读全量 -> 只改目标字段 -> 原样回传。这是同时避开 T1/T2/T3 的唯一写法。"""
    body = {}
    for k in _WRITABLE:
        if k in rec:
            body[k] = rec[k]
    body['id'] = rec.get('id')
    for k, v in (flags or {}).items():
        if k in CONTROL_FIELDS:
            body[k] = int(v)
    return body


def _diff(rec, flags):
    """只列出真正会变的字段。"""
    out = {}
    for k, v in (flags or {}).items():
        if k not in CONTROL_FIELDS:
            continue
        old = rec.get(k)
        new = int(v)
        if (old if old is not None else 0) != new:
            out[k] = {'label': CONTROL_FIELDS[k]['label'],
                      'before': old, 'after': new}
    return out


# ============ 1) judge_location_control —— 只读判断 ============

def _area_from_location(client, location_code):
    """由库位编码反查它的库区。只读。

    为什么要有这个：用户经常只知道库位编码（如 ZZTEST-A-1），
    不知道它属于哪个库区。库位详情里本来就带 areaName，
    直接拿它去解析就行，不要让模型自己拼。返回 (area_name, err)。
    """
    if not location_code or not str(location_code).strip():
        return None, '需要库位编码'
    rec, err = _fetch_location(client, str(location_code).strip())
    if err:
        return None, err
    nm = rec.get('areaName') or rec.get('areaCode')
    if not nm:
        return None, '库位 %s 没有关联库区' % location_code
    return nm, None


def _impl_lds_judge_location_control(client, scenario, area=None, location_codes=None,
                                     location_code=None):
    """根据业务场景判断某库区的库位该开哪些控制信息。只读，绝不写入。

    area 可以是库区名；只知道库位编码时传 location_code，
    工具会自己反查它属于哪个库区，不要让用户去查。
    """
    if not scenario or not str(scenario).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='请用一句话描述业务场景，'
                                           '例如「库位空了就自动叫料」或「货到了就算入库」',
                          suggestions=['可以说：空着就自动叫料',
                                       '也可以说：满了就自动下料'])
    if (not area or not str(area).strip()) and location_code:
        area, _e = _area_from_location(client, location_code)
        if _e:
            return ToolResult(False, error_code='REF_NOT_FOUND',
                              message_for_user='由库位 %s 反查库区失败：%s' % (location_code, _e))
    if not area or not str(area).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供库区名称或编码，或者直接给一个库位编码')

    rr = _resolve_area(client, area)
    if not rr.ok:
        rr.message_for_user = '库区解析失败：%s' % rr.message_for_user
        return rr
    a = rr.data['resolved']

    recs, err = _list_area_locations(client, a['id'])
    if err:
        return ToolResult(False, error_code='API_ERROR', detail=err,
                          message_for_user='查询库位失败：%s' % err)

    if location_codes:
        want = {str(x).strip() for x in location_codes}
        recs = [r for r in recs if str(r.get('locationCode')) in want]
        missing = want - {str(r.get('locationCode')) for r in recs}
        if missing:
            return ToolResult(False, error_code='REF_NOT_FOUND',
                              message_for_user='这些库位在该库区下查不到：%s'
                                               % '、'.join(sorted(missing)),
                              suggestions=['确认库位编码是否正确',
                                           '确认这个库位确实属于该库区'])

    if not recs:
        return ToolResult(True, data={'area': a, 'total': 0, 'recommended': [],
                                      'perLocation': [], 'conflicts': [],
                                      'notEffective': NOT_EFFECTIVE,
                                      'needConfirm': ['该库区下一个库位都没有，无从判断']},
                          message_for_user='库区「%s」下没有库位。' % (a.get('name') or area),
                          warnings=['库区存在但库位为空，规则配了也定位不到位置'])

    # 移动货架库区的小库位不该勾 isSaveShelf，下面会把它剔除
    shelf_ctx = _shelf_context(client, a['id'])
    shelf_hint_text = _shelf_hint(shelf_ctx)

    hits, detail = _match_scenario(scenario, shelf_ctx=shelf_ctx)
    flags = {k: 1 for k in hits}

    # 默认不开的字段：只有人明确说了才给，绝不主动推荐
    for k in DEFAULT_OFF:
        if any(kw.lower() in _norm(scenario).lower()
               for kw in CONTROL_FIELDS[k]['keywords']):
            flags[k] = 1
            detail[k] = [kw for kw in CONTROL_FIELDS[k]['keywords']
                         if kw.lower() in _norm(scenario).lower()]

    # 「全部打开」：不能只回「请指定一个」，必须先把互斥组合说清楚
    all_kw = _wants_all_flags(scenario)
    conflict_groups = []
    if all_kw:
        conflict_groups = _conflict_brief()

    conflicts = _check_conflicts(flags)
    notes = _notes(flags)
    if shelf_hint_text:
        notes = [shelf_hint_text] + notes
    n_disabled = sum(1 for r in recs if r.get('lockEnable') != LOCK_ENABLE_OK)
    if n_disabled:
        notes = [('该库区 %d/%d 个库位处于禁用状态（lockEnable != 1）。'
                  'autoProcessLocation 第一道门就是查它（源码 594 行），'
                  '禁用的库位勾了控制信息也永远不会执行 —— 先确认这些库位该不该启用。')
                 % (n_disabled, len(recs))] + notes

    need_confirm = []
    if all_kw:
        need_confirm.append(
            '用户要求「全部打开」，但 11 个控制信息不能同时生效。'
            '必须先把 conflictGroups 里三组互斥说给用户，再让他选要哪几个。'
            '全开下去会被 preview_location_control 直接拒绝（CONFLICT_REJECTED），'
            '所以不要先说「好的我来试试」。')
    elif not hits:
        need_confirm.append('这句话里没有能对上判断表的关键词，'
                            '不要自己猜，请用户从 11 个选项里指一个')

    per_loc = []
    for r in recs:
        cur = {k: r.get(k) for k in CONTROL_FIELDS}
        dis = r.get('lockEnable') != LOCK_ENABLE_OK
        per_loc.append({
            'locationCode': r.get('locationCode'),
            'locationName': r.get('locationName'),
            'locationStatus': r.get('locationStatus'),
            'lockEnable': r.get('lockEnable'),
            'disabled': dis,
            'current': cur,
            'diff': _diff(r, flags),
        })

    n_change = sum(1 for x in per_loc if x['diff'])
    rec_labels = [{'field': k, 'label': CONTROL_FIELDS[k]['label'],
                   'why': CONTROL_FIELDS[k]['why'],
                   'effective': CONTROL_FIELDS[k]['effective'],
                   'matchedKeywords': detail.get(k, [])}
                  for k in flags]

    msg = '库区「%s」共 %d 个库位' % (a.get('name') or area, len(recs))
    if flags:
        msg += '，按「%s」判断该开：%s' % (
            scenario, '、'.join(CONTROL_FIELDS[k]['label'] for k in flags))
        msg += '。其中 %d 个库位需要改。' % n_change
        if n_change == 0:
            msg += '（当前已经是这个配置，无需改动）'
    else:
        msg += '，这句话我判断不出来该开哪些，需要你确认。'

    return ToolResult(True,
                      data={
                          'area': a,
                          'scenario': scenario,
                          'total': len(recs),
                          'recommended': rec_labels,
                          'needChangeCount': n_change,
                          'perLocation': per_loc,
                          'conflicts': [{'message': m, 'fields': f} for m, f in conflicts],
                          'shelfHint': ({'isShelfMove': shelf_ctx.get('isShelfMove'),
                                         'shelfLocationId': shelf_ctx.get('shelfLocationId'),
                                         'shelfLocationCode': shelf_ctx.get('shelfLocationCode'),
                                         'shelfOwnerArea': shelf_ctx.get('shelfOwnerArea'),
                                         'hint': shelf_hint_text}
                                        if shelf_ctx.get('isShelfMove') else None),
                          'conflictGroups': conflict_groups,
                          'allFlagsRequested': bool(all_kw),
                          'notes': notes,
                          'disabledCount': n_disabled,
                          'notEffective': NOT_EFFECTIVE,
                          'needConfirm': need_confirm,
                      },
                      message_for_user=msg,
                      warnings=_judge_warnings(conflicts, conflict_groups, notes),
                      suggestions=['把 perLocation 里 diff 非空的库位列给用户看，确认后再预演',
                                   '用户明确说「执行」才调 preview_create_rule 或 preview_location_control'])


def _judge_warnings(conflicts, conflict_groups, notes):
    """把冲突、全开说明、其它提醒合成一个列表。"""
    out = [c[0] for c in (conflicts or [])]
    if conflict_groups:
        for g in conflict_groups:
            out.append('全开不可行（%s 组）：%s' % (g['group'], g['rule']))
    out.extend(notes or [])
    return out


def lds_judge_location_control(client, *a, **k):
    return _safe(lambda: _impl_lds_judge_location_control(client, *a, **k))


# ============ 2) preview_location_control —— 只读预演 ============

def _impl_lds_preview_location_control(client, plan):
    """按 plan 生成逐库位的改前/改后对照 + controlToken。绝不写入。"""
    if not plan or not isinstance(plan, list):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='plan 必须是非空列表，'
                                           '每项形如 {"locationCode": "A01", '
                                           '"flags": {"emptyLocationIn": 1}}')
    if len(plan) > _LOCATION_BATCH_LIMIT:
        return ToolResult(False, error_code='BATCH_TOO_LARGE',
                          message_for_user='一次最多改 %d 个库位，你给了 %d 个。'
                                           '请收窄库区或用 locationCodes 分批。'
                                           % (_LOCATION_BATCH_LIMIT, len(plan)),
                          suggestions=['只改这次场景真正涉及的库位',
                                       '分批执行，每批不超过 %d 个' % _LOCATION_BATCH_LIMIT])

    # ---- 先做全局冲突检查（跨库位合并看，因为一个人可能想全开）----
    merged = {}
    for item in plan:
        if not isinstance(item, dict):
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='plan 里每一项都必须是对象')
        for k, v in (item.get('flags') or {}).items():
            if k not in CONTROL_FIELDS:
                return ToolResult(False, error_code='VALIDATION_FAILED',
                                  message_for_user='不认识的字段 %s。可用字段：%s'
                                                   % (k, '/'.join(sorted(CONTROL_FIELDS))),
                                  suggestions=['只能用那 11 个控制信息字段'])
            if int(v) == 1:
                merged[k] = 1

    conflicts = _check_conflicts(merged)
    if conflicts:
        return ToolResult(False, error_code='CONFLICT_REJECTED',
                          data={'conflicts': [{'message': m, 'fields': f}
                                              for m, f in conflicts]},
                          message_for_user='配置冲突，不能执行：' +
                                           '；'.join(m for m, _ in conflicts),
                          suggestions=['按冲突说明改成互斥组合里的一个',
                                       '这些字段同时开，排在后面的永远不会执行'])

    # ---- 逐库位读全量、算 body ----
    items, skipped = [], []
    for item in plan:
        code = str(item.get('locationCode') or '').strip()
        flags = {k: int(v) for k, v in (item.get('flags') or {}).items()
                 if k in CONTROL_FIELDS}
        if not code:
            skipped.append({'locationCode': None, 'reason': '缺 locationCode'})
            continue
        rec, err = _fetch_location(client, code)
        if err:
            skipped.append({'locationCode': code, 'reason': err})
            continue
        # T1 防呆：没有 areaId 时 update 只改 lockEnable，必须直接拒绝
        if rec.get('lockEnable') != LOCK_ENABLE_OK:
            skipped.append({'locationCode': code,
                            'reason': '库位是禁用状态（lockEnable=%s），'
                                      '后端自动处理第一道门就 return，写了也不会执行；'
                                      '要让它生效得先确认这个库位该不该启用' % rec.get('lockEnable')})
            continue
        if rec.get('areaId') is None:
            skipped.append({'locationCode': code,
                            'reason': '该库位没挂库区，改控制信息会静默失败'
                                      '（后端不带 areaId 时只更新启用状态）'})
            continue

        body = _build_body(rec, flags)
        items.append({
            'locationCode': code,
            'locationName': rec.get('locationName'),
            'before': {k: rec.get(k) for k in CONTROL_FIELDS},
            'witness': {k: rec.get(k) for k in _WITNESS},
            'flags': flags,
            'diff': _diff(rec, flags),
            'body': body,
        })

    if not items:
        return ToolResult(False, error_code='NOTHING_TO_DO',
                          data={'skipped': skipped},
                          message_for_user='没有可改的库位：' +
                                           '；'.join('%s（%s）' % (s['locationCode'],
                                                                  s['reason'])
                                                    for s in skipped[:8]))

    payload = {'action': 'update_location_control', 'items': items}
    _clean_cache()
    token = _make_token(payload)
    _PREVIEW_CACHE[token] = {'payload': payload,
                             'expire_at': time.time() + _PREVIEW_TTL}

    n_change = sum(1 for x in items if x['diff'])
    msg = ('将修改 %d 个库位的控制信息（其中 %d 个真有变化）。'
           '每个库位会先读全量再原样回传，不会动库位状态、默认物料、指定规则、备注。'
           '确认执行吗？') % (len(items), n_change)

    return ToolResult(True,
                      data={
                          'preview': [{'locationCode': x['locationCode'],
                                       'locationName': x['locationName'],
                                       'diff': x['diff']} for x in items],
                          'skipped': skipped,
                          'notes': _notes(merged),
                          'notEffective': NOT_EFFECTIVE,
                          'counts': {'total': len(items),
                                     'changeCount': n_change,
                                     'skippedCount': len(skipped)},
                          'controlToken': token,
                          **_PREVIEW_EXPIRY_FIELDS(_PREVIEW_TTL),
                      },
                      message_for_user=msg,
                      warnings=_notes(merged),
                      suggestions=['把 preview 里 diff 非空的项给用户看',
                                   '用户明确回复 执行 / 可以 / 就这样 后再调 '
                                   'apply_location_control(controlToken)',
                                   '用户回复「嗯」「哦」「继续」不算确认'])


def lds_preview_location_control(client, *a, **k):
    return _safe(lambda: _impl_lds_preview_location_control(client, *a, **k))


# ============ 3) apply_location_control —— 写入 ============

def _impl_lds_apply_location_control(client, control_token):
    """执行写控制信息。逐条写入 + 逐条回读；单条失败只回滚这一条。"""
    if not control_token or not str(control_token).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要 controlToken。'
                                           '请先调 preview_location_control 生成预演。',
                          suggestions=['先预演', '把预演结果给用户确认后再执行'])
    token = str(control_token).strip()
    _clean_cache()
    entry = _PREVIEW_CACHE.get(token)
    if not entry:
        return ToolResult(False, error_code='TOKEN_EXPIRED',
                          message_for_user='controlToken 已失效或不存在'
                                           '（有效期 %d 秒，且只能用一次）' % _PREVIEW_TTL,
                          suggestions=['重新调用 preview_location_control',
                                       '如果之前执行过，先查一下库位是不是已经改好了'])
    payload = entry['payload']
    _PREVIEW_CACHE.pop(token, None)

    items = payload.get('items') or []
    applied, verified, rolled_back, failed = [], [], [], []

    for it in items:
        code = it['locationCode']
        body = it['body']
        flags = it.get('flags') or {}
        before = it.get('before') or {}
        witness = it.get('witness') or {}

        # ---- 写 ----
        st, js = client._raw('/storage/location/update', body, 'POST')
        if not _ok(js):
            failed.append({'locationCode': code, 'stage': 'write',
                           'reason': _msg(js)})
            continue
        applied.append(code)

        # ---- 立刻回读比对 ----
        rec2, err = _fetch_location(client, code)
        if err:
            failed.append({'locationCode': code, 'stage': 'readback',
                           'reason': '写后回读失败：%s（状态未知，需人工核对）' % err})
            continue

        bad = []
        for k in flags:
            got = rec2.get(k)
            want = int(flags[k])
            if (got if got is not None else 0) != want:
                bad.append('%s 期望 %s 实际 %s' % (CONTROL_FIELDS[k]['label'], want, got))
        for k, cn in _WITNESS.items():
            old = witness.get(k)
            got = rec2.get(k)
            if (old if old is not None else 0) != (got if got is not None else 0):
                bad.append('守字段「%s」被意外改动：%s -> %s' % (cn, old, got))

        if not bad:
            verified.append(code)
            continue

        # ---- 不一致：只回滚这一条 ----
        rb_body = _build_body(rec2, {k: (before.get(k) if before.get(k) is not None else 0)
                                     for k in CONTROL_FIELDS})
        st3, js3 = client._raw('/storage/location/update', rb_body, 'POST')
        rec3, _ = _fetch_location(client, code)
        restored = True
        if rec3:
            for k in CONTROL_FIELDS:
                if k in (it.get('flags') or {}):
                    old = before.get(k)
                    got = rec3.get(k)
                    if (old if old is not None else 0) != (got if got is not None else 0):
                        restored = False
                        break
        rolled_back.append({'locationCode': code, 'mismatch': bad,
                            'rolledBack': bool(_ok(js3)) and restored})
        failed.append({'locationCode': code, 'stage': 'verify',
                       'reason': '；'.join(bad)})

    total = len(items)
    ok_all = (len(verified) == total)

    if ok_all:
        msg = '已改好 %d 个库位，逐条回读比对通过，库位状态/默认物料/指定规则/备注都没变。' % total
    else:
        msg = ('共 %d 个库位：回读通过 %d 个，失败 %d 个，其中已回滚 %d 个。'
               % (total, len(verified), len(failed),
                  sum(1 for x in rolled_back if x['rolledBack'])))
        bad_rollback = [x for x in rolled_back if not x['rolledBack']]
        if bad_rollback:
            msg += '回滚不完整的有 %d 个，必须人工核对：%s。' % (
                len(bad_rollback),
                '、'.join(x['locationCode'] for x in bad_rollback))

    return ToolResult(ok_all,
                      data={'total': total,
                            'applied': applied,
                            'verified': verified,
                            'failed': failed,
                            'rolledBack': rolled_back,
                            'state': 'OK' if ok_all else 'PARTIAL'},
                      message_for_user=msg,
                      warnings=([] if ok_all else
                                ['没全部通过就不要说「已经改好了」，按 failed 里的原因逐条报告']),
                      suggestions=(['让用户去界面抽查一个库位',
                                    '如果后面还要配规则，用同样的场景再走一次判断']
                                   if ok_all else
                                   ['按 failed 的 stage 分辨是写入失败还是回读不一致',
                                    '回滚不完整的必须人工去 LDS 界面核对']))


# ============ 库位写入门禁（bash 路线唯一的写入口）============
def _impl_lds_location_guard(client, items, action='add', confirm=False):
    """库位新增/修改的唯一安全写入口。

    解决两个已发生的真实事故：
      1. 控制信息字段冲突（emptyContainerIn + containerEmptyOut 同时开，
         判定链前者盖住后者，勾了等于没勾）
      2. 用同一个变量批量喂多个字段，导致多勾
    以及一个通用缺口：bash 路线写完不回读，把「200 成功」当成「配对了」。

    confirm=False 时只做校验、不写入（相当于 preview）；
    confirm=True 才真正写入，并在写后自动回读逐字段比对。

    Args:
        items: [{'locationCode': str, 'fields': {...}, 'control': {...}}]
        action: 'add' | 'update'
        confirm: False=只校验不写；True=写入并回读
    """
    from tools_location_control import (
        CONTROL_FIELDS, _check_conflicts, _fetch_location, _WRITABLE, LOCK_ENABLE_OK,
    )

    if not isinstance(items, list) or not items:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='items 必须是非空列表')

    problems = []
    warnings = []
    plans = []

    for it in items:
        if not isinstance(it, dict):
            problems.append({'locationCode': None, 'reason': '每一项必须是对象'})
            continue
        code = str(it.get('locationCode') or '').strip()
        fields = dict(it.get('fields') or {})
        control = dict(it.get('control') or {})
        if not code:
            problems.append({'locationCode': None, 'reason': '缺 locationCode'})
            continue

        bad = [k for k in control if k not in CONTROL_FIELDS]
        if bad:
            problems.append({'locationCode': code,
                             'reason': '不认识的控制字段 %s（只认 11 个开关）' % bad})
            continue
        flags = {k: 1 for k, v in control.items() if int(v) == 1}

        conflicts = _check_conflicts(flags)
        if conflicts:
            problems.append({
                'locationCode': code,
                'reason': '控制信息冲突：' + '；'.join(m for m, _ in conflicts),
                'conflicts': [{'message': m, 'fields': f} for m, f in conflicts],
            })
            continue

        a_group = [k for k in flags if k in ('emptyLocationIn', 'fullLocationOut')]
        want_ap = int(fields.get('autoProcess', 0) or 0)
        if a_group and want_ap != 1:
            warnings.append({'locationCode': code,
                             'reason': 'A 组开关 %s 需要同时传 autoProcess=1，否则不会执行'
                                       % a_group})

        plans.append({'locationCode': code, 'flags': flags, 'fields': fields})

    if problems:
        return ToolResult(
            False, error_code='LOCATION_GUARD_REJECTED',
            data={'problems': problems, 'warnings': warnings,
                  'total': len(items), 'passed': len(plans)},
            message_for_user=('库位写入被拦下：%d 条有问题。%s'
                              % (len(problems), problems[0]['reason'])),
            suggestions=['按 problems 里的说明改正后再提交',
                         '控制信息只能用互斥组合里的一个',
                         '不确定要勾哪些，先调 judge_location_control'],
        )

    if not confirm:
        return ToolResult(True, data={
            'dryRun': True, 'total': len(plans),
            'plans': [{'locationCode': p['locationCode'], 'flags': p['flags']} for p in plans],
            'warnings': warnings,
        }, warnings=[w['reason'] for w in warnings],
           message_for_user='校验通过 %d 条，未写入。确认后传 confirm=True 执行。' % len(plans))

    done, failed = [], []
    for pl in plans:
        code = pl['locationCode']
        if action == 'update':
            rec, err = _fetch_location(client, code)
            if err:
                failed.append({'locationCode': code, 'reason': err})
                continue
            if rec.get('lockEnable') != LOCK_ENABLE_OK:
                failed.append({'locationCode': code,
                               'reason': '库位禁用（lockEnable=%s），写了也不执行' % rec.get('lockEnable')})
                continue
            if rec.get('areaId') is None:
                failed.append({'locationCode': code, 'reason': '库位没挂库区，改控制信息会静默失败'})
                continue
            body = dict(rec)
            body.update({k: v for k, v in pl['fields'].items() if k in _WRITABLE})
            body.update(pl['flags'])
            st, js = client._raw('/storage/location/update', body, 'POST')
        else:
            body = {k: v for k, v in pl['fields'].items() if k in _WRITABLE}
            body['locationCode'] = code
            body.update(pl['flags'])
            st, js = client._raw('/storage/location/add', body, 'POST')

        ok = isinstance(js, dict) and js.get('code') == 200
        if not ok:
            failed.append({'locationCode': code,
                           'reason': '写接口失败: %s' % str((js or {}).get('message') or js)[:120]})
            continue

        rec2, err2 = _fetch_location(client, code)
        if err2:
            done.append({'locationCode': code, 'verified': False,
                         'reason': '写入成功但回读失败：%s（记为未校验）' % err2})
            continue
        mismatch = []
        for k, v in pl['flags'].items():
            actual = rec2.get(k)
            if int(actual or 0) != int(v):
                mismatch.append({'field': k, 'plan': int(v), 'actual': int(actual or 0)})
        done.append({'locationCode': code, 'verified': not mismatch, 'mismatch': mismatch})

    bad = [d for d in done if not d['verified']]
    ok_n = len(done) - len(bad)
    return ToolResult(
        True, data={'action': action, 'total': len(plans),
                    'written': len(done), 'verifiedOk': ok_n,
                    'mismatch': bad, 'failed': failed, 'warnings': warnings},
        warnings=[w['reason'] for w in warnings],
        message_for_user=('写入 %d 条：回读一致 %d 条，不一致 %d 条，失败 %d 条。'
                          % (len(done), ok_n, len(bad), len(failed))),
    )


def lds_location_guard(client, *a, **k):
    return _safe(lambda: _impl_lds_location_guard(client, *a, **k))

def lds_apply_location_control(client, *a, **k):
    return _safe(lambda: idempotent_apply(_impl_lds_apply_location_control, client, a, k))
