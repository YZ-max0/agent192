# -*- coding: utf-8 -*-
"""U6~U9 · 上下料规则【写工具】第一阶段：参考解析 + 预演（全只读）

设计依据：97_写工具骨架设计.md
本文件**不含任何写操作**，所有函数都是只读。
写操作在 tools_updown_write.py（第二阶段）。

核心设计：
1. 名称→ID 解析绝不允许猜：多命中必须返回候选让人选
2. 预演返回 confirmToken，绑定当次方案，防止「预演A执行B」
3. 七个坑在预演阶段就拦住，不给模型选择权
"""
import hashlib
import json
import re
import time

from lds_client import (ToolResult, _ok, _msg, idempotent_apply,
                        token_expiry_fields as _PREVIEW_EXPIRY_FIELDS)


# ---------- 与 tools_updown.py 保持一致的常量 ----------
MATCH_FIELDS_EFFECTIVE = {
    'areaId': '库区', 'locationId': '单个库位', 'locationIds': '多个库位',
    'containerTypeId': '容器类型', 'materialCode': '物料编码',
    'containerStatus': '容器空满', 'isNg': '是否NG料', 'factoryAreaId': '工厂区域',
}

# 这些字段在匹配条件里填了不生效，但在命中顺序里生效
FIELDS_ONLY_IN_SEQUENCE = {
    'materialSortId': '物料分类',
    'materialGroupId': '物料组',
    'materialId': '物料id',
    'inventoryAge': '库龄',
    'inventoryAgeType': '库龄比较符',
}

RULE_TYPE_NAME = {0: '上料', 1: '下料', 2: '空满交换'}

# 外键校验表：字段 -> (参考接口, 额外参数)
# 返回结构三种都不同，已由 _ref_exists 统一处理
_FK_CHECKS = {
    'containerTypeId': ('容器类型', '/base/container/type/listAll', {'method': 'GET'}),
    'materialId':      ('物料',     '/base/material/management/listMaterialManagement', {'method': 'GET'}),
    'materialSortId':  ('物料分类', '/base/material/list', {'method': 'POST', 'body': {'pageNo': 1, 'pageSize': 500}}),
    'materialGroupId': ('物料组',   '/base/material/group/list', {'method': 'POST', 'body': {'pageNo': 1, 'pageSize': 500}}),
}

# 预演缓存：token -> {payload, expire_at}
# 注意：这是进程内内存，重启即丢失。丢失时用户重新预演即可。
_PREVIEW_CACHE = {}
_PREVIEW_TTL = 600  # 10 分钟


def _clean_cache():
    """清理过期 token。

    【2026-12-08】过期时不再直接丢弃，而是留一块墓碑（只留 payload 摘要）。
    原因：token 10 分钟过期，而用户看草稿、回「确认」经常超过 10 分钟。
    直接丢 → 过期后无法判断「重新预演出来的是不是同一份东西」→
    要么拿旧 token 死磕（撞框架 hard_limit 硬停），要么重新问用户（白等）。
    留摘要后，apply 时能判断新旧是否一致：一致就静默续期执行，
    不一致就停下来把差异告诉用户。
    """
    now = time.time()
    for k in list(_PREVIEW_CACHE.keys()):
        ent = _PREVIEW_CACHE[k]
        if ent.get('expire_at', 0) < now:
            from lds_client import remember_dead, cleanup_dead
            # expire_at 是写入时刻 + TTL，反推即得签发时刻，不必改 7 处写入点
            _exp = ent.get('expire_at')
            _issued = (_exp - _PREVIEW_TTL) if _exp else None
            remember_dead(k, ent.get('payload'),
                          issued_at=_issued, ttl=_PREVIEW_TTL)
            _PREVIEW_CACHE.pop(k, None)
    from lds_client import cleanup_dead
    cleanup_dead()


def _make_token(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True) + str(time.time())
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def _ref_exists(client, path, ref_id, id_key='id', method='GET', body=None):
    """检查某个参考 id 是否真实存在。返回 (存在?, 原因)。

    各接口返回结构不统一，实测有三种：
      - data.records[]   （area / location / materialGroup）
      - data.list[]      （materialSort）
      - data[]           （containerType / material / agvType）
    所以这里统一兼容，避免因为结构猜错而误判「不存在」。
    """
    try:
        st, js = client._raw(path, body, method)
        if not _ok(js):
            return True, '接口不可用，放行'
        d = js.get('data')
        if isinstance(d, dict):
            lst = d.get('records') or d.get('list') or []
        elif isinstance(d, list):
            lst = d
        else:
            lst = []
        if not lst:
            return True, '参考数据为空，放行'
        for x in lst:
            if str(x.get(id_key)) == str(ref_id):
                return True, ''
        return False, '该 id 在参考数据里查不到'
    except Exception as e:
        return True, '校验出错已放行：%s' % e


def _safe(fn):
    """任何未预期异常都转成 TOOL_ERROR，不抛给上层。"""
    try:
        return fn()
    except Exception as e:
        return ToolResult(False, error_code='TOOL_ERROR', detail=str(e),
                          message_for_user='工具执行出错：%s' % e,
                          suggestions=['不要反复重试，把这条信息报告给维护者'])


# ============ U6 · resolve_ref 名称→ID 解析 ============

REF_TYPES = {
    'area':      ('库区',    '/storage/area/page',       ('areaCode', 'areaName'),      'areaName'),
    'location':  ('库位',    '/storage/location/page',   ('locationCode','locationName'),'locationName'),
    'containertype': ('容器类型', '/base/container/type/listAll', ('containerTypeCode','containerTypeName'), None),
    'material':  ('物料',    '/base/material/management/listMaterialManagement', ('key','value'), None),
    'materialsort': ('物料分类', '/base/material/list',    ('classificationCode','classificationName'), None),
    'materialgroup': ('物料组',  '/base/material/group/list', ('materialGroupCode','materialGroupName'), None),
    'agvtype':   ('AGV类型', '/base/AgvType/list',        ('agvTypeCode','agvTypeName'), None),
}

_MAX_CANDIDATES = 10   # 超过这个数就要求用户缩小范围，不返回全部


# ============ 同库区规则索引（性能优化，2026-11-19）============
# 为什么要这个：
#   plan_updown_rule 每次都要回答「这个起点库区已有哪些规则」。
#   原实现是「拉全部规则 → 逐条查子表」，实测 175 条规则 = 171 次 HTTP 调用，
#   单条就要 6~10 秒；配 10 条时这个扫描重复 10 轮，占满批 68 秒里的绝大部分。
#   改成「建一次索引，全批复用」，单条降到 0.5 秒量级。
#
# 安全性：
#   这份数据只用来「向用户提一个冲突提醒」，不参与任何写入判断。
#   即使缓存陈旧，最坏结果是冲突提醒里的条数不准，不会写错数据。
#   TTL 60 秒是安全网（规则可能被 LDS 网页端改动）；任何写操作开头都会强制失效。
_AREA_RULE_INDEX = {'data': None, 'ts': 0.0}
_AREA_RULE_TTL = 60.0


def _invalidate_area_rule_index():
    """写操作后必须调，否则下一轮会读到写之前的老索引。"""
    _AREA_RULE_INDEX['data'] = None
    _AREA_RULE_INDEX['ts'] = 0.0


def _find_rules_by_area(client, area_id):
    """返回匹配条件里引用了 area_id 的规则简表。带进程级缓存。"""
    import time as _t
    now = _t.time()
    cache = _AREA_RULE_INDEX
    if cache['data'] is None or now - cache['ts'] > _AREA_RULE_TTL:
        index = {}
        st, js = client.list_rules_raw(page_no=1, page_size=500)
        recs = ((js.get('data') or {}).get('records') or []) if _ok(js) else []
        for r in recs:
            rid = r.get('id')
            if not rid or not r.get('ruleCode'):
                continue
            st2, js2 = client.get_rule_sub_raw(rid)
            d2 = (js2.get('data') or {}) if _ok(js2) else {}
            seen = set()
            for m in (d2.get('match') or []):
                aid = m.get('areaId')
                if aid is None or aid in seen:
                    continue
                seen.add(aid)
                index.setdefault(aid, []).append({
                    'id': rid, 'code': r.get('ruleCode'),
                    'name': r.get('ruleName'), 'ruleType': r.get('ruleType')})
        cache['data'] = index
        cache['ts'] = now
    return cache['data'].get(area_id, [])


def _impl_lds_resolve_ref(client, ref_type, keyword, factory_code_only=False):
    """把一个名称解析成 ID。命中 0/1/多 三种情况分开处理，绝不猜。"""
    if not ref_type or str(ref_type).strip().lower() not in REF_TYPES:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='refType 必须是 %s 之一' % '/'.join(sorted(REF_TYPES.keys())))
    if not keyword or not str(keyword).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 keyword（要查的名称或编码）')

    rt = str(ref_type).strip().lower()
    cn, path, (code_key, name_key), search_key = REF_TYPES[rt]

    # 符号归一化：实施从 Excel/Word 复制库区名时，连字符常变成全角。
    # 全角破折号和半角连字符肉眼几乎一样，但服务端 like 匹配不到，会误报「查不到」。
    _raw_kw = str(keyword)
    kw = str(keyword).strip()
    _norm_applied = False
    for _full, _half in ((chr(0x2014), '-'), (chr(0x2013), '-'), (chr(0xFF0D), '-'),
                         (chr(0x2015), '-'), (chr(0x2212), '-'),
                         (chr(0xFF0E), '.'), (chr(0x3000), ' ')):
        if _full in kw:
            kw = kw.replace(_full, _half)
            _norm_applied = True
    if _norm_applied:
        kw = ' '.join(kw.split())

    # area / location 支持服务端模糊搜索（实测有效）；其余只有全量列表，本地筛
    # 注意：服务端对 code 和 name 是两个独立过滤参数，只传一个会用不上另一个。
    # 实测 locationName 搜编码返回 0 条，locationCode 才命中，所以两个都要试。
    if rt in ('area', 'location'):
        # 【2026-12-01 实测】area/page 与 location/page 都带数据权限过滤：
        # 登录人数据角色没绑库区时直接返回 total=0，AI 就看不见任何库区/库位，
        # 表现为「所有库区名都查不到」。改用不受权限过滤的接口：
        #   库区 -> POST /storage/area/getAllArea（与 LDS 界面库区树同源）
        #   库位 -> GET  /storage/area/generalTree?type=L
        _allrows = []
        try:
            if rt == 'area':
                _st, _js = client._raw('/storage/area/getAllArea', {}, 'POST')
                _d = (_js or {}).get('data')
                _allrows = _d if isinstance(_d, list) else []
            else:
                _st, _js = client._raw('/storage/area/generalTree?type=L', None, 'GET')
                _flat = []
                def _walkL(node):
                    if isinstance(node, list):
                        for _x in node:
                            _walkL(_x)
                    elif isinstance(node, dict):
                        if node.get('areaType') == 'L':
                            _flat.append(node)
                        for _k in ('children', 'childList', 'list'):
                            if node.get(_k):
                                _walkL(node[_k])
                _walkL((_js or {}).get('data'))
                # generalTree 的库位节点用的是 areaCode/areaName，
                # 而 location/page 用的是 locationCode/locationName。
                # 这里统一补一份 location 字段，后面按同一套 key 过滤。
                for _r in _flat:
                    if not _r.get('locationCode'):
                        _r['locationCode'] = _r.get('areaCode')
                    if not _r.get('locationName'):
                        _r['locationName'] = _r.get('areaName')
                _allrows = _flat
        except Exception:
            _allrows = []

        if _allrows:
            js = {'code': 200, 'data': {'records': _allrows}}
        else:
            # 全量接口也拿不到才退回原分页接口（保持旧行为）
            st, js = client._raw(path, {'pageNo': 1, 'pageSize': 50, search_key: kw}, 'POST')
        d0 = (js or {}).get('data') or {}
        got = d0.get('records') or []
        if len(got) <= 1:
            # 这个字段没搜到或只搜到一个，再用另一个字段试一次，取并集
            other_key = code_key if search_key == name_key else name_key
            st2, js2 = client._raw(path, {'pageNo': 1, 'pageSize': 50, other_key: kw}, 'POST')
            d1 = (js2 or {}).get('data') or {}
            got2 = d1.get('records') or []
            if got2:
                seen = {r.get('id') for r in got}
                got = got + [r for r in got2 if r.get('id') not in seen]
                js = js2 if not got else js
        js = {'code': 200, 'data': {'records': got}}
    else:
        st, js = client._raw(path, None, 'GET')
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询%s失败：%s' % (cn, _msg(js)))

    d = js.get('data')
    if isinstance(d, dict):
        recs = d.get('records') or []
    elif isinstance(d, list):
        recs = d
    else:
        recs = []

    # 本地二次过滤：服务端 like 可能过宽（尤其编码互为前缀），这里按包含关系再筛
    low = kw.lower()
    def hit(r):
        for k in (code_key, name_key):
            v = r.get(k)
            if v and low in str(v).lower():
                return True
        return False

    matched = [r for r in recs if hit(r)]

    def shape(r):
        return {
            'id': r.get('id'),
            'code': r.get(code_key),
            'name': r.get(name_key),
            'areaId': r.get('areaId'),
        }

    if not matched:
        _msg_txt = '没有找到匹配「%s」的%s' % (kw, cn)
        _sug = ['检查名称是否写错', '先用更短的词试一次']
        if _norm_applied:
            _msg_txt += ('。注意：你给的名称里有全角符号，已自动转成半角再查，仍然没找到。'
                         '请确认是不是库区名本身抄错了。')
        else:
            _msg_txt += ('。如果这个名字是从 Excel 或 Word 里复制的，连字符可能是全角，'
                         '我看不出来差别，但数据库里存的是半角。你可以改成半角连字符再试，'
                         '或者给我一个更短的关键词，我列出候选让你挑。')
        return ToolResult(False, error_code='REF_NOT_FOUND',
                          message_for_user=_msg_txt,
                          suggestions=_sug,
                          )

    if len(matched) == 1:
        o = shape(matched[0])
        return ToolResult(True, data={'refType': rt, 'matched': 1, 'resolved': o},
                          message_for_user='「%s」唯一匹配到%s：%s（id=%s）'
                                           % (kw, cn, o.get('name') or o.get('code'), o.get('id')))

    # 多个命中：拒绝执行，返回候选
    if len(matched) > _MAX_CANDIDATES:
        return ToolResult(False, error_code='TOO_MANY_CANDIDATES',
                          message_for_user='「%s」匹配到 %d 个%s，太多了，请用更精确的名称或编码'
                                           % (kw, len(matched), cn),
                          suggestions=['改用完整编码，例如带后缀的那一段'],
                          data=None)

    cands = [shape(r) for r in matched[:_MAX_CANDIDATES]]
    return ToolResult(False, error_code='AMBIGUOUS_NAME',
                      message_for_user='「%s」匹配到 %d 个%s，请指明是哪一个' % (kw, len(matched), cn),
                      suggestions=['把候选列给用户，让他选一个',
                                   '不要自己挑一个最像的'],
                      data={'refType': rt, 'matched': len(matched), 'candidates': cands})


def lds_resolve_ref(client, *a, **k):
    return _safe(lambda: _impl_lds_resolve_ref(client, *a, **k))

# ============ U7 · next_sequence_no 下一个可用顺序号 ============
def _impl_lds_next_sequence_no(client, rule_id):
    """查某规则下一个可用的命中顺序号（后端有空号、重复号两种情况都存在）。"""
    if rule_id is None or str(rule_id).strip() == '':
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 ruleId')
    st, js = client.get_rule_sub_raw(rule_id)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询规则子表失败：%s' % _msg(js))
    d = js.get('data') or {}
    seqs = d.get('Sequence') or d.get('sequence') or []
    used = sorted({s.get('ruleSequence') for s in seqs if s.get('ruleSequence') is not None})
    nxt = 1
    while nxt in used:
        nxt += 1

    warnings = []
    if len(used) != len(seqs):
        warnings.append('现有命中顺序里有重复序号，执行顺序不确定，建议先修正')
    missing = [i for i in range(1, (max(used) if used else 0) + 1) if i not in used]
    if missing:
        warnings.append('现有序号缺号 %s，可能有步骤被误删' % missing)

    return ToolResult(True,
                      data={'ruleId': int(rule_id), 'usedSequences': used,
                            'nextSequence': nxt, 'count': len(seqs)},
                      message_for_user='该规则现有 %d 条命中顺序，已用序号 %s，下一个可用序号是 %d'
                                       % (len(seqs), used or '无', nxt),
                      warnings=warnings)


def lds_next_sequence_no(client, *a, **k):
    return _safe(lambda: _impl_lds_next_sequence_no(client, *a, **k))


# ============ 库位控制信息 · 判断层接口 ============
# 库位控制信息决定 autoProcessLocation 走哪条分支，
# 再决定用哪条规则去叫料/下料。
# 规则配得再对，控制信息没开，库位永远不会自动动。
# 这里只读判断，不写；判不出来就不给结论。
# 延迟导入：tools_location_control 要用本文件的 _impl_lds_resolve_ref。

def _control_hint(client, description, resolved_areas):
    """只读推荐库位控制信息。任何异常都降级为空，不影响主流程。

    为什么要按角色分别问：
      用户原话是「从 A 下料到 B」，里面没有「满了就自动下料」
      这类关键词，整句丢给 judge 只会得到空。
      而起点和终点的语义是固定的：
        起点：货在这儿，满了就要走  -> 满库位自动下料
        终点：空位等着接货      -> 空库位自动叫料
      所以按角色生成场景词再问，比整句丢过去准。

    只提示不阻碍：判不出来就只写一句说明，
    不进 openQuestions，不影响 readyToPreview。
    """
    out = {'fields': [], 'reason': '', 'area': None, 'perArea': []}
    try:
        import tools_location_control as _tlc
    except Exception:
        out['reason'] = 'control layer not available'
        return out
    if not resolved_areas:
        out['reason'] = 'no area resolved'
        return out

    ROLE_SCENES = (
        ('start', '库位满了就自动下料'),
        ('end',   '库位空着就自动叫料'),
    )
    merged = {}
    for idx, a in enumerate(resolved_areas[:3]):
        role, scene = ROLE_SCENES[0] if idx == 0 else ROLE_SCENES[1]
        item = {'area': a.get('name') or a.get('code'), 'role': role,
                'fields': [], 'notes': [], 'disabledCount': 0, 'reason': ''}
        try:
            r = _tlc._impl_lds_judge_location_control(
                client, scene, a.get('name') or a.get('code'))
        except Exception as _e:
            item['reason'] = str(_e)[:120]
            out['perArea'].append(item)
            continue
        if not getattr(r, 'ok', False):
            item['reason'] = (getattr(r, 'message_for_user', '') or 'judge failed')[:120]
            out['perArea'].append(item)
            continue
        d = r.data or {}
        item['fields'] = d.get('recommended') or []
        item['notes'] = (d.get('notes') or []) + ([d['shelfHint']['hint']]
                        if (d.get('shelfHint') or {}).get('hint') else [])
        item['disabledCount'] = d.get('disabledCount') or 0
        for f in item['fields']:
            merged[f['field']] = f
        out['perArea'].append(item)

    out['fields'] = list(merged.values())
    if not out['fields']:
        out['reason'] = ('没说到控制信息，不影响规则本身；'
                         '需要的话可以另外问「这批库位要勾什么」')
    return out


# ============ U8 · preview_create_rule 预演建规则 ============
# ============ 前置门禁：preview 之前的硬校验 ============
def _impl_lds_prereq_gate(client, area_ids):
    """preview 之前强制校验引用到的库区：必须存在，且下面有库位。

    为什么放在 preview：apply_* 必须用 preview_* 发的 token，
    preview 拒绝就不会有 token —— 这是唯一绕不过的位置。

    设计取舍：
    - **不做「至少两个库区」判定**：同库区内的空满交换本来就只有一个库区，
      用启发式会误伤合法配置。这里只查客观事实。
    - **查不到就放行（fail-open）**：接口异常、空表等无法判定的情况一律不阻塞，
      避免把正常流程或离线测试卡死。
    """
    ids = []
    for a in (area_ids or []):
        try:
            v = int(a)
        except (TypeError, ValueError):
            continue
        if v not in ids:
            ids.append(v)
    if not ids:
        return None

    try:
        from tools_updown import _fetch_all as _fa
        try:
            _st, _js = client._raw('/storage/area/getAllArea', {}, 'POST')
            _d = (_js or {}).get('data')
            recs = _d if isinstance(_d, list) else []
            err = None if recs else 'getAllArea 返回空'
        except Exception as _e:
            recs, err = [], str(_e)
        if not recs:
            recs, _total, err = _fa(client, '/storage/area/page', 'POST')
    except Exception:
        return None
    if err or not recs:
        return None   # 无法判定 -> 放行

    by_id = {r.get('id'): r for r in recs}
    missing = [i for i in ids if i not in by_id]
    if missing:
        return ToolResult(
            False, error_code='PREREQ_NOT_READY',
            message_for_user=('前置检查未通过：引用的库区 id=%s 在库区表里查不到。'
                              '先跑 check_prerequisites 确认依赖，不要直接预演。') % (missing,),
            detail='库区表共 %d 条，没有这些 id' % len(recs),
            suggestions=['调用 check_prerequisites 查清缺什么',
                         '用 resolve_ref 重新解析库区名拿到正确 id',
                         '缺库区就先让用户在 LDS 界面补建'],
            data={'gate': 'area_exists', 'missingAreaIds': missing})

    # 【2026-12-01】location/page 同样带数据权限过滤，账号没绑库位时恒返回 total=0，
    # 会把「库区下没有库位」误判成真，导致前置检查永远不通过。
    # 改用 generalTree?type=L（不受权限过滤），按 parentId 统计每个库区的库位数。
    _loc_cnt = {}
    try:
        _st, _js = client._raw('/storage/area/generalTree?type=L', None, 'GET')
        _flat = []
        def _walkL2(node):
            if isinstance(node, list):
                for _x in node:
                    _walkL2(_x)
            elif isinstance(node, dict):
                if node.get('areaType') == 'L':
                    _flat.append(node)
                for _k in ('children', 'childList', 'list'):
                    if node.get(_k):
                        _walkL2(node[_k])
        _walkL2((_js or {}).get('data'))
        for _n in _flat:
            _pid = str(_n.get('parentId') or '')
            _digits = ''.join(ch for ch in _pid if ch.isdigit())
            if _digits:
                _i = int(_digits)
                _loc_cnt[_i] = _loc_cnt.get(_i, 0) + 1
    except Exception:
        _loc_cnt = {}

    empty = []
    for aid in ids:
        if _loc_cnt:
            # 拿到全量库位分布，直接判定；查不到该库区也算 0
            if _loc_cnt.get(aid, 0) == 0:
                row = by_id.get(aid) or {}
                empty.append(row.get('areaName') or row.get('areaCode') or str(aid))
            continue
        # 兜底：全量接口拿不到时才用分页接口
        try:
            _st, js = client._raw('/storage/location/page',
                                  {'pageNo': 1, 'pageSize': 1, 'areaId': aid}, 'POST')
        except Exception:
            continue
        if _ok(js) and ((js.get('data') or {}).get('total') == 0):
            row = by_id.get(aid) or {}
            empty.append(row.get('areaName') or row.get('areaCode') or str(aid))
    if empty:
        return ToolResult(
            False, error_code='PREREQ_NOT_READY',
            message_for_user=('前置检查未通过：库区 %s 下一个库位都没有，规则无法定位到具体位置。'
                              '先补库位再预演。') % ('、'.join(empty),),
            detail='这些库区的 location 总数为 0',
            suggestions=['调用 check_prerequisites 看完整阻塞项',
                         '先建库位，再配上下料规则'],
            data={'gate': 'area_has_no_location', 'areas': empty})

    return None


