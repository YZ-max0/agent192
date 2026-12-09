# -*- coding: utf-8 -*-
"""只读工具 T1 / T2 / T3 / T8"""
from lds_client import ToolResult, _ok, _msg


# ============ T1 · lds_get_user ============
def lds_get_user(client, user_id=None, user_name=None):
    """读一个用户的完整信息。所有写操作的前置。"""
    if user_id is None and user_name is None:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 userId 或 userName')

    warnings = []

    # 若给的是 userName，先解析出 id
    if user_id is None:
        st, js = client.list_users_raw(userName=user_name)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询用户列表失败')
        recs = ((js.get('data') or {}).get('records') or [])
        exact = [r for r in recs if r.get('userName') == user_name]
        if not exact:
            return ToolResult(False, error_code='USER_NOT_FOUND',
                              message_for_user='没找到账号为 %s 的用户' % user_name,
                              suggestions=['请确认账号拼写', '可以用 lds_find_user 模糊查找'])
        user_id = exact[0]['id']

    # 详情接口：对无角色用户/不存在 id 均返回 500，必须容错
    detail_failed = False
    base = {}
    st, js = client.get_user_detail_raw(user_id)
    if st == 200 and _ok(js) and js.get('data'):
        d = js['data']
        base = {
            'id': d.get('id'),
            'userName': d.get('userName'),
            'name': d.get('name'),
            'status': d.get('status'),
            'position': d.get('position'),
            'contact': d.get('contact'),
            'email': d.get('email'),
            'remark': d.get('remark'),
        }
    else:
        detail_failed = True
        # 退路：从列表里找
        st2, js2 = client.list_users_raw(userName=user_name if user_name else None)
        recs = ((js2 or {}).get('data') or {}).get('records') or []
        hit = [r for r in recs if r.get('id') == user_id]
        if hit:
            r = hit[0]
            base = {
                'id': r.get('id'), 'userName': r.get('userName'), 'name': r.get('name'),
                'status': r.get('status'), 'position': r.get('position'),
                'contact': r.get('contact'), 'email': r.get('email'),
                'remark': r.get('remark'),
            }
        elif not user_name:
            return ToolResult(False, error_code='USER_NOT_FOUND',
                              message_for_user='没找到 ID 为 %s 的用户' % user_id)

    # 绑定（稳定接口）
    st, js = client.get_user_bindings(user_id)
    raw_bindings = (js or {}).get('data') or [] if _ok(js) else []

    # 工厂真实名映射
    st, js = client.list_factories()
    fac_name = {}
    if _ok(js):
        for f in ((js.get('data') or {}).get('records') or []):
            fac_name[f.get('id')] = f.get('factoryName')

    bindings = []
    has_menu = has_data = False
    stale = False
    for b in raw_bindings:
        fid = b.get('factoryId')
        actual = fac_name.get(fid)
        if b.get('factoryName') and actual and b.get('factoryName') != actual:
            stale = True
        m = b.get('menuRoleId') or []
        d = b.get('dataRoleId') or []
        if m:
            has_menu = True
        if d:
            has_data = True
        bindings.append({
            'factoryId': fid,
            'factoryName': b.get('factoryName'),
            'factoryNameActual': actual,
            'menuRoleIds': m, 'menuRoleNames': b.get('menuRoleName') or [],
            'dataRoleIds': d, 'dataRoleNames': b.get('dataRoleName') or [],
            'idCard': b.get('idCard'),
        })

    if not bindings:
        warnings.append('该用户未绑定任何工厂')
    if not has_menu:
        warnings.append('该用户未绑定任何菜单角色')
    if not has_data:
        warnings.append('该用户未绑定任何数据角色')
    if stale:
        warnings.append('绑定里的工厂名是旧快照，不影响功能')

    data = dict(base)
    data.update({
        'detailApiFailed': detail_failed,
        'bindings': bindings,
        'health': {
            'hasMenuRole': has_menu,
            'hasDataRole': has_data,
            'factoryNameStale': stale,
        },
    })

    msg = '已读取用户 %s' % (base.get('userName') or user_id)
    if detail_failed:
        msg = '已读取用户 %s（基础信息查询报错，说明该用户没有角色，这是已知问题）' % (base.get('userName') or user_id)

    return ToolResult(True, data=data, message_for_user=msg, warnings=warnings)


