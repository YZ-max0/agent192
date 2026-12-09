# -*- coding: utf-8 -*-
"""看板管理 · 只读工具（第一批）

设计原则（与上下料/用户/定时任务三个模块一致）：
1. 只读工具不产生任何副作用，全部 GET/POST 查询
2. 返回值带 message_for_user / warnings，AI 直接使用
3. 每个结论都能追到源码依据

⚠️ 本模块最重要的边界（源码 LdsDockSiteViewServiceImpl#dockSiteViewDisplay 逐行确认）：
   - stockStatus 只有 0/1/2。判定看「该库位有没有库存记录」+「material_code 是否为空」
   - 一个库位有多条库存记录时只取第一条（toMap 的 (k1,k2)->k1），其余忽略
   - locationsErrorList 是【库位备注】+【看板 warningMessage 里的设备报警】拼起来的，
     不是「异常库位」——名字容易误解，工具里要说清楚
   - materialCountList 只统计【当前班次】的订单（白班 08:30-20:30，其余算晚班）
   - viewDisplay 传不存在的 id 会抛空指针（不像详情接口返回 null），必须先确认看板存在
"""
import json
import urllib.parse
from lds_client import ToolResult, _ok, _msg

STOCK_STATUS = {0: '空闲', 1: '满料', 2: '空容器'}
NODE_TYPE = {1: '库位', 2: '文字'}


def _q(path, params=None):
    """拼 GET 查询串。_raw 的 GET 不吃 body，参数必须进 URL。"""
    if not params:
        return path
    clean = {k: v for k, v in params.items() if v is not None and str(v) != ''}
    if not clean:
        return path
    return path + ('&' if '?' in path else '?') + urllib.parse.urlencode(clean)


def _get(client, path, params=None, what='接口'):
    st, js = client._raw(_q(path, params), None, 'GET')
    if not _ok(js):
        return None, '%s查询失败：%s' % (what, _msg(js) or '接口无返回')
    return js.get('data'), None


def _get_board(client, board_id):
    """取看板本体。返回 (board, err)。不存在时 data 为 null 而不是报错。"""
    st, js = client._raw('/dockSiteView/%s' % board_id, None, 'GET')
    if not _ok(js):
        return None, '看板 %s 查询失败：%s' % (board_id, _msg(js) or '接口无返回')
    d = js.get('data')
    if not d:
        return None, '看板 id=%s 不存在' % board_id
    return d, None


def _display(client, board_id):
    """取看板实时展示数据。先确认看板存在，避免后端空指针。"""
    board, err = _get_board(client, board_id)
    if err:
        return None, err
    st, js = client._raw('/dockSiteView/viewDisplay/%s' % board_id, None, 'GET')
    if not _ok(js):
        return None, '看板 %s 展示数据查询失败：%s' % (board_id, _msg(js) or '接口无返回')
    return (js.get('data') or {}), None


def _resolve_board(client, board):
    """把用户给的「看板名或 id」解析成 (id, name, err)。

    规则（按清单「参数来源写法」）：先按 id 精确，再按名称精确相等，
    再按唯一包含匹配；仍不唯一则要求澄清。
    """
    if board is None or str(board).strip() == '':
        return None, None, '需要指定看板：给看板 id，或看板名称'
    s = str(board).strip()

    # 纯数字先当 id 试
    if s.isdigit():
        d, err = _get_board(client, int(s))
        if d:
            return d.get('id'), d.get('name'), None
        # 当 id 查不到，继续按名称走

    data, err = _get(client, '/dockSiteView/page', {'pageNo': 1, 'pageSize': 500},
                     '看板分页查询')
    if err:
        return None, None, err
    recs = (data or {}).get('records') or []

    exact = [r for r in recs if (r.get('name') or '').strip() == s]
    if len(exact) == 1:
        return exact[0].get('id'), exact[0].get('name'), None

    contains = [r for r in recs if s in (r.get('name') or '')]
    if len(contains) == 1:
        return contains[0].get('id'), contains[0].get('name'), None
    if len(contains) > 1:
        cand = '、'.join('%s(id=%s)' % (r.get('name'), r.get('id')) for r in contains[:8])
        return None, None, ('「%s」匹配到 %d 块看板：%s。请说清楚是哪一块。'
                            % (s, len(contains), cand))
    if exact:
        return exact[0].get('id'), exact[0].get('name'), None
    return None, None, ('没有叫「%s」的看板。可先调 list_kanban_boards 看全部看板名。' % s)