def _impl_lds_preview_create_rule(client, rule_type, rule_name, rule_code,
                                  match_conditions=None, sequences=None,
                                  rule_priority=1, control_plan=None):
    """预演建规则：只读校验 + 解析名称 + 生成 confirmToken。绝不写入。"""
    errors = []
    warnings = []
    risks = []

    # --- 必填 ---
    if rule_type not in (0, 1, 2):
        errors.append('rule_type 必须是 0(上料) / 1(下料) / 2(空满交换)')
    if not rule_name or not str(rule_name).strip():
        errors.append('rule_name 不能为空')
    if not rule_code or not str(rule_code).strip():
        errors.append('rule_code 不能为空')
    if errors:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='；'.join(errors))

    rule_name = str(rule_name).strip()
    rule_code = str(rule_code).strip()

    # --- 重名查重（后端也查，这里提前查，省得白跑）---
    st, js = client._raw('/storage/ruleManage/page',
                         {'pageNo': 1, 'pageSize': 500, 'ruleCode': rule_code}, 'POST')
    if _ok(js):
        recs = ((js.get('data') or {}).get('records') or [])
        dup = [r for r in recs if str(r.get('ruleCode') or '') == rule_code]
        if dup:
            return ToolResult(False, error_code='DUPLICATE_CODE',
                              message_for_user='规则编码「%s」已被占用（id=%s）' % (rule_code, dup[0].get('id')),
                              suggestions=['换一个编码', '先确认老规则是否该保留'])

    st, js = client._raw('/storage/ruleManage/page',
                         {'pageNo': 1, 'pageSize': 500, 'ruleName': rule_name}, 'POST')
    if _ok(js):
        recs = ((js.get('data') or {}).get('records') or [])
        dup = [r for r in recs if str(r.get('ruleName') or '') == rule_name]
        if dup:
            return ToolResult(False, error_code='DUPLICATE_NAME',
                              message_for_user='规则名称「%s」已被占用（id=%s）' % (rule_name, dup[0].get('id')),
                              suggestions=['换一个名称'])
    # --- 匹配条件：七个坑的硬拦截 ---
    mcs = match_conditions or []
    resolved_matches = []
    for i, m in enumerate(mcs, 1):
        if not isinstance(m, dict):
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='第 %d 条匹配条件格式不对，必须是对象' % i)
        # ---- 外键存在性校验 ----
        # 后端 getRuleMatch() 对每个外键都直接解引用（.getXxxName()），
        # 查不到就 NPE，不会给出可读报错。所以必须在这里提前拦。
        for fk, spec in _FK_CHECKS.items():
            v = m.get(fk)
            if v in (None, '', 0):
                continue
            ok_ref, why = _ref_exists(client, spec[1], v, **spec[2])
            if not ok_ref:
                return ToolResult(False, error_code='REF_NOT_EXISTS',
                                  message_for_user='第 %d 条匹配条件里的%s id=%s 不存在（%s）' % (i, spec[0], v, why),
                                  suggestions=['先调 resolve_ref 查正确的 id',
                                               '不要凭印象填 id，后端查不到会直接 NPE'],
                                  )

        bad = [FIELDS_ONLY_IN_SEQUENCE[k] for k in FIELDS_ONLY_IN_SEQUENCE if m.get(k) not in (None, '', 0)]
        if bad:
            return ToolResult(False, error_code='INEFFECTIVE_FIELD',
                              message_for_user=('第 %d 条匹配条件里填了 %s，这些字段在匹配条件中不生效，'
                                                '系统会静默忽略。要按这些条件筛选，请填在命中顺序里。')
                                               % (i, '、'.join(bad)),
                              suggestions=['从匹配条件里删掉这些字段',
                                           '如需按库龄/物料分类筛选，改填到 sequences 的对应字段',
                                           '按物料筛选请用 materialCode（这个是生效的）'],
                              )
        resolved_matches.append(dict(m))

    # --- 命中顺序：解析库区名 ---
    seqs = sequences or []
    resolved_seqs = []
    for i, s in enumerate(seqs, 1):
        if not isinstance(s, dict):
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='第 %d 条命中顺序格式不对，必须是对象' % i)
        item = dict(s)
        # 支持直接给 areaName / areaCode，自动解析成 areaId
        if not item.get('areaId'):
            key = item.get('areaName') or item.get('areaCode')
            if not key:
                return ToolResult(False, error_code='VALIDATION_FAILED',
                                  message_for_user='第 %d 条命中顺序必须提供 areaId 或 areaName/areaCode' % i)
            r = _impl_lds_resolve_ref(client, 'area', key)
            if not r.ok:
                r.message_for_user = '第 %d 条命中顺序：%s' % (i, r.message_for_user)
                return r
            item['areaId'] = r.data['resolved']['id']
            item['_resolvedArea'] = r.data['resolved']
        if item.get('orderTypeId'):
            warnings.append('第 %d 条命中顺序指定了订单流程 id=%s：**这一步的起终点库区配置将完全失效**'
                            % (i, item['orderTypeId']))
            risks.append('命中顺序绑定订单流程属于高危配置，请确认流程 id 正确')
        # 自动编号：没给 ruleSequence 就按书写顺序补 1,2,3...
        if item.get('ruleSequence') is None:
            item['ruleSequence'] = i
        resolved_seqs.append(item)

    if len(resolved_seqs) == 1:
        warnings.append('命中顺序只有 1 条：该库区找不到库位时会直接报错，不会自动换下一个库区')
    if not resolved_seqs:
        warnings.append('没有配命中顺序：这条规则触发时会报「没有查到顺序的规则」，等于配了不能用')
    if not resolved_matches:
        warnings.append('没有配匹配条件：这条规则永远匹配不上，等于配了不能用')

    risks.append('规则将以『停用』状态创建（lock_enable=0），确认无误后需要另行启用')

    # --- 前置门禁：库区必须真实存在且有库位，否则不发 token ---
    _gate_area_ids = []
    for _m in resolved_matches:
        if _m.get('areaId'):
            _gate_area_ids.append(_m.get('areaId'))
    for _s in resolved_seqs:
        if _s.get('areaId'):
            _gate_area_ids.append(_s.get('areaId'))
    _gate = _impl_lds_prereq_gate(client, _gate_area_ids)
    if _gate is not None:
        return _gate

    # --- 生成预演 ---
    # --- 处理库位控制信息（可选）---
    # 不传 control_plan 时，下面这段一行都不执行，返回结构与改前逐字节一致。
    _ctl_items = None
    control_info = None
    if control_plan:
        try:
            import tools_location_control as _tlc
            _cr = _tlc._impl_lds_preview_location_control(client, control_plan)
            if _cr.ok:
                _ct = (_cr.data or {}).get('controlToken')
                _ent = _tlc._PREVIEW_CACHE.pop(_ct, None) if _ct else None
                _ctl_items = (_ent or {}).get('payload', {}).get('items')
                control_info = {
                    'controlToken': (_cr.data or {}).get('controlToken'),
                    'preview': (_cr.data or {}).get('preview'),
                    'skipped': (_cr.data or {}).get('skipped'),
                    'notes': (_cr.data or {}).get('notes'),
                    'counts': (_cr.data or {}).get('counts'),
                }
                warnings.extend(_cr.warnings or [])
            else:
                # 控制信息没过就不给 token，但规则预演本身不受影响
                control_info = {'rejected': True,
                                'reason': _cr.message_for_user,
                                'errorCode': _cr.error_code,
                                'conflicts': (_cr.data or {}).get('conflicts')}
                warnings.append('库位控制信息未通过：%s' % _cr.message_for_user)
        except Exception as _e:
            control_info = {'rejected': True, 'reason': '控制信息层异常：%s' % str(_e)[:120]}

    payload = {
        'action': 'create_rule',
        'controlItems': _ctl_items,
        'ruleType': rule_type,
        'ruleName': rule_name,
        'ruleCode': rule_code,
        'rulePriority': int(rule_priority) if rule_priority is not None else 1,
        'matchConditions': resolved_matches,
        'sequences': resolved_seqs,
    }
    _clean_cache()
    token = _make_token(payload)
    _PREVIEW_CACHE[token] = {'payload': payload,
                             'expire_at': time.time() + _PREVIEW_TTL}

    n_m = len(resolved_matches)
    n_s = len(resolved_seqs)
    msg = ('将创建 1 条规则「%s」(%s，类型=%s)，%d 条匹配条件，%d 条命中顺序，全部以停用状态。'
           '确认执行吗？') % (rule_name, rule_code, RULE_TYPE_NAME.get(rule_type), n_m, n_s)

    return ToolResult(True,
                      data={
                          'preview': payload,
                          'sequenceResolved': [{k: v for k, v in s.items() if not k.startswith('_')}
                                               for s in resolved_seqs],
                          'confirmToken': token,
                          **_PREVIEW_EXPIRY_FIELDS(_PREVIEW_TTL),
                          'counts': {'matchConditions': n_m, 'sequences': n_s},
                          'controlInfo': control_info,
                      },
                      message_for_user=msg,
                      warnings=warnings,
                      suggestions=['请用户明确回复 执行 / 可以 / 就这样，然后调用 apply_create_rule(confirmToken)',
                                   '用户回复「嗯」「哦」「继续」不算确认'])


def lds_preview_create_rule(client, *a, **k):
    return _safe(lambda: _impl_lds_preview_create_rule(client, *a, **k))

# ============ U9 · apply_create_rule 真正写入（多步 + 补偿）============
def _impl_lds_apply_create_rule(client, confirm_token):
    """执行建规则。必须带 preview 返回的 confirmToken。

    提交顺序：主表 -> N 条匹配条件 -> M 条命中顺序 -> 回读比对。
    任何一步失败都会反序删除已成功的部分。
    """
    _invalidate_area_rule_index()   # 写完规则，同库区索引必须失效
    if not confirm_token or not str(confirm_token).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要 confirmToken。请先调用 preview_create_rule 生成预演。',
                          suggestions=['先预演', '把预演结果给用户确认後再执行'])
    token = str(confirm_token).strip()
    _clean_cache()
    entry = _PREVIEW_CACHE.get(token)
    if not entry:
        return ToolResult(False, error_code='TOKEN_EXPIRED',
                          message_for_user='confirmToken 已失效或不存在（有效期 %d 秒，且只能用一次）' % _PREVIEW_TTL,
                          suggestions=['重新调用 preview_create_rule 生成新的预演',
                                       '如果之前已经执行过，先查一下规则是否已创建，不要重复建'])

    payload = entry['payload']
    # 一次性：先移除，防止重复提交建出两条规则
    _PREVIEW_CACHE.pop(token, None)

    rule_type = payload['ruleType']
    rule_name = payload['ruleName']
    rule_code = payload['ruleCode']
    rule_priority = payload.get('rulePriority', 1)
    matches = payload['matchConditions']
    seqs = payload['sequences']

    created = {'ruleId': None, 'matchIds': [], 'seqIds': []}
    err = None

    # ---- 第 1 步：建主表 ----
    try:
        body = {
            'ruleCode': rule_code,
            'ruleName': rule_name,
            'ruleType': rule_type,
            'rulePriority': rule_priority,
            'lockEnable': 0,      # 一律以停用状态创建，确认后再启用
        }
        st, js = client._raw('/storage/ruleManage/add', body, 'POST')
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='创建规则主表失败：%s' % _msg(js),
                              suggestions=['检查编码/名称是否重复', '什么都没写入，可以重试'])
        # 回查拿到 id
        st2, js2 = client._raw('/storage/ruleManage/page',
                               {'pageNo': 1, 'pageSize': 50, 'ruleCode': rule_code}, 'POST')
        recs = ((js2.get('data') or {}).get('records') or []) if _ok(js2) else []
        hit = [r for r in recs if str(r.get('ruleCode')) == rule_code]
        if not hit:
            raise RuntimeError('规则已提交但回查不到 id，状态未知')
        created['ruleId'] = hit[0]['id']
    except Exception as e:
        err = '创建规则主表时出错：%s' % e

    # ---- 第 2 步：建匹配条件 ----
    if err is None:
        for i, m in enumerate(matches, 1):
            try:
                body = dict(m)
                body['ruleId'] = created['ruleId']
                body['type'] = 0
                st, js = client._raw('/storage/ruleMatch/add', body, 'POST')
                if not _ok(js):
                    err = '第 %d 条匹配条件创建失败：%s' % (i, _msg(js))
                    break
            except Exception as e:
                err = '第 %d 条匹配条件出错：%s' % (i, e)
                break

    # ---- 第 3 步：建命中顺序 ----
    if err is None:
        for i, s in enumerate(seqs, 1):
            try:
                body = {k: v for k, v in s.items() if not k.startswith('_')}
                body['ruleId'] = created['ruleId']
                body['type'] = 1
                st, js = client._raw('/storage/ruleMatch/add', body, 'POST')
                if not _ok(js):
                    err = '第 %d 条命中顺序创建失败：%s' % (i, _msg(js))
                    break
            except Exception as e:
                err = '第 %d 条命中顺序出错：%s' % (i, e)
                break
    # ---- 第 4/5 步：回读比对 + 补偿 ----
    def rollback():
        """反序删除已成功的部分，逐条报告。"""
        log = {'deletedSequences': 0, 'deletedMatches': 0, 'deletedRule': False,
               'failures': []}
        # 先删子表（用 ruleId 整体删，最可靠）
        rid = created['ruleId']
        if rid is None:
            return log
        try:
            st, js = client.get_rule_sub_raw(rid)
            if _ok(js):
                d = js.get('data') or {}
                ms = d.get('match') or []
                ss = d.get('Sequence') or d.get('sequence') or []
                if ms:
                    ids = ','.join(str(x['id']) for x in ms)
                    st2, js2 = client._raw('/storage/ruleMatch/removeRuleMatch?id=%s&type=0' % ids, None, 'GET')
                    if _ok(js2):
                        log['deletedMatches'] = len(ms)
                    else:
                        log['failures'].append('匹配条件删除失败：%s' % _msg(js2))
                if ss:
                    ids = ','.join(str(x['id']) for x in ss)
                    st3, js3 = client._raw('/storage/ruleMatch/removeRuleMatch?id=%s&type=1' % ids, None, 'GET')
                    if _ok(js3):
                        log['deletedSequences'] = len(ss)
                    else:
                        log['failures'].append('命中顺序删除失败：%s' % _msg(js3))
        except Exception as e:
            log['failures'].append('删除子表出错：%s' % e)
        # 再删主表
        try:
            st4, js4 = client._raw('/storage/ruleManage/remove/%s' % rid, None, 'DELETE')
            if _ok(js4):
                log['deletedRule'] = True
            else:
                log['failures'].append('规则删除失败：%s' % _msg(js4))
        except Exception as e:
            log['failures'].append('删除规则出错：%s' % e)
        return log

    if err is not None:
        rb = rollback()
        state = 'CLEANED' if (rb['deletedRule'] and not rb['failures']) else 'UNKNOWN'
        msg = '创建失败：%s。' % err
        if state == 'CLEANED':
            msg += '已回滚（删除规则 1 条、匹配条件 %d 条、命中顺序 %d 条），数据库已恢复原状。' % (
                rb['deletedMatches'], rb['deletedSequences'])
        else:
            msg += ('回滚不完整！已删匹配条件 %d 条、命中顺序 %d 条、规则删除=%s。'
                    ' 残留项必须人工核对。') % (rb['deletedMatches'], rb['deletedSequences'], rb['deletedRule'])
            if rb['failures']:
                msg += ' 失败明细：' + '；'.join(rb['failures'])
        return ToolResult(False,
                          error_code='PARTIAL_SUCCESS' if state != 'CLEANED' else 'API_ERROR',
                          detail=err,
                          message_for_user=msg,
                          data={'rollback': rb, 'state': state,
                                'created': created},
                          suggestions=(['立刻调 get_updown_rule 查看规则 %s 的当前状态' % created['ruleId'],
                                        '告诉用户状态未知，需人工到 LDS 界面核对并清理']
                                       if state != 'CLEANED' else
                                       ['什么都没留下，可以修正后重试']))

    # ---- 回读比对 ----
    st, js = client.get_rule_sub_raw(created['ruleId'])
    d = (js.get('data') or {}) if _ok(js) else {}
    got_m = d.get('match') or []
    got_s = d.get('Sequence') or d.get('sequence') or []

    problems = []
    if len(got_m) != len(matches):
        problems.append('匹配条件条数不符：期望 %d，实际 %d' % (len(matches), len(got_m)))
    if len(got_s) != len(seqs):
        problems.append('命中顺序条数不符：期望 %d，实际 %d' % (len(seqs), len(got_s)))
    # 逐条核对库区
    want_areas = sorted(str(s.get('areaId')) for s in seqs)
    got_areas = sorted(str(s.get('areaId')) for s in got_s)
    if want_areas != got_areas:
        problems.append('命中顺序的库区不一致：期望 %s，实际 %s' % (want_areas, got_areas))

    if problems:
        rb = rollback()
        state = 'CLEANED' if (rb['deletedRule'] and not rb['failures']) else 'UNKNOWN'
        return ToolResult(False,
                          error_code='PARTIAL_SUCCESS' if state != 'CLEANED' else 'VERIFY_FAILED',
                          message_for_user='规则已创建但回读校验不通过：%s。%s' % (
                              '；'.join(problems),
                              '已回滚。' if state == 'CLEANED' else '回滚不完整，状态未知，需人工核对。'),
                          data={'problems': problems, 'rollback': rb,
                                'state': state, 'created': created},
                          suggestions=(['先调 get_updown_rule 核对实际状态'] if state != 'CLEANED'
                                       else ['可以修正参数后重试']))

    # ---- 第 6 步：写库位控制信息（预演时带了才写）----
    ctl_result = None
    _ctl_warnings = []
    _items = payload.get('controlItems')
    if _items:
        try:
            import tools_location_control as _tlc
            _itok = _tlc._make_token({'action': 'update_location_control',
                                      'items': _items})
            _tlc._PREVIEW_CACHE[_itok] = {
                'payload': {'action': 'update_location_control', 'items': _items},
                'expire_at': time.time() + _tlc._PREVIEW_TTL}
            _arc = _tlc._impl_lds_apply_location_control(client, _itok)
            ctl_result = _arc.data if _arc.ok else {
                'ok': False, 'reason': _arc.message_for_user,
                'data': _arc.data}
            if not _arc.ok:
                _ctl_warnings.append(
                    '规则已建成（id=%s），但库位控制信息未全部写入：%s'
                    % (created['ruleId'], _arc.message_for_user))
        except Exception as _ce:
            ctl_result = {'ok': False,
                          'reason': '控制信息层异常：%s' % str(_ce)[:120]}
            _ctl_warnings.append('规则已建成，但控制信息写入出错：%s'
                            % str(_ce)[:120])

    _ctl_msg = ''
    if isinstance(ctl_result, dict):
        _v = ctl_result.get('verified') or []
        _f = ctl_result.get('failed') or []
        _t = ctl_result.get('total')
        if _t and len(_v) == _t and not _f:
            _ctl_msg = ('库位控制信息已同步写入并校验 %d 个库位。'
                        % _t)
        elif _t:
            _ctl_msg = ('库位控制信息部分写入：成功 %d/%d，失败 %d。'
                        % (len(_v), _t, len(_f)))
        elif ctl_result.get('ok') is False:
            _ctl_msg = '库位控制信息未写入。'

    # ---- 成功 ----
    return ToolResult(True,
                      data={
                          'ruleId': created['ruleId'],
                          'ruleCode': rule_code,
                          'ruleName': rule_name,
                          'ruleType': rule_type,
                          'lockEnable': 0,
                          'matchConditionsCreated': len(got_m),
                          'sequencesCreated': len(got_s),
                          'verified': True,
                          'controlInfo': ctl_result,
                      },
                      message_for_user=('已创建规则「%s」(%s)，id=%s，%d 条匹配条件，%d 条命中顺序，'
                                        '回读校验通过。%s规则当前是【停用】状态。'
                                        '订单流程还没建好之前不要启用 —— 启用后一触发就报'
                                        '「没有查到订单类型」。等订单流程（含步骤）建完，'
                                        '再用 preview_set_rules_status + apply_set_rules_status 统一启用。')
                                       % (rule_name, rule_code, created['ruleId'], len(got_m), len(got_s), _ctl_msg),
                      warnings=(['规则不会生效，直到启用（lock_enable=1）——用 preview_set_rules_status + apply_set_rules_status',
                                '启用前建议先用 get_updown_rule 再核对一遍配置']
                                + _ctl_warnings),
                      suggestions=['把 ruleId 告诉用户并说明当前是停用状态',
                                   '不要自动启用'])


def lds_apply_create_rule(client, *a, **k):
    return _safe(lambda: idempotent_apply(_impl_lds_apply_create_rule, client, a, k, token_at=0))

# ============ U10 · preview_update_rule 预演修改 ============
def _impl_lds_preview_update_rule(client, rule_id, new_name=None, new_code=None,
                                  new_priority=None, new_rule_type=None,
                                  match_conditions=None, sequences=None,
                                  force=False):
    """预演修改已有规则。只读，绝不写入。

    修改类操作的核心难点：后端 updateSubTask 会把「没传的字段」显式置为 NULL。
    所以这里必须先读完整现状，明确算出「改前 / 改后」，让人看清到底动了什么。
    """
    if rule_id is None or str(rule_id).strip() == '':
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 ruleId')
    rid = int(rule_id)

    # ---- 读现状 ----
    st, js = client._raw('/storage/ruleManage/getRuleManage?id=%s' % rid, None, 'GET')
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询规则失败：%s' % _msg(js))
    cur = js.get('data')
    if not cur:
        return ToolResult(False, error_code='RULE_NOT_FOUND',
                          message_for_user='没有找到 id=%s 的规则' % rid)

    st, js = client.get_rule_sub_raw(rid)
    sub = (js.get('data') or {}) if _ok(js) else {}
    cur_matches = sub.get('match') or []
    cur_seqs = sub.get('Sequence') or sub.get('sequence') or []

    changes = []          # 主表字段变更
    warnings = []
    risks = []

    # ---- 主表字段变更计算 ----
    upd = {}
    if new_name is not None and str(new_name).strip() != str(cur.get('ruleName') or ''):
        changes.append(('ruleName', cur.get('ruleName'), str(new_name).strip()))
        upd['ruleName'] = str(new_name).strip()
    if new_code is not None and str(new_code).strip() != str(cur.get('ruleCode') or ''):
        changes.append(('ruleCode', cur.get('ruleCode'), str(new_code).strip()))
        upd['ruleCode'] = str(new_code).strip()
    if new_priority is not None and int(new_priority) != cur.get('rulePriority'):
        changes.append(('rulePriority', cur.get('rulePriority'), int(new_priority)))
        upd['rulePriority'] = int(new_priority)
    if new_rule_type is not None and int(new_rule_type) != cur.get('ruleType'):
        if int(new_rule_type) not in (0, 1, 2):
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='ruleType 只能是 0(上料)/1(下料)/2(空满交换)')
        changes.append(('ruleType', cur.get('ruleType'), int(new_rule_type)))
        upd['ruleType'] = int(new_rule_type)
        risks.append('改规则类型会改变触发逻辑，原来匹配的场景可能不再匹配')

    # 【2026-12-01】改类型必须连带名称/编码一起改。
    # 实测事故：规则 933 被改成 ruleType=2（空满交换），名称却还是「上料原材料区至投料区规则」，
    # 编码还是 YCLQ-TLQ-SL。名实不符，后面谁看都会被误导，也掩盖了「本来配对了」这个事实。
    if 'ruleType' in upd:
        _tgt = upd['ruleType']
        _cn, _suf = {0: ('上料', 'SL'), 1: ('下料', 'XL'), 2: ('空满交换', 'KM')}[_tgt]
        _name = str(upd.get('ruleName') or cur.get('ruleName') or '')
        _code = str(upd.get('ruleCode') or cur.get('ruleCode') or '')
        _name_hit = [c for c in ('上料', '下料', '空满交换') if c in _name]
        _code_hit = [s for s in ('SL', 'XL', 'KM') if _code.upper().endswith('-' + s)]
        _bad = []
        if _name_hit and _cn not in _name_hit:
            _bad.append('名称里写着「%s」' % _name_hit[0])
        if _code_hit and _suf not in _code_hit:
            _bad.append('编码以 -%s 结尾' % _code_hit[0])
        if _bad:
            return ToolResult(
                False, error_code='TYPE_NAME_MISMATCH',
                data={'ruleId': rid, 'targetType': _tgt,
                      'targetTypeName': _cn,
                      'currentName': _name, 'currentCode': _code},
                message_for_user=(
                    '不能只改类型：%s，但你要把类型改成「%s」。'
                    '这样会留下名实不符的规则，以后排查会被误导。'
                    % ('、'.join(_bad), _cn)),
                suggestions=[
                    '同时传 new_name 和 new_code 一起改，例如名称以「%s」开头、编码以 -%s 结尾' % (_cn, _suf),
                    '或者保留原类型不改',
                ])

    # ---- 风险判定 ----
    if not changes and match_conditions is None and sequences is None:
        return ToolResult(False, error_code='NO_CHANGE',
                          message_for_user='没有检测到任何变更，请说明要改什么',
                          suggestions=['name / code / priority / ruleType / match_conditions / sequences 至少给一个'])

    # 这条规则是否被在飞订单引用
    try:
        st2, js2 = client._raw('/order/type/getAllOrderType', None, 'POST')
        allflows = ((js2 or {}).get('data') or []) if _ok(js2) else []
        pinned = [s for s in cur_seqs if s.get('orderTypeId')]
        if pinned:
            warnings.append('该规则的命中顺序绑定了订单流程（%d 处），改这些步骤会影响那几条流程的执行'
                            % len(pinned))
    except Exception:
        pass

    if not force and (match_conditions is not None or sequences is not None):
        risks.append('修改匹配条件或命中顺序属于高危操作：后端会把「未传的字段」置为 NULL。'
                     '本工具已自动补全未传字段，但仍建议先用 get_updown_rule 核对改前状态')

    # ---- 如果要改匹配条件/命中顺序，先算出改后内容 ----
    plan_matches = None
    plan_seqs = None
    if match_conditions is not None:
        plan_matches = []
        for i, m in enumerate(match_conditions, 1):
            bad = [FIELDS_ONLY_IN_SEQUENCE[k] for k in FIELDS_ONLY_IN_SEQUENCE
                   if m.get(k) not in (None, '', 0)]
            if bad:
                return ToolResult(False, error_code='INEFFECTIVE_FIELD',
                    message_for_user='第 %d 条匹配条件里填了 %s，这些字段在匹配条件中不生效' % (i, '、'.join(bad)),
                    suggestions=['从匹配条件里删掉它们', '要按库龄/物料分类筛选请填在命中顺序里'])
            for fk, spec in _FK_CHECKS.items():
                v = m.get(fk)
                if v in (None, '', 0):
                    continue
                ok_ref, why = _ref_exists(client, spec[1], v, **spec[2])
                if not ok_ref:
                    return ToolResult(False, error_code='REF_NOT_EXISTS',
                        message_for_user='第 %d 条匹配条件的%s id=%s 不存在（%s）' % (i, spec[0], v, why))
            plan_matches.append(dict(m))

    if sequences is not None:
        plan_seqs = []
        for i, s in enumerate(sequences, 1):
            item = dict(s)
            if not item.get('areaId'):
                key = item.get('areaName') or item.get('areaCode')
                if not key:
                    return ToolResult(False, error_code='VALIDATION_FAILED',
                                      message_for_user='第 %d 条命中顺序必须给 areaId 或 areaName' % i)
                r = _impl_lds_resolve_ref(client, 'area', key)
                if not r.ok:
                    r.message_for_user = '第 %d 条命中顺序：%s' % (i, r.message_for_user)
                    return r
                item['areaId'] = r.data['resolved']['id']
            if item.get('ruleSequence') is None:
                item['ruleSequence'] = i
            plan_seqs.append(item)
        seq_nums = [x.get('ruleSequence') for x in plan_seqs]
        if len(seq_nums) != len(set(seq_nums)):
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='命中顺序的 ruleSequence 有重复值：%s' % seq_nums)

    payload = {
        'action': 'update_rule',
        'ruleId': rid,
        'ruleCode': upd.get('ruleCode', cur.get('ruleCode')),
        'ruleName': upd.get('ruleName', cur.get('ruleName')),
        'rulePriority': upd.get('rulePriority', cur.get('rulePriority')),
        'ruleType': upd.get('ruleType', cur.get('ruleType')),
        'matchConditions': plan_matches,
        'sequences': plan_seqs,
        'replaceMatches': match_conditions is not None,
        'replaceSequences': sequences is not None,
    }

    _clean_cache()
    token = _make_token(payload)
    _PREVIEW_CACHE[token] = {'payload': payload, 'expire_at': time.time() + _PREVIEW_TTL}

    lines = []
    if changes:
        for f, old, new in changes:
            lines.append('%s: %r -> %r' % (f, old, new))
    if plan_matches is not None:
        lines.append('匹配条件: %d 条 -> %d 条（全量替换）' % (len(cur_matches), len(plan_matches)))
    if plan_seqs is not None:
        lines.append('命中顺序: %d 条 -> %d 条（全量替换）' % (len(cur_seqs), len(plan_seqs)))

    msg = ('将修改规则「%s」(id=%s)：%s。改完仍是原启用/停用状态。确认执行吗？'
           % (cur.get('ruleName'), rid, '；'.join(lines)))

    return ToolResult(True,
                      data={
                          'ruleId': rid,
                          'before': {
                              'ruleCode': cur.get('ruleCode'),
                              'ruleName': cur.get('ruleName'),
                              'ruleType': cur.get('ruleType'),
                              'rulePriority': cur.get('rulePriority'),
                              'lockEnable': cur.get('lockEnable'),
                              'matchCount': len(cur_matches),
                              'sequenceCount': len(cur_seqs),
                          },
                          'after': {
                              'ruleCode': payload['ruleCode'],
                              'ruleName': payload['ruleName'],
                              'ruleType': payload['ruleType'],
                              'rulePriority': payload['rulePriority'],
                              'lockEnable': cur.get('lockEnable'),
                              'matchCount': len(cur_matches) if plan_matches is None else len(plan_matches),
                              'sequenceCount': len(cur_seqs) if plan_seqs is None else len(plan_seqs),
                          },
                          'changes': [{'field': f, 'before': o, 'after': n} for f, o, n in changes],
                          'confirmToken': token,
                          **_PREVIEW_EXPIRY_FIELDS(_PREVIEW_TTL),
                      },
                      message_for_user=msg,
                      warnings=warnings,
                      suggestions=['把 before/after 对照表给用户看，等明确回复 执行/可以/就这样',
                                   '修改现有规则属于高危操作，务必确认后再执行'])


def lds_preview_update_rule(client, *a, **k):
    return _safe(lambda: _impl_lds_preview_update_rule(client, *a, **k))

