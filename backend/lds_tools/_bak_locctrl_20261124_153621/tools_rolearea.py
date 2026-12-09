# -*- coding: utf-8 -*-
"""T11 查数据角色的库区绑定 / T12 设置数据角色的库区绑定

areaList 格式（源码 SysRoleServiceImpl.getRoleAreaList 第 262-264 行）：
  roleArea.setAreaId(Integer.valueOf(areaId.substring(1)));  // 去掉首字母转数字
  roleArea.setType(areaId.substring(0, 1));                  // 首字母作类型
  → "R1725514691" 表示 库区(R) + id 1725514691
  → "A123"        表示 区域(A) + id 123
"""
from lds_client import ToolResult, _ok, _msg
from tools_read import lds_list_refs


def _parse_area_token(tok):
    """拆 "R1725514691" 为 (type, areaId)"""
    if not tok or len(tok) < 2:
        return None, None
    t = tok[0]
    try:
        return t, int(tok[1:])
    except ValueError:
        return t, None


def _area_name_map(client, extra_ids=None):
    """库区 id → 编码/名称，用于把 id 翻译成人能看懂的东西。

    两个来源合并，缺一不可：
      1. getAllArea —— 一次拿全，但它硬过滤了 lock_enable=1
         （LdsAreaManageServiceImpl 第 142-149 行），
         lock_enable=0/NULL 的库区查不到。
      2. getAreaManage?id= —— 按 id 单查，不带 lock_enable 也不带数据权限过滤，
         用来补上第 1 步漏掉的锁定库区。

    只对「第 1 步查不到、且确实出现在角色绑定里」的少数 id 走第 2 步，
    不会因为一次调用打几百个请求。
    """
    st, js = client.list_all_areas()
    m = {}
    if _ok(js):
        for a in (js.get('data') or []):
            m[a.get('id')] = {'code': a.get('areaCode'), 'name': a.get('areaName')}

    for aid in (extra_ids or []):
        if aid in m:
            continue
        st2, js2 = client.get_area_by_id(aid)
        d = (js2 or {}).get('data') if _ok(js2) else None
        if isinstance(d, dict) and d.get('areaCode'):
            m[aid] = {'code': d.get('areaCode'), 'name': d.get('areaName')}
        else:
            m[aid] = None   # 明确标记为「真的查不到」
    return m


# ============ T11 · lds_get_role_areas ============
def lds_get_role_areas(client, role_id):
    """查一个数据角色绑了哪些库区。只读。"""
    st, js = client.get_role_areas(role_id)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查角色库区绑定失败：%s' % _msg(js))

    raw = js.get('data') or []

    # 先把要翻译的库区 id 挑出来，让 _area_name_map 知道要补查哪些
    wanted = [aid for t, aid in (_parse_area_token(x) for x in raw)
              if t == 'R' and aid is not None]
    names = _area_name_map(client, extra_ids=wanted)

    areas = []
    regions = []
    unknown = []
    for tok in raw:
        t, aid = _parse_area_token(tok)
        item = {'token': tok, 'type': t, 'areaId': aid}
        if t == 'R':
            info = names.get(aid)
            if info:
                item['code'] = info['code']
                item['name'] = info['name']
            else:
                item['code'] = None
                item['name'] = None
                unknown.append(aid)
            areas.append(item)
        elif t == 'A':
            regions.append(item)
        else:
            unknown.append(tok)

    data = {
        'roleId': role_id,
        'areaCount': len(areas),
        'areas': areas,
        'regionCount': len(regions),
        'regions': regions,
    }
    if unknown:
        data['unknown'] = unknown

    if not areas and not regions:
        msg = '这个数据角色没有绑定任何库区，等于看不到任何数据'
    else:
        names_str = '、'.join(str(a.get('name') or a.get('code') or a['areaId']) for a in areas[:8])
        msg = '这个数据角色绑定了 %d 个库区：%s%s' % (
            len(areas), names_str, (' 等' if len(areas) > 8 else ''))

    return ToolResult(True, data=data, message_for_user=msg,
                      warnings=(['有 %d 个库区 id 在系统里查不到' % len(unknown)] if unknown else []))