# ============ T2 · lds_find_user ============
def lds_find_user(client, keyword=None, factory_id=None, group_id=None,
                  status=None, limit=20):
    """按条件找人。三个条件走不同接口，因为 LDS 的过滤能力分散在不同接口。"""
    limit = min(int(limit or 20), 100)
    candidates = None   # dict: id -> row

    # 条件1：group_id → 必须用 userGroup/userList
    if group_id is not None:
        st, js = client.users_by_group(group_id)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询用户组成员失败')
        rows = (js.get('data') or [])
        candidates = {}
        for r in rows:
            candidates[r.get('id')] = {
                'id': r.get('id'), 'userName': r.get('userName'),
                'name': r.get('realName'), 'linkId': r.get('id'),
            }

    # 条件2：factory_id → 必须用 getUsers
    if factory_id is not None:
        st, js = client.users_by_factory(factory_id)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询工厂用户失败')
        m = (js.get('data') or {})
        fac_map = {int(k): v for k, v in m.items()}
        if candidates is None:
            candidates = {uid: {'id': uid, 'name': nm} for uid, nm in fac_map.items()}
        else:
            candidates = {k: v for k, v in candidates.items() if k in fac_map}

    # 条件3：keyword → 用 getUserList
    if keyword:
        st, js = client.list_users_raw(userName=keyword)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询用户列表失败')
        recs = ((js.get('data') or {}).get('records') or [])
        st2, js2 = client.list_users_raw(page_size=200)
        recs2 = (((js2 or {}).get('data') or {}).get('records') or [])
        allrecs = {r['id']: r for r in recs + recs2}
        matched = {rid: allrecs[rid] for rid in allrecs
                   if keyword.lower() in str(allrecs[rid].get('userName') or '').lower()
                   or keyword in str(allrecs[rid].get('name') or '')}
        if candidates is None:
            candidates = {k: {'id': k, 'userName': v.get('userName'), 'name': v.get('name')}
                          for k, v in matched.items()}
        else:
            candidates = {k: v for k, v in candidates.items() if k in matched}

    if candidates is None:
        # 无条件：全量
        st, js = client.list_users_raw(page_size=200)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询用户列表失败')
        recs = ((js.get('data') or {}).get('records') or [])
        total = ((js.get('data') or {}).get('total') or 0)
        if total > len(recs):
            # 单页取不全，再取一页（最多 200 条）
            st2, js2 = client.list_users_raw(page_size=200)
            if _ok(js2):
                recs = ((js2.get('data') or {}).get('records') or [])
        candidates = {r['id']: {'id': r['id'], 'userName': r.get('userName'),
                                'name': r.get('name'), 'status': r.get('status')}
                      for r in recs}
        if total > limit:
            # 关键：给前 N 个，并标记还有更多，而不是返回空数组
            head = list(candidates.values())[:limit]
            return ToolResult(True,
                              data={'total': total, 'returned': len(head),
                                    'users': head, 'truncated': True},
                              message_for_user='共 %d 个用户，先列出前 %d 个；'
                                               '要看特定的人请补充筛选条件'
                                               % (total, len(head)))

    # status 过滤
    if status is not None:
        st, js = client.list_users_raw(page_size=200)
        if _ok(js):
            st_map = {r['id']: r.get('status')
                      for r in (((js.get('data') or {}).get('records')) or [])}
            candidates = {k: v for k, v in candidates.items()
                          if st_map.get(k) == status}

    users = list(candidates.values())[:limit]
    return ToolResult(True,
                      data={'total': len(candidates), 'users': users,
                            'truncated': len(candidates) > limit},
                      message_for_user='找到 %d 个用户' % len(candidates))