# ============ U11 · apply_update_rule 执行修改（自动补全 + 回读比对）============
def _impl_lds_apply_update_rule(client, confirm_token):
    """按预演执行修改。核心是「未传字段自动补全」，防止后端把它们置 NULL。"""
    _invalidate_area_rule_index()   # 写完规则，同库区索引必须失效
    if not confirm_token or not str(confirm_token).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要 confirmToken。请先调用 preview_update_rule。')
    token = str(confirm_token).strip()
    _clean_cache()
    entry = _PREVIEW_CACHE.get(token)
    if not entry:
        return ToolResult(False, error_code='TOKEN_EXPIRED',
                          message_for_user='confirmToken 已失效或不存在（有效期 %d 秒，只能用一次）' % _PREVIEW_TTL,
                          suggestions=['重新调用 preview_update_rule'])

    payload = entry['payload']
    _PREVIEW_CACHE.pop(token, None)

    rid = payload['ruleId']

    # ---- 1. 读完整现状（补全的基础）----
    st, js = client._raw('/storage/ruleManage/getRuleManage?id=%s' % rid, None, 'GET')
    if not _ok(js) or not (js.get('data')):
        return ToolResult(False, error_code='RULE_NOT_FOUND',
                          message_for_user='规则 id=%s 已不存在，无法修改' % rid)
    cur = js.get('data')

    before = {
        'ruleCode': cur.get('ruleCode'), 'ruleName': cur.get('ruleName'),
        'ruleType': cur.get('ruleType'), 'rulePriority': cur.get('rulePriority'),
        'lockEnable': cur.get('lockEnable'),
    }

    # ---- 2. 主表更新：带全所有字段，防止后端把没传的当空处理 ----
    body = {
        'id': rid,
        'ruleCode': payload['ruleCode'],
        'ruleName': payload['ruleName'],
        'ruleType': payload['ruleType'],
        'rulePriority': payload['rulePriority'],
        'lockEnable': cur.get('lockEnable'),
    }
    try:
        st, js = client._raw('/storage/ruleManage/update', body, 'POST')
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='修改规则主表失败：%s（数据库未变更）' % _msg(js))
    except Exception as e:
        return ToolResult(False, error_code='TOOL_ERROR', detail=str(e),
                          message_for_user='修改规则主表时出错：%s' % e,
                          suggestions=['先调 get_updown_rule 确认规则是否被改了一半'])

    problems = []

    # ---- 3. 匹配条件全量替换：先删后建，失败则回滚 ----
    # 【2026-12-01】原来是「删光 → 逐条建」，没有回滚。实测事故：规则 933 的匹配条件
    # 删除成功、新建被后端拒（未给原因），规则就永久停在「0 条匹配条件」的半成品状态，
    # 而且工具只报一句「新建失败」，不告诉人已经把它改坏了。
    # 现在：建失败时把删掉的旧记录重建回来；回滚不全就明确说「需人工核对」。
    if payload['replaceMatches']:
        st, js = client.get_rule_sub_raw(rid)
        old_ms = ((js.get('data') or {}).get('match') or []) if _ok(js) else []
        _m_deleted = False
        if old_ms:
            ids = ','.join(str(m['id']) for m in old_ms)
            st2, js2 = client._raw('/storage/ruleMatch/removeRuleMatch?id=%s&type=0' % ids, None, 'GET')
            if not _ok(js2):
                problems.append('旧匹配条件删除失败：%s' % _msg(js2))
            else:
                _m_deleted = True
        _m_ok = True
        for i, m in enumerate(payload['matchConditions'] or [], 1):
            b = dict(m)
            b['ruleId'] = rid
            b['type'] = 0
            st3, js3 = client._raw('/storage/ruleMatch/add', b, 'POST')
            if not _ok(js3):
                problems.append('第 %d 条匹配条件新建失败：%s' % (i, _msg(js3)))
                _m_ok = False
                break
        if (not _m_ok) and _m_deleted and old_ms:
            _restored = 0
            for om in old_ms:
                rb = {k: v for k, v in om.items()
                      if k not in ('id', 'ruleId', 'type', 'createTime', 'createUser',
                                   'updateTime', 'updateUser', 'isDeleted')}
                rb['ruleId'] = rid
                rb['type'] = 0
                try:
                    _st4, _js4 = client._raw('/storage/ruleMatch/add', rb, 'POST')
                    if _ok(_js4):
                        _restored += 1
                except Exception:
                    pass
            if _restored == len(old_ms):
                problems.append('匹配条件新建失败，已回滚：%d 条旧匹配条件全部恢复，规则回到改前状态'
                                % _restored)
            else:
                problems.append('匹配条件新建失败，回滚不完整：应恢复 %d 条、实际 %d 条，'
                                '规则现在是「无匹配条件」的半成品，必须人工核对'
                                % (len(old_ms), _restored))

    # ---- 4. 命中顺序全量替换：先删后建，失败则回滚 ----
    if payload['replaceSequences']:
        st, js = client.get_rule_sub_raw(rid)
        old_ss = ((js.get('data') or {}).get('Sequence') or []) if _ok(js) else []
        _s_deleted = False
        if old_ss:
            ids = ','.join(str(s['id']) for s in old_ss)
            st2, js2 = client._raw('/storage/ruleMatch/removeRuleMatch?id=%s&type=1' % ids, None, 'GET')
            if not _ok(js2):
                problems.append('旧命中顺序删除失败：%s' % _msg(js2))
            else:
                _s_deleted = True
        _s_ok = True
        for i, s in enumerate(payload['sequences'] or [], 1):
            b = {k: v for k, v in s.items() if not k.startswith('_')}
            b['ruleId'] = rid
            b['type'] = 1
            st3, js3 = client._raw('/storage/ruleMatch/add', b, 'POST')
            if not _ok(js3):
                problems.append('第 %d 条命中顺序新建失败：%s' % (i, _msg(js3)))
                _s_ok = False
                break
        if (not _s_ok) and _s_deleted and old_ss:
            _s_restored = 0
            for os_ in old_ss:
                rb = {k: v for k, v in os_.items()
                      if k not in ('id', 'ruleId', 'type', 'createTime', 'createUser',
                                   'updateTime', 'updateUser', 'isDeleted')}
                rb['ruleId'] = rid
                rb['type'] = 1
                try:
                    _st5, _js5 = client._raw('/storage/ruleMatch/add', rb, 'POST')
                    if _ok(_js5):
                        _s_restored += 1
                except Exception:
                    pass
            if _s_restored == len(old_ss):
                problems.append('命中顺序新建失败，已回滚：%d 条旧记录全部恢复' % _s_restored)
            else:
                problems.append('命中顺序新建失败，回滚不完整：应恢复 %d 条、实际 %d 条，必须人工核对'
                                % (len(old_ss), _s_restored))

    # ---- 5. 回读比对 ----
    st, js = client._raw('/storage/ruleManage/getRuleManage?id=%s' % rid, None, 'GET')
    now = (js.get('data') or {}) if _ok(js) else {}
    for f in ('ruleCode', 'ruleName', 'ruleType', 'rulePriority', 'lockEnable'):
        if now.get(f) != payload.get(f, before.get(f)):
            problems.append('%s 未生效：期望 %r，实际 %r' % (f, payload.get(f), now.get(f)))

    if payload['replaceMatches'] or payload['replaceSequences']:
        st, js = client.get_rule_sub_raw(rid)
        sub = (js.get('data') or {}) if _ok(js) else {}
        got_m = sub.get('match') or []
        got_s = sub.get('Sequence') or sub.get('sequence') or []
        if payload['replaceMatches'] and len(got_m) != len(payload['matchConditions'] or []):
            problems.append('匹配条件条数不符：期望 %d，实际 %d'
                            % (len(payload['matchConditions'] or []), len(got_m)))
        if payload['replaceSequences'] and len(got_s) != len(payload['sequences'] or []):
            problems.append('命中顺序条数不符：期望 %d，实际 %d'
                            % (len(payload['sequences'] or []), len(got_s)))

    if problems:
        # 【2026-12-01】区分两种情况，不要一律吓唬人：
        #   A. 失败了但已完整回滚 -> 规则没被改动，可以直接重试修正
        #   B. 回滚不完整或有字段没生效 -> 真的是半成品，必须人工核对
        _unrecovered = any(k in p for p in problems
                           for k in ('回滚不完整', '未生效', '条数不符', '删除失败'))
        if not _unrecovered:
            return ToolResult(False, error_code='ABORTED_AND_ROLLED_BACK',
                              message_for_user=('本次修改没有生效，已完整回滚到改前状态，'
                                                '规则本身没有被改坏。原因：%s。'
                                                % '；'.join(problems)),
                              data={'ruleId': rid, 'before': before, 'problems': problems,
                                    'rolledBack': True},
                              suggestions=['可以直接重试，或换成合法的字段值再试',
                                           '调 get_updown_rule 复核规则仍是改前状态'],
                              )
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          message_for_user='修改已提交，但回读校验发现问题：%s。'
                                           '数据库可能处于半完成状态，需要人工核对。' % '；'.join(problems),
                          data={'ruleId': rid, 'before': before, 'problems': problems},
                          suggestions=['立刻调 get_updown_rule 查看规则 %s 的实际状态' % rid,
                                       '告诉用户状态未知，需人工到 LDS 界面核对',
                                       '不要重试整个修改'])

    after = {f: now.get(f) for f in ('ruleCode','ruleName','ruleType','rulePriority','lockEnable')}
    changed = [f for f in after if before.get(f) != after.get(f)]
    # 子表变更也要算进去，否则会出现「改了命中顺序却报变更字段：无」的误导
    if payload['replaceMatches']:
        changed.append('matchConditions')
    if payload['replaceSequences']:
        changed.append('sequences')

    return ToolResult(True,
                      data={'ruleId': rid, 'before': before, 'after': after,
                            'changedFields': changed, 'verified': True},
                      message_for_user='已修改规则 id=%s。本次处理：%s。回读校验通过。'
                                       % (rid, '、'.join(changed) if changed else '无（值未变）'),
                      warnings=['规则状态未变：' + ('启用' if after.get('lockEnable')==1 else '停用')],
                      suggestions=['把变更清单报给用户', '不要自动启用或停用'])


def lds_apply_update_rule(client, *a, **k):
    return _safe(lambda: idempotent_apply(_impl_lds_apply_update_rule, client, a, k, token_at=0))


# ============ U12 · preview_delete_rule 预演删规则（只读 + 状态闸门）============
#
# 为什么删除必须自己长眼睛（改这段前先读）：
# 1. LdsRuleManageServiceImpl.removeRuleManage 虽然带 @Transactional，但方法内部把异常
#    try/catch 成 ResultJson.error("删除失败")。Spring 只在抛 RuntimeException 时回滚，
#    异常被吞 = 事务照常提交。于是「主表删掉了、匹配条件/命中顺序残留，接口却只说删除
#    失败」是可能出现的。结论：接口返回值一律不可信，结局只认回读。
# 2. LdsRuleManageController 的批量分支用 getById(逗号串) 查主表，查不到，审计日志不写。
#    也就是说删规则在服务端没有留痕。所以本工具删完自己出一份「删除凭据」。

_SEQ_KEYS = ('Sequence', 'sequence')


def _parse_single_rule_id(rule_id):
    """ruleId 只接受单个正整数。逗号 / 空格 / 分号等批量写法一律拒绝。

    后端 DELETE /storage/ruleManage/remove/{id} 本身支持逗号分隔批量，
    但批量删除没人逐条复核，而删除不可逆 —— 所以必须在这一层把批量堵死。
    返回 (rid, None) 或 (None, 错误话术)。
    """
    if rule_id is None:
        return None, '需要提供 ruleId'
    s = str(rule_id).strip()
    if not s:
        return None, '需要提供 ruleId'
    if any(c in s for c in (',', '，', ' ', ';', '；', '\t')):
        return None, ('不支持批量删除：本工具一次只删 1 条规则，你传入的是「%s」。'
                      '请拆成多次单条调用，逐条预演、逐条确认。' % s)
    if not s.isdigit():
        return None, 'ruleId 必须是单个数字，你传入的是「%s」' % s
    rid = int(s)
    if rid <= 0:
        return None, 'ruleId 必须大于 0'
    return rid, None


def _read_sub_rows(client, rid):
    """读一条规则的子表行。返回 (匹配条件行列表, 命中顺序行列表, 错误)。

    error 非空表示「没读到」，不等于「没有」。删除后的判断全靠这个区别。
    """
    try:
        st, js = client.get_rule_sub_raw(rid)
    except Exception as e:
        return None, None, '查询子表出错：%s' % e
    if not _ok(js):
        return None, None, '查询子表失败：%s' % _msg(js)
    d = js.get('data') or {}
    seqs = []
    for k in _SEQ_KEYS:
        seqs = d.get(k) or []
        if seqs:
            break
    return d.get('match') or [], seqs, None


def _read_rule_state(client, rid):
    """读一条规则的现状快照。删除前/删除后都用它。

    关键区分（不能混）：
      mainTableReadable=False  -> 主表压根没查成功，exists 不可信
      mainTableReadable=True + exists=False -> 确认主表已不存在
    """
    snap = {'exists': False, 'mainTableReadable': False, 'rule': None,
            'name': None, 'code': None, 'type': None, 'priority': None,
            'lockEnable': None, 'matchCount': 0, 'seqCount': 0,
            'matches': [], 'sequences': [], 'error': None}
    try:
        st, js = client._raw('/storage/ruleManage/getRuleManage?id=%s' % rid, None, 'GET')
    except Exception as e:
        snap['error'] = '查询规则主表出错：%s' % e
        return snap
    if not _ok(js):
        snap['error'] = '查询规则主表失败：%s' % _msg(js)
        return snap
    snap['mainTableReadable'] = True
    rule = js.get('data')
    if not rule:
        return snap                      # 主表确认为不存在
    snap['exists'] = True
    snap['rule'] = rule
    snap['name'] = rule.get('ruleName')
    snap['code'] = rule.get('ruleCode')
    snap['type'] = rule.get('ruleType')
    snap['priority'] = rule.get('rulePriority')
    snap['lockEnable'] = rule.get('lockEnable')
    ms, ss, sub_err = _read_sub_rows(client, rid)
    if sub_err:
        snap['error'] = sub_err
        return snap
    snap['matches'] = ms
    snap['sequences'] = ss
    snap['matchCount'] = len(ms)
    snap['seqCount'] = len(ss)
    return snap


def _state_gate(snap, rid, when):
    """删除的状态闸门。preview 与 apply 各走一次（不能只靠预演那一刻）。

    返回 None 表示放行，否则返回 ToolResult（拒绝）。
    """
    if not snap['mainTableReadable']:
        return ToolResult(False, error_code='API_ERROR', detail=snap['error'],
                          message_for_user='%s查询规则失败，没有做任何改动：%s'
                                           % (when, snap['error']),
                          suggestions=['先调 get_updown_rule 或 list_updown_rules 确认规则当前状态',
                                       '不要凭上次的印象删'])
    if not snap['exists']:
        return ToolResult(False, error_code='RULE_NOT_FOUND',
                          message_for_user='规则不存在或已被删除（id=%s），不需要再删' % rid,
                          suggestions=['先调 list_updown_rules 确认要删的是哪一条'])
    if snap['lockEnable'] == 1:
        return ToolResult(False, error_code='RULE_ENABLED',
                          message_for_user=('这条规则现在是启用状态（「%s」id=%s），不能删。'
                                            '先把它停用，再回来删。')
                                           % (snap['name'], rid),
                          data={'ruleId': rid, 'ruleName': snap['name'],
                                'ruleCode': snap['code'], 'lockEnable': 1},
                          suggestions=['先用 preview_set_rules_status(ruleIds=[%s], enable=False) 停用' % rid,
                                       '停用后重新调用 preview_delete_rule 生成新的预演'])
    if snap['lockEnable'] != 0:
        return ToolResult(False, error_code='RULE_STATE_UNKNOWN',
                          message_for_user=('这条规则的启用标志读出来是 %r，不是明确的「停用(0)」'
                                            '（「%s」id=%s）。删除不可逆，这种情况一律不删。')
                                           % (snap['lockEnable'], snap['name'], rid),
                          data={'ruleId': rid, 'ruleName': snap['name'],
                                'lockEnable': snap['lockEnable']},
                          suggestions=['先到 LDS 界面确认这条规则确实是停用状态',
                                       '确认后重新预演'])
    return None


def _impl_lds_preview_delete_rule(client, rule_id):
    """预演删规则：只读。查现状 + 状态闸门 + 算影响面 + 发一次性 token。绝不写入。"""
    rid, err = _parse_single_rule_id(rule_id)
    if err:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user=err,
                          suggestions=['一次只删一条，先说清楚删哪一条',
                                       '批量删除需人工在 LDS 界面逐条复核，本工具不做'])

    snap = _read_rule_state(client, rid)
    denied = _state_gate(snap, rid, '删除前')
    if denied is not None:
        return denied
    if snap['error']:
        # 子表没读出来 ≠ 没有子表。影响面报不准就不许预演。
        return ToolResult(False, error_code='API_ERROR', detail=snap['error'],
                          message_for_user='查不清这条规则会连带删掉多少东西，不预演也不删除：%s'
                                           % snap['error'],
                          suggestions=['重试一次；仍然失败就到 LDS 界面人工确认这条规则的内容'])

    warnings = []
    if snap['matchCount'] == 0 and snap['seqCount'] == 0:
        warnings.append('这条规则本来就没有匹配条件和命中顺序，删掉不影响任何匹配逻辑')
    if snap['matchCount'] == 0 and snap['seqCount'] > 0:
        warnings.append('这条规则没有匹配条件但有序号：删掉前建议确认它是不是一条废弃的半成品')

    payload = {
        'action': 'delete_rule',
        'ruleId': rid,
        'ruleName': snap['name'],
        'ruleCode': snap['code'],
        'ruleType': snap['type'],
        'rulePriority': snap['priority'],
        'lockEnable': snap['lockEnable'],
        'matchCount': snap['matchCount'],
        'seqCount': snap['seqCount'],
        'previewAt': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    _clean_cache()
    token = _make_token(payload)
    _PREVIEW_CACHE[token] = {'payload': payload, 'expire_at': time.time() + _PREVIEW_TTL}

    msg = ('将删除规则「%s」(%s, id=%s)：会连带删掉 %d 条匹配条件、%d 条命中顺序，'
           '删完不可恢复。确认执行吗？') % (snap['name'], snap['code'], rid,
                                          snap['matchCount'], snap['seqCount'])

    return ToolResult(True,
                      data={
                          'ruleId': rid,
                          'ruleName': snap['name'],
                          'ruleCode': snap['code'],
                          'ruleType': snap['type'],
                          'ruleTypeName': RULE_TYPE_NAME.get(snap['type']),
                          'rulePriority': snap['priority'],
                          'lockEnable': snap['lockEnable'],
                          'lockEnableText': '停用',
                          'impact': {
                              'matchConditions': snap['matchCount'],
                              'sequences': snap['seqCount'],
                              'totalChildRows': snap['matchCount'] + snap['seqCount'],
                          },
                          'confirmToken': token,
                          **_PREVIEW_EXPIRY_FIELDS(_PREVIEW_TTL),
                      },
                      message_for_user=msg,
                      warnings=warnings,
                      suggestions=['把影响面（N 条条件、M 条顺序）原样告诉用户，等明确回复 执行/可以/就这样',
                                   '用户回复「嗯」「哦」不算确认'])


def lds_preview_delete_rule(client, *a, **k):
    return _safe(lambda: _impl_lds_preview_delete_rule(client, *a, **k))


# ============ U13 · apply_delete_rule 真正删除（回读验证 + 自留痕）============
def _impl_lds_apply_delete_rule(client, rule_id, confirm_token):
    """执行预演过的删除。必须带 preview_delete_rule 给的 confirmToken。

    结局不看接口 code，只看三处回读：主表在不在、匹配条件清没清、命中顺序清没清。
    """
    _invalidate_area_rule_index()   # 写完规则，同库区索引必须失效
    rid, err = _parse_single_rule_id(rule_id)
    if err:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user=err,
                          suggestions=['一次只删一条'])

    if not confirm_token or not str(confirm_token).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要 confirmToken。请先调用 preview_delete_rule 生成预演。',
                          suggestions=['先预演，把影响面给用户确认后再执行'])
    token = str(confirm_token).strip()
    _clean_cache()
    entry = _PREVIEW_CACHE.get(token)
    if not entry:
        return ToolResult(False, error_code='TOKEN_EXPIRED',
                          message_for_user='confirmToken 已失效或不存在（有效期 %d 秒，且只能用一次）'
                                           % _PREVIEW_TTL,
                          suggestions=['重新调用 preview_delete_rule',
                                       '如果刚才已经删过，先用 get_updown_rule 确认规则是不是已经没了'])
    payload = entry['payload']

    # ---- token 绑定校验：不能拿 A 的预演去删 B ----
    if payload.get('action') != 'delete_rule':
        return ToolResult(False, error_code='TOKEN_MISMATCH',
                          message_for_user='这个 token 属于「%s」预演，不是删除预演。'
                                           '删除必须用 preview_delete_rule 生成的 token。'
                                           % payload.get('action'),
                          suggestions=['重新调用 preview_delete_rule'])
    if str(payload.get('ruleId')) != str(rid):
        return ToolResult(False, error_code='TOKEN_MISMATCH',
                          message_for_user=('这个 token 是给规则 %s 的（「%s」），不是给规则 %s 的。'
                                            'token 与规则一一绑定，不能拿 A 的预演去删 B。')
                                           % (payload.get('ruleId'), payload.get('ruleName'), rid),
                          data={'tokenRuleId': payload.get('ruleId'), 'requestedRuleId': rid},
                          suggestions=['为规则 %s 单独调用 preview_delete_rule' % rid])

    # ---- 状态闸门 2/2：执行前重新查一次（不能只信预演那一刻）----
    snap = _read_rule_state(client, rid)
    denied = _state_gate(snap, rid, '删除前（执行那一刻重新查）')
    if denied is not None:
        return denied

    # 子表没读出来 ≠ 没有子表。读不清就中止，不能拿 0 去比对影响面
    # （否则会误报成「预演过期」，把一次读故障说成「规则变了」）。
    if snap['error']:
        return ToolResult(False, error_code='API_ERROR', detail=snap['error'],
                          message_for_user='删除前查不清这条规则的现状，已中止（什么都没删）：%s'
                                           % snap['error'],
                          suggestions=['重试一次；仍然失败就到 LDS 界面人工确认这条规则'])

    # ---- 影响面比对：现状必须与预演时一致，否则中止 ----
    if (snap['matchCount'] != payload['matchCount']
            or snap['seqCount'] != payload['seqCount']
            or str(snap['name']) != str(payload['ruleName'])):
        return ToolResult(False, error_code='PREVIEW_STALE',
                          message_for_user=('规则在预演之后变了，已中止删除（什么都没删）。'
                                            '预演时：名称「%s」%d 条匹配条件 / %d 条命中顺序；'
                                            '现在是：名称「%s」%d / %d。'
                                            '请重新预演一次，看清这次会连带删掉什么再确认。')
                                           % (payload['ruleName'], payload['matchCount'],
                                              payload['seqCount'], snap['name'],
                                              snap['matchCount'], snap['seqCount']),
                          data={'preview': {'ruleName': payload['ruleName'],
                                            'matchCount': payload['matchCount'],
                                            'seqCount': payload['seqCount']},
                                'now': {'ruleName': snap['name'],
                                        'matchCount': snap['matchCount'],
                                        'seqCount': snap['seqCount']}},
                          suggestions=['重新调用 preview_delete_rule 生成新 token'])

    before = {
        'ruleId': rid,
        'ruleName': snap['name'],
        'ruleCode': snap['code'],
        'ruleType': snap['type'],
        'rulePriority': snap['priority'],
        'lockEnable': snap['lockEnable'],
        'matchCount': snap['matchCount'],
        'seqCount': snap['seqCount'],
    }
    deleted_at = time.strftime('%Y-%m-%d %H:%M:%S')

    # ---- 真删。token 在发出请求之前作废（一次性，且此刻起已无退路）----
    _PREVIEW_CACHE.pop(token, None)
    api = {'httpStatus': None, 'code': None, 'message': None, 'transportError': None}
    try:
        st, js = client._raw('/storage/ruleManage/remove/%s' % rid, None, 'DELETE')
        api['httpStatus'] = st
        api['code'] = (js or {}).get('code')
        api['message'] = _msg(js)
        if st == 0:
            api['transportError'] = (js or {}).get('_transport_error')
    except Exception as e:
        api['transportError'] = str(e)

    # ---- 删除后三重回读：主表 / 匹配条件 / 命中顺序 ----
    after = _read_rule_state(client, rid)
    main_readable = after['mainTableReadable']
    main_gone = main_readable and not after['exists']
    a_match_rows, a_seq_rows, sub_err = _read_sub_rows(client, rid)
    a_match = len(a_match_rows) if a_match_rows is not None else None
    a_seq = len(a_seq_rows) if a_seq_rows is not None else None

    if not main_readable or sub_err:
        verdict = 'UNKNOWN'
    elif main_gone and a_match == 0 and a_seq == 0:
        verdict = 'CLEANED'
    elif main_gone:
        verdict = 'ORPHANED'
    else:
        verdict = 'NOT_DELETED'

    receipt = {
        'documentType': 'LDS 规则删除凭据',
        'note': '服务端审计日志在删除场景下不可用，本凭据是唯一留痕，请复制保存',
        'ruleId': rid,
        'ruleName': before['ruleName'],
        'ruleCode': before['ruleCode'],
        'ruleType': before['ruleType'],
        'rulePriority': before['rulePriority'],
        'lockEnableBefore': before['lockEnable'],
        'deletedAt': deleted_at,
        'snapshotBefore': {'matchCount': before['matchCount'],
                           'seqCount': before['seqCount']},
        'apiResponse': api,
        'readBack': {
            'mainTableExists': (None if not main_readable else after['exists']),
            'matchCount': a_match,
            'seqCount': a_seq,
            'subTableError': sub_err,
        },
        'verdict': verdict,
    }

    # ---- (a) 全部清干净 ----
    if verdict == 'CLEANED':
        return ToolResult(True,
                          data={'ruleId': rid, 'verdict': verdict,
                                'apiResponse': api,
                                'readBack': receipt['readBack'],
                                'deleteReceipt': receipt,
                                'verified': True},
                          message_for_user=('已删除规则「%s」(%s, id=%s)，并已回读确认：'
                                            '主表已不存在、%d 条匹配条件与 %d 条命中顺序都已清空。')
                                           % (before['ruleName'], before['ruleCode'], rid,
                                              before['matchCount'], before['seqCount']),
                          warnings=['删除不可恢复',
                                    '服务端删除操作没有审计日志，data.deleteReceipt 是唯一留痕，建议复制保存'],
                          suggestions=['把删除凭据原样贴给用户',
                                       '不要再对同一个 ruleId 调用删除'])

    # ---- (b) 主表没了但子表残留（事务失效的典型后果）----
    if verdict == 'ORPHANED':
        orphan_m = [m.get('id') for m in (a_match_rows or [])]
        orphan_s = [s.get('id') for s in (a_seq_rows or [])]
        return ToolResult(False,
                          error_code='PARTIAL_SUCCESS',
                          detail='主表已删除，子表残留',
                          message_for_user=('主表已删（id=%s，接口返回 code=%s），但有 %d 条匹配条件 / '
                                            '%d 条命中顺序残留。这是删除事务失效的典型后果：子表没跟着删。'
                                            '残留必须人工清理，接口说成功还是失败都不作数。')
                                           % (rid, api['code'], a_match, a_seq),
                          data={'ruleId': rid, 'verdict': verdict,
                                'apiResponse': api,
                                'orphanMatchIds': orphan_m,
                                'orphanSequenceIds': orphan_s,
                                'readBack': receipt['readBack'],
                                'deleteReceipt': receipt},
                          warnings=['不要对同一个 ruleId 再调一次删除，那只会重复报告残留',
                                    '孤儿数据会让规则查询出现脏数据'],
                          suggestions=['把残留条数和 orphan*Ids 报给用户，由人工或后续工具清理',
                                       '不要自己直接调子表删除接口去「顺手清掉」'])

    # ---- (c) 什么都没变 / 回读失败 ----
    if verdict == 'NOT_DELETED':
        extra = ''
        if (before['matchCount'], before['seqCount']) != (a_match, a_seq):
            extra = ('另外子表条数也变了（条件 %d->%s，顺序 %d->%s），说明删了一半，'
                     '状态不确定。') % (before['matchCount'], a_match,
                                        before['seqCount'], a_seq)
        return ToolResult(False,
                          error_code='DELETE_NOT_EFFECTIVE',
                          detail='接口返回 %s' % api,
                          message_for_user=('删除未生效，规则仍在（「%s」id=%s 回读依然存在，'
                                            '匹配条件 %d 条、命中顺序 %d 条）。%s'
                                            '接口原始返回：HTTP=%s code=%s message=%s。')
                                           % (before['ruleName'], rid, a_match, a_seq, extra,
                                              api['httpStatus'], api['code'], api['message']),
                          data={'ruleId': rid, 'verdict': verdict,
                                'apiResponse': api,
                                'readBack': receipt['readBack'],
                                'deleteReceipt': receipt},
                          warnings=['接口说成功也不算数，回读说没删就是没删'],
                          suggestions=['把接口原始返回一并报给用户',
                                       '要重试必须重新预演，不要拿旧 token 反复试'])

    # ---- 回读本身失败：状态未知，不许猜 ----
    return ToolResult(False,
                      error_code='VERIFY_FAILED',
                      detail=after['error'] or sub_err,
                      message_for_user=('删除请求已发出（接口返回 code=%s），但回读没查成功，'
                                        '**现在状态未知**，不要当成功也不要当失败：%s')
                                       % (api['code'], after['error'] or sub_err),
                      data={'ruleId': rid, 'verdict': verdict,
                            'apiResponse': api,
                            'readBack': receipt['readBack'],
                            'deleteReceipt': receipt},
                      warnings=['状态未知时再删一次可能把问题放大'],
                      suggestions=['让用户到 LDS 界面人工核对规则 %s 是否还在' % rid,
                                   '确认前不要再调任何写工具'])