# ============ T12 · lds_set_role_areas（高危） ============
def lds_set_role_areas(client, role_id, area_ids, confirm=False, confirm_all=False):
    """设置一个数据角色绑的库区（全量覆盖，不是追加）。

    源码依据 SysRoleServiceImpl.updateAreaRole 第 160-162 行：
      sysRoleAreaService.remove(...eq("role_id", ...));   // 先删光
      sysRoleAreaService.saveBatch(sysRoleAreaList);        // 再按传入重建
    → 传空数组 = 解除全部绑定
    → 只传部分 = 其余全部丢失
    """
    if not confirm:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='这是全量覆盖操作，会替换掉该角色现有的全部库区绑定。'
                                           '请确认后传 confirm=True',
                          suggestions=['先用 lds_get_role_areas 看现有绑定，'
                                       '再决定新的完整列表'])

    # 1. 读现状
    cur = lds_get_role_areas(client, role_id)
    if not cur.ok:
        return ToolResult(False, error_code=cur.error_code,
                          message_for_user=cur.message_for_user)
    before = [a['token'] for a in cur.data['areas']] + \
             [r['token'] for r in cur.data['regions']]

    # 2. 组装 areaList（R + id）
    #    ⚠️ 必须把原有的 A 型（区域）token 原样带回去：
    #    updateAreaRole（SysRoleServiceImpl 第 160-162 行）是先 remove 全部
    #    sys_role_area 再 saveBatch，不管 type 是 R 还是 A。
    #    只传 R 会把角色的区域绑定静默删光（实测 roleId=36 有 49 条 A）。
    keep_regions = [t for t in before if t.startswith('A')]

    if isinstance(area_ids, int):
        area_ids = [area_ids]
    new_tokens = keep_regions + ['R%s' % int(x) for x in (area_ids or [])]

    # 3. 校验：库区是否真实存在
    #    同样要带 extra_ids，否则 lock_enable=0/NULL 的真实库区会被误判为「不存在」
    names = _area_name_map(client, extra_ids=[int(x) for x in (area_ids or [])])
    missing = [x for x in (area_ids or []) if not names.get(int(x))]
    if missing:
        return ToolResult(False, error_code='REF_NOT_EXISTS',
                          message_for_user='这些库区 id 不存在：%s' % ', '.join(str(m) for m in missing),
                          suggestions=['用 lds_list_refs(area) 查现有库区'])

    # 4. 拒绝清空库区（除非显式 confirm_all=True）
    #    注意：区域(A) token 会被原样保留，所以这里要看的是「库区列表是不是空的」，
    #    不是「new_tokens 是不是空的」。
    if not area_ids and not confirm_all:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='这样会解除该角色与全部库区的绑定，用户将看不到任何数据。'
                                           '如果确实要清空，请传 confirm_all=True',
                          suggestions=['如果只是想换一个库区，传新的完整列表即可'])

    # 5. 提交（需要角色基本信息，先查一次）
    st, js = client.update_role_areas_raw(role_id, new_tokens)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='设置库区绑定失败：%s' % _msg(js))

    # 6. 回读核对
    after = lds_get_role_areas(client, role_id)
    if not after.ok:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          message_for_user='已提交，但回读失败，需要人工确认',
                          suggestions=['到 LDS 界面核对角色库区绑定'])

    got = sorted(a['areaId'] for a in after.data['areas'])
    want = sorted(int(x) for x in (area_ids or []))

    if got != want:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          detail='期望=%s 实际=%s' % (want, got),
                          message_for_user='已提交，但回读结果与预期不一致，需要检查',
                          suggestions=['用 lds_get_role_areas 再查一次',
                                       '不要重复提交，先确认当前状态'])

    # 区域(A) 有没有被保住——这是本轮最容易静默出事的点
    regions_after = set(r['token'] for r in after.data['regions'])
    regions_lost = sorted(set(keep_regions) - regions_after)
    if regions_lost:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          detail='丢失的区域绑定=%s' % regions_lost,
                          message_for_user='库区绑好了，但这个角色原有的 %d 条区域(A)绑定没保住，需要人工恢复'
                                           % len(regions_lost),
                          suggestions=['到 LDS 界面重新勾上这些区域',
                                       '不要重复调用本工具，它修不好区域'])

    added = set(want) - set(int(t[1:]) for t in before if t.startswith('R'))
    removed = set(int(t[1:]) for t in before if t.startswith('R')) - set(want)

    msg = '已更新，现在绑定 %d 个库区' % len(got)
    if added:
        msg += '，新增 %d 个' % len(added)
    if removed:
        msg += '，移除 %d 个' % len(removed)

    msg += '，区域绑定 %d 条已保留' % len(keep_regions)

    return ToolResult(True,
                      data={'roleId': role_id,
                            'areasBefore': before,
                            'areasAfter': new_tokens,
                            'regionsKept': keep_regions,
                            'added': sorted(added),
                            'removed': sorted(removed),
                            'verified': True},
                      message_for_user=msg)