# ============ K1 · 看板列表 ============

def _impl_lds_list_kanban_boards(client, keyword=None):
    """列出库位看板。只读。"""
    if keyword:
        data, err = _get(client, '/dockSiteView/page',
                         {'pageNo': 1, 'pageSize': 200, 'name': keyword},
                         '看板分页查询')
        if err:
            return ToolResult(False, error_code='API_ERROR', detail=err,
                              message_for_user=err)
        rows = (data or {}).get('records') or []
        total = (data or {}).get('total')
        src = '按名称「%s」包含匹配' % keyword
    else:
        data, err = _get(client, '/dockSiteView/list', None, '看板列表')
        if err:
            return ToolResult(False, error_code='API_ERROR', detail=err,
                              message_for_user=err)
        rows = data or []
        total = len(rows)
        src = '全部启用中的看板'

    L = ['【库位看板列表】' + src, '']
    if not rows:
        L.append('没有查到看板。')
        if keyword:
            L.append('提示：名称是「包含匹配」，可以用更短的关键词。')
    else:
        L.append('共 %d 块：' % len(rows))
        L.append('')
        for r in rows:
            L.append('  id=%-5s %-28s %s' % (
                r.get('id'), (r.get('name') or '(无名)')[:28], _board_note(r)))

    warnings = []
    if not keyword:
        warnings.append('这个接口固定只返回启用状态（op_status=1）的看板，'
                        '禁用的查不到。要看禁用的，用名称查。')
        warnings.append('列表接口只返回 id/name/svgData，排序号和分组都是空值。')
    warnings.append('要看某块看板的实时情况，拿 id 调 get_kanban_overview。')

    return ToolResult(True,
                      data={'total': total, 'count': len(rows),
                            'boards': [{'id': r.get('id'), 'name': r.get('name'),
                                        'opStatus': r.get('opStatus'),
                                        'viewGroup': r.get('viewGroup'),
                                        'sortNumber': r.get('sortNumber')}
                                       for r in rows]},
                      message_for_user='\n'.join(L),
                      warnings=warnings,
                      suggestions=['拿到 id 之后查这块看板的实时概览'])


def _board_note(r):
    bits = []
    if r.get('viewGroup') is not None:
        bits.append('分组=%s' % r.get('viewGroup'))
    if r.get('sortNumber') is not None:
        bits.append('排序=%s' % r.get('sortNumber'))
    if str(r.get('opStatus')) == '0':
        bits.append('已禁用')
    return '、'.join(bits) or '—'


# ============ K2 · 看板概览 ============