def lds_apply_delete_rule(client, *a, **k):
    return _safe(lambda: idempotent_apply(_impl_lds_apply_delete_rule, client, a, k, token_at=1))

# ============ U14/U15 · 订单流程（order type）写工具 ============
# 源码依据见 reports/订单流程写工具_勘察.md，每条都带文件:行号。
#
# 为什么是「1 个预演 + 1 个写入」而不是 4 个：
#   建流程 = 1 次 /order/type/add + N 次 /order/process/add，HTTP 上多次、
#   业务上一体（空流程下单会抛「当前订单类型下的流程为空」）。
#   拆开必然在「主表已建、步骤未建」处留下半成品，那正是要防的东西。
PROCESS_TYPE_NAME = {0: '人工', 1: 'AGV', 2: '输送线', 3: '设备'}
NEXT_PROCESS_NAME = {0: '当前流程结束后', 1: '当前流程开始后', 2: '当前流程下发后'}
_PREV_AREA_TYPE_NAME = {4: '与上一流程起点库区相同', 5: '与上一流程终点库区相同'}

# 步骤可透传字段白名单。不在表里的键一律丢弃并告警，
# 避免把写错名字的字段塞进请求体（add 侧虽然不会置 NULL，但脏字段容易被忽略）。
_PROCESS_PASSTHROUGH = (
    'startGetType', 'endGetType', 'startGetAreaType', 'endGetAreaType',
    'startAreaId', 'endAreaId', 'startLocationId', 'endLocationId',
    'startOutSystem', 'endOutSystem', 'startAreaType', 'endAreaType',
    'startPutSource', 'endPutSource', 'isCheck', 'percent',
    'agvTypeId', 'agvVehicleGroupId', 'agvSubtaskId', 'agvMapId',
    'conveyorLineId', 'cellsId', 'deviceTypeId', 'deviceId',
    'deviceActionId', 'deviceActionType',
    'userId', 'userGroupId', 'remark', 'taskType', 'extend',
)


def _parse_area_id_list(value, label):
    """把库区 id 参数规范成 int 列表。返回 (ids, 错误话术)。

    startAreaIds / endAreaIds 在实体里是**逗号分隔字符串**
    （LdsOrderType.java:80-86），但工具对外允许 list 或 csv 字符串，
    统一成 list[int] 便于逐条做存在性校验（源码 204-228 对不存在的 id 会 NPE）。
    """
    if value is None:
        return None, '需要提供%s' % label
    raw = []
    if isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        s = str(value).strip()
        if not s:
            return None, '需要提供%s' % label
        raw = [p for p in s.replace('，', ',').split(',')]
    ids = []
    for p in raw:
        s = str(p).strip()
        if not s:
            continue
        if not s.isdigit():
            return None, '%s 里有一项不是数字 id：「%s」' % (label, s)
        n = int(s)
        if n <= 0:
            return None, '%s 里有一项不是正整数：「%s」' % (label, s)
        if n not in ids:
            ids.append(n)
    if not ids:
        return None, '需要提供%s' % label
    return ids, None


def _read_area_brief(client, area_id):
    """按 id 读一个库区。返回 (area dict 或 None, 错误话术)。

    用 /storage/area/getAreaManage：源码 orderTypeService.getOrderType() 里
    就是 areaManageService.getById(s)，同一个 getById，且不做 lockEnable 过滤
    （与角色绑库区那个 getAllArea 不同，见 lds_client.py:330-343）。
    """
    try:
        st, js = client._raw('/storage/area/getAreaManage?id=%s' % int(area_id), None, 'GET')
    except Exception as e:
        return None, '查询库区 %s 出错：%s' % (area_id, e)
    if not _ok(js):
        return None, '查询库区 %s 失败：%s' % (area_id, _msg(js))
    return js.get('data'), None


def _verify_area_ids(client, ids, label):
    """逐个校验库区 id 真实存在。返回 (area 列表, 错误话术)。

    源码 LdsOrderTypeServiceImpl.java:212-221 对每个 id 直接 getById().getAreaCode()，
    没有 null 检查 —— 传错一个 id 就是 500 NPE。所以必须在这里拦住。
    """
    out = []
    missing = []
    for aid in ids:
        area, err = _read_area_brief(client, aid)
        if err:
            return None, err
        if not area:
            missing.append(aid)
        else:
            out.append({'id': aid, 'areaCode': area.get('areaCode'),
                        'areaName': area.get('areaName')})
    if missing:
        return None, ('%s里的这些库区 id 在系统里查不到，接口会直接 500（源码对空库区没做判断）：%s'
                      % (label, '、'.join(str(x) for x in missing)))
    return out, None


def _query_flow_page(client, filters):
    """调 /order/type/page 并取 records。返回 (记录列表, 错误话术)。

    该查询固定过滤 is_deleted=0（LdsOrderTypeServiceImpl.java:63）；
    orderTypeCode 是精确匹配、orderTypeName 是 like 模糊匹配（:58-59），
    所以名称查重必须在本地再精确比一次。
    """
    body = {'pageNo': 1, 'pageSize': 500}
    body.update(filters)
    try:
        st, js = client._raw('/order/type/page', body, 'POST')
    except Exception as e:
        return None, '查询订单流程列表出错：%s' % e
    if not _ok(js):
        return None, '查询订单流程列表失败：%s' % _msg(js)
    d = js.get('data')
    if isinstance(d, dict):
        return (d.get('records') or d.get('list') or []), None
    if isinstance(d, list):
        return d, None
    return [], None


def _find_flow_dupes(client, flow_code=None, flow_name=None, exclude_id=None):
    """查重名流程。返回 (同编码记录, 同名称记录, 错误话术)。"""
    code_hits, name_hits = [], []
    if flow_code:
        recs, err = _query_flow_page(client, {'orderTypeCode': flow_code})
        if err:
            return None, None, err
        for r in recs:
            if str(r.get('orderTypeCode')) != str(flow_code):
                continue
            if exclude_id is not None and str(r.get('id')) == str(exclude_id):
                continue
            code_hits.append(r)
    if flow_name:
        recs, err = _query_flow_page(client, {'orderTypeName': flow_name})
        if err:
            return None, None, err
        for r in recs:
            # 接口是 like 模糊匹配，这里必须精确比，否则「A区上料」会把「A区上料2」判成重名
            if str(r.get('orderTypeName')) != str(flow_name):
                continue
            if exclude_id is not None and str(r.get('id')) == str(exclude_id):
                continue
            name_hits.append(r)
    return code_hits, name_hits, None


def _read_flow_processes(client, order_type_id):
    """读一个流程下的全部步骤。返回 (行列表, 错误话术)。

    error 非空表示「没读到」，不等于「没有步骤」——回读判定全靠这个区别。
    """
    try:
        st, js = client.list_order_process_raw(order_type_id)
    except Exception as e:
        return None, '查询流程步骤出错：%s' % e
    if not _ok(js):
        return None, '查询流程步骤失败：%s' % _msg(js)
    d = js.get('data')
    if isinstance(d, dict):
        return (d.get('records') or d.get('list') or []), None
    if isinstance(d, list):
        return d, None
    return [], None


def _read_flow_state(client, order_type_id):
    """读一个订单流程的现状快照（主表 + 步骤）。应用前后都用它。"""
    snap = {'exists': False, 'readable': False,
            'code': None, 'name': None, 'lockEnable': None,
            'priority': None, 'isDeleted': None,
            'processCount': 0, 'sequences': [], 'processes': [],
            'error': None, 'flow': None}
    try:
        st, js = client._raw('/order/type/getOrderType?id=%s' % int(order_type_id),
                             None, 'GET')
    except Exception as e:
        snap['error'] = '查询订单流程主表出错：%s' % e
        return snap
    if not _ok(js):
        snap['error'] = '查询订单流程主表失败：%s' % _msg(js)
        return snap
    snap['readable'] = True
    flow = js.get('data')
    if flow:
        snap['exists'] = True
        snap['flow'] = flow
        snap['code'] = flow.get('orderTypeCode')
        snap['name'] = flow.get('orderTypeName')
        snap['lockEnable'] = flow.get('lockEnable')
        snap['priority'] = flow.get('priority')
        snap['isDeleted'] = flow.get('isDeleted')
    # 主表不存在时也要读步骤：删流程不级联（LdsOrderTypeController.java:78-88），
    # 主表没了但步骤还在（孤儿）是真实存在的结局，提前 return 会把它误报成「干净」。
    rows, err = _read_flow_processes(client, order_type_id)
    if err:
        snap['error'] = err
        return snap
    snap['processes'] = rows
    snap['processCount'] = len(rows)
    snap['sequences'] = [r.get('processSequence') for r in rows]
    return snap


def _norm_processes(processes):
    """规范化 + 校验步骤数组。返回 (规范化列表, 错误列表, 告警列表, 丢弃键列表)。

    必填 6 项来自 LdsOrderProcessController.java:162-183：
      order_type_id（工具自动补）、process_sequence、process_type、
      lock_enable、next_process、next_process_time。
    后三项允许缺省，缺省值会写进预演 payload，人能在确认前看到。
    """
    errors, warnings, dropped = [], [], []
    out = []
    if not isinstance(processes, (list, tuple)) or not processes:
        return None, ['需要提供 processes（流程步骤数组，至少 1 条）'], warnings, dropped
    seen_seq = {}
    for i, item in enumerate(processes, 1):
        if not isinstance(item, dict):
            errors.append('第 %d 步不是一个对象（key-value），收到的是 %r' % (i, item))
            continue
        body = {k: v for k, v in item.items() if not str(k).startswith('_')}
        for k in list(body.keys()):
            if k not in _PROCESS_PASSTHROUGH and k not in (
                    'processSequence', 'processType', 'lockEnable',
                    'nextProcess', 'nextProcessTime'):
                dropped.append('第 %d 步的字段 %s' % (i, k))
                body.pop(k, None)
        seq = body.get('processSequence')
        if seq is None:
            errors.append('第 %d 步缺少 processSequence（流程顺序，从 1 开始）' % i)
            continue
        try:
            seq = int(str(seq).strip())
        except Exception:
            errors.append('第 %d 步的 processSequence 不是整数：%r' % (i, seq))
            continue
        if seq < 1:
            errors.append('第 %d 步的 processSequence 必须 >= 1，收到 %d' % (i, seq))
            continue
        if seq in seen_seq:
            errors.append('processSequence 重复：第 %d 步和第 %d 步都填了 %d。'
                          '后端对 (流程id, 顺序号) 有唯一校验（LdsOrderProcessController.java:71-74），'
                          '重复会直接被拒' % (seen_seq[seq], i, seq))
            continue
        seen_seq[seq] = i
        body['processSequence'] = seq

        pt = body.get('processType')
        if pt is None:
            errors.append('第 %d 步缺少 processType（0=人工 1=AGV 2=输送线 3=设备）' % i)
            continue
        try:
            pt = int(str(pt).strip())
        except Exception:
            errors.append('第 %d 步的 processType 不是整数：%r' % (i, pt))
            continue
        if pt not in PROCESS_TYPE_NAME:
            errors.append('第 %d 步的 processType=%r 不在 0-3 范围（0=人工 1=AGV 2=输送线 3=设备）'
                          % (i, pt))
            continue
        body['processType'] = pt

        # 三个可选但后端必填的字段：给默认值并显式写进 payload
        if body.get('lockEnable') is None:
            body['lockEnable'] = 1
        else:
            try:
                body['lockEnable'] = int(str(body['lockEnable']).strip())
            except Exception:
                errors.append('第 %d 步的 lockEnable 不是整数：%r' % (i, body.get('lockEnable')))
                continue
            if body['lockEnable'] not in (0, 1):
                errors.append('第 %d 步的 lockEnable 只能是 0/1，收到 %r' % (i, body['lockEnable']))
                continue
        if body.get('nextProcess') is None:
            body['nextProcess'] = 0
        else:
            try:
                body['nextProcess'] = int(str(body['nextProcess']).strip())
            except Exception:
                errors.append('第 %d 步的 nextProcess 不是整数：%r' % (i, body.get('nextProcess')))
                continue
            if body['nextProcess'] not in NEXT_PROCESS_NAME:
                errors.append('第 %d 步的 nextProcess 只能是 0/1/2（0=当前流程结束后 '
                              '1=当前流程开始后 2=当前流程下发后），收到 %r'
                              % (i, body['nextProcess']))
                continue
        if body.get('nextProcessTime') is None:
            body['nextProcessTime'] = 0
        else:
            try:
                body['nextProcessTime'] = int(str(body['nextProcessTime']).strip())
            except Exception:
                errors.append('第 %d 步的 nextProcessTime 不是整数：%r'
                              % (i, body.get('nextProcessTime')))
                continue
            if body['nextProcessTime'] < 0:
                errors.append('第 %d 步的 nextProcessTime 不能是负数：%r'
                              % (i, body['nextProcessTime']))
                continue
        out.append(body)
    if errors:
        return None, errors, warnings, dropped
    out.sort(key=lambda x: x['processSequence'])
    return out, errors, warnings, dropped


def _flow_step_warnings(procs):
    """把源码里读出来的「填了也不生效 / 会踩坑」的地方，在预演阶段全部说出来。"""
    w = []
    disabled = [p['processSequence'] for p in procs if p.get('lockEnable') == 0]
    if disabled:
        w.append('第 %s 步填了 lockEnable=0（不启用）——但查询步骤时根本不看这个字段'
                 '（LdsOrderProcessServiceImpl.java:63-68 只过滤 is_deleted），'
                 '这些步骤照样会执行。要真正停掉某一步，只能删掉它。'
                 % '、'.join(str(x) for x in disabled))
    bad_check = [p['processSequence'] for p in procs
                 if p.get('isCheck') == 1 and p.get('processType') != 1]
    if bad_check:
        w.append('第 %s 步勾了「全局校验」(isCheck=1)，但流程类型不是 AGV，'
                 '该开关不生效（既有结论，非本次源码新发现）'
                 % '、'.join(str(x) for x in bad_check))
    first = procs[0]
    hit = [k for k in ('startGetAreaType', 'endGetAreaType')
           if first.get(k) in _PREV_AREA_TYPE_NAME]
    if hit:
        w.append('第 1 步用了「%s」，但它是第一步、没有上一步，'
                 '代码 switch 缺 break 会穿透到错误分支取到意料之外的库区'
                 % '」「'.join(_PREV_AREA_TYPE_NAME[first[k]] for k in hit))
    for p in procs:
        pt = p.get('processType')
        if pt == 1 and p.get('agvTypeId') is None:
            w.append('第 %d 步是 AGV 类型，但没给 agvTypeId；'
                     '后端不校验，下单时才可能出问题' % p['processSequence'])
        if pt == 2 and p.get('conveyorLineId') is None:
            w.append('第 %d 步是输送线类型，但没给 conveyorLineId' % p['processSequence'])
        if pt == 3 and p.get('deviceActionId') is None:
            w.append('第 %d 步是设备类型，但没给 deviceActionId' % p['processSequence'])
    return w