# ============ T3 · lds_list_refs ============
_REF_TYPES = ('factory', 'menuRole', 'dataRole', 'area', 'group')


def lds_list_refs(client, ref_type, keyword=None):
    """查参照数据。AI 出方案前必须调。"""
    if ref_type not in _REF_TYPES:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='不支持的类型 %s' % ref_type,
                          suggestions=['可用类型：' + ', '.join(_REF_TYPES)])

    out = []
    visible = None   # 仅 area 分支填充：权限过滤后的可见集合

    if ref_type == 'factory':
        st, js = client.list_factories()
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询工厂失败')
        for r in ((js.get('data') or {}).get('records') or []):
            if (r.get('status') or 0) != 1:
                continue
            out.append({'id': r.get('id'), 'code': r.get('factoryCode'),
                        'name': r.get('factoryName'), 'type': 'factory'})

    elif ref_type == 'menuRole':
        st, js = client.list_menu_roles()
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询菜单角色失败')
        for r in ((js.get('data') or {}).get('records') or []):
            if (r.get('status') or 0) != 1:
                continue
            out.append({'id': r.get('id'), 'code': r.get('roleCode'),
                        'name': r.get('roleName'), 'type': 'menuRole'})

    elif ref_type == 'dataRole':
        st, js = client.list_data_roles()
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询数据角色失败')
        for r in ((js.get('data') or {}).get('records') or []):
            if (r.get('status') or 0) != 1:
                continue
            out.append({'id': r.get('id'), 'code': r.get('roleCode'),
                        'name': r.get('roleName'), 'type': 'dataRole'})

    elif ref_type == 'area':
        # 用 getAllArea 而不是 area/page：
        #   area/page 带数据权限过滤（LdsAreaManageServiceImpl 第 94-100、110 行），
        #   登录人数据角色没绑库区时直接返回 total=0，AI 就看不见任何库区，
        #   而「给角色绑库区」这件事恰恰要求先看见全部可勾选项。
        # getAllArea（第 142-149 行）与 LDS 界面那个库区树同源，才是要勾的清单。
        st, js = client.list_all_areas()
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询库区失败')
        rows = js.get('data') or []
        for r in rows:
            out.append({'id': r.get('id'), 'code': r.get('areaCode'),
                        'name': r.get('areaName'), 'type': 'area',
                        'factoryArea': r.get('factoryAreaName')})

        # 同时探一次权限过滤后的集合，用于提示「这里面有多少个你账号本来看不到」
        st2, js2 = client.list_areas(page_size=1000)
        visible = None
        if _ok(js2):
            visible = {r.get('id') for r in
                       ((js2.get('data') or {}).get('records') or [])}

    elif ref_type == 'group':
        st, js = client.list_groups()
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='查询用户组失败')
        for r in (js.get('data') or []):
            out.append({'id': r.get('id'), 'code': r.get('groupCode'),
                        'name': r.get('groupName'), 'type': 'group'})

    if keyword:
        kw = keyword.lower()
        out = [x for x in out if kw in str(x.get('code') or '').lower()
               or kw in str(x.get('name') or '').lower()]

    warns = []
    if ref_type == 'area' and visible is not None:
        hidden = len(out) - len([x for x in out if x['id'] in visible])
        if hidden > 0:
            warns.append(
                '这里有 %d 个库区超出了你登录账号的数据权限范围。'
                '这是正常的：绑库区就是要把「本来看不到」的库区授权给别人。' % hidden)
        if len(out) < 3 and not keyword:
            warns.append(
                '库区总数偏少（%d 个）。若与现场不符，先确认工厂区域(factoryAreaId)是否配全。'
                % len(out))

    return ToolResult(True, data=out, warnings=warns,
                      message_for_user='找到 %d 个%s' % (
                          len(out),
                          {'factory': '工厂', 'menuRole': '菜单角色',
                           'dataRole': '数据角色', 'area': '库区',
                           'group': '用户组'}[ref_type]))