def _impl_lds_get_kanban_overview(client, board):
    """看板实时概览：库位总数、满/空/空容器、本班次任务数。只读。"""
    bid, bname, err = _resolve_board(client, board)
    if err:
        return ToolResult(False, error_code='BOARD_NOT_FOUND', detail=err,
                          message_for_user=err)
    d, err = _display(client, bid)
    if err:
        return ToolResult(False, error_code='API_ERROR', detail=err,
                          message_for_user=err)

    tv = d.get('totalVo') or {}
    nodes = d.get('nodeVoList') or []
    agv = d.get('agvTaskList') or []
    mat = d.get('materialCountList') or []
    remarks = d.get('locationsErrorList') or []
    groups = d.get('groupIdList') or []

    total = tv.get('totalNumber') or 0
    stock = tv.get('stockNumber') or 0
    empty = tv.get('empNumber') or 0
    krq = tv.get('krqNumber') or 0

    L = []
    L.append('【看板概览】%s（id=%s）' % (bname or '(无名)', bid))
    L.append('')
    L.append('库位总数 %d 个：' % total)
    L.append('  满料   %3d 个' % stock)
    L.append('  空容器 %3d 个' % krq)
    L.append('  空闲   %3d 个' % empty)
    L.append('')
    L.append('本班次任务（白班 08:30-20:30，其余算晚班）：')
    L.append('  出库 %d / 入库 %d / 上料 %d / 取消 %d'
             % (tv.get('outboundCount') or 0, tv.get('inboundCount') or 0,
                tv.get('feedingCount') or 0, tv.get('cancelledCount') or 0))
    if agv:
        L.append('  进行中的 AGV 任务 %d 条' % len(agv))
    else:
        L.append('  进行中的 AGV 任务：无')
    if mat:
        L.append('')
        L.append('本班次按物料统计（%d 项）：' % len(mat))
        for m in mat[:10]:
            L.append('  %-4s %-24s %s 单' % (
                '出库' if m.get('taskType') == 'outbound' else '入库',
                (m.get('materialName') or '?')[:24], m.get('quantity')))
    if remarks:
        L.append('')
        L.append('看板上挂了 %d 条备注/报警：' % len(remarks))
        for r in remarks[:10]:
            L.append('  %s：%s' % (r.get('locationName') or '?',
                                   (r.get('remark') or '')[:50]))
    if groups:
        L.append('')
        L.append('同组看板（viewGroup 联动）：%s' % '、'.join(str(x) for x in groups))

    loc_nodes = [n for n in nodes if n.get('nodeType') == 1]
    unbound = [n for n in loc_nodes if not n.get('dockSiteId')]
    if unbound:
        L.append('')
        L.append('⚠️ 有 %d 个库位节点没绑定库位（dockSiteId 为空），不参与统计。'
                 % len(unbound))

    warnings = []
    if total == 0:
        warnings.append('这块看板统计到 0 个有效库位。'
                        '可能是节点还没绑定库位，或节点 nodeType 不是 1。')
    warnings.append('统计只算 nodeType=1 且绑定了库位的节点；文字节点不算。')
    warnings.append('本班次任务数按订单 create_time 过滤，跨班的看不见。')

    return ToolResult(True,
                      data={'boardId': bid, 'boardName': bname,
                            'totalNumber': total, 'stockNumber': stock,
                            'empNumber': empty, 'krqNumber': krq,
                            'outboundCount': tv.get('outboundCount') or 0,
                            'inboundCount': tv.get('inboundCount') or 0,
                            'feedingCount': tv.get('feedingCount') or 0,
                            'cancelledCount': tv.get('cancelledCount') or 0,
                            'agvTaskCount': len(agv),
                            'remarkCount': len(remarks),
                            'groupIdList': groups},
                      message_for_user=chr(10).join(L),
                      warnings=warnings,
                      suggestions=['要看具体哪些库位空着，调 get_kanban_locations'])


# ============ K3 · 库位明细 ============