def _impl_lds_preview_create_order_flow(client, flow_code, flow_name,
                                        start_area_ids, end_area_ids,
                                        processes, priority=1,
                                        is_full_empty=1, is_default=0,
                                        is_check_location=0, is_occupy_location=0,
                                        remark=None):
    """预演新建一个订单流程（主表 + 全部步骤）。只读，绝不写入。"""
    errors = []
    code = (str(flow_code).strip() if flow_code is not None else '')
    name = (str(flow_name).strip() if flow_name is not None else '')
    if not code:
        errors.append('需要提供 flowCode（类型编码，后端必填：'
                      'LdsOrderTypeController.java:120-122）')
    if not name:
        errors.append('需要提供 flowName（类型名称，后端必填：'
                      'LdsOrderTypeController.java:123-125）')
    if errors:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          detail='；'.join(errors),
                          message_for_user='；'.join(errors),
                          suggestions=['编码和名称都是后端硬校验，缺一个就直接被拒'])

    s_ids, err = _parse_area_id_list(start_area_ids, '起点库区 id')
    if err:
        return ToolResult(False, error_code='VALIDATION_FAILED', detail=err,
                          message_for_user=err,
                          suggestions=['起点/终点库区 id 是后端必填（LdsOrderTypeController.java:133-135）',
                                       '先用 resolve_ref 把库区名换成 id'])
    e_ids, err = _parse_area_id_list(end_area_ids, '终点库区 id')
    if err:
        return ToolResult(False, error_code='VALIDATION_FAILED', detail=err,
                          message_for_user=err,
                          suggestions=['起点/终点库区 id 是后端必填',
                                       '先用 resolve_ref 把库区名换成 id'])

    s_areas, err = _verify_area_ids(client, s_ids, '起点库区')
    if err:
        return ToolResult(False, error_code='REF_NOT_FOUND', detail=err,
                          message_for_user=err,
                          suggestions=['用 resolve_ref(refType="area") 重新确认库区 id',
                                       '不存在的库区 id 会让接口 500（源码没有 null 检查）'])
    e_areas, err = _verify_area_ids(client, e_ids, '终点库区')
    if err:
        return ToolResult(False, error_code='REF_NOT_FOUND', detail=err,
                          message_for_user=err,
                          suggestions=['用 resolve_ref(refType="area") 重新确认库区 id'])

    # 数值型开关统一校验，别靠 int() 抛异常（那样只会得到 TOOL_ERROR，用户看不懂）
    switches = {}
    raw_switches = (('priority', 'priority', priority),
                    ('is_full_empty', 'isFullEmpty', is_full_empty),
                    ('is_default', 'isDefault', is_default),
                    ('is_check_location', 'isCheckLocation', is_check_location),
                    ('is_occupy_location', 'isOccupyLocation', is_occupy_location))
    for key, label, val in raw_switches:
        try:
            switches[key] = int(str(val).strip()) if val is not None else None
        except Exception:
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              detail='%s 不是整数：%r' % (label, val),
                              message_for_user='%s 必须是整数，你传的是 %r' % (label, val),
                              suggestions=['这些是 0/1 开关位或数字优先级，传整数'])
    if switches['priority'] is None:
        switches['priority'] = 1
    for k, label in (('is_full_empty', 'isFullEmpty'), ('is_default', 'isDefault'),
                     ('is_check_location', 'isCheckLocation'),
                     ('is_occupy_location', 'isOccupyLocation')):
        if switches[k] is None:
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              detail='缺少 %s' % label,
                              message_for_user='需要提供 %s（0/1 开关位）' % label)
    if switches['is_full_empty'] not in (0, 1):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          detail='isFullEmpty=%r' % switches['is_full_empty'],
                          message_for_user='isFullEmpty 只能是 0 或 1（0=是空满交换，1=否），你传的是 %r'
                                           % switches['is_full_empty'],
                          suggestions=['源码 LdsOrderType.java:100-102 就是这么定义的'])
    if switches['is_check_location'] not in (0, 1) or switches['is_occupy_location'] not in (0, 1):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          detail='isCheckLocation/isOccupyLocation 只能是 0/1',
                          message_for_user='isCheckLocation 与 isOccupyLocation 只能是 0 或 1')

    procs, perr, _, dropped = _norm_processes(processes)
    if perr:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          detail='；'.join(perr),
                          message_for_user='流程步骤有不合法的地方：%s' % '；'.join(perr),
                          suggestions=['一个流程至少要 1 个步骤，否则下单时会抛'
                                       '「当前订单类型下的流程为空」'
                                       '（LdsOrderServiceImpl.java:1097-1100）'])

    # 重名预检：后端是 count + 报错，没有 DB 唯一约束（LdsOrderTypeServiceImpl.java:85-92）
    code_hits, name_hits, err = _find_flow_dupes(client, flow_code=code, flow_name=name)
    if err:
        return ToolResult(False, error_code='API_ERROR', detail=err,
                          message_for_user='查不了现有流程，没法确认重名，不预演也不创建：%s' % err,
                          suggestions=['重试一次；仍然失败就到 LDS 界面人工确认是否已有同名流程'])
    if code_hits or name_hits:
        parts = []
        if code_hits:
            parts.append('编码「%s」已被 id=%s 的流程占用' %
                         (code, ', '.join(str(r.get('id')) for r in code_hits)))
        if name_hits:
            parts.append('名称「%s」已被 id=%s 的流程占用' %
                         (name, ', '.join(str(r.get('id')) for r in name_hits)))
        return ToolResult(False, error_code='NAME_CONFLICT',
                          detail='；'.join(parts),
                          message_for_user='%s，不能重复创建。后端对这个有唯一校验'
                                           '（LdsOrderTypeServiceImpl.java:85-92）。' % '；'.join(parts),
                          data={'codeHits': [{'id': r.get('id'),
                                              'orderTypeCode': r.get('orderTypeCode'),
                                              'orderTypeName': r.get('orderTypeName')}
                                             for r in code_hits],
                                'nameHits': [{'id': r.get('id'),
                                              'orderTypeCode': r.get('orderTypeCode'),
                                              'orderTypeName': r.get('orderTypeName')}
                                             for r in name_hits]},
                          suggestions=['换一个编码或名称',
                                       '如果确实要用同一个名字，得先在 LDS 界面改掉旧流程或删掉它'])

    warnings = _flow_step_warnings(procs)
    warnings.append('后端唯一性校验的 count 查询**不过滤 is_deleted**（LdsOrderTypeServiceImpl.java:85-91），'
                    '而本工具查重用的 /order/type/page 过滤了 is_deleted=0（:63）。'
                    '所以万一系统里存在「已逻辑删除的同名流程」，这里查不出重名，'
                    '创建时接口仍会返回「该类型编码已存在」。')
    if dropped:
        warnings.append('以下字段因不在白名单内被丢弃：%s' % '、'.join(dropped))

    payload = {
        'action': 'create_order_flow',
        'orderTypeCode': code,
        'orderTypeName': name,
        'startAreaIds': s_ids,
        'endAreaIds': e_ids,
        'startAreas': s_areas,
        'endAreas': e_areas,
        'priority': switches['priority'],
        'lockEnable': 0,                      # 一律停用创建，见下
        'isFullEmpty': switches['is_full_empty'],
        'isDefault': switches['is_default'],
        'isCheckLocation': switches['is_check_location'],
        'isOccupyLocation': switches['is_occupy_location'],
        'remark': remark,
        'processes': procs,
        'previewAt': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    _clean_cache()
    token = _make_token(payload)
    _PREVIEW_CACHE[token] = {'payload': payload, 'expire_at': time.time() + _PREVIEW_TTL}

    warnings.append('这条流程会以【停用】状态创建（lock_enable=0）。流程的 lock_enable 是有效的：'
                    '三个匹配入口都过滤 lock_enable=1（LdsOrderTypeServiceImpl.java:136,154,176），'
                    '所以停用的流程不参与任何订单匹配。确认无误后需要另行启用。')

    msg = ('将新建订单流程「%s」(%s)：起点库区 %s，终点库区 %s，priority=%s，'
           '以及 %d 个步骤（序号 %s）。主表将以【停用】状态创建。共需 %d 次写请求'
           '（1 次建主表 + %d 次建步骤），后端无事务，中途失败会自动反序补偿。确认执行吗？'
           ) % (name, code,
                '/'.join(a['areaCode'] or str(a['id']) for a in s_areas),
                '/'.join(a['areaCode'] or str(a['id']) for a in e_areas),
                payload['priority'], len(procs),
                ','.join(str(p['processSequence']) for p in procs),
                len(procs) + 1, len(procs))

    return ToolResult(True,
                      data={
                          'orderTypeCode': code,
                          'orderTypeName': name,
                          'startAreas': s_areas,
                          'endAreas': e_areas,
                          'priority': payload['priority'],
                          'lockEnable': 0,
                          'lockEnableText': '停用',
                          'isFullEmpty': payload['isFullEmpty'],
                          'isDefault': payload['isDefault'],
                          'isCheckLocation': payload['isCheckLocation'],
                          'isOccupyLocation': payload['isOccupyLocation'],
                          'remark': remark,
                          'processCount': len(procs),
                          'processes': [{
                              'processSequence': p['processSequence'],
                              'processType': p['processType'],
                              'processTypeName': PROCESS_TYPE_NAME.get(p['processType']),
                              'lockEnable': p['lockEnable'],
                              'nextProcess': p['nextProcess'],
                              'nextProcessName': NEXT_PROCESS_NAME.get(p['nextProcess']),
                              'nextProcessTime': p['nextProcessTime'],
                          } for p in procs],
                          'writeRequestCount': len(procs) + 1,
                          'confirmToken': token,
                          **_PREVIEW_EXPIRY_FIELDS(_PREVIEW_TTL),
                      },
                      message_for_user=msg,
                      warnings=warnings,
                      suggestions=['把步骤清单（序号 + 类型 + 起终点）原样念给用户，等明确回复 执行/可以/就这样',
                                   '用户回复「嗯」「哦」不算确认',
                                   '确认后再调 apply_create_order_flow(confirmToken)'])


def lds_preview_create_order_flow(client, *a, **k):
    return _safe(lambda: _impl_lds_preview_create_order_flow(client, *a, **k))


def _rollback_order_flow(client, order_type_id):
    """反序补偿：先删步骤，再删主表，然后回读验证。

    顺序不能反：/order/type/remove/{id} 只删主表、**不级联子表**
    （LdsOrderTypeController.java:78-88 → removeByIds，无子表清理），
    先删主表会留下孤儿步骤行。这一点与规则删除正好相反
    （规则删除是级联删匹配条件和命中顺序）。

    返回 {'deletedProcesses': n, 'deletedFlow': bool, 'failures': [...],
          'readBackClean': bool, 'residualProcessIds': [...], 'readBackError': str|None}
    """
    log = {'deletedProcesses': 0, 'deletedFlow': False, 'failures': [],
           'readBackClean': False, 'residualProcessIds': [],
           'readBackError': None}

    # ---- 第 1 步（反序）：删掉这个流程下的所有步骤 ----
    rows, err = _read_flow_processes(client, order_type_id)
    if err:
        # 读不到 ≠ 没有。记下失败，仍然尝试按「计划里的序号」再删一次没有意义，
        # 所以这里只记录，并明确告知补偿无法确认干净。
        log['failures'].append('补偿前读步骤失败，无法确认要删哪些：%s' % err)
        rows = []
    ids = [r.get('id') for r in (rows or []) if r.get('id') is not None]
    if ids:
        try:
            st, js = client._raw('/order/process/remove/%s'
                                 % ','.join(str(x) for x in ids), None, 'DELETE')
            if _ok(js):
                log['deletedProcesses'] = len(ids)
            else:
                log['failures'].append('删除步骤失败：%s' % _msg(js))
        except Exception as e:
            log['failures'].append('删除步骤出错：%s' % e)

    # ---- 第 2 步（反序）：删主表 ----
    try:
        st, js = client._raw('/order/type/remove/%s' % order_type_id, None, 'DELETE')
        if _ok(js):
            log['deletedFlow'] = True
        else:
            log['failures'].append('删除流程主表失败：%s' % _msg(js))
    except Exception as e:
        log['failures'].append('删除流程主表出错：%s' % e)

    # ---- 第 3 步：补偿自身也要回读验证 ----
    after = _read_flow_state(client, order_type_id)
    if after['error']:
        log['readBackError'] = after['error']
        log['failures'].append('补偿后回读失败：%s' % after['error'])
        return log
    main_gone = after['readable'] and not after['exists']
    log['residualProcessIds'] = [r.get('id') for r in after['processes']]
    log['readBackClean'] = bool(main_gone and after['processCount'] == 0)
    if not main_gone:
        log['failures'].append('补偿后主表仍然存在（id=%s）' % order_type_id)
    if after['processCount']:
        log['failures'].append('补偿后仍有 %d 条步骤残留（id=%s）'
                               % (after['processCount'],
                                  ','.join(str(x) for x in log['residualProcessIds'])))
    return log


def _impl_lds_apply_create_order_flow(client, confirm_token):
    """执行预演过的建流程方案。必须带 preview 返回的 confirmToken。

    提交顺序：主表 → N 条步骤 → 回读比对。任何一步失败都反序补偿
    （先删已建步骤、再删主表），补偿本身也要回读验证。
    """
    if not confirm_token or not str(confirm_token).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要 confirmToken。请先调用 preview_create_order_flow 生成预演。',
                          suggestions=['先预演，把步骤清单给用户确认后再执行'])
    token = str(confirm_token).strip()
    _clean_cache()
    entry = _PREVIEW_CACHE.get(token)
    if not entry:
        return ToolResult(False, error_code='TOKEN_EXPIRED',
                          message_for_user='confirmToken 已失效或不存在（有效期 %d 秒，且只能用一次）'
                                           % _PREVIEW_TTL,
                          suggestions=['重新调用 preview_create_order_flow 生成新的预演',
                                       '如果之前已经执行过，先调 list_order_flows 看流程是不是已经建出来了，不要重复建'])

    payload = entry['payload']
    if payload.get('action') != 'create_order_flow':
        return ToolResult(False, error_code='TOKEN_MISMATCH',
                          message_for_user='这个 token 属于「%s」预演，不是建订单流程的预演。'
                                           '必须用 preview_create_order_flow 生成的 token。'
                                           % payload.get('action'),
                          suggestions=['重新调用 preview_create_order_flow'])

    code = payload['orderTypeCode']
    name = payload['orderTypeName']
    procs = payload['processes']
    s_ids = payload['startAreaIds']
    e_ids = payload['endAreaIds']

    # ---- 现状比对 1/3：重名（预演之后可能有人建了同名流程）----
    code_hits, name_hits, err = _find_flow_dupes(client, flow_code=code, flow_name=name)
    if err:
        return ToolResult(False, error_code='API_ERROR', detail=err,
                          message_for_user='执行前查不了现有流程，已中止（什么都没写）：%s' % err,
                          suggestions=['重试一次；仍然失败就到 LDS 界面人工确认'])
    if code_hits or name_hits:
        return ToolResult(False, error_code='PREVIEW_STALE',
                          message_for_user=('预演之后出现了同名/同编码的流程（编码冲突 %d 条、名称冲突 %d 条），'
                                            '已中止创建（什么都没写）。请重新预演，确认到底要不要再建一条。')
                                           % (len(code_hits), len(name_hits)),
                          data={'codeHits': [r.get('id') for r in code_hits],
                                'nameHits': [r.get('id') for r in name_hits]},
                          suggestions=['重新调用 preview_create_order_flow'])

    # ---- 现状比对 2/3：库区还在不在 ----
    _, err = _verify_area_ids(client, s_ids, '起点库区')
    if err:
        return ToolResult(False, error_code='PREVIEW_STALE', detail=err,
                          message_for_user='执行前发现库区对不上了，已中止（什么都没写）：%s' % err,
                          suggestions=['重新预演'])
    _, err = _verify_area_ids(client, e_ids, '终点库区')
    if err:
        return ToolResult(False, error_code='PREVIEW_STALE', detail=err,
                          message_for_user='执行前发现库区对不上了，已中止（什么都没写）：%s' % err,
                          suggestions=['重新预演'])

    # ---- 现状比对 3/3：步骤序号在「未来主表」上不可能重复（新流程），
    #      但 payload 内部必须自洽，防止 token 被改 ----
    seqs = sorted(p['processSequence'] for p in procs)
    if len(set(seqs)) != len(seqs) or not seqs:
        return ToolResult(False, error_code='TOKEN_MISMATCH',
                          message_for_user='token 里的步骤序号不合法（%s），已中止。'
                                           '请重新预演。' % seqs,
                          suggestions=['重新调用 preview_create_order_flow'])

    created = {'orderTypeId': None, 'processIds': []}
    err = None

    # ---- 第 1 步：建主表。token 在发出请求之前作废（一次性）----
    _PREVIEW_CACHE.pop(token, None)
    try:
        body = {
            'orderTypeCode': code,
            'orderTypeName': name,
            'startAreaIds': ','.join(str(x) for x in s_ids),
            'endAreaIds': ','.join(str(x) for x in e_ids),
            'priority': payload['priority'],
            'lockEnable': 0,          # 一律停用创建，确认后再启用
            'isFullEmpty': payload['isFullEmpty'],
            'isDefault': payload['isDefault'],
            'isCheckLocation': payload['isCheckLocation'],
            'isOccupyLocation': payload['isOccupyLocation'],
        }
        if payload.get('remark'):
            body['remark'] = payload['remark']
        st, js = client._raw('/order/type/add', body, 'POST')
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='创建流程主表失败：%s' % _msg(js),
                              suggestions=['检查编码/名称是否重复（后端唯一校验不过滤 is_deleted）',
                                           '库区 id 是否还有效',
                                           '什么都没写入，可以修正后重试'])
        # 回查拿 id：/order/type/page 固定过滤 is_deleted=0，所以查得到就说明新行是正常的
        recs, qerr = _query_flow_page(client, {'orderTypeCode': code})
        if qerr:
            raise RuntimeError('主表已提交但回查失败，状态未知：%s' % qerr)
        hit = [r for r in recs
               if str(r.get('orderTypeCode')) == code and str(r.get('orderTypeName')) == name]
        if not hit:
            raise RuntimeError('主表已提交但回查不到（可能是 is_deleted 落成了 NULL，'
                               '/order/type/page 只查 is_deleted=0），状态未知')
        created['orderTypeId'] = hit[0]['id']
    except Exception as e:
        err = '创建流程主表时出错：%s' % e

    # 主表没拿到 id 时无法补偿（不知道该删谁），必须如实说「状态未知」
    if err is not None and created['orderTypeId'] is None:
        return ToolResult(False, error_code='PARTIAL_SUCCESS', detail=err,
                          message_for_user=('创建流程主表失败或结果未知：%s。'
                                            '**没有拿到新流程的 id，所以无法自动补偿**。'
                                            '请立刻到 LDS 界面「订单流程」里按编码「%s」查一下，'
                                            '如果看到它，手工删掉再重试。') % (err, code),
                          data={'created': created, 'orderTypeCode': code},
                          warnings=['状态未知时不要直接重试：重试可能建出第二条残留',
                                    '这条路径只在「接口说成功但回查不到」时出现'],
                          suggestions=['先调 list_order_flows(keyword) 或到界面确认',
                                       '确认不存在后再重新预演'])

    # ---- 第 2 步：逐条建步骤 ----
    if err is None:
        for i, p in enumerate(procs, 1):
            try:
                body = dict(p)
                body['orderTypeId'] = created['orderTypeId']
                st, js = client._raw('/order/process/add', body, 'POST')
                if not _ok(js):
                    err = '第 %d 个步骤（序号 %s）创建失败：%s' % (
                        i, p.get('processSequence'), _msg(js))
                    break
            except Exception as e:
                err = '第 %d 个步骤（序号 %s）出错：%s' % (i, p.get('processSequence'), e)
                break

    # ---- 第 3 步：失败则反序补偿 ----
    if err is not None:
        rb = _rollback_order_flow(client, created['orderTypeId'])
        if rb['readBackClean']:
            return ToolResult(False, error_code='API_ERROR', detail=err,
                              message_for_user=('创建失败：%s。已反序补偿并回读确认：'
                                                '删掉 %d 条步骤、主表已删除，数据库恢复原状。')
                                               % (err, rb['deletedProcesses']),
                              data={'rollback': rb, 'state': 'CLEANED',
                                    'created': created},
                              warnings=['补偿是逐条 HTTP 删除，不是事务回滚；'
                                        '但因为回读确认主表与步骤都没了，可以认为干净'],
                              suggestions=['修正参数后重新预演、重新执行'])
        return ToolResult(False, error_code='PARTIAL_SUCCESS', detail=err,
                          message_for_user=('创建失败：%s。**补偿不干净，数据库现在有残留**：'
                                            '已删步骤 %d 条、主表删除=%s；回读结果：'
                                            '主表%s、残留步骤 %d 条。必须人工清理。')
                                           % (err, rb['deletedProcesses'], rb['deletedFlow'],
                                              '仍在' if rb.get('readBackError') is None else '读不到',
                                              len(rb['residualProcessIds'])),
                          data={'rollback': rb, 'state': 'UNKNOWN', 'created': created},
                          warnings=['不要重复调用 apply：token 已作废，'
                                    '重复调用只会再报一次同样的错',
                                    '残留清单在 data.rollback.failures 与 '
                                    'data.rollback.residualProcessIds'],
                          suggestions=['把 data.rollback 原样贴给用户',
                                       '让用户到 LDS 界面按编码「%s」核对并手工删除残留' % code])

    # ---- 第 4 步：创建后回读验证（不读 process_num，直接数步骤）----
    snap = _read_flow_state(client, created['orderTypeId'])
    problems = []
    if snap['error']:
        problems.append('回读失败：%s' % snap['error'])
    else:
        if not snap['exists']:
            problems.append('回读查不到刚创建的主表（id=%s）' % created['orderTypeId'])
        else:
            if str(snap['code']) != str(code):
                problems.append('编码不符：期望 %s，实际 %s' % (code, snap['code']))
            if str(snap['name']) != str(name):
                problems.append('名称不符：期望 %s，实际 %s' % (name, snap['name']))
            if snap['lockEnable'] != 0:
                problems.append('停用状态不符：期望 lockEnable=0，实际 %r' % snap['lockEnable'])
            if snap['processCount'] != len(procs):
                problems.append('步骤条数不符：期望 %d，实际 %d'
                                % (len(procs), snap['processCount']))
            got_seqs = sorted(snap['sequences'])
            if got_seqs != seqs:
                problems.append('步骤序号不符：期望 %s，实际 %s' % (seqs, got_seqs))
            # 逐条比对流程类型
            want_types = {p['processSequence']: p['processType'] for p in procs}
            got_types = {r.get('processSequence'): r.get('processType')
                         for r in snap['processes']}
            bad = [(s, want_types.get(s), got_types.get(s))
                   for s in sorted(want_types) if got_types.get(s) != want_types.get(s)]
            if bad:
                problems.append('步骤类型不符：%s'
                                % '；'.join('序号 %s 期望 %r 实际 %r' % b for b in bad))

    if problems:
        rb = _rollback_order_flow(client, created['orderTypeId'])
        if rb['readBackClean']:
            return ToolResult(False, error_code='VERIFY_FAILED',
                              detail='；'.join(problems),
                              message_for_user=('流程已创建但回读校验不通过：%s。'
                                                '已反序补偿并回读确认（删掉 %d 条步骤、主表已删），'
                                                '数据库恢复原状。')
                                               % ('；'.join(problems), rb['deletedProcesses']),
                              data={'problems': problems, 'rollback': rb,
                                    'state': 'CLEANED', 'created': created},
                              suggestions=['修正参数后重新预演'])
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          detail='；'.join(problems),
                          message_for_user=('流程已创建但回读校验不通过：%s。'
                                            '**补偿不干净，数据库有残留**：已删步骤 %d 条、'
                                            '主表删除=%s、残留步骤 %d 条。必须人工核对。')
                                           % ('；'.join(problems), rb['deletedProcesses'],
                                              rb['deletedFlow'], len(rb['residualProcessIds'])),
                          data={'problems': problems, 'rollback': rb,
                                'state': 'UNKNOWN', 'created': created},
                          warnings=['把 data.problems 与 data.rollback 原样贴给用户'],
                          suggestions=['让用户到 LDS 界面按编码「%s」核对并手工清理' % code])

    # ---- 成功 ----
    return ToolResult(True,
                      data={
                          'orderTypeId': created['orderTypeId'],
                          'orderTypeCode': code,
                          'orderTypeName': name,
                          'lockEnable': 0,
                          'lockEnableText': '停用',
                          'priority': snap['priority'],
                          'processCount': snap['processCount'],
                          'processSequences': got_seqs,
                          'verified': True,
                      },
                      message_for_user=('已创建订单流程「%s」(%s)，id=%s，%d 个步骤（序号 %s），'
                                        '回读校验通过。流程当前是【停用】状态，确认无误后需要另行启用。')
                                       % (name, code, created['orderTypeId'],
                                          snap['processCount'],
                                          ','.join(str(x) for x in got_seqs)),
                      warnings=['流程不会参与任何订单匹配，直到有人把 lock_enable 改成 1',
                                '步骤的 lock_enable 是无效字段，别指望用它停掉某一步',
                                '启用前建议先调 get_order_flow_process 再核对一遍步骤'],
                      suggestions=['把 orderTypeId 告诉用户并说明当前是停用状态',
                                   '不要自动启用',
                                   '如果用户要把它挂到上下料规则的命中顺序里，'
                                   '这个 id 就是 orderTypeId'])


def lds_apply_create_order_flow(client, *a, **k):
    return _safe(lambda: _impl_lds_apply_create_order_flow(client, *a, **k))


# ============ 意图解析：把实施的人话变成配置草稿 ============
# 设计原则：
#   1. 只出草稿，绝不写数据。确认后才走 preview_create_rule。
#   2. 能推导的推导（有实测依据），推不出的问，绝不瞎猜。
#   3. 输出必须让非技术实施一眼看懂。

# 类型关键词（依据：02_上下料规则.md + 现场规则名实测 107/171 含方向词）
_TYPE_WORDS = [
    ('空满交换', 2, ['空满交换', '满换空', '空换满']),
    # 【2026-12-06】补「回收/搬回」：场景22「空托盘回收信号」原先判不出类型。
    # 这两个都是动作（把东西取走），不是状态词，符合「状态不是意图」的口径。
    ('下料', 1, ['下料', '下空', '取走', '拿出', '回收', '搬回']),
    ('上料', 0, ['上料', '上满', '送入', '补料']),
]

# 场景关键词
_SCENE_WORDS = [
    # fallback：前一个去处满了/找不到，就去下一个
    # 注意：「满了就」单独出现不算 fallback —— 「库位满了就自动下料」是控制信息描述。
    # 只有明确提到第二个去处（再去/再到/备选…）才算，见 _has_second_destination。
    ('fallback', ['再去', '再到', '备选', '回退', '第二选择',
                  '没有库位就', '没有空位就', '找不到就',                  '满了再去', '满了就去']),
    ('split_by_material', ['按物料', '物料区分为', '物料不同', '不同物料']),
    ('split_by_status', ['按容器状态', '按空满', '按占用']),
    ('partial_location', ['部分库位', '指定库位', '某几个库位']),
    ('with_flow', ['走流程', '指定流程', '订单流程']),
]

# 匹配条件字段的中文别名 → 内部字段名
_MATCH_ALIAS = {
    '物料': 'materialCode', '物料编码': 'materialCode',
    '容器类型': 'containerTypeId', '容器': 'containerTypeId',
    '空满': 'containerStatus', '容器状态': 'containerStatus',
    'ng': 'isNg', 'NG': 'isNg', '不良': 'isNg',
    '库位': 'locationId',
}


def _normalize_text(s):
    """全角符号归一化（与 resolve_ref 保持一致）"""
    out = str(s or '').strip()
    for _full, _half in ((chr(0x2014), '-'), (chr(0x2013), '-'), (chr(0xFF0D), '-'),
                         (chr(0x2015), '-'), (chr(0x2212), '-'),
                         (chr(0xFF0E), '.'), (chr(0x3000), ' ')):
        out = out.replace(_full, _half)
    return ' '.join(out.split())


# ==================== 语义映射层（2026-11-30）====================
# 依据：官方《LDS上下料规则+订单流程配置说明》第 7-9、13-15、20-21 段
#   上料：根据需上料的空库位(终点)，寻找满足条件的库存(起点)
#   下料：根据需下料的库存(起点)，寻找满足条件的空库位(终点)
#   空满交换：根据需交换的下料库存(起点)，寻找需交换库存(终点)
# 触发点匹配条件填"固定的一端"，命中顺序填"要找的一端"：
#   上料   -> 匹配=终点(上料库位)   顺序=起点(需求库存)
#   下料   -> 匹配=起点(下料库存)   顺序=终点(空库位)
#   空满交换-> 匹配=起点(下料库存)  顺序=终点(交换需求库存)
# 现网 13 条规则印证：上料原材料区至投料区 -> 匹配=投料区；下料反之。

# 结构标签：优先级高于"按出现顺序"猜测
# 分隔符：冒号(中/英)和等号(中/英)都算。
# 为什么加等号：2026-12-08 实测，模型写的是「匹配条件=正极切叠上机台1」，
# 原来只认冒号 -> 标签一个都没解析出来 -> 退回「按出现顺序猜」 -> 上料方向配反
# （草稿 match=缓存架/seq=机台，而库里已有的规则 1364 是 match=机台/Sequence=缓存架）。
_TAG_SEP = r'\s*[:：=＝]\s*'

_TAG_PATTERNS = [
    # (正则, 语义键)
    (r'匹配条件' + _TAG_SEP + r'([^\s,，;；]+)', 'match'),
    (r'触发点匹配条件' + _TAG_SEP + r'([^\s,，;；]+)', 'match'),
    (r'上下料顺序' + _TAG_SEP + r'([^\s,，;；]+)', 'sequence'),
    (r'命中顺序' + _TAG_SEP + r'([^\s,，;；]+)', 'sequence'),
    (r'起点库区' + _TAG_SEP + r'([^\s,，;；]+)', 'start'),
    (r'终点库区' + _TAG_SEP + r'([^\s,，;；]+)', 'end'),
    (r'规则类型' + _TAG_SEP + r'([^\s,，;；]+)', 'type'),
    (r'类型' + _TAG_SEP + r'([^\s,，;；]+)', 'type'),
]

# 复合词：含类型名但不是类型证据，匹配前先剔除
_TYPE_FALSE_FRIENDS = ('上下料顺序', '上下料规则', '上下料')


def _strip_false_friends(text):
    """把含"下料/上料"字样的复合名词先挖掉，避免子串误判类型。"""
    t = str(text or '')
    for w in sorted(_TYPE_FALSE_FRIENDS, key=len, reverse=True):
        t = t.replace(w, ' ')
    return t


def _detect_type(text):
    """从文字判断规则类型。返回 (ruleType, 证据词) 或 (None, None)。

    优先级：
      1. 显式标签「类型：上料 / 规则类型：下料」——用户写明了，最高优先
      2. 剔除复合词后按词表匹配
    复合词问题实测：文本含「上下料顺序：原材料区」时，"下料"被子串命中，
    把明确写了「类型：上料」的场景误判成下料。
    """
    t = _normalize_text(text)

    # 1) 显式标签优先
    for pat, key in _TAG_PATTERNS:
        if key != 'type':
            continue
        m = re.search(pat, t)
        if m:
            raw = m.group(1)
            for name, code, words in _TYPE_WORDS:
                for w in words:
                    if w in raw:
                        return code, '类型标签:' + raw

    # 2) 剔除复合词后按词表匹配
    stripped = _strip_false_friends(t)
    low = stripped.lower()
    for name, code, words in _TYPE_WORDS:
        for w in words:
            if w in stripped or w.lower() in low:
                return code, w
    return None, None


def _expand_area_label(client, raw):
    """把标签文本展开成库区列表。只读。

    支持三种写法（都来自真实需求表）：
        「正极切叠上缓存架1」     单个
        「正极切叠上机台8-9」     区间
        「正极切叠上机台1、2、3」 逗号/顿号分隔，后几个省略前缀

    解析不出来返回 []。**不猜**：任何一段查不到就整个当失败，由上层追问。
    """
    raw = (raw or '').strip()
    if not raw:
        return []

    def _one(name):
        try:
            rr = _impl_lds_resolve_ref(client, 'area', name).to_dict()
        except Exception:
            return None
        if rr.get('ok'):
            o = rr['data']['resolved']
            return {'id': o.get('id'), 'name': o.get('name'), 'code': o.get('code')}
        return None

    out, seen = [], set()

    def _add(item):
        if item and item['id'] not in seen:
            seen.add(item['id'])
            out.append(item)

    # 1) 整串当单个库区名
    single = _one(raw)
    if single:
        return [single]

    # 2) 区间：X8-9 / X1~3 / X1到3
    m = re.match(r'^(.+?)(\d+)\s*[-~～—到至]\s*(\d+)$', raw)
    if m:
        prefix, a, b = m.group(1), int(m.group(2)), int(m.group(3))
        if a <= b and (b - a) <= 30:
            for n in range(a, b + 1):
                _add(_one('%s%d' % (prefix, n)))
            if out:
                return out

    # 3) 分隔符：顿号/逗号/斜杠/和/与，后几段可能只写数字
    parts = [p.strip() for p in re.split(r'[、,，/和与及]+', raw) if p.strip()]
    if len(parts) > 1:
        prefix = ''
        mp = re.match(r'^(.*?)(\d+)$', parts[0])
        if mp:
            prefix = mp.group(1)
        for p in parts:
            cand = p
            if prefix and re.match(r'^\d+$', p):
                cand = prefix + p
            _add(_one(cand))
        if out:
            return out

    return []


def _parse_structured_hints(client, text):
    """解析结构标签，返回 {'match':受控, 'sequence':受控, 'start':受控, 'end':受控}。

    每个值是已解析的库区 dict，解析不出来就是 None。
    这是"用户写明了"的信号，优先级高于按出现顺序猜。
    """
    t = _normalize_text(text)
    out = {}
    for pat, key in _TAG_PATTERNS:
        if key == 'type':
            continue
        if key in out:
            continue
        m = re.search(pat, t)
        if not m:
            continue
        raw = m.group(1).strip()
        if len(raw) < 2:
            continue
        items = _expand_area_label(client, raw)
        if not items:
            continue
        if key in ('match', 'sequence'):
            # match / sequence 可能是多个库区（「机台8-9」「机台1、2、3」），统一成列表
            out[key] = items
        else:
            out[key] = items[0]
    return out


class _LabelTypeConflict(Exception):
    """显式标签和规则类型语义相反。上料配成下料没有任何正当理由，直接拒。"""

    def __init__(self, message):
        Exception.__init__(self, message)
        self.message = message


def _map_endpoints_by_type(rtype, start_area, end_area, match_area, seq_area, roles_confident=False):
    """按规则类型决定 matchConditions / sequences 各填哪些库区。

    返回 (match_areas, seq_areas, direction_note)，两个都是**列表**：
    一条规则可以挂多条匹配条件（「机台8-9」= 机台8 + 机台9）。

    参数里可能为 None 或列表——按优先级取值：
      1. 用户显式写的 match/sequence 标签
      2. 按类型语义：上料匹配=终点、下料/空满交换匹配=起点
      3. 都没有 -> 返回 None，由调用方提问
    """
    def _as_list(x):
        if x is None:
            return []
        return list(x) if isinstance(x, (list, tuple)) else [x]

    m_list = _as_list(match_area)
    s_list = _as_list(seq_area)

    # 1) 显式标签最高优先 —— 但先和类型语义对一下，矛盾必须拒
    if m_list and s_list:
        note = '按用户显式标签'
        # 只在「角色是真判出来的」且两端标签都只有一个时才比对：
        # 角色靠出现顺序兜底时 start/end 本身没有语义，拿它当基准会误伤正确配置；
        # 一端有多个库区时也无法一一对应，不比对。
        if (roles_confident and rtype in (0, 1, 2) and start_area and end_area
                and len(m_list) == 1 and len(s_list) == 1):
            exp_match = end_area if rtype == 0 else start_area
            exp_seq = start_area if rtype == 0 else end_area

            def _same(a, b):
                if not a or not b:
                    return False
                for k in ('id', 'name', 'code'):
                    av = a.get(k) if isinstance(a, dict) else (a if k == 'name' else None)
                    bv = b.get(k) if isinstance(b, dict) else (b if k == 'name' else None)
                    if av is not None and bv is not None and av == bv:
                        return True
                return False

            if _same(m_list[0], exp_seq) and not _same(m_list[0], exp_match):
                _mv = m_list[0] if not isinstance(m_list[0], dict) else m_list[0].get('name')
                _sv = s_list[0] if not isinstance(s_list[0], dict) else s_list[0].get('name')
                raise _LabelTypeConflict(
                    '不能这样配：类型是「%s」，按系统语义匹配条件应该填「%s」、命中顺序应该填「%s」，'
                    '但现在标签写成了匹配「%s」、顺序「%s」—— 方向反了。'
                    % (RULE_TYPE_NAME.get(rtype, rtype),
                       exp_match.get('name') if isinstance(exp_match, dict) else exp_match,
                       exp_seq.get('name') if isinstance(exp_seq, dict) else exp_seq,
                       _mv, _sv))
        return m_list, s_list, note

    # 2) 只给了一端，另一端按类型补
    #    上料：匹配=目的(end)、顺序=取货(start)；下料/空满交换：匹配=取货(start)、顺序=目的(end)
    if m_list and not s_list:
        other = _as_list(start_area if rtype == 0 else end_area)
        return m_list, other, '匹配条件按标签，另一端按类型推导'
    if s_list and not m_list:
        other = _as_list(end_area if rtype == 0 else start_area)
        return other, s_list, '命中顺序按标签，另一端按类型推导'

    # 3) 按类型语义
    if not start_area or not end_area:
        return None, None, '起终点不全'

    if rtype == 0:      # 上料：匹配=终点，顺序=起点
        return _as_list(end_area), _as_list(start_area), '上料：匹配条件=目的库区，命中顺序=取货库区'
    if rtype in (1, 2):  # 下料/空满交换：匹配=起点，顺序=终点
        return _as_list(start_area), _as_list(end_area), '%s：匹配条件=取货库区，命中顺序=目的库区' % (
            '下料' if rtype == 1 else '空满交换')

    return None, None, '类型未知'

_CT_STATUS = {'占用': 1, '满': 1, '满料': 1, '有货': 1,
              '空闲': 0, '空': 0, '空容器': 0, '没有货': 0}


def _detect_container_status(text):
    """从文本识别"容器状态：占用/空闲"。没有就返回 None。

    实测现网 13 条规则 0 条用过这个字段，所以**只在用户明确写了才填**，
    不默认推导，避免凭空加条件。
    取值依据：container_status 0=空闲 / 1=占用（界面叫法）。
    交付文档里写成「0 空 / 1 满」，是同一字段的旧称，不要被它带偏。
    注意：这是【容器】状态；库位本身的空闲/占用是 locationStatus，别混。
    """
    t = _normalize_text(text)
    m = re.search(r'(?:容器状态|空满)\s*[:：]\s*([^\s,，;；]+)', t)
    if not m:
        return None
    raw = m.group(1).strip()
    for k, v in _CT_STATUS.items():
        if k in raw:
            return v
    return None


_SECOND_DEST_HINTS = ('再去', '再到', '然后到', '最后到', '备选', '回退',
                      '第二选择', '没有空位就', '找不到就',
                      '就去', '就到', '满了就去', '满了就到')


def _has_second_destination(text):
    """这句话有没有明确提到「第二个去处」。

    为什么需要：「库位满了就自动下料」和「满了就去 B 库区」前半句一模一样，
    但前者是控制信息描述，后者才是命中顺序回退。只有出现明确的第二去处信号，
    才能当 fallback 场景处理，否则会凭空生成一条没要求的回退顺序。
    """
    t = _normalize_text(text)
    return any(h in t for h in _SECOND_DEST_HINTS)


def _detect_scene(text):
    """判断场景模式。可能命中多个，返回列表。"""
    hits = []
    for scene, words in _SCENE_WORDS:
        for w in words:
            if w in text:
                if scene == 'fallback' and not _has_second_destination(text):
                    break
                hits.append(scene)
                break
    return hits


