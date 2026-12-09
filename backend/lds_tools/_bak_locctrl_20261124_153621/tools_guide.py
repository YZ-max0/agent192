# -*- coding: utf-8 -*-
"""T9 整厂体检 / T10 下一步建议 —— 让 AI 能主动带路，而不只是被动回答"""
from lds_client import ToolResult, _ok, _msg
from tools_read import lds_get_user, lds_list_refs


# ============ T9 · lds_check_factory ============
def lds_check_factory(client, factory_id=None):
    """整厂体检：把某个工厂下的角色、用户、绑定全查一遍，给出问题清单。

    这是「AI 主动引导」的基础——不知道现状，就没法告诉人下一步做什么。
    """
    # 1. 参照数据
    facs = lds_list_refs(client, 'factory')
    if not facs.ok:
        return ToolResult(False, error_code='API_ERROR',
                          message_for_user='查询工厂失败：%s' % facs.message_for_user)
    factories = facs.data or []
    if factory_id is None:
        if len(factories) == 1:
            factory_id = factories[0]['id']
        elif not factories:
            return ToolResult(False, error_code='REF_NOT_EXISTS',
                              message_for_user='系统里没有任何工厂')
        else:
            return ToolResult(True,
                              data={'need_select': True, 'factories': factories},
                              message_for_user='系统里有 %d 个工厂，请先指定要体检哪一个'
                                               % len(factories))
    target = next((f for f in factories if f['id'] == factory_id), None)
    if target is None:
        return ToolResult(False, error_code='REF_NOT_EXISTS',
                          message_for_user='工厂 %s 不存在' % factory_id,
                          suggestions=['可用工厂：' + ', '.join(
                              '%s(%s)' % (f['name'], f['id']) for f in factories)])

    # 2. 角色
    menus = lds_list_refs(client, 'menuRole')
    datas = lds_list_refs(client, 'dataRole')
    areas = lds_list_refs(client, 'area')
    menu_list = menus.data or []
    data_list = datas.data or []
    area_list = areas.data or []

    # 3. 该工厂下的用户
    r = lds_list_refs(client, 'group')
    groups = r.data or []

    st, js = client.users_by_factory(factory_id)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR',
                          message_for_user='查询工厂用户失败：%s' % _msg(js))
    fac_users = (js.get('data') or {})
    user_ids = [int(k) for k in fac_users.keys()]

    # 4. 逐个体检（只查该工厂用户，避免全量太慢）
    findings = []
    healthy = 0
    for uid in user_ids:
        u = lds_get_user(client, user_id=uid)
        if not u.ok:
            findings.append({'userId': uid, 'level': 'ERROR',
                             'code': 'USER_UNREADABLE',
                             'message': fac_users.get(str(uid)) or str(uid)})
            continue
        d = u.data
        b = next((x for x in d['bindings'] if x['factoryId'] == factory_id), None)
        if b is None:
            findings.append({'userId': uid, 'userName': d['userName'],
                             'level': 'ERROR', 'code': 'NO_FACTORY_BINDING',
                             'message': '未绑定本工厂'})
            continue
        problems = []
        if not b.get('menuRoleIds'):
            problems.append(('NO_MENU_ROLE', '缺菜单角色'))
        if not b.get('dataRoleIds'):
            problems.append(('NO_DATA_ROLE', '缺数据角色'))
        if d.get('status') == 0:
            problems.append(('DISABLED', '账号已禁用'))
        if problems:
            for code, msg in problems:
                findings.append({'userId': uid, 'userName': d['userName'],
                                 'level': 'ERROR', 'code': code, 'message': msg})
        else:
            healthy += 1
        if d['health'].get('factoryNameStale'):
            findings.append({'userId': uid, 'userName': d['userName'],
                             'level': 'INFO', 'code': 'FACTORY_NAME_STALE',
                             'message': '绑定里工厂名是旧快照'})

    # 5. 全局性问题
    global_findings = []
    if not menu_list:
        global_findings.append({'level': 'ERROR', 'code': 'NO_MENU_ROLE_DEFINED',
                                'message': '系统里一个菜单角色都没有，无法给任何人配权限'})
    if not data_list:
        global_findings.append({'level': 'ERROR', 'code': 'NO_DATA_ROLE_DEFINED',
                                'message': '系统里一个数据角色都没有'})
    if not area_list:
        global_findings.append({'level': 'WARN', 'code': 'NO_AREA_DEFINED',
                                'message': '系统里没有库区，数据角色绑不了库区'})

    err = [f for f in findings if f['level'] == 'ERROR']
    warn = [f for f in findings if f['level'] == 'INFO']
    overall = 'ERROR' if (err or any(g['level'] == 'ERROR' for g in global_findings)) else (
        'WARN' if warn or global_findings else 'OK')

    data = {
        'factory': target,
        'scope': {
            'users': len(user_ids),
            'healthyUsers': healthy,
            'menuRoles': len(menu_list),
            'dataRoles': len(data_list),
            'areas': len(area_list),
            'groups': len(groups),
        },
        'overall': overall,
        'findings': findings,
        'globalFindings': global_findings,
    }

    if overall == 'OK':
        msg = '工厂 %s 配置完整：%d 个用户全部配好，%d 个菜单角色、%d 个数据角色' % (
            target['name'], len(user_ids), len(menu_list), len(data_list))
    else:
        msg = '工厂 %s 体检结果：%d 个用户中 %d 个有问题，%d 个正常' % (
            target['name'], len(user_ids), len({f['userId'] for f in err}), healthy)
        if global_findings:
            msg += '；另有 %d 项全局问题' % len(global_findings)

    return ToolResult(True, data=data, message_for_user=msg,
                      warnings=['%s：%s' % (g['code'], g['message']) for g in global_findings])