def _impl_lds_get_kanban_locations(client, board, status=None, limit=50):
    """列出看板下每个库位的实时状态。只读。

    status 可选：idle / full / empty_container / unbound，不传返回全部。
    """
    bid, bname, err = _resolve_board(client, board)
    if err:
        return ToolResult(False, error_code='BOARD_NOT_FOUND', detail=err,
                          message_for_user=err)
    d, err = _display(client, bid)
    if err:
        return ToolResult(False, error_code='API_ERROR', detail=err,
                          message_for_user=err)

    nodes = d.get('nodeVoList') or []
    want = (status or '').strip().lower()
    want_map = {'idle': 0, 'full': 1, 'empty_container': 2,
                '空': 0, '满': 1, '空容器': 2}
    if want and want not in want_map and want != 'unbound':
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='status 只能是 idle / full / '
                                           'empty_container / unbound')

    rows = []
    for n in nodes:
        if n.get('nodeType') == 2:
            continue
        if not n.get('dockSiteId'):
            if want == 'unbound':
                rows.append(n)
            continue
        if want == 'unbound':
            continue
        if want and n.get('stockStatus') != want_map.get(want):
            continue
        rows.append(n)

    try:
        limit = max(1, min(int(limit or 50), 400))
    except Exception:
        limit = 50

    if not rows:
        label = {'idle': '空闲', 'full': '满料', 'empty_container': '空容器',
                 'unbound': '未绑定库位'}.get(want, '')
        return ToolResult(True,
                          data={'boardId': bid, 'boardName': bname,
                                'count': 0, 'items': []},
                          message_for_user='【看板库位】%s（id=%s）%s%s没有%s的节点。'
                                           % (bname, bid, chr(10), chr(10),
                                              label or '符合条件'),
                          warnings=['如果整块看板都是空闲，可能是这个库区本来就没货。'])

    shown = rows[:limit]
    dist = {}
    for n in shown:
        k = n.get('stockStatus')
        dist[k] = dist.get(k, 0) + 1

    L = ['【看板库位】%s（id=%s）' % (bname, bid), '']
    L.append('符合条件 %d 个，显示前 %d 个：' % (len(rows), len(shown)))
    L.append('')
    L.append('  %-14s %-12s %s' % ('节点名', '状态', '绑定库位 id'))
    for n in shown:
        L.append('  %-14s %-12s %s' % (
            (n.get('name') or '?')[:14],
            _fmt_status(n.get('stockStatus')),
            n.get('dockSiteId')))

    warnings = ['状态只有三态：空闲 / 满料 / 空容器，来源是库存记录与 material_code。',
                '一个库位有多条库存记录时只取第一条，其余不反映。']
    if len(rows) > limit:
        warnings.append('还有 %d 个没显示，可以加大 limit 或用 status 过滤。'
                        % (len(rows) - limit))

    return ToolResult(True,
                      data={'boardId': bid, 'boardName': bname,
                            'count': len(rows), 'shown': len(shown),
                            'statusDist': dist,
                            'items': [{'nodeId': n.get('id'), 'name': n.get('name'),
                                       'stockStatus': n.get('stockStatus'),
                                       'stockStatusText': _fmt_status(n.get('stockStatus')),
                                       'dockSiteId': n.get('dockSiteId')}
                                      for n in shown]},
                      message_for_user=chr(10).join(L),
                      warnings=warnings)


def _fmt_status(s):
    return STOCK_STATUS.get(s, '未知(%s)' % s)


# ============ K4 · diagnose_kanban_location 库位诊断 ============