# 标点集合（用于从句子片段里剥掉首尾标点）
PUNCT_STRIP = (chr(0x3002) + chr(0xFF1B) + chr(0xFF1A) + chr(0xFF01) + chr(0xFF1F)
               + chr(0x300C) + chr(0x300D) + chr(0x300E) + chr(0x300F)
               + chr(0x3010) + chr(0x3011) + chr(0x201C) + chr(0x201D)
               + chr(0x2018) + chr(0x2019) + chr(0xFF08) + chr(0xFF09)
               + "()[]" + " " + chr(9))

# ==================== 反向库区匹配（2026-11-30）====================
# 正向切词的问题：一段业务话切出来的片段都粘着后缀
#   「投料区有空库位」-> 整段去查库区 -> 查不到
# 反向匹配：拿库区全表去原文里找，命中位置就是顺序依据。
# 库区名是有限集合（实测 371 个），逐个 in 判断成本极低。

_AREA_CACHE = {}
_AREA_CACHE_TTL = 300


def _load_all_areas(client):
    """拉全部库区，按 TTL 缓存。返回 [{'id','name','code'}]。"""
    now = time.time()
    ent = _AREA_CACHE.get('areas')
    if ent and (now - ent['ts']) < _AREA_CACHE_TTL:
        return ent['data']
    out = []
    # 【2026-12-01】area/page 带数据权限过滤，账号没绑库区时 total=0。
    # 改用 getAllArea（与 LDS 界面库区树同源），必要时退回 generalTree。
    recs = []
    try:
        _st, _js = client._raw('/storage/area/getAllArea', {}, 'POST')
        _d = (_js or {}).get('data')
        if isinstance(_d, list):
            recs = _d
    except Exception:
        recs = []
    # 【2026-12-01】实测 getAllArea / area.page / generalTree 三者会交替失效：
    # 同一时刻可能只有其中一个返回数据（LDS 侧疑似在做数据同步）。
    # 所以三个都试，取返回条数最多的那个，不要只依赖一个。
    if not recs:
        try:
            _st, _js = client._raw('/storage/area/page',
                                   {'pageNo': 1, 'pageSize': 500}, 'POST')
            _d = (_js or {}).get('data') or {}
            _r2 = _d.get('records') or []
            if _r2:
                recs = _r2
        except Exception:
            pass
    if not recs:
        try:
            _st, _js = client._raw('/storage/area/generalTree?type=R', None, 'GET')
            _flat = []
            def _walkR(node):
                if isinstance(node, list):
                    for _x in node:
                        _walkR(_x)
                elif isinstance(node, dict):
                    if node.get('areaType') == 'R':
                        _flat.append(node)
                    for _k in ('children', 'childList', 'list'):
                        if node.get(_k):
                            _walkR(node[_k])
            _walkR((_js or {}).get('data'))
            recs = _flat
        except Exception:
            recs = []
    for r in recs:
        nm = r.get('areaName')
        if nm:
            out.append({'id': r.get('id'), 'name': str(nm),
                        'code': r.get('areaCode')})
    _AREA_CACHE['areas'] = {'ts': now, 'data': out}
    return out


def _match_areas_reverse(client, text):
    """拿库区全表反向在原文里找。返回按出现位置排序的候选。

    返回 [{'id','name','code','pos','len','via'}]，同一库区只保留最早出现位置。
    匹配规则（保守）：
      1. 库区全名直接出现在原文里 -> 命中
      2. 库区编码出现在原文里 -> 命中
      3. 不做更激进的模糊（避免「投料区」误命中「投料一区」）
    """
    t = _normalize_text(text)
    areas = _load_all_areas(client)
    hits = {}
    for a in areas:
        nm = a['name']
        cd = a.get('code') or ''
        pos = -1
        via = None
        if nm and nm in t:
            pos = t.find(nm)
            via = 'name'
        elif cd and len(cd) >= 3 and cd in t:
            pos = t.find(cd)
            via = 'code'
        if pos < 0:
            continue
        key = a['id']
        if key not in hits or pos < hits[key]['pos']:
            hits[key] = {'id': a['id'], 'name': nm, 'code': cd,
                         'pos': pos, 'len': len(nm) if via == 'name' else len(cd),
                         'via': via}
    cands = sorted(hits.values(), key=lambda x: x['pos'])

    # 去重：短名被更长库区名完全覆盖时丢弃。
    # 实测 .153 上真有叫「测试」「库区A」「001」的库区，
    # 「红色测试库区」会被「测试」「测试库区」三重命中，必须只留最长的那个。
    kept = []
    for c in cands:
        covered = False
        for o in cands:
            if o is c:
                continue
            if o['name'] == c['name']:
                continue
            # 同一位置或包含关系，且对方更长 -> 丢弃短的
            if (o['pos'] <= c['pos'] and
                    o['pos'] + o['len'] >= c['pos'] + c['len'] and
                    o['len'] > c['len']):
                covered = True
                break
        if not covered:
            kept.append(c)
    # 长度 <3 的名字太容易误伤，除非它在文本里独立成词（前后都是分隔符）
    final = []
    for c in kept:
        if c['len'] >= 3:
            final.append(c)
            continue
        p = c['pos']; ln = c['len']
        left_ok = (p == 0) or (not t[p-1].isalnum())
        right_ok = (p+ln >= len(t)) or (not t[p+ln].isalnum())
        if left_ok and right_ok and len(final) < 6:
            final.append(c)
    return sorted(final, key=lambda x: x['pos'])


# ⚠️ 状态词 ≠ 意图词。这是本文件最容易写错的地方之一。
#
# 「满料」「有满库存」「空库位」「空位」描述的是**库里现在的状态**，
# 不表达"要做什么"。把它们当类型证据，会把「A有满库存，B有空库位」
# 这种纯现状描述误判成上料或下料——用户根本没说要干什么。
#
# 另有易混复合词：「上下料规则」「上下料顺序」是业务名词，不是类型声明。
#
# 真正的类型证据只有三种（见 _detect_type / _infer_type_from_business）：
#   1. 结构标签「类型：上料」
#   2. 独立出现的类型词「上料」「下料」「空满交换」
#   3. 触发式表述：状态 + 要对它做的动作（如「空了要补货」「满了要搬走」）
#      —— 状态和对它的动作同时在，才构成意图

# 触发式表述：上料。空的那一端要补料。
_TRIGGER_UP = ('空了要补', '空库位要补', '空位要补', '没料要补', '缺料要补',
               '要补货到', '需要补货', '等料', '等着补', '补进去', '送进去',
               '要给.*补', '要上料', '需要上料')

# 触发式表述：下料。满的那一端要清走。
_TRIGGER_DOWN = ('满了要搬', '满了要清', '满了要下', '满料要搬', '满料要清',
                 '满库存要下', '要搬走', '要清走', '要运走', '要取走',
                 '需要下料', '要下料', '要腾位', '要腾出来')

_TRIGGER_SWAP = ('空满交换', '满换空', '空换满', '要换箱', '换箱')

# 状态词——只用于**已知类型后**判断谁是目的地、谁是来源，绝不能当类型证据。
# 规则来源：官方文档「上料根据空库位(终点)找库存(起点)；下料根据库存(起点)找空库位(终点)」
# 两种类型下「空的一端都是目的地、满的一端都是来源」，所以这一层可以通用。
_STATE_EMPTY = ('有空库位', '有空位', '空着', '空的', '空了', '空库位', '缺料', '没有货', '没料',
                # 【2026-12-06】信号句式：「收到 X 上料信号」= 材料要送进 X，X 是目的地。
                # 实测场景19/21：「收到正极切叠上机台1 的上料信号」原先判不出，
                # 兜底按出现顺序 -> 方向配反。
                '上料信号', '上料请求', '要求上料', '叫料', '要料')
_STATE_FULL = ('有满库存', '有满料', '满库库存', '满库存', '满了', '满料', '有货',
               # 信号句式：「收到 X 下料信号 / 回收信号」= 材料要从 X 取走，X 是来源。
               '下料信号', '下料请求', '要求下料', '回收信号')


def _infer_type_from_business(text):
    """从业务话推规则类型。返回 (ruleType|None, 证据, 是否需追问)。

    **只认触发式表述**：状态 + 对该状态要做的动作。
        「空了要补货」「满了要搬走」「要换箱」
    这类话里同时有"状态"和"意图动作"，意图是明确的。

    **不认纯状态描述**：
        「A有满库存，B有空库位」
    这只是陈述现状，没说要对它做什么。上料/下料都成立（区别在触发点），
    必须追问，不许猜。

    也不认：「上下料规则」「上下料顺序」这类业务名词里的字。
    """
    t = _normalize_text(text)

    swap = [w for w in _TRIGGER_SWAP if re.search(w, t)]
    up = [w for w in _TRIGGER_UP if re.search(w, t)]
    down = [w for w in _TRIGGER_DOWN if re.search(w, t)]

    if swap:
        return 2, '触发式表述:' + swap[0], False
    if up and down:
        # 两类触发同时出现，意图冲突，必须问清楚
        return None, '上料/下料触发同时出现:%s / %s' % (up[0], down[0]), True
    if up:
        return 0, '触发式表述:' + up[0], False
    if down:
        return 1, '触发式表述:' + down[0], False
    return None, None, False


def _area_names(x):
    """把单个 dict / 列表 / None 统一成可读名字串，给提示语用。"""
    if not x:
        return None
    if isinstance(x, dict):
        return x.get('name')
    return '、'.join(str(i.get('name') if isinstance(i, dict) else i) for i in x)


def _classify_area_roles(text, hits):
    """判断哪个库区是目的地、哪个是来源。返回 (dest_hit, src_hit)。

    **规则依据（不是猜）**：官方文档《LDS上下料规则+订单流程配置说明》
      - 上料：根据需上料的空库位（终点），寻找满足条件的库存（起点）
      - 下料：根据需下料的库存（起点），寻找满足条件的空库位（终点）
    两种类型下，**空的一端都是目的地，满的一端都是来源**，所以这一层可通用。

    注意：这里只定"谁是谁的两端"，**不决定规则类型**。
    类型（上料/下料/空满交换）取决于哪一端是触发点，必须由用户明确说明。

    判断不出就返回 (None, None)，交给上层追问。
    """
    t = _normalize_text(text)
    if not hits:
        return None, None

    # 相邻库区之间的文本才是这个库区的后缀。
    # 坑：「红色测试库区空的，从切叠…」里的"从"属于下一个库区的前缀，
    # 不能算作红色库区的线索，所以按下一个库区的位置截断。
    dest, src = [], []
    for i, h in enumerate(hits):
        p, ln = h['pos'], h['len']
        nxt = hits[i + 1]['pos'] if i + 1 < len(hits) else len(t)
        after = t[p + ln: min(nxt, p + ln + 12)]

        before = t[max(0, p - 4): p]

        is_empty = any(w in after for w in _STATE_EMPTY)
        is_full = any(w in after for w in _STATE_FULL)
        # 连接词：库区名紧前面的「从/由」表示它是来源；
        # 「搬到/送到/补到」表示它是目的地。
        # 窗口取 4 字是为了不漏「，从」「的从」，同时不会跨越到上一个库区
        # （上一个库区的 after 已按下一个库区位置截断，两者不重叠）。
        link_src = any(w in before for w in ('从', '由'))
        link_dest = any(w in before for w in ('搬到', '送到', '补到', '放进', '送往'))

        # 【2026-12-08】紧跟库区名的信号句式：「<库区>上料」= 该库区在叫料 -> 目的地；
        # 「<库区>下料 / 取货」= 该库区有料要出 -> 来源。
        # 实测「正极切叠上机台1上料，从正极切叠上缓存架1取货」原先一个都认不出，
        # 退回按出现顺序 -> 上料的匹配条件填成了缓存架，方向整个配反。
        # 用 startswith 不用 in：只认紧贴库区名的那个词，避免「上料规则」等无关词误命中。
        # 「A上料至B / A下料至B」：A 是发货方（来源），B 是收货方（目的地）。
        # 必须先判这个，再判裸信号词，否则「上料至」会被当成「A上料」（A 是目的地）判反。
        _GOTO = ('上料至', '下料至', '运至', '送至', '搬至', '移至', '送到', '搬到', '发往')
        go_out = any(after.startswith(w) for w in _GOTO)
        # 收货方：库区名紧前面是「至」。
        # 不能再放宽到「到」——「收**到** X 的回收信号」里的「到」不是方向词，
        # 实测会把信号方误判成目的地。
        is_target = before.endswith('至')

        sig_dest = any(after.startswith(w) for w in ('上料', '要料', '叫料', '需上料', '请求上料'))
        sig_src = any(after.startswith(w) for w in ('下料', '回收', '取货', '出货', '有料'))

        is_dest_side = (not go_out) and (is_empty or sig_dest)
        is_src_side = go_out or is_full or sig_src

        if (is_dest_side or link_dest or is_target) and not (is_src_side or link_src):
            dest.append(h)
        elif (is_src_side or link_src) and not (is_dest_side or link_dest or is_target):
            src.append(h)

    # 「X 空满交换」：紧跟它的库区是触发方。
    # 按 3.1「空满交换匹配=取货库区」+ 场景7 实例，触发方就是取货方
    # （把满桶从它那儿取走、换空桶回来），所以匹配条件填它。
    # 另一端不管是「从Y取」还是「放到Y」，一律当目的端。
    # 实测「机台空满交换，空筒从缓存区取」两端都会被判成来源，
    # 不分出触发方的话只能退回出现顺序。
    _trig = None
    for h in hits:
        p0, l0 = h['pos'], h['len']
        nx = hits[hits.index(h) + 1]['pos'] if hits.index(h) + 1 < len(hits) else len(t)
        if t[p0 + l0: min(nx, p0 + l0 + 12)].startswith('空满交换'):
            _trig = h
            break
    if _trig is not None:
        _rest = [h for h in hits if h is not _trig]
        if _rest:
            return _rest, [_trig]

    # 「机台8和机台9上料」：两个库区之间只有连接词时，它们属于同一端。
    if dest or src:
        _CONN = '和与及、跟'
        def _linked(i, j):
            gap = t[hits[i]['pos'] + hits[i]['len']: hits[j]['pos']].strip()
            return gap != '' and all(ch in _CONN or ch in '，, ' for ch in gap)
        def _expand(group):
            out = [(hits.index(x), x) for x in group]
            changed = True
            while changed:
                changed = False
                for k, x in list(out):
                    for k2 in (k - 1, k + 1):
                        if 0 <= k2 < len(hits) and k2 not in [o[0] for o in out] and _linked(min(k, k2), max(k, k2)):
                            out.append((k2, hits[k2])); changed = True
            return [x for _k, x in sorted(out)]
        dest = _expand(dest); src = _expand(src)

    # 只判出一端、另一端只剩唯一候选时，直接归到剩下那端。
    # 实测场景14：「机台下料至缓存架，下料目标为缓存架1-6」——
    # 反向匹配给的位置在「下料目标为」后面，前面没有「至」，
    # 目的地判不出来；此时按出现顺序兜底反而不可靠。
    if dest and not src:
        _rest = [h for h in hits if h not in dest]
        if len(_rest) == 1:
            src = _rest
    if src and not dest:
        _rest = [h for h in hits if h not in src]
        if len(_rest) == 1:
            dest = _rest

    if dest and src:
        return dest, src
    return None, None


def _resolve_areas_smart(client, text):
    """库区识别总入口：先反向匹配，再用正向切词补充。

    返回 (resolved, method)：
      resolved = [{'id','name','code'}]，按出现顺序
      method   = 'reverse' / 'split' / 'none'
    """
    rev = _match_areas_reverse(client, text)
    if len(rev) >= 2:
        return [{'id': x['id'], 'name': x['name'], 'code': x['code']} for x in rev], 'reverse'
    # 反向不够，退回原有切词
    return None, None


def _extract_area_names(client, text):
    """从文字里找出所有可能是库区名的片段。

    做法：先按常见分隔词切开，再对每段调 resolve_ref 试。
    只保留能解析成功的，且记录出现顺序。
    """
    import re as _re
    # 常见连接词，把它们当切分点
    # 切分词按长度从长到短匹配，避免「下料至」被「至」先切掉
    # 类型词本身也要当切分点，否则「X库区下料」会整段拿去查，必然查不到
    seps = ['下料至', '上料至', '交换至', '下料到', '上料到', '交换到', '先到', '再到', '再去', '然后到', '最后到',
            '满了再', '没有库位就', '没有空位就', '找不到就',
            '送到', '送至', '->', '→',
            '的规则', '的库区', '的货',
            '从', '到', '至', '去', '和', '、', '，', ',', '部分', '如果', '就',
            '空满交换', '下料', '上料', '下空', '上满', '送入', '补料', '取走', '拿出',
            # 行为描述词也要切开，否则「满了就自动下料」里的「自动」会被当库区名去搜
            '自动', '手动', '系统', '应该', '要', '需',
            # 动词也要切：否则「…缓存站台做空满交换」切完残留「做」字，库区名永远匹不上
            '做', '进行', '当成', '当作', '换成', '改成', '来做',
            '满了就', '满了则', '满了后', '满了',
            '空着就', '空了就', '空着', '空了',
            '下料搬走', '叫料进来', '送走', '补货',
            '帮我', '配一条', '配置', '规则',
            ' ', chr(0x3000), chr(9)]      # 空格也是重要切分点：用户常说「从 X 下料到 Y」
    seps.sort(key=len, reverse=True)
    parts = [text]
    for s in seps:
        nxt = []
        for p in parts:
            nxt.extend(p.split(s))
        parts = nxt
    # 词尾虚词清理：切完后常残留「的」「了」这类单字尾巴
    _TAIL = ('的', '了', '吗', '呢', '吧', '啊')
    cands = []
    for p in parts:
        p = _normalize_text(p)
        if not p or len(p) < 2:
            continue
        p = p.strip(PUNCT_STRIP)
        for _ in range(2):
            for suf in _TAIL:
                if p.endswith(suf) and len(p) > len(suf) + 1:
                    p = p[:-len(suf)].strip()
        if len(p) < 2:
            continue
        if p not in cands:
            cands.append(p)
    return cands


def _plan_tips(questions):
    """解析失败时给出下一步动作，避免模型去用 grep/bash 搜 LDS 数据。"""
    base = [
        "把草稿念给用户听，重点问 openQuestions 里的问题",
        "用户确认后，用 preview_create_rule 走正式预演",
        "draftRules 里的 areaName 是给人看的，提交时按 areaId 或名称再解析",
    ]
    if not questions:
        return base
    return [
        "库区名对不上时，用 resolve_ref(refType=area, keyword=...) 查准确名称和编码",
        "不要用 grep / bash / 文件搜索去找 LDS 库区——LDS 数据不在文件系统里",
        "也可以让用户直接给库区编码（比名称稳，例如 ZJGF1-SKXMZT / GFXHCQ）",
        "补齐后重新调本工具；不要把描述里已经对的部分改掉",
    ] + base