# ============ T10 · lds_suggest_next ============
# code 必须与 lds_check_factory 实际产出的 code 完全一致，否则匹配不上
_STEP_ORDER = [
    ('NO_MENU_ROLE_DEFINED', '先把菜单角色建起来', '没有菜单角色，任何人都看不到功能入口'),
    ('NO_DATA_ROLE_DEFINED', '先把数据角色建起来', '没有数据角色，任何人都看不到库区数据'),
    ('USER_UNREADABLE', '处理查不出来的用户', '这类账号连基础信息都读不到，无法判断状态'),
    ('NO_MENU_ROLE', '给用户补菜单角色', '有账号没菜单角色，登录后看不到功能入口'),
    ('NO_DATA_ROLE', '给用户补数据角色', '有账号没数据角色，登录后看不到库区'),
    ('NO_FACTORY_BINDING', '给用户补绑工厂', '不绑工厂，登录后界面全空'),
    ('DISABLED', '确认禁用账号是否需要恢复', '禁用账号无法登录'),
    ('NO_AREA_DEFINED', '先建库区', '没有库区，数据角色绑不了任何数据范围'),
    ('FACTORY_NAME_STALE', '核对工厂名快照（不急）', '不影响功能，只是显示旧名字'),
]


def lds_suggest_next(client, factory_id=None):
    """基于整厂体检结果，给出「下一步该做什么」，并按优先级排序。

    这是「正向引导」的核心——不等人问，主动告诉人该干什么。
    """
    chk = lds_check_factory(client, factory_id=factory_id)
    if not chk.ok:
        return chk
    d = chk.data
    if d.get('need_select'):
        return ToolResult(True, data=d,
                          message_for_user='系统里有多个工厂，请先指定要处理哪一个')

    findings = d['findings']
    glob = d['globalFindings']
    by_code = {}
    for f in findings + glob:
        by_code.setdefault(f['code'], []).append(f)

    # 按顺序汇总待办
    todos = []
    for code, title, why in _STEP_ORDER:
        hits = by_code.get(code)
        if not hits:
            continue
        names = [h.get('userName') or h.get('message') for h in hits[:6]]
        more = len(hits) - 6
        todos.append({
            'code': code,
            'priority': len(todos) + 1,
            'title': title,
            'why': why,
            'count': len(hits),
            'targets': names,
            'moreCount': more if more > 0 else 0,
        })

    # 定结论
    if not todos:
        if d['overall'] == 'OK':
            verdict = 'DONE'
            msg = '工厂 %s 配置是完整的，没有待办事项。' % d['factory']['name']
            nxt = ('可以开始配下一个模块了吗？比如库区、容器类型、物料',)
        else:
            verdict = 'MINOR'
            msg = '没有必须处理的问题，只有一些提示项。'
            nxt = ('可以先不管，或者按提示逐条核对',)
        data = {'factory': d['factory'], 'verdict': verdict, 'todos': [],
                'nextActions': list(nxt), 'scope': d['scope']}
        return ToolResult(True, data=data, message_for_user=msg)

    worst = todos[0]
    urgent_codes = ('NO_MENU_ROLE_DEFINED', 'NO_DATA_ROLE_DEFINED', 'USER_UNREADABLE')
    verdict = 'URGENT' if worst['code'] in urgent_codes else 'HAS_WORK'
    msg = '共 %d 类待办。最该先做：%s（涉及 %d 处）。原因：%s' % (
        len(todos), worst['title'], worst['count'], worst['why'])

    return ToolResult(
        True,
        data={'factory': d['factory'], 'verdict': verdict,
              'todos': todos, 'scope': d['scope'],
              'overall': d['overall']},
        message_for_user=msg)