def _impl_lds_diagnose_kanban_location(client, board, node_name=None, location_id=None):
    """诊断看板上某个库位为什么是这个状态。只读。

    做四段对照（源码依据见 LdsDockSiteViewServiceImpl#dockSiteViewDisplay）：
      1. 节点配置：这个节点绑了哪个库位、nodeType 对不对
      2. 库存记录：该库位在 lds_material_inventory 里有几条、material_code 是否为空
      3. 看板备注：该库位在 locationsErrorList 里有没有被挂备注/报警
      4. AGV 任务：本班次有没有以它为起点/终点的进行中任务
    """
    bid, bname, err = _resolve_board(client, board)
    if err:
        return ToolResult(False, error_code='BOARD_NOT_FOUND', detail=err,
                          message_for_user=err)
    d, err = _display(client, bid)
    if err:
        return ToolResult(False, error_code='API_ERROR', detail=err,
                          message_for_user=err)

    nodes = d.get('nodeVoList') or []
    remarks = d.get('locationsErrorList') or []
    agv = d.get('agvTaskList') or []

    # ---- 定位节点 ----
    target = None
    if location_id is not None:
        try:
            lid = int(location_id)
        except Exception:
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='location_id 必须是整数')
        hits = [n for n in nodes if n.get('dockSiteId') == lid]
        if not hits:
            return ToolResult(False, error_code='NODE_NOT_FOUND',
                              detail='看板 %s 下没有绑定库位 %s 的节点' % (bid, lid),
                              message_for_user='看板「%s」下没有绑定库位 id=%s 的节点。'
                                               '先调 get_kanban_locations 看有哪些库位。'
                                               % (bname, lid))
        target = hits[0]
    elif node_name:
        nm = str(node_name).strip()
        exact = [n for n in nodes if (n.get('name') or '').strip() == nm]
        if len(exact) == 1:
            target = exact[0]
        elif len(exact) > 1:
            return ToolResult(False, error_code='AMBIGUOUS',
                              message_for_user='节点名「%s」有 %d 个，请改用 location_id。'
                                               % (nm, len(exact)))
        else:
            cont = [n for n in nodes if nm in (n.get('name') or '')]
            if len(cont) == 1:
                target = cont[0]
            elif len(cont) > 1:
                return ToolResult(False, error_code='AMBIGUOUS',
                                  message_for_user='「%s」匹配到 %d 个节点：%s。请说全名。'
                                                   % (nm, len(cont),
                                                      '、'.join((x.get('name') or '?') for x in cont[:8])))
            else:
                return ToolResult(False, error_code='NODE_NOT_FOUND',
                                  message_for_user='看板「%s」下没有叫「%s」的节点。'
                                                   % (bname, nm))
    else:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要给节点名（node_name）或库位 id（location_id）')

    lid = target.get('dockSiteId')
    status = target.get('stockStatus')

    L = []
    L.append('【库位诊断】看板「%s」节点「%s」' % (bname, target.get('name')))
    L.append('')
    L.append('① 节点配置')
    L.append('   节点类型：%s（nodeType=%s）' % (
        NODE_TYPE.get(target.get('nodeType'), '未知'), target.get('nodeType')))
    L.append('   绑定库位：%s' % (('id=%s' % lid) if lid else '⚠️ 没绑定'))
    L.append('   当前状态：%s' % _fmt_status(status))
    L.append('')

    problems = []
    suggestions = []

    if not lid:
        problems.append('这个节点没绑定库位，所以永远显示空闲，也不进统计。')
        suggestions.append('要让它在看板上显示库存，得先给它绑定一个库位。')

    # ---- ② 库存记录 ----
    # ⚠️ 重要：/business/inv/page 不认 locationId / location_code 等任何库位过滤参数，
    #    传了照样返回全量（实测 2026-11-23，118 条）。所以只能拉全量自己在本地筛。
    #    直接拿它的结果当「这个库位的库存」会张冠李戴，之前踩过这个坑。
    inv_rows = []
    inv_note = None
    if lid:
        st, js = client._raw('/business/inv/page',
                             {'pageNo': 1, 'pageSize': 500}, 'POST')
        if _ok(js):
            page = (js.get('data') or {})
            all_rows = page.get('records') or []
            inv_rows = [r for r in all_rows if r.get('locationId') == lid]
            total_all = page.get('total')
            if total_all and total_all > len(all_rows):
                inv_note = ('库存表共有 %s 条，本次只拉到 %d 条，可能有遗漏。'
                            % (total_all, len(all_rows)))
        else:
            L.append('② 库存记录')
            L.append('   ⚠️ 查询失败：%s' % (_msg(js) or '接口无返回'))
            L.append('')

    if lid:
        L.append('② 库存记录（lds_material_inventory 里 locationId=%s）' % lid)
        if inv_note:
            L.append('   ⚠️ %s' % inv_note)
        if not inv_rows:
            L.append('   0 条 —— 所以显示「空闲」。')
            if status == 0:
                pass
        else:
            L.append('   共 %d 条：' % len(inv_rows))
            for r in inv_rows[:5]:
                mc = r.get('materialCode')
                L.append('     container=%s  materialCode=%s  invStatus=%s  lockStatus=%s'
                         % (r.get('containerCode'), mc if mc else '(空)',
                            r.get('invStatus'), r.get('lockStatus')))
            if len(inv_rows) > 1:
                problems.append('该库位有 %d 条库存记录，但看板只取第一条判定状态，其余不反映。'
                                % len(inv_rows))
                suggestions.append('如果看板状态和实际不符，先核对是不是多条记录里第一条不对。')
            first_mc = inv_rows[0].get('materialCode')
            expect = 1 if (first_mc and str(first_mc).strip()) else 2
            if status != expect:
                problems.append('状态对不上：按第一条记录（materialCode=%s）应该显示「%s」，'
                                '实际显示「%s」。'
                                % (first_mc or '(空)', _fmt_status(expect), _fmt_status(status)))
        L.append('')

    # ---- ③ 看板备注 / 报警 ----
    L.append('③ 看板备注与报警（locationsErrorList）')
    node_name = (target.get('name') or '').strip()
    hit_remark = [r for r in remarks
                  if (r.get('locationName') or '').strip() == node_name]
    if hit_remark:
        for r in hit_remark:
            L.append('   ⚠️ %s' % (r.get('remark') or ''))
        problems.append('这个库位在看板上挂了备注/报警。')
    else:
        L.append('   没有针对这个节点的备注。')
    if remarks and not hit_remark:
        L.append('   （本看板另有 %d 条备注，不属于这个节点）' % len(remarks))
    L.append('')
    L.append('   说明：这个字段的名字叫「异常库位」，实际是库位备注 + 看板设备报警的合集，')
    L.append('   不是系统判定的异常。来源是 lds_location_manage.remark 和看板 warningMessage。')
    L.append('')

    # ---- ④ AGV 任务 ----
    L.append('④ 本班次 AGV 任务')
    mine = [t for t in agv
            if t.get('startLocationId') == lid or t.get('endLocationId') == lid]
    if mine:
        L.append('   有 %d 条进行中任务以它为起点或终点：' % len(mine))
        for t in mine[:5]:
            role = '起点' if t.get('startLocationId') == lid else '终点'
            L.append('     [%s] %s → %s  AGV=%s' % (
                role, t.get('startLocationCode') or t.get('startLocationName') or '?',
                t.get('endLocationCode') or t.get('endLocationName') or '?',
                t.get('agvCode') or '?'))
    else:
        L.append('   没有。')
    L.append('')

    # ---- 结论 ----
    if problems:
        L.append('结论：这个库位有 %d 处需要说明的地方' % len(problems))
        for i, p in enumerate(problems, 1):
            L.append('  %d. %s' % (i, p))
    else:
        L.append('结论：这个库位的状态与数据一致，没有发现异常。')

    warnings = [
        '看板状态只有三态，判定依据是「有没有库存记录」+「material_code 是否为空」，'
        '不代表库存数量或可用性。',
        '只看当前班次（白班 08:30-20:30，其余算晚班）的任务，跨班任务查不到。',
        '库存与任务来自看板展示接口的当期快照，不是实时推送。',
    ]

    return ToolResult(True,
                      data={'boardId': bid, 'boardName': bname,
                            'nodeId': target.get('id'),
                            'nodeName': target.get('name'),
                            'nodeType': target.get('nodeType'),
                            'dockSiteId': lid,
                            'stockStatus': status,
                            'stockStatusText': _fmt_status(status),
                            'inventoryCount': len(inv_rows),
                            'remarkHits': hit_remark,
                            'agvTaskCount': len(mine),
                            'problems': problems},
                      message_for_user=chr(10).join(L),
                      warnings=warnings,
                      suggestions=suggestions or ['如需看别的库位，换 node_name 或 location_id'])


# ============ 对外包装（MCP 层 import 用）============

def _safe(fn):
    """任何未预期异常都转成 TOOL_ERROR，不抛给上层。"""
    try:
        return fn()
    except Exception as e:
        return ToolResult(False, error_code='TOOL_ERROR', detail=str(e),
                          message_for_user='看板工具执行出错：%s' % e,
                          suggestions=['不要反复重试，把这条信息报告给维护者'])


def lds_list_kanban_boards(client, *a, **k):
    return _safe(lambda: _impl_lds_list_kanban_boards(client, *a, **k))


def lds_get_kanban_overview(client, *a, **k):
    return _safe(lambda: _impl_lds_get_kanban_overview(client, *a, **k))


def lds_get_kanban_locations(client, *a, **k):
    return _safe(lambda: _impl_lds_get_kanban_locations(client, *a, **k))


def lds_diagnose_kanban_location(client, *a, **k):
    return _safe(lambda: _impl_lds_diagnose_kanban_location(client, *a, **k))