def _impl_lds_plan_updown_rule(client, description):
    """把实施的人话描述变成一份配置草稿。只读，绝不写数据。

    输出：理解结果 + 推导出的配置 + 必须确认的问题。
    确认后由调用方走 preview_create_rule。
    """
    if not description or not str(description).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='请用一句话描述你要配的规则，例如「1F卸货平台下料至1F平库」',
                          suggestions=['可以说：A库区下料至B库区',
                                       '也可以说：A先到B，B满了再去C'])

    text = _normalize_text(description)
    warnings = []
    questions = []

    # ---- 1) 识别类型（标签 -> 词表 -> 业务推断）----
    rtype, tkw = _detect_type(text)
    _type_conflict = False
    if rtype is None:
        rtype, tkw, _type_conflict = _infer_type_from_business(text)
    if rtype is None:
        questions.append(
            '这条规则是「上料」「下料」还是「空满交换」？'
            '（上料=把货送进库区；下料=把货从库区取走；空满交换=满箱换空箱）')
    else:
        warnings.append('从「%s」判断类型为「%s」。' % (
            tkw, RULE_TYPE_NAME.get(rtype, str(rtype))))

    # ---- 2) 解析库区（反向匹配优先，不够再退回切词）----
    _rev_areas, _rev_method = _resolve_areas_smart(client, text)
    raw_parts = _extract_area_names(client, text)
    resolved = []
    unresolved = []
    for p in raw_parts:
        rr = _impl_lds_resolve_ref(client, 'area', p).to_dict()
        if rr.get('ok'):
            o = rr['data']['resolved']
            if not any(x['id'] == o['id'] for x in resolved):
                resolved.append({'query': p, 'id': o.get('id'),
                                 'name': o.get('name'), 'code': o.get('code')})
        else:
            code = rr.get('error_code')
            if code in ('TOO_MANY_CANDIDATES', 'AMBIGUOUS_NAME'):
                cands = (rr.get('data') or {}).get('candidates') or []
                if cands:
                    unresolved.append({'query': p, 'reason': '匹配到多个库区',
                                       'candidates': cands[:8]})
                else:
                    unresolved.append({'query': p,
                                       'reason': rr.get('message_for_user') or '匹配到多个库区'})
            elif code == 'REF_NOT_FOUND':
                # 不报错，可能只是句子里的普通词
                pass
            else:
                unresolved.append({'query': p, 'reason': rr.get('message_for_user')})

    # 反向匹配优先：库区名是有限集合，拿全表去原文里找比切词稳得多。
    # 实测：一段业务话切出来的片段都粘着后缀（「投料区有空库位」），必然查不到；
    # 反向匹配能直接认出「投料区」，且命中位置就是先后顺序。
    if _rev_areas and len(_rev_areas) >= 2:
        # 反向匹配已经拿到足够数量时，直接采用，不与切词结果混合。
        # 实测：切词会把「一楼测试点到点搬运」这种误识别混进来（它是真实库区名，
        # 但原文里只有「测试」二字命中，属于噪声）。
        _old_names = [x.get('name') for x in resolved]
        _rev_names = [x.get('name') for x in _rev_areas]
        if _old_names != _rev_names:
            resolved = list(_rev_areas)
            warnings.append('库区识别方式：反向匹配（用库区表在原文里找），命中 %d 个：%s'
                            % (len(resolved), '、'.join(str(x.get('name') or '') for x in resolved)))
            if _old_names:
                warnings.append('切词法认出的是 %s，已丢弃不用'
                                % '、'.join(str(n) for n in _old_names))
    # 残片过滤：若某个未解析片段是已解析库区名的子串，
    # 说明它只是被切分词劈开的残片（如「…机台1上满…」被「上满」劈开），
    # 不应当成歧义去打扰用户。
    if resolved:
        _rnames = [x.get('name') or '' for x in resolved]
        unresolved = [u for u in unresolved
                      if not any((u.get('query') or '') in nm and (u.get('query') or '') != nm
                                 for nm in _rnames)]

    # ---- 2.5) 结构标签与类型语义（2026-11-30 新增）----
    # 为什么：实测「匹配条件：投料区」「上下料顺序：原材料区」这类标签
    # 之前会被整段拿去查库区，必然查不到，导致语义最明确的那几行反而失效；
    # 同时起终点只按"出现顺序"填，不按规则类型的语义方向，方向会颠倒。
    hints = _parse_structured_hints(client, text)
    _ct_status = _detect_container_status(text)

    _start_area = hints.get('start')
    _end_area = hints.get('end')
    _match_area = hints.get('match') or []
    _seq_area = hints.get('sequence') or []

    # 用户没写起点/终点标签时，先按业务线索判角色，判不出再退回出现顺序。
    # _dest/_src 必须先初始化：下面用 roles_confident=bool(_dest and _src)，
    # 走不到这个分支时它们就是未定义（实测会 NameError）。
    _dest = _src = None
    if not _start_area and not _end_area and len(resolved) >= 2:
        _hits = _match_areas_reverse(client, text)
        _dest, _src = _classify_area_roles(text, _hits)
        if _dest and _src:
            # 能分出目的地和来源：起点=来源，终点=目的地（与出现顺序无关）。
            # 两端都可能是多个（「机台8和机台9上料」），统一存成列表。
            _start_area = [{'id': x['id'], 'name': x['name'], 'code': x.get('code')} for x in _src]
            _end_area = [{'id': x['id'], 'name': x['name'], 'code': x.get('code')} for x in _dest]
            warnings.append('按业务线索判定：目的地=%s，来源=%s'
                            % ('、'.join(x['name'] for x in _dest),
                               '、'.join(x['name'] for x in _src)))
        else:
            _start_area = {'id': resolved[0]['id'], 'name': resolved[0]['name'],
                           'code': resolved[0].get('code')}
            _end_area = {'id': resolved[1]['id'], 'name': resolved[1]['name'],
                         'code': resolved[1].get('code')}
            warnings.append('未能从描述判断哪端是目的地，暂按出现顺序：%s -> %s'
                            % (resolved[0]['name'], resolved[1]['name']))

    try:
        _match_areas, _seq_areas, _dir_note = _map_endpoints_by_type(
            rtype, _start_area, _end_area, _match_area, _seq_area,
            roles_confident=bool(_dest and _src))
    except _LabelTypeConflict as _e:
        return ToolResult(False, error_code='LABEL_CONTRADICTS_TYPE',
                          message_for_user=_e.message,
                          data={'ruleType': rtype,
                                'ruleTypeName': RULE_TYPE_NAME.get(rtype),
                                'matchLabel': _match_area,
                                'seqLabel': _seq_area,
                                'startArea': _area_names(_start_area),
                                'endArea': _area_names(_end_area)},
                          suggestions=[
                              '先确认规则类型对不对（上料 / 下料 / 空满交换）',
                              '再看「上下料规则」那一行的匹配条件和上下料顺序，按那一行填，不要从订单流程的起点/终点反推',
                              '订单流程的「起点库区」只有下料/空满交换才等于匹配条件，上料正好相反',
                          ])

    if _dir_note:
        warnings.append('起终点判定：%s' % _dir_note)
    if _ct_status is not None:
        warnings.append('从文本识别到容器状态=%s（0空/1满），将写入命中顺序。'
                        % _ct_status)
    # 需求没写容器状态时：上料/空满交换按默认「占用(1)」，下料不填。
    # 依据：需求里上料/空满交换共 10 处全部显式写了值，其中 2 处是「空闲」
    # （送空筒、换空桶），所以默认只是兜底，必须标出来源并提示复核。
    _ct_from = 'input' if _ct_status is not None else None
    if _ct_status is None and rtype in (0, 2):
        _ct_status = 1
        _ct_from = 'default'
        warnings.append('需求没写容器状态，已按默认填「占用(1)」。'
                        '若这条是送空筒或换空桶，应改为「空闲(0)」——'
                        '默认值不代表需求，请复核。')
    elif _ct_status == 0 and rtype in (0, 2):
        warnings.append('容器状态=空闲(0)，与多数情况（占用）相反。'
                        '若这是回空段（送空筒、换空桶）属正常，否则请复核需求。')

    # 只有按类型/标签都定不下方向时，才提问（不猜）
    if rtype is not None and (_match_areas is None or _seq_areas is None):
        _need = '目的库区（货要送到哪）' if rtype == 0 else '取货库区（货从哪里来）'
        questions.append(
            '这是「%s」规则。按系统语义，匹配条件要填%s。'
            '你说的这几个库区里，哪个是%s？'
            % ({0: '上料', 1: '下料', 2: '空满交换'}.get(rtype, '未知'), _need, _need))

    # 只在"标签没定出方向"且"库区不足两个"时才问。
    # 标签已明确时，resolved 少是切分词没切到，不影响草稿正确性。
    if len(resolved) < 2 and not (_match_areas and _seq_areas):
        questions.append(
            '我只认出了 %d 个库区（%s）。请明确「从哪里、到哪里」，'
            '库区名要和 LDS 里显示的一致。'
            % (len(resolved), '、'.join(x['name'] for x in resolved) or '无'))

    for u in unresolved:
        if u['reason'] == '匹配到多个库区':
            names = '、'.join('%s(%s)' % (c.get('name'), c.get('code'))
                             for c in u.get('candidates', [])[:5])
            questions.append('「%s」匹配到多个库区：%s。是哪一个？'
                             % (u['query'], names))

    # ---- 3) 识别场景 ----
    scenes = _detect_scene(text)
    scene = 'simple'
    if 'fallback' in scenes:
        scene = 'fallback'
    elif 'split_by_material' in scenes:
        scene = 'split_by_material'
    elif 'split_by_status' in scenes:
        scene = 'split_by_status'
    elif 'partial_location' in scenes:
        scene = 'partial_location'
    elif 'with_flow' in scenes:
        scene = 'with_flow'

    # ---- 3.5) 生成规则名称与编码 ----
    # 为什么在这里生成：早先只出结构不出名称编码，模型只能自己编，
    # 编不出来就传空 -> 批量预演第一次必然因「ruleCode 不能为空」整批失败，
    # 白烧一轮约 18K token 的上下文。实测 2026-11-20 复现过。
    #
    # 硬约束（不能超，超了后端报错）：
    #   rule_code VARCHAR(32)
    #   rule_name VARCHAR(64)
    def _mk_names(type_name, rs):
        """按 LDS 现有习惯生成 ruleName / ruleCode。rs = 已解析的库区列表。"""
        def _short(a):
            # 优先用库区编码；没有编码就用名称前 8 字
            cd = (a.get('code') or '').strip()
            if cd:
                return cd
            nm = (a.get('name') or '').strip()
            return nm[:8] if nm else 'AREA'

        parts = [_short(a) for a in rs]
        # 动作词：上料 SL / 下料 XL，与既有编码习惯一致
        act = {'上料': 'SL', '下料': 'XL', '空满交换': 'KM'}.get(type_name, 'XL')
        code_core = '-'.join(parts[:2])
        code = ('%s-%s' % (code_core, act))[:32]
        name_core = '至'.join((a.get('name') or '') for a in rs[:3])
        if len(rs) > 3:
            name_core += '等%d处' % len(rs)
        name = ('%s%s规则' % (type_name, name_core))[:64]
        return name, code

    _type_cn = {0: '上料', 1: '下料', 2: '空满交换'}.get(rtype, '下料')

    # 名称/编码按 LDS 现有习惯拼，不是按库区出现顺序。
    # 实测 bug（2026-11-30，规则 912）：上料规则写成「上机台至拆包间」，
    # 实际流向是「拆包间至上机台」，名字正好反了。原因就是直接拿 resolved
    # （出现顺序=匹配条件、命中顺序）去拼，没按类型换向。
    # LDS 现网习惯（对照 Excel 场景5/7 和现网 910/911）：
    #   上料            -> 顺序至匹配（起点至终点）
    #   下料 / 空满交换  -> 匹配至顺序
    if _match_areas and _seq_areas:
        if rtype == 0:
            _name_areas = list(_seq_areas) + list(_match_areas)
        else:
            _name_areas = list(_match_areas) + list(_seq_areas)
    else:
        _name_areas = list(resolved)
    _auto_name, _auto_code = (_mk_names(_type_cn, _name_areas)
                              if len(_name_areas) >= 2 else (None, None))

    # ---- 4) 组装草稿 ----
    draft_rules = []
    def _mk_seq(a, idx):
        """组装一条命中顺序。

        容器状态来自需求原文（_statusFrom='input'）或类型默认值（'default'）。
        下划线开头的键是内部元数据，发接口前会被剔除，不是 LDS 字段。
        """
        item = {'areaId': a['id'], 'areaName': a.get('name'),
                'ruleSequence': idx, 'isPreOccupyLocation': 1}
        if _ct_status is not None:
            item['containerStatus'] = _ct_status
            item['_statusFrom'] = _ct_from or 'input'
        return item

    def _mk_match(a):
        return {'areaId': a['id'], 'areaName': a.get('name'), 'isNg': 0}

    # 只有语义方向和残片都齐了才出草稿，否则交给 questions
    if scene == 'simple' and _match_areas and _seq_areas:
        draft_rules.append({
            'ruleType': rtype,
            'ruleName': _auto_name,
            'ruleCode': _auto_code,
            'matchConditions': [_mk_match(a) for a in _match_areas],
            'sequences': [_mk_seq(a, i + 1) for i, a in enumerate(_seq_areas)],
            'directionBasis': _dir_note,
        })
    elif scene == 'fallback' and len(resolved) >= 3:
        seqs = [_mk_seq(a, i) for i, a in enumerate(resolved[1:], 1)]
        draft_rules.append({
            'ruleType': rtype,
            'ruleName': _auto_name,
            'ruleCode': _auto_code,
            'matchConditions': [{'areaId': resolved[0]['id'],
                                 'areaName': resolved[0]['name'], 'isNg': 0}],
            'sequences': seqs,
        })
    elif scene == 'fallback' and len(resolved) == 2:
        questions.append('你提到了「满了再去」，但只认出 2 个库区。'
                         '备选库区（第 2 个去处）叫什么？')
    elif scene in ('split_by_material', 'split_by_status'):
        questions.append(
            '「按%s分流」需要为每个分流配一条规则，请分别说明：'
            '第一组是什么条件、去哪个库区；第二组是什么条件、去哪个库区。'
            % ('物料' if scene == 'split_by_material' else '容器状态'))
    elif scene == 'partial_location':
        questions.append('要指定 B 库区的哪几个库位？请给库位编码。')
    elif scene == 'with_flow':
        questions.append('要走哪个订单流程？请给流程名称或 ID。')

    # ---- 5) 查起点库存（关键：让实施看到真实情况）----
    stock_info = None
    if resolved:
        # MCP 懒加载下 tools_updown 可能还没就绪，直接 import 会失败。改成运行时查找。
        import sys as _sys
        _tu = _sys.modules.get(chr(116)+chr(111)+chr(111)+chr(108)+chr(115)+chr(95)+chr(117)+chr(112)+chr(100)+chr(111)+chr(119)+chr(110))
        _get_stock = getattr(_tu, chr(95)+chr(105)+chr(109)+chr(112)+chr(108)+chr(95)+chr(108)+chr(100)+chr(115)+chr(95)+chr(103)+chr(101)+chr(116)+chr(95)+chr(97)+chr(114)+chr(101)+chr(97)+chr(95)+chr(115)+chr(116)+chr(111)+chr(99)+chr(107), None) if _tu else None
        if _get_stock is None:
            try:
                import tools_updown as _tu2
                _get_stock = getattr(_tu2, chr(95)+chr(105)+chr(109)+chr(112)+chr(108)+chr(95)+chr(108)+chr(100)+chr(115)+chr(95)+chr(103)+chr(101)+chr(116)+chr(95)+chr(97)+chr(114)+chr(101)+chr(97)+chr(95)+chr(115)+chr(116)+chr(111)+chr(99)+chr(107), None)
            except Exception:
                _get_stock = None
        if _get_stock is None:
            sr = {chr(111)+chr(107): False, chr(109)+chr(101)+chr(115)+chr(115)+chr(97)+chr(103)+chr(101)+chr(95)+chr(102)+chr(111)+chr(114)+chr(95)+chr(117)+chr(115)+chr(101)+chr(114): chr(0x5E93)+chr(0x5B58)+chr(0x6A21)+chr(0x5757)+chr(0x672A)+chr(0x5C31)+chr(0x7EEA)}
        else:
            try:
                sr = _get_stock(client, area=resolved[0][chr(110)+chr(97)+chr(109)+chr(101)]).to_dict()
            except Exception as _e:
                sr = {chr(111)+chr(107): False, chr(109)+chr(101)+chr(115)+chr(115)+chr(97)+chr(103)+chr(101)+chr(95)+chr(102)+chr(111)+chr(114)+chr(95)+chr(117)+chr(115)+chr(101)+chr(114): str(_e)[:120]}
        if sr.get('ok'):
            sd = sr.get('data') or {}
            stock_info = {
                'total': sd.get('total'),
                'matchable': sd.get('matchable'),
                'blocked': sd.get('blocked'),
                'containers': [{'name': x['containerTypeName'], 'count': x['count'],
                                'materials': x.get('materialNames') or []}
                               for x in (sd.get('byContainer') or [])],
            }
            if sd.get('matchable') == 0 and sd.get('total'):
                warnings.append(
                    '起点库区「%s」现有 %d 条库存，但一条都不能被匹配（全被占用或锁定）。'
                    '这条规则配了也不会动。' % (resolved[0]['name'], sd.get('total')))
            elif sd.get('containers') and len(sd['containers']) > 1:
                names = '、'.join('%s×%d' % (c['name'], c['count'])
                                  for c in sd['containers'][:5])
                questions.append(
                    '起点库区「%s」的可匹配库存有 %d 种容器：%s。'
                    '这条规则是全都管，还是只某一种？'
                    % (resolved[0]['name'], len(sd['containers']), names))
        else:
            warnings.append('查起点库存失败，无法确认实际有什么货：%s'
                            % sr.get('message_for_user'))

    # ---- 6) 查同库区已有规则 ----
    # 走缓存索引：全库只扫一次，同批 N 条规则复用，不再每条重扫一遍。
    existing = []
    if resolved:
        existing = _find_rules_by_area(client, resolved[0]['id'])
    if existing:
        same_type = [x for x in existing if x['ruleType'] == rtype]
        if same_type:
            questions.append(
                '起点库区「%s」已经有 %d 条同类型规则：%s。新规则和它们会不会冲突？'
                % (resolved[0]['name'], len(same_type),
                   '、'.join('%s(%s)' % (x['name'], x['code']) for x in same_type[:3])))

    # ---- 6.5) 库位控制信息建议 ----
    # 规则配得再对，控制信息没开，库位永远不会自动动。
    control_suggestion = _control_hint(client, description, resolved)
    if control_suggestion.get('conflicts'):
        for _c in control_suggestion['conflicts']:
            warnings.append('库位控制信息冲突：' + str(_c.get('message') or ''))
    # ---- 7) 组装人话方案 ----
    L = []
    L.append('我理解你要配的是：')
    L.append('')
    L.append('【类型】' + (RULE_TYPE_NAME.get(rtype, '未识别') if rtype is not None else '未识别'))
    if resolved:
        L.append('【起点】' + resolved[0]['name'])
        if stock_info:
            L.append('   └ 现有库存 %d 条，可匹配 %d 条' % (
                stock_info['total'], stock_info['matchable']))
            for c in stock_info['containers'][:5]:
                mats = ('，物料 ' + '/'.join(c['materials'])) if c['materials'] else ''
                L.append('     · %s ×%d%s' % (c['name'], c['count'], mats))
        if len(resolved) > 1:
            L.append('【去向】' + ' → '.join(
                ('%d.%s' % (i, x['name'])) for i, x in enumerate(resolved[1:], 1)))
        if scene != 'simple':
            L.append('【场景】' + {
                'fallback': '顺序回退（前一个找不到空位自动去下一个）',
                'split_by_material': '按物料分流（需要多条规则）',
                'split_by_status': '按容器状态分流（需要多条规则）',
                'partial_location': '指定部分库位',
                'with_flow': '指定订单流程',
            }.get(scene, scene))
    L.append('【新建】%d 条规则' % len(draft_rules))
    L.append('【优先级】1（系统默认）')
    _pa = control_suggestion.get('perArea') or []
    if _pa:
        L.append('【库位控制信息】（只是建议，不影响规则本身）')
        _ROLE_CN = {'start': '起点', 'end': '终点'}
        for _it in _pa:
            if _it['fields']:
                L.append('   %s %s：%s' % (
                    _ROLE_CN.get(_it['role'], _it['role']), _it['area'],
                    '/'.join(x['label'] for x in _it['fields'])))
            else:
                L.append('   %s %s：未判断出' % (
                    _ROLE_CN.get(_it['role'], _it['role']), _it['area']))
            if _it.get('disabledCount'):
                L.append('     ⚠ %d 个库位禁用，勾了也不执行'
                         % _it['disabledCount'])
            for _n in (_it.get('notes') or [])[:2]:
                L.append('     · ' + str(_n)[:70])
        _ne = [x['label'] for x in (control_suggestion.get('fields') or [])
               if not x.get('effective', True)]
        if _ne:
            L.append('   └ 注意：' + '/'.join(_ne) + ' 当前版本没有业务逻辑读它')
    if draft_rules:
        L.append('')
        L.append('草稿明细（供核对，还不是最终配置）：')
        for i, dr in enumerate(draft_rules, 1):
            L.append('  规则%d：' % i)
            for mc in dr['matchConditions']:
                L.append('    匹配条件：%s（isNg=0）' % mc['areaName'])
            for sq in dr['sequences']:
                L.append('    命中顺序 %d：%s（预占库位）' % (sq['ruleSequence'], sq['areaName']))

    msg = chr(10).join(L)

    if questions:
        msg += chr(10) + chr(10) + '需要你确认 %d 点：' % len(questions)
        for i, q in enumerate(questions, 1):
            msg += chr(10) + '  %d. %s' % (i, q)
    else:
        msg += chr(10) + chr(10) + '信息齐了，可以直接预演。'

    msg += chr(10) + chr(10) + '确认后我再走预演（preview_create_rule），不会直接建。'

    return ToolResult(True,
                      data={
                          'understood': {'type': rtype,
                                         'typeName': RULE_TYPE_NAME.get(rtype),
                                         'resolvedAreas': resolved,
                                         'scene': scene},
                          'stock': stock_info,
                          'existingRules': existing,
                          'draftRules': draft_rules,
                          'controlSuggestion': control_suggestion,
                          'openQuestions': questions,
                          'readyToPreview': (not questions and bool(draft_rules)),
                      },
                      message_for_user=msg,
                      warnings=warnings,
                      suggestions=_plan_tips(questions))


def lds_plan_updown_rule(client, *a, **k):
    return _safe(lambda: _impl_lds_plan_updown_rule(client, *a, **k))

# ============ U14 · 批量建规则（预演）============
#
# 设计要点：
#   1. 每条规则单独校验，不通过的那条标红，其余照常生成 payload
#   2. 只回过一条不通过，整批 canApply=false（用户可显式 skipInvalid=True 只建能建的）
#   3. token 一次性、10 分钟过期，与单条一致
#   4. 上限 10 条，超过直接拒绝（一次预演要查 5 类依赖 N 遍，太多会超时）

_BATCH_LIMIT = 10


def _impl_lds_preview_create_rules_batch(client, rules, skip_invalid=False,
                                         force=False):
    """批量预演建规则。只读，绝不写入。

    Args:
        rules: 规则列表，每项是一个 dict，字段与 preview_create_rule 相同：
               {ruleType, ruleName, ruleCode, matchConditions, sequences, rulePriority}
        skip_invalid: 默认 False —— 只要有任一条不通过就整批 canApply=false；
                      设 True 则只把可通过的那些纳入执行计划。
        force: 跳过重名/重码预检（不推荐）
    """
    if not rules or not isinstance(rules, list):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='rules 必须是一个非空列表');
    if len(rules) > _BATCH_LIMIT:
        return ToolResult(False, error_code='BATCH_TOO_LARGE',
                          message_for_user='一次最多 %d 条，你给了 %d 条。请拆成多批。'
                                            % (_BATCH_LIMIT, len(rules)),
                          suggestions=['按优先级或按物料分批',
                                       '先配最急的几条，其余的下一批再配'])

    # 先检查批次内重名/重码（自己和自己撞）
    seen_code, seen_name = {}, {}
    dup_in_batch = []
    for i, r in enumerate(rules, 1):
        c = str(r.get('ruleCode') or '').strip()
        n = str(r.get('ruleName') or '').strip()
        if c and c in seen_code:
            dup_in_batch.append('第 %d 条与第 %d 条编码重复：%s' % (i, seen_code[c], c))
        if n and n in seen_name:
            dup_in_batch.append('第 %d 条与第 %d 条名称重复：%s' % (i, seen_name[n], n))
        if c:
            seen_code[c] = i
        if n:
            seen_name[n] = i
    if dup_in_batch:
        return ToolResult(False, error_code='DUPLICATE_IN_BATCH',
                          message_for_user='这批规则自己内部就撞了：' + '；'.join(dup_in_batch),
                          suggestions=['改掉重复的编码或名称再来']);

    ok_items, bad_items = [], []
    all_warnings = []

    for i, r in enumerate(rules, 1):
        one = {'index': i, 'ruleName': str(r.get('ruleName') or '').strip(),
               'ruleCode': str(r.get('ruleCode') or '').strip()}
        rt = r.get('ruleType')
        nm = one['ruleName']
        cd = one['ruleCode']

        # ---- 必填 ----
        errs = []
        if rt is None or int(rt) not in (0, 1, 2):
            errs.append('ruleType 必须是 0(上料)/1(下料)/2(空满交换)')
        if not nm:
            errs.append('ruleName 不能为空')
        if not cd:
            errs.append('ruleCode 不能为空')
        if errs:
            one['ok'] = False
            one['reason'] = '；'.join(errs)
            bad_items.append(one)
            continue

        # ---- 重名/重码（走单条的同一套逻辑）----
        if not force:
            dup = None
            st, js = client._raw('/storage/ruleManage/page',
                                 {'pageNo': 1, 'pageSize': 500, 'ruleCode': cd}, 'POST')
            if _ok(js):
                recs = ((js.get('data') or {}).get('records') or [])
                h = [x for x in recs if str(x.get('ruleCode') or '') == cd]
                if h:
                    dup = '编码「%s」已被占用（id=%s）' % (cd, h[0].get('id'))
            if dup is None:
                st, js = client._raw('/storage/ruleManage/page',
                                     {'pageNo': 1, 'pageSize': 500, 'ruleName': nm}, 'POST')
                if _ok(js):
                    recs = ((js.get('data') or {}).get('records') or [])
                    h = [x for x in recs if str(x.get('ruleName') or '') == nm]
                    if h:
                        dup = '名称「%s」已被占用（id=%s）' % (nm, h[0].get('id'))
            if dup:
                one['ok'] = False
                one['reason'] = dup
                bad_items.append(one)
                continue

        # ---- 复用单条的完整校验：直接调 preview 的实现，拿 payload ----
        sub = _impl_lds_preview_create_rule(
            client, int(rt), nm, cd,
            match_conditions=r.get('matchConditions'),
            sequences=r.get('sequences'),
            rule_priority=r.get('rulePriority', 1))
        sd = sub.to_dict()
        if not sd.get('ok'):
            one['ok'] = False
            one['reason'] = str(sd.get('message_for_user') or '')[:200]
            bad_items.append(one)
            continue

        # 单条预演已经把 payload 塞进 _PREVIEW_CACHE 了，这里捞出来再删掉，
        # 避免留下一个能单独执行的孤儿 token
        sub_token = (sd.get('data') or {}).get('confirmToken')
        sub_payload = None
        if sub_token:
            ent = _PREVIEW_CACHE.pop(sub_token, None)
            if ent:
                sub_payload = ent['payload']
        if not sub_payload:
            one['ok'] = False
            one['reason'] = '内部错误：预演结果未生成 payload'
            bad_items.append(one)
            continue

        one['ok'] = True
        one['warnings'] = sd.get('warnings') or []
        one['counts'] = (sd.get('data') or {}).get('counts') or {}
        one['_payload'] = sub_payload
        ok_items.append(one)
        all_warnings.extend(['第 %d 条：%s' % (i, w) for w in (sd.get('warnings') or [])])

    # ---- 决定能不能执行 ----
    if bad_items and not skip_invalid:
        return ToolResult(
            False, error_code='BATCH_HAS_INVALID',
            data={'total': len(rules), 'readyCount': len(ok_items),
                  'blockedCount': len(bad_items),
                  'rules': [{'index': x['index'], 'ruleName': x['ruleName'],
                             'ok': x.get('ok'), 'reason': x.get('reason'),
                             'warnings': x.get('warnings')}
                            for x in (ok_items + bad_items)],
                  'canApply': False},
            message_for_user=('这批 %d 条里有 %d 条不能建：'
                              % (len(rules), len(bad_items))
                              + '；'.join('第 %d 条 %s' % (x['index'], x.get('reason') or '')
                                          for x in bad_items)
                              + '。要么改完再来，要么让我只建能建的那 %d 条。' % len(ok_items)),
            suggestions=['改掉报错的那几条，重新批量预演',
                         '或者明确说「只建能建的」，把 skipInvalid 设为 True'])

    if not ok_items:
        return ToolResult(False, error_code='BATCH_ALL_INVALID',
                          message_for_user='这 %d 条一条都不满足条件，没有可建的。' % len(rules),
                          data={'total': len(rules), 'rules': bad_items, 'canApply': False})

    # ---- 生成批量 token ----
    batch_payload = {'action': 'create_rules_batch',
                     'rules': [x['_payload'] for x in ok_items]}
    _clean_cache()
    token = _make_token(batch_payload)
    _PREVIEW_CACHE[token] = {'payload': batch_payload,
                             'expire_at': time.time() + _PREVIEW_TTL}

    msg = ('批量预演通过：共 %d 条，可建 %d 条' % (len(rules), len(ok_items)))
    if bad_items:
        msg += '，跳过 %d 条不满足条件的' % len(bad_items)
    msg += '。全部以停用状态创建。确认执行吗？'
    # 界面耗时与条数强相关：plan_updown_rule 是逐条调的，每调一次都要重传全部上下文
    n_total = len(rules)
    if n_total >= 4:
        est = int(round(n_total * 1.2))
        msg += (chr(10) + chr(10) + '⚠️ 提醒：这批 %d 条，在界面上大约要 %d~%d 分钟。' % (n_total, est, est + 3)
                + chr(10) + '   条数越多越慢（每条都要重新走一遍草稿和校验）。')
        if n_total >= 6:
            msg += (chr(10) + '   超过 6 条时，拆成每批 2~3 条反而更快——'
                    + chr(10) + '   建议改成拆批，除非你就是想一次说完。')
        else:
            msg += chr(10) + '   如果赶时间，建议拆成每批 2~3 条跑。'

    return ToolResult(True,
                      data={'total': len(rules),
                            'readyCount': len(ok_items),
                            'blockedCount': len(bad_items),
                            'canApply': True,
                            'rules': [{'index': x['index'], 'ruleName': x['ruleName'],
                                       'ruleCode': x['ruleCode'], 'ok': x.get('ok'),
                                       'reason': x.get('reason'),
                                       'warnings': x.get('warnings'),
                                       'counts': x.get('counts')}
                                      for x in (ok_items + bad_items)],
                            'batchToken': token,
                            **_PREVIEW_EXPIRY_FIELDS(_PREVIEW_TTL)},
                      message_for_user=msg,
                      warnings=all_warnings,
                      suggestions=['用户明确回复 执行 / 可以 后，调 apply_create_rules_batch(batchToken)',
                                   '用户回复「嗯」「哦」不算确认'])


def lds_preview_create_rules_batch(client, *a, **k):
    return _safe(lambda: _impl_lds_preview_create_rules_batch(client, *a, **k))


# ============ U15 · 批量建规则（执行）============
#
# 回滚颗粒度：单条规则级别。
#   - 某一条内部失败（主表建了但子表没建完）→ 只回滚这一条
#   - 其他条不受影响，继续执行
# 这与单条 apply_create_rule 的补偿逻辑一致，只是把「整批」换成「逐条」。


def _auto_renew_hint(dead):
    """把「token 过期」说清楚：什么时候发的、超时多久、该怎么办。

    看 lds_client.describe_expired —— 那边负责措辞，这里只做转发，
    避免两处文案不一致。
    """
    if not dead:
        return '（这个 batchToken 从未生成过。请先调用 preview_create_rules_batch。）'
    try:
        from lds_client import describe_expired
        return describe_expired(dead)
    except Exception:
        return ('\n（这个 token 已超过 %d 秒有效期。'
                '立刻重新预演拿新 token，拿到后马上执行，不要拿旧 token 重试。）'
                % _PREVIEW_TTL)


def _do_apply_create_rules_batch(client, payload):
    """执行主体：给定已定稿的 payload，逐条建规则。

    从 _impl_lds_apply_create_rules_batch 里抽出来的，不含 token 处理，
    这样「正常 apply」和「过期后自动续期」能共用同一段执行逻辑，
    不必维护两份。
    """
    _invalidate_area_rule_index()
    rule_payloads = payload.get('rules') or []
    results = []
    n_ok = 0
    n_fail = 0

    for idx, rp in enumerate(rule_payloads, 1):
        one = {'index': idx, 'ruleName': rp.get('ruleName'),
               'ruleCode': rp.get('ruleCode'), 'ok': False,
               'ruleId': None, 'rolledBack': False, 'error': None}
        created = {'ruleId': None}
        err = None

        # ---- 第 1 步：主表 ----
        try:
            body = {
                'ruleCode': rp['ruleCode'],
                'ruleName': rp['ruleName'],
                'ruleType': rp['ruleType'],
                'rulePriority': rp.get('rulePriority', 1),
                'lockEnable': 0,
            }
            st, js = client._raw('/storage/ruleManage/add', body, 'POST')
            if not _ok(js):
                err = '创建主表被后端拒绝：%s（多半是 ruleCode 或 ruleName 重复）' % (_msg(js) or '后端未返回原因')
            else:
                st2, js2 = client._raw('/storage/ruleManage/page',
                                       {'pageNo': 1, 'pageSize': 50,
                                        'ruleCode': rp['ruleCode']}, 'POST')
                recs = ((js2.get('data') or {}).get('records') or []) if _ok(js2) else []
                hit = [x for x in recs if str(x.get('ruleCode')) == rp['ruleCode']]
                if not hit:
                    err = '规则已提交但回查不到 id，状态未知'
                else:
                    created['ruleId'] = hit[0]['id']
                    one['ruleId'] = created['ruleId']
        except Exception as e:
            err = '创建主表出错：%s' % e

        # ---- 第 2 步：匹配条件 ----
        if err is None:
            for j, m in enumerate(rp.get('matchConditions') or [], 1):
                try:
                    body = dict(m)
                    body['ruleId'] = created['ruleId']
                    body['type'] = 0
                    st, js = client._raw('/storage/ruleMatch/add', body, 'POST')
                    if not _ok(js):
                        err = '第 %d 条匹配条件被后端拒绝：%s（检查 areaId/containerTypeId/materialId 是否真实存在）' % (j, _msg(js) or '后端未返回原因')
                        break
                except Exception as e:
                    err = '第 %d 条匹配条件出错：%s' % (j, e)
                    break

        # ---- 第 3 步：命中顺序 ----
        if err is None:
            for j, sq in enumerate(rp.get('sequences') or [], 1):
                try:
                    body = {k: v for k, v in sq.items() if not k.startswith('_')}
                    body['ruleId'] = created['ruleId']
                    body['type'] = 1
                    st, js = client._raw('/storage/ruleMatch/add', body, 'POST')
                    if not _ok(js):
                        err = '第 %d 条命中顺序被后端拒绝：%s（检查 areaId/locationId 是否真实存在）' % (j, _msg(js) or '后端未返回原因')
                        break
                except Exception as e:
                    err = '第 %d 条命中顺序出错：%s' % (j, e)
                    break

        # ---- 失败则只回滚这一条 ----
        if err is not None:
            one['error'] = err
            rid = created['ruleId']
            if rid is not None:
                try:
                    st, js = client.get_rule_sub_raw(rid)
                    if _ok(js):
                        d = js.get('data') or {}
                        ms = d.get('match') or []
                        ss = d.get('Sequence') or d.get('sequence') or []
                        if ms:
                            ids = ','.join(str(x['id']) for x in ms)
                            client._raw('/storage/ruleMatch/removeRuleMatch?id=%s&type=0' % ids,
                                        None, 'GET')
                        if ss:
                            ids = ','.join(str(x['id']) for x in ss)
                            client._raw('/storage/ruleMatch/removeRuleMatch?id=%s&type=1' % ids,
                                        None, 'GET')
                    client._raw('/storage/ruleManage/remove/%s' % rid, None, 'DELETE')
                    one['rolledBack'] = True
                except Exception as e2:
                    one['error'] += '（回滚也失败了：%s，需人工核对 id=%s）' % (e2, rid)
            n_fail += 1
            results.append(one)
            continue

        # ---- 这条成功：回读校验 ----
        try:
            st, js = client.get_rule_sub_raw(created['ruleId'])
            d = (js.get('data') or {}) if _ok(js) else {}
            expect_m = len(rp.get('matchConditions') or [])
            expect_s = len(rp.get('sequences') or [])
            got_m = len(d.get('match') or [])
            got_s = len(d.get('Sequence') or d.get('sequence') or [])
            if got_m != expect_m or got_s != expect_s:
                one['error'] = ('回读不一致：期望 %d 条匹配条件/%d 条命中顺序，'
                                '实际 %d/%d' % (expect_m, expect_s, got_m, got_s))
                n_fail += 1
            else:
                one['ok'] = True
                n_ok += 1
        except Exception as e:
            one['error'] = '回读校验出错：%s' % e
            n_fail += 1

        results.append(one)

    # ---- 汇总 ----
    lines = []
    for x in results:
        if x['ok']:
            lines.append('  ✅ 第 %d 条「%s」已创建，id=%s'
                         % (x['index'], x['ruleName'], x['ruleId']))
        else:
            extra = '，已回滚' if x.get('rolledBack') else ''
            lines.append('  ❌ 第 %d 条「%s」失败：%s%s'
                         % (x['index'], x['ruleName'], x['error'], extra))

    head = '批量执行完成：成功 %d 条，失败 %d 条（共 %d 条）。' % (n_ok, n_fail, len(rule_payloads))
    if n_ok:
        head += ' 新建的规则全部是【停用】状态，需要手动启用才会生效。'
    msg = head + chr(10) + chr(10) + chr(10).join(lines)

    warn = []
    if n_fail:
        warn.append('有 %d 条没建成，失败的规则已单独回滚，不影响已成功的那些' % n_fail)
        warn.append('重试时只需要补建失败的那几条，不要整批重跑')

    return ToolResult(True,
                      data={'total': len(rule_payloads),
                            'successCount': n_ok,
                            'failedCount': n_fail,
                            'rules': results,
                            'allDisabledByDefault': True},
                      message_for_user=msg,
                      warnings=warn,
                      suggestions=['告诉用户哪些建成了、哪些没建成',
                                   '提醒用户去 LDS 后台逐条确认后再启用'])