# ============ T8 · lds_diagnose_user ============
def lds_diagnose_user(client, user_id=None, user_name=None):
    """诊断用户权限问题。专治「登进去空白」。"""
    r = lds_get_user(client, user_id=user_id, user_name=user_name)
    if not r.ok:
        return ToolResult(False, error_code=r.error_code,
                          message_for_user=r.message_for_user,
                          suggestions=r.suggestions)

    u = r.data
    findings = []
    severity = 'OK'
    verdict = 'HEALTHY'

    if u.get('status') == 0:
        findings.append({'code': 'DISABLED', 'level': 'ERROR',
                         'message': '账号已被禁用'})
        verdict, severity = 'DISABLED', 'ERROR'

    elif not u.get('bindings'):
        findings.append({'code': 'NO_FACTORY_BINDING', 'level': 'ERROR',
                         'message': '未绑定任何工厂'})
        verdict, severity = 'NO_FACTORY_BINDING', 'ERROR'

    else:
        miss_menu = [b for b in u['bindings'] if not b.get('menuRoleIds')]
        miss_data = [b for b in u['bindings'] if not b.get('dataRoleIds')]

        if miss_menu and miss_data:
            verdict, severity = 'MISSING_BOTH_ROLES', 'ERROR'
        elif miss_menu:
            verdict, severity = 'MISSING_MENU_ROLE', 'ERROR'
        elif miss_data:
            verdict, severity = 'MISSING_DATA_ROLE', 'ERROR'

        for b in miss_menu:
            findings.append({'code': 'NO_MENU_ROLE', 'level': 'ERROR',
                             'message': '工厂 %s 下没有菜单角色'
                                        % (b.get('factoryNameActual') or b.get('factoryId'))})
        for b in miss_data:
            findings.append({'code': 'NO_DATA_ROLE', 'level': 'ERROR',
                             'message': '工厂 %s 下没有数据角色'
                                        % (b.get('factoryNameActual') or b.get('factoryId'))})

    if u.get('health', {}).get('factoryNameStale'):
        findings.append({'code': 'FACTORY_NAME_STALE', 'level': 'INFO',
                         'message': '绑定里工厂名是旧快照，不影响功能'})
        if severity == 'OK':
            verdict, severity = 'ONLY_WARNINGS', 'INFO'

    fix_plan = []
    if verdict in ('MISSING_MENU_ROLE', 'MISSING_BOTH_ROLES'):
        fix_plan.append('为该用户补绑菜单角色')
    if verdict in ('MISSING_DATA_ROLE', 'MISSING_BOTH_ROLES'):
        fix_plan.append('为该用户补绑数据角色')
    if fix_plan:
        fix_plan.append('补绑时必须带完整 factoryRoleList，否则会清空现有权限')
    if verdict == 'NO_FACTORY_BINDING':
        fix_plan.append('先给该用户绑定工厂，再绑角色')
    if verdict == 'DISABLED':
        fix_plan.append('把状态改回启用')

    human = {
        'HEALTHY': '这个用户的配置是完整的。',
        'ONLY_WARNINGS': '用户能用，只是绑定里的工厂名是旧快照，不影响功能。',
        'DISABLED': '这个账号被禁用了，所以登不进去。',
        'NO_FACTORY_BINDING': '这个用户没绑任何工厂，登录后界面会全空白。',
        'MISSING_MENU_ROLE': '这个用户没有菜单角色，登录后看不到任何功能入口。',
        'MISSING_DATA_ROLE': '这个用户没有数据角色，登录成功但看不到库区数据。',
        'MISSING_BOTH_ROLES': '这个用户能登录，但菜单角色和数据角色都没配，所以进去什么都看不到。',
    }.get(verdict, '诊断完成。')

    return ToolResult(True,
                      data={'user': {'id': u.get('id'), 'userName': u.get('userName'),
                                     'name': u.get('name')},
                            'verdict': verdict, 'severity': severity,
                            'findings': findings, 'fix_plan': fix_plan},
                      message_for_user=human)