def _impl_lds_apply_create_rules_batch(client, batch_token):
    """按批量 token 逐条执行建规则。

    每条独立成功或失败：失败的那条自己反序回滚，其余照建。
    返回逐条结果 + 汇总。
    """
    _invalidate_area_rule_index()   # 写完规则，同库区索引必须失效
    if not batch_token or not str(batch_token).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要 batchToken。请先调用 preview_create_rules_batch。')
    token = str(batch_token).strip()
    _clean_cache()
    entry = _PREVIEW_CACHE.get(token)
    if not entry:
        from lds_client import lookup_dead, fingerprint
        _dead = lookup_dead(token)
        # ---- 自动续期：token 过期但预演内容还在 → 重演一遍比对，一致就执行 ----
        if _dead and _dead.get('payload'):
            _old_fp = _dead.get('fingerprint')
            _old_rules = _dead['payload'].get('rules') or []
            _rebuild = [{'ruleType': _rp.get('ruleType'),
                         'ruleName': _rp.get('ruleName'),
                         'ruleCode': _rp.get('ruleCode'),
                         'matchConditions': _rp.get('matchConditions'),
                         'sequences': _rp.get('sequences'),
                         'rulePriority': _rp.get('rulePriority', 1)}
                        for _rp in _old_rules]
            _pv = None
            try:
                _pv = _impl_lds_preview_create_rules_batch(client, _rebuild)
            except Exception:
                _pv = None
            _nd = (_pv.data or {}) if (_pv and _pv.ok) else {}
            _ntok = _nd.get('batchToken')
            _nent = _PREVIEW_CACHE.get(_ntok) if _ntok else None
            _nfp = fingerprint(_nent.get('payload')) if _nent else None
            if _ntok and _nent and _nfp == _old_fp:
                # 内容完全一致 → 静默续期、直接执行
                _PREVIEW_CACHE.pop(_ntok, None)
                _out = _do_apply_create_rules_batch(client, _nent['payload'])
                _out.message_for_user = (
                    '（原 token 已过期，已用同一份预演内容自动续期并执行，'
                    '规则没有重复建。本次结果如下。）\n'
                    + (_out.message_for_user or ''))
                if _out.warnings is None:
                    _out.warnings = []
                _out.warnings.append('token 过期后自动续期执行，预演内容与上次完全一致')
                return _out
            if _ntok:
                # 内容变了 → 拒绝执行，把新草稿交回用户重新确认
                return ToolResult(
                    False, error_code='PREVIEW_CHANGED',
                    data={'oldToken': token, 'newToken': _ntok,
                          'oldRuleCount': len(_old_rules),
                          'newReadyCount': _nd.get('readyCount'),
                          'newRules': _nd.get('rules')},
                    message_for_user=(
                        '原 token 已过期。按原来的内容重新预演后，'
                        '**预演结果的指纹和上次不一致**——说明这期间库区、库位或规则有变化，'
                        '不能拿旧的确认直接执行（上次可建 %d 条，这次可建 %s 条；'
                        '条数相同也不代表内容相同，所以按指纹判定而不是按条数）。'
                        '请把新的预演结果交给用户重新确认一次。'
                        % (len(_old_rules), _nd.get('readyCount'))),
                    suggestions=['把新预演结果完整展示给用户',
                                 '用户重新确认后用新 token 执行',
                                 '不要沿用上一次的确认'])
        return ToolResult(False, error_code='TOKEN_EXPIRED',
                          message_for_user=('batchToken 无法使用' + _auto_renew_hint(_dead)),
                          suggestions=['立刻重新调用 preview_create_rules_batch 拿新 token',
                                       '拿到新 token 后马上 apply，中间不要停顿',
                                       '用户此前的确认仍然有效，不要再问一遍',
                                       '如果之前执行过，先查一下规则是否已建，不要重复建'])

    payload = entry['payload']
    # 一次性：先移除，防止重复提交
    _PREVIEW_CACHE.pop(token, None)
    return _do_apply_create_rules_batch(client, payload)



def lds_apply_create_rules_batch(client, *a, **k):
    return _safe(lambda: idempotent_apply(_impl_lds_apply_create_rules_batch, client, a, k, token_at=0))


# ============ U16 · 批量出草稿（一次调用解多条，省上下文重传）============
#
# 为什么要这个工具：
#   plan_updown_rule 一次只处理一条描述。配 N 条规则时模型要调 N 次，
#   而每次调用都会把全部上下文（SOUL + 知识库 + 工具 schema，约 18K token）
#   重新提交一遍。配 4 条就是 4 轮 × 18K+，实测界面要 5 分钟。
#   本工具一次进 N 条描述，内部循环调同一个实现，模型只花 1 轮上下文。

_PLAN_BATCH_LIMIT = 10


def _impl_lds_plan_updown_rules_batch(client, descriptions):
    """一次把多条人话描述变成多份配置草稿。只读，绝不写数据。

    每条独立评估：某条信息不全时只影响它自己，其余照出草稿。
    内部复用 plan_updown_rule 的同一套逻辑，不产生第二套判断标准。
    """
    if not descriptions or not isinstance(descriptions, list):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='descriptions 必须是一个非空列表，每项一句话');
    if len(descriptions) > _PLAN_BATCH_LIMIT:
        return ToolResult(False, error_code='BATCH_TOO_LARGE',
                          message_for_user='一次最多 %d 条，你给了 %d 条。请拆成多批。'
                                            % (_PLAN_BATCH_LIMIT, len(descriptions)),
                          suggestions=['按优先级分批', '先出最急的几条'])

    items = []
    ready_n = 0
    all_warnings = []

    for idx, desc in enumerate(descriptions, 1):
        one = {'index': idx, 'description': str(desc or '').strip()}
        if not one['description']:
            one['ok'] = False
            one['error'] = '描述为空'
            items.append(one)
            continue

        try:
            sub = _impl_lds_plan_updown_rule(client, one['description'])
            sd = sub.to_dict()
        except Exception as e:
            one['ok'] = False
            one['error'] = '解析出错：%s' % e
            items.append(one)
            continue

        if not sd.get('ok'):
            one['ok'] = False
            one['error'] = str(sd.get('message_for_user') or '')[:200]
            items.append(one)
            continue

        d = sd.get('data') or {}
        one['ok'] = True
        one['understood'] = d.get('understood')
        one['draftRules'] = d.get('draftRules')
        one['openQuestions'] = d.get('openQuestions') or []
        one['readyToPreview'] = d.get('readyToPreview');
        one['stock'] = d.get('stock')
        one['message'] = sd.get('message_for_user');
        if one['readyToPreview']:
            ready_n += 1
        for w in (sd.get('warnings') or []):
            all_warnings.append('第 %d 条：%s' % (idx, w))
        items.append(one)

    # ---- 冲突提醒去重 ----
    # 10 条起点都是同一个库区时，每条都会生成一句一模一样的提醒。
    # 逐条重复 10 遍既吵又误导（看着像 10 个问题）。
    # 做法：同一句提醒出现 >=2 次时，从各条里摘掉，在末尾统一说一次。
    _conflict = '起点库区「'
    _qcount = {}
    for x in items:
        for q in (x.get('openQuestions') or []):
            if q.startswith(_conflict):
                _qcount[q] = _qcount.get(q, 0) + 1
    _dup_qs = {q: n for q, n in _qcount.items() if n >= 2}
    if _dup_qs:
        # ⚠️ 只改呈现位置，不改语义：被摘走的提醒仍然算「这条待确认」。
        # 早先的错误写法会把它当成「没有待确认」，导致 10 条全判 ready=True，
        # 反而让模型以为没冲突。这里只标记 _moved，readyToPreview 保持原样。
        for x in items:
            qs0 = x.get('openQuestions') or []
            moved = [q for q in qs0 if q in _dup_qs]
            if not moved:
                continue
            x['openQuestions'] = [q for q in qs0 if q not in _dup_qs]
            x['sharedQuestions'] = moved

    # ---- 汇总成一段人能读的话 ----
    lines = []
    for x in items:
        lines.append('')
        lines.append('── 第 %d 条 ──────────────────────────' % x['index'])
        if not x.get('ok'):
            lines.append('  解析失败：%s' % (x.get('error') or '未知原因'))
            continue
        u = x.get('understood') or {}
        areas = u.get('resolvedAreas') or []
        lines.append('  类型：%s' % (u.get('typeName') or '未识别'))
        if areas:
            lines.append('  库区：' + ' → '.join(a.get('name') or str(a.get('id')) for a in areas))
        dr = x.get('draftRules') or []
        lines.append('  草稿：%d 条规则' % len(dr))
        for i2, one_rule in enumerate(dr, 1):
            # 名称和编码必须写进正文：data.items 体积大，调用方会按体积截断成摘要，
            # 模型就看不到 ruleName/ruleCode，只能自己瞎编，导致预演反复失败。
            lines.append('    规则%d：%s' % (i2, one_rule.get('ruleName') or '(无名)'))
            lines.append('         编码：%s' % (one_rule.get('ruleCode') or '(无编码)'))
            lines.append('         匹配条件 %d 条，命中顺序 %d 条'
                         % (len(one_rule.get('matchConditions') or []),
                            len(one_rule.get('sequences') or [])))
        qs = x.get('openQuestions') or []
        shared = x.get('sharedQuestions') or []
        if qs:
            lines.append('  ⚠️ 待确认 %d 点：' % len(qs))
            for q in qs:
                lines.append('     · %s' % q)
        if shared:
            lines.append('  ⚠️ 待确认 %d 点（与同批其他条重复，见文末合并说明）' % len(shared))
        if not qs and not shared:
            lines.append('  ✓ 无待确认问题')

    if _dup_qs:
        lines.append('')
        lines.append('── 以下提醒适用于多条，合并说明 ──────────')
        for q, n in sorted(_dup_qs.items(), key=lambda kv: -kv[1]):
            lines.append('  ⚠️ 上述 %d 条共同的问题（不是 %d 个不同问题）：' % (n, n))
            lines.append('     %s' % q)

    body = chr(10).join(lines)
    head = '批量出了 %d 条草稿：%d 条可以直接预演，%d 条需要先确认。' % (
        len(items), ready_n, len(items) - ready_n)
    # 附一份「名称+编码」速查表：即使 data 被截断，模型也能从这里原样取用
    _idx = []
    for x in items:
        for one_rule in (x.get('draftRules') or []):
            if one_rule.get('ruleCode'):
                _idx.append('  第%-2d条  %s  |  %s'
                            % (x['index'], one_rule.get('ruleCode'), one_rule.get('ruleName')))
    if _idx:
        lines.append('')
        lines.append('── 名称与编码（预演时原样用这组，不要自己另编）──')
        lines.extend(_idx)

    if ready_n == len(items):
        _tail_txt = ('信息齐了，可以走批量预演（preview_create_rules_batch）。'
                     + chr(10)
                     + '预演时 rules 里的 ruleName / ruleCode 必须用上面那张表的原值。')
    else:
        _tail_txt = '先把上面待确认的问题问清楚，再走预演。'
    tail = chr(10) + chr(10) + _tail_txt

    warn = []
    if len(items) >= 4:
        warn.append('这批 %d 条，界面大约要 %d 分钟。条数越多越慢，赶时间可以拆批。'
                    % (len(items), int(round(len(items) * 0.5))))
        if len(items) >= 6:
            warn.append('超过 6 条建议拆成每批 2~3 条：实测 10 条界面上要 5~6 分钟，'
                        '拆成 4 批各 2~3 条反而更快，而且中途出问题更好定位。')

    return ToolResult(True,
                      data={'total': len(items),
                            'readyCount': ready_n,
                            'needConfirmCount': len(items) - ready_n,
                            # ⚠️ 这里刻意瘦身：原样带 understood / stock 会让整包超 11K 字符，
                            # 调用方按体积截断成摘要，模型就看不到 ruleName / ruleCode。
                            # understood 的库区名、stock 的库存数，正文里都有人话版本。
                            'items': [{'index': x['index'],
                                       'description': x['description'],
                                       'ok': x.get('ok'),
                                       'error': x.get('error'),
                                       'ruleType': (x.get('understood') or {}).get('type'),
                                       'areaIds': [a.get('id') for a in
                                                   ((x.get('understood') or {}).get('resolvedAreas') or [])],
                                       'draftRules': x.get('draftRules'),
                                       'openQuestions': x.get('openQuestions'),
                                       'sharedQuestions': x.get('sharedQuestions') or [],
                                       'readyToPreview': x.get('readyToPreview')}
                                      for x in items]},
                      message_for_user=head + chr(10) + body + tail,
                      warnings=warn + all_warnings[:10],
                      suggestions=['把每条的草稿和待确认问题分别念给用户',
                                   '全部确认后调 preview_create_rules_batch 一次预演全部'])


def lds_plan_updown_rules_batch(client, *a, **k):
    return _safe(lambda: _impl_lds_plan_updown_rules_batch(client, *a, **k))


# ============================================================================
# 启用 / 停用规则
# ============================================================================

_STATUS_MAX_BATCH = 50


def _status_collect_context(client):
    """一次性拉三类上下文：库区、订单流程、全部规则。"""
    areas = []
    try:
        areas = _load_all_areas(client) or []
    except Exception:
        areas = []
    area_ids, area_code, area_label = set(), {}, {}
    for a in areas:
        aid = a.get('id')
        if aid is None:
            continue
        area_ids.add(aid)
        area_code[aid] = (a.get('code') or '').strip()
        area_label[aid] = a.get('name') or a.get('code') or str(aid)

    flows = []
    try:
        _st, _js = client._raw('/order/type/getAllOrderType', None, 'POST')
        if _ok(_js):
            flows = _js.get('data') or []
    except Exception:
        flows = []

    all_rules = []
    try:
        _st, _js = client._raw('/storage/ruleManage/page',
                               {'pageNo': 1, 'pageSize': 200}, 'POST')
        if _ok(_js):
            all_rules = ((_js.get('data') or {}).get('records') or [])
    except Exception:
        all_rules = []

    return area_ids, area_code, area_label, flows, all_rules


def _status_check_one(client, snap, enable, area_ids, area_code, area_label, flows, all_rules):
    """单条规则的启停体检。返回 (blocks, warnings)。"""
    blocks, warnings = [], []
    if not snap.get('mainTableReadable'):
        blocks.append('查询规则主表失败：%s' % (snap.get('error') or '未知原因'))
        return blocks, warnings
    if not snap.get('exists'):
        blocks.append('规则不存在或已被删除')
        return blocks, warnings
    if not enable:
        # 停用永远安全：残缺规则更该停，不做内容体检
        return blocks, warnings

    if not snap.get('matchCount'):
        blocks.append('没有任何匹配条件 —— 启用后永远匹配不上，等于没启用')
    if not snap.get('seqCount'):
        blocks.append('没有任何命中顺序 —— 触发时会报「没有查到 xx 顺序的规则」')

    ref_ids = []
    for m in (snap.get('matches') or []):
        if m.get('areaId') is not None:
            ref_ids.append(m.get('areaId'))
    for sq in (snap.get('sequences') or []):
        if sq.get('areaId') is not None:
            ref_ids.append(sq.get('areaId'))
    if area_ids and ref_ids:
        missing = sorted({str(x) for x in ref_ids if x not in area_ids})
        if missing:
            blocks.append('引用的库区已不存在（areaId=%s）—— 启用后必然报错'
                          % '、'.join(missing))

    if snap.get('seqCount') == 1:
        warnings.append('命中顺序只有 1 条，该库区找不到库位时会直接失败，不会自动换下一个库区')

    # 订单流程：按起终点库区编码比（下料 起点=匹配库区；上料/空满交换 起点=命中顺序）
    m_ids = [m.get('areaId') for m in (snap.get('matches') or []) if m.get('areaId') is not None]
    s_ids = [sq.get('areaId') for sq in (snap.get('sequences') or []) if sq.get('areaId') is not None]
    if flows and m_ids and s_ids:
        if snap.get('type') == 1:
            start_codes = {area_code.get(x) for x in m_ids}
            end_codes = {area_code.get(x) for x in s_ids}
        else:
            start_codes = {area_code.get(x) for x in s_ids}
            end_codes = {area_code.get(x) for x in m_ids}
        start_codes.discard(None)
        end_codes.discard(None)
        hit = False
        for f in flows:
            if str(f.get('lockEnable')) != '1':
                continue
            if f.get('isDeleted') in (1, True, '1'):
                continue
            sa = {x.strip() for x in str(f.get('startAreaCode') or '').split(',') if x.strip()}
            ea = {x.strip() for x in str(f.get('endAreaCode') or '').split(',') if x.strip()}
            if (start_codes & sa) and (end_codes & ea):
                hit = True
                break
        if not hit:
            warnings.append('找不到对应的订单流程（起点 %s → 终点 %s）'
                            '—— 启用后一旦触发会报「没有查到订单类型」'
                            % ('/'.join(sorted(start_codes)) or '?',
                               '/'.join(sorted(end_codes)) or '?'))

    # 同类型 + 匹配库区有重叠的已启用规则（只读前 5 条，避免批量展开）
    mine = {m.get('areaId') for m in (snap.get('matches') or []) if m.get('areaId') is not None}
    me_id = (snap.get('rule') or {}).get('id')
    if mine and all_rules and snap.get('type') in (0, 1, 2):
        cands = [r for r in all_rules
                 if r.get('id') != me_id and r.get('lockEnable') == 1
                 and r.get('ruleType') == snap.get('type')]
        dup = []
        for r in cands[:5]:
            try:
                ms2, _ss2, _err2 = _read_sub_rows(client, r.get('id'))
            except Exception:
                continue
            other = {m.get('areaId') for m in (ms2 or []) if m.get('areaId') is not None}
            if mine & other:
                dup.append('%s(%s)' % (r.get('ruleName'), r.get('id')))
        if dup:
            warnings.append('同类型且匹配同一库区的规则已启用：%s，注意可能重复触发'
                            % '、'.join(dup))
    return blocks, warnings


def _impl_lds_preview_set_rules_status(client, rule_ids, enable=True):
    """预演启用/停用规则。只读，绝不写入。批量。"""
    enable = bool(enable)
    if isinstance(rule_ids, (int, str)):
        rule_ids = [rule_ids]
    if not isinstance(rule_ids, (list, tuple)):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='ruleIds 要传规则 id 列表，例如 [930, 931]')
    ids, invalid = [], []
    for x in rule_ids:
        try:
            v = int(str(x).strip())
            if v not in ids:
                ids.append(v)
        except Exception:
            invalid.append(x)
    if not ids:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='没有拿到任何合法的规则 id',
                          data={'invalid': invalid})
    if len(ids) > _STATUS_MAX_BATCH:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='一次最多 %d 条，本次给了 %d 条，请分批'
                                           % (_STATUS_MAX_BATCH, len(ids)),
                          data={'requested': len(ids), 'cap': _STATUS_MAX_BATCH})

    area_ids, area_code, area_label, flows, all_rules = _status_collect_context(client)
    target = 1 if enable else 0
    action_cn = '启用' if enable else '停用'

    per_rule, items = [], []
    for rid in ids:
        snap = _read_rule_state(client, rid)
        before = snap.get('lockEnable')
        entry = {
            'ruleId': rid,
            'ruleCode': snap.get('code'),
            'ruleName': snap.get('name'),
            'ruleType': snap.get('type'),
            'ruleTypeName': RULE_TYPE_NAME.get(snap.get('type')),
            'lockEnableBefore': before,
            'lockEnableAfter': target,
        }
        if snap.get('mainTableReadable') and snap.get('exists') and before == target:
            entry['verdict'] = 'noop'
            entry['blocks'] = []
            entry['warnings'] = ['已经是%s状态，不需要变更' % action_cn]
        else:
            blocks, warnings = _status_check_one(client, snap, enable, area_ids,
                                                 area_code, area_label, flows, all_rules)
            entry['verdict'] = 'blocked' if blocks else 'ok'
            entry['blocks'] = blocks
            entry['warnings'] = warnings
            if not blocks:
                items.append({
                    'ruleId': rid,
                    'ruleCode': snap.get('code'),
                    'ruleName': snap.get('name'),
                    'ruleType': snap.get('type'),
                    'rulePriority': snap.get('priority'),
                    'lockEnableBefore': before,
                })
        per_rule.append(entry)

    n_ok = sum(1 for x in per_rule if x['verdict'] == 'ok')
    n_blocked = sum(1 for x in per_rule if x['verdict'] == 'blocked')
    n_noop = sum(1 for x in per_rule if x['verdict'] == 'noop')

    if not items:
        reason = []
        if n_noop:
            reason.append('%d 条已经是%s状态' % (n_noop, action_cn))
        if n_blocked:
            reason.append('%d 条被拦下' % n_blocked)
        return ToolResult(False, error_code='NO_EXECUTABLE',
                          message_for_user='没有需要变更的规则（%s）。' % '，'.join(reason or ['无']),
                          data={'enable': enable, 'perRule': per_rule,
                                'invalid': invalid})

    payload = {'action': 'set_rules_status', 'enable': enable, 'items': items}
    _clean_cache()
    token = _make_token(payload)
    _PREVIEW_CACHE[token] = {'payload': payload,
                             'expire_at': time.time() + _PREVIEW_TTL}

    parts = ['将%s %d 条规则：%s。全部以当前状态为准逐条写后回读。确认执行吗？'
             % (action_cn, n_ok,
                '、'.join('%s(%s)' % (x['ruleName'], x['ruleId']) for x in per_rule
                         if x['verdict'] == 'ok'))]
    if n_blocked:
        parts.append('另有 %d 条被拦下，不会执行。' % n_blocked)
    if n_noop:
        parts.append('%d 条已经是%s状态，跳过。' % (n_noop, action_cn))

    return ToolResult(True,
                      data={'enable': enable, 'perRule': per_rule,
                            'confirmable': n_ok,
                            'confirmToken': token,
                            **_PREVIEW_EXPIRY_FIELDS(_PREVIEW_TTL),
                            'invalid': invalid},
                      message_for_user=' '.join(parts),
                      warnings=[w for x in per_rule for w in x['warnings']])


def _impl_lds_apply_set_rules_status(client, confirm_token):
    """按预演执行启用/停用。逐条写、逐条回读；失败即停，已成功的不回滚。"""
    _invalidate_area_rule_index()
    if not confirm_token or not str(confirm_token).strip():
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要 confirmToken。请先调用 preview_set_rules_status。')
    token = str(confirm_token).strip()
    _clean_cache()
    entry = _PREVIEW_CACHE.get(token)
    if not entry:
        return ToolResult(False, error_code='TOKEN_EXPIRED',
                          message_for_user='confirmToken 已失效或不存在（有效期 %d 秒，只能用一次）'
                                           % _PREVIEW_TTL,
                          suggestions=['重新调用 preview_set_rules_status'])
    payload = entry['payload']
    _PREVIEW_CACHE.pop(token, None)

    enable = bool(payload.get('enable'))
    target = 1 if enable else 0
    action_cn = '启用' if enable else '停用'
    items = payload.get('items') or []

    succeeded, failed, skipped, not_executed = [], [], [], []
    stop = False
    for it in items:
        rid = it.get('ruleId')
        base = {'ruleId': rid, 'ruleCode': it.get('ruleCode'), 'ruleName': it.get('ruleName')}
        if stop:
            not_executed.append(base)
            continue

        snap = _read_rule_state(client, rid)
        if not snap.get('exists'):
            failed.append(dict(base, reason='规则已不存在'))
            stop = True
            continue
        if snap.get('lockEnable') != it.get('lockEnableBefore'):
            skipped.append(dict(base, reason='预演之后状态已被改动（预演时 %r，现在 %r），未覆盖'
                                             % (it.get('lockEnableBefore'), snap.get('lockEnable'))))
            continue

        body = {
            'id': rid,
            'ruleCode': snap.get('code'),
            'ruleName': snap.get('name'),
            'ruleType': snap.get('type'),
            'rulePriority': snap.get('priority'),
            'lockEnable': target,
        }
        try:
            _st, _js = client._raw('/storage/ruleManage/update', body, 'POST')
            if not _ok(_js):
                failed.append(dict(base, reason='更新失败：%s' % _msg(_js)))
                stop = True
                continue
        except Exception as e:
            failed.append(dict(base, reason='更新出错：%s' % e))
            stop = True
            continue

        snap2 = _read_rule_state(client, rid)
        got = snap2.get('lockEnable')
        if got == target:
            succeeded.append(dict(base, lockEnable=got))
        else:
            failed.append(dict(base, reason='回读不符：期望 %r，实际 %r' % (target, got)))
            stop = True

    parts = []
    if succeeded:
        parts.append('已%s %d 条：%s' % (action_cn, len(succeeded),
                                        '、'.join('%s(%s)' % (x['ruleName'], x['ruleId'])
                                                 for x in succeeded)))
    if failed:
        parts.append('%d 条失败：%s' % (len(failed),
                                       '；'.join('%s(%s) %s' % (x['ruleName'], x['ruleId'], x['reason'])
                                                for x in failed)))
    if skipped:
        parts.append('%d 条跳过：%s' % (len(skipped),
                                       '；'.join('%s(%s) %s' % (x['ruleName'], x['ruleId'], x['reason'])
                                                for x in skipped)))
    if not_executed:
        parts.append('%d 条未执行（前面失败后已停止）：%s'
                     % (len(not_executed),
                        '、'.join('%s(%s)' % (x['ruleName'], x['ruleId']) for x in not_executed)))
    if not parts:
        parts.append('没有任何规则被处理')

    ok_all = (not failed) and bool(succeeded or skipped)
    return ToolResult(bool(ok_all),
                      error_code=None if ok_all else 'PARTIAL_SUCCESS',
                      data={'enable': enable, 'succeeded': succeeded, 'failed': failed,
                            'skipped': skipped, 'notExecuted': not_executed},
                      message_for_user='。'.join(parts) + '。',
                      suggestions=([] if ok_all else
                                   ['用 list_updown_rules 或 get_updown_rule 复核实际状态',
                                    '已成功的没有回滚；需要还原就对它们再调一次停用']))


def lds_preview_set_rules_status(client, *a, **k):
    return _safe(lambda: _impl_lds_preview_set_rules_status(client, *a, **k))


def lds_apply_set_rules_status(client, *a, **k):
    return _safe(lambda: idempotent_apply(_impl_lds_apply_set_rules_status, client, a, k, token_at=0))
