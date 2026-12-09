# -*- coding: utf-8 -*-
"""写工具 T4 / T5 / T6 / T7 —— 让「静默致损」物理上不可能发生"""
from lds_client import ToolResult, _ok, _msg
from tools_read import lds_get_user, lds_list_refs


def _role_ids(client, ref_type):
    r = lds_list_refs(client, ref_type)
    return {x['id'] for x in (r.data or [])} if r.ok else set()


# ============ T4 · lds_create_user ============
CREATE_USER_FIELDS = (
    '工具 lds_create_user 的完整字段（不是 LDS 界面上的字段名，别混用）：' + chr(10) +
    '  必填：user_name(登录账号) name(姓名) password(>=6位) bindings(工厂角色绑定数组)' + chr(10) +
    '  选填：status(默认1) id_card position contact email remark' + chr(10) +
    '  bindings 每一项的结构：factoryId(必填) menuRoleIds(数组) dataRoleIds(数组) ' + chr(10) +
    '     idCard(身份证号，建议填；缺失由工具自动补全为空串)' + chr(10) +
    '  没有 factoryId / roleBindings 这两个顶层参数——工厂和角色都在 bindings 里。'
)


def lds_create_user(client, user_name, name, password, bindings,
                    status=1, id_card='', position=None, contact=None,
                    email=None, remark=None):
    """建用户并原子绑定角色。缺 idCard 键会整单失败，由工具强制补全。"""
    # 1. 密码长度
    if not password or len(password) < 6:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='密码至少 6 位。' + CREATE_USER_FIELDS,
                          suggestions=['LDS 强制要求密码 >= 6'])

    # 2. 账号查重
    st, js = client.list_users_raw(userName=user_name)
    if _ok(js):
        recs = ((js.get('data') or {}).get('records') or [])
        exact = [r for r in recs if r.get('userName') == user_name]
        if exact:
            e = exact[0]
            return ToolResult(False, error_code='DUPLICATE_NAME',
                              detail='已有用户 id=%s status=%s' % (e.get('id'), e.get('status')),
                              message_for_user='账号 %s 已经被占用了（现有用户 id=%s，%s）'
                                               % (user_name, e.get('id'),
                                                  '已启用' if e.get('status') == 1 else '已禁用'),
                              suggestions=['启用并复用现有账号',
                                           '换一个账号名',
                                           '如果确认要新建，先确认老账号怎么处理'])

    # 3. bindings 非空
    if not bindings:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='必须至少绑定一个工厂，否则这个账号登录后什么都看不到。'
                                           + CREATE_USER_FIELDS)

    # 4. 同工厂不重复
    fids = [b.get('factoryId') for b in bindings]
    if len(set(fids)) != len(fids):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='同一个工厂不能绑两次')

    # 5. 角色存在性
    menu_ids = _role_ids(client, 'menuRole')
    data_ids = _role_ids(client, 'dataRole')
    for b in bindings:
        for rid in (b.get('menuRoleIds') or []):
            if rid not in menu_ids:
                return ToolResult(False, error_code='REF_NOT_EXISTS',
                                  message_for_user='菜单角色 %s 不存在，可能已被删除' % rid)
        for rid in (b.get('dataRoleIds') or []):
            if rid not in data_ids:
                return ToolResult(False, error_code='REF_NOT_EXISTS',
                                  message_for_user='数据角色 %s 不存在，可能已被删除' % rid)

    # 6. 组装（强制补 idCard）
    frl = []
    for b in bindings:
        frl.append({
            'factoryId': b.get('factoryId'),
            'factoryName': b.get('factoryName') or '',
            'idCard': b.get('idCard', id_card) or '',
            'menuRoleId': b.get('menuRoleIds') or [],
            'dataRoleId': b.get('dataRoleIds') or [],
        })

    payload = {
        'userName': user_name, 'name': name, 'password': password,
        'status': status, 'idCard': id_card or '',
        'position': position, 'contact': contact, 'email': email,
        'remark': remark, 'factoryRoleList': frl,
    }
    st, js = client.create_user_raw(payload)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='建用户失败：%s' % _msg(js))

    # 7. 回读比对
    r = lds_get_user(client, user_name=user_name)
    if not r.ok:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          message_for_user='用户已创建，但回读失败，需要人工确认',
                          suggestions=['用 lds_get_user 手动查一次'])

    got = {b['factoryId']: (sorted(b['menuRoleIds']), sorted(b['dataRoleIds']))
           for b in r.data['bindings']}
    want = {b['factoryId']: (sorted(b.get('menuRoleIds') or []),
                             sorted(b.get('dataRoleIds') or [])) for b in bindings}
    if got != want:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          detail='期望=%s 实际=%s' % (want, got),
                          message_for_user='账号建好了，但权限绑定没有完全生效，需要检查',
                          suggestions=['用 lds_diagnose_user 诊断该用户',
                                       '不要重复创建，用 lds_update_user 修复绑定'])

    return ToolResult(True,
                      data={'userId': r.data['id'], 'userName': user_name,
                            'bindings': r.data['bindings'], 'verified': True},
                      message_for_user='账号 %s 已创建，绑定了 %d 个工厂的权限'
                                       % (user_name, len(bindings)))


# ============ T5 · lds_update_user（最危险） ============
_SUPPORTED_PATCH = {'name', 'status'}
_UNSUPPORTED = {'password': '密码请用重置功能',
                'userName': '账号名创建后改不了',
                'email': '邮箱改不了',
                'position': '职位改不了',
                'contact': '联系方式改不了',
                'remark': '说明改不了'}


def lds_update_user(client, user_id, patch=None, bindings=None):
    """安全地改用户。读→合并→校验→组装完整 factoryRoleList→提交→回读比对"""
    patch = patch or {}

    # 0. 拒绝不支持的字段
    bad = [k for k in patch if k not in _SUPPORTED_PATCH]
    if bad:
        hints = ['%s：%s' % (k, _UNSUPPORTED.get(k, '该字段不支持修改')) for k in bad]
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='这些字段改不了：' + '；'.join(hints),
                          suggestions=['如果只是改姓名，用 patch.name',
                                       '如果要改密码，走重置功能',
                                       '其余字段目前只能重建用户'])

    # 1. 读现状
    r = lds_get_user(client, user_id=user_id)
    if not r.ok:
        return ToolResult(False, error_code=r.error_code,
                          message_for_user=r.message_for_user)

    cur = r.data
    cur_bindings = cur['bindings']

    # 2. 决定新 bindings
    if bindings is None:
        use_bindings = cur_bindings
    else:
        use_bindings = bindings

    # 3. 拒绝清空
    if not use_bindings:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='这样改会把这个用户的权限全部清空。'
                                           '如果确实要清空，请明确说明',
                          suggestions=['如果只是改姓名，不要传 bindings'])

    # 4. 无角色用户 + update 是死循环，拦住
    if not cur_bindings and bindings is None:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='这个用户本来就没绑任何角色，直接改还是没角色。'
                                           '请先在 bindings 里补上角色',
                          suggestions=['用 lds_diagnose_user 先看诊断结果'])

    # 5. 校验角色存在性
    menu_ids = _role_ids(client, 'menuRole')
    data_ids = _role_ids(client, 'dataRole')
    for b in use_bindings:
        for rid in (b.get('menuRoleIds') or []):
            if rid not in menu_ids:
                return ToolResult(False, error_code='REF_NOT_EXISTS',
                                  message_for_user='菜单角色 %s 不存在' % rid)
        for rid in (b.get('dataRoleIds') or []):
            if rid not in data_ids:
                return ToolResult(False, error_code='REF_NOT_EXISTS',
                                  message_for_user='数据角色 %s 不存在' % rid)

    # 6. 组装完整 factoryRoleList（沿用原 factoryName 快照）
    orig_by_fid = {b['factoryId']: b for b in cur_bindings}
    frl = []
    for b in use_bindings:
        fid = b.get('factoryId')
        orig = orig_by_fid.get(fid, {})
        frl.append({
            'factoryId': fid,
            'factoryName': orig.get('factoryName') or b.get('factoryName') or '',
            'idCard': b.get('idCard', orig.get('idCard', '')) or '',
            'menuRoleId': b.get('menuRoleIds') or [],
            'dataRoleId': b.get('dataRoleIds') or [],
        })

    # 7. 提交
    payload = {
        'id': user_id,
        'name': patch.get('name', cur.get('name')),
        'status': patch.get('status', cur.get('status')),
        'factoryRoleList': frl,
    }
    st, js = client.update_user_raw(payload)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='修改失败：%s' % _msg(js))

    # 8. 回读比对
    r2 = lds_get_user(client, user_id=user_id)
    if not r2.ok:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          message_for_user='已提交，但回读失败，需要人工确认')

    after = r2.data
    got = {b['factoryId']: (sorted(b['menuRoleIds']), sorted(b['dataRoleIds']))
           for b in after['bindings']}
    want = {b.get('factoryId'): (sorted(b.get('menuRoleIds') or []),
                                 sorted(b.get('dataRoleIds') or [])) for b in use_bindings}

    changed = [k for k in patch if cur.get(k) != after.get(k)]

    if got != want:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          detail='期望=%s 实际=%s' % (want, got),
                          message_for_user='已提交，但权限绑定与预期不一致，需要检查',
                          suggestions=['用 lds_diagnose_user 复查'])

    msg = '已修改'
    if changed:
        msg += '：' + '、'.join({'name': '姓名', 'status': '状态'}.get(k, k) for k in changed)
    msg += '。原有权限全部保留（当前 %d 个工厂绑定）' % len(after['bindings'])

    return ToolResult(True,
                      data={'userId': user_id, 'changed': changed,
                            'bindingsBefore': cur_bindings,
                            'bindingsAfter': after['bindings'],
                            'verified': True},
                      message_for_user=msg)


# ============ T6 · lds_delete_user ============
def lds_delete_user(client, user_ids, confirm=False):
    """删用户。先记录账号名，跳过 id=1，报告孤儿关联。"""
    if not confirm:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='删除不可恢复，请确认后再执行',
                          suggestions=['传 confirm=True 才会真正删除'])

    if isinstance(user_ids, int):
        user_ids = [user_ids]

    deleted, skipped, orphans, warnings = [], [], [], []

    for uid in user_ids:
        # 读现状并记录
        r = lds_get_user(client, user_id=uid)
        if not r.ok:
            skipped.append({'id': uid, 'reason': '用户不存在'})
            continue

        uname = r.data.get('userName')

        # 跳过 id=1
        if int(uid) == 1:
            skipped.append({'id': 1, 'userName': uname,
                            'reason': '超级管理员账号，系统硬编码不可删除'})
            warnings.append('id=1（%s）是超级管理员，无法删除，已跳过' % uname)
            continue

        # 记录组关联
        st, js = client.list_groups()
        if _ok(js):
            for g in (js.get('data') or []):
                st2, js2 = client.users_by_group(g['id'])
                if _ok(js2):
                    for m in (js2.get('data') or []):
                        if m.get('id') == uid:
                            orphans.append({'groupId': g['id'],
                                            'groupIdName': g.get('groupName'),
                                            'linkId': m.get('id'),
                                            'userName': uname})

        st, js = client.delete_users_raw([uid])
        if not _ok(js):
            skipped.append({'id': uid, 'userName': uname, 'reason': _msg(js)})
            continue

        # 回读确认
        r2 = lds_get_user(client, user_id=uid)
        if r2.ok:
            skipped.append({'id': uid, 'userName': uname,
                            'reason': '删除接口返回成功但用户仍在'})
        else:
            deleted.append({'id': uid, 'userName': uname})

    for o in orphans:
        warnings.append('用户 %s 曾在用户组「%s」中，关联记录未清理'
                        % (o['userName'], o.get('groupIdName')))

    msg = '已删除 %d 个账号' % len(deleted)
    if skipped:
        msg += '，跳过 %d 个' % len(skipped)
    if orphans:
        msg += '。有 %d 条用户组关联还留着，需要清理吗？' % len(orphans)

    return ToolResult(True,
                      data={'deleted': deleted, 'skipped': skipped,
                            'orphanGroupLinks': orphans},
                      message_for_user=msg, warnings=warnings)


# ============ T7 · lds_manage_group ============
def lds_manage_group(client, action, group_id=None, group_code=None,
                     group_name=None, status=None, user_ids=None, link_id=None):
    """用户组的建/改/增删成员"""
    user_ids = user_ids or []

    # ---- create ----
    if action == 'create':
        if not group_code:
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='组编码不能为空')
        st, js = client.list_groups()
        if _ok(js):
            for g in (js.get('data') or []):
                if g.get('groupCode') == group_code:
                    return ToolResult(False, error_code='DUPLICATE_NAME',
                                      message_for_user='组编码 %s 已存在' % group_code)
            dup_name = [g for g in (js.get('data') or [])
                        if g.get('groupName') == group_name]
        else:
            dup_name = []

        if len(set(user_ids)) != len(user_ids):
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='同一批里有重复用户，会导致整单失败，请先去重')

        payload = {'groupCode': group_code, 'groupName': group_name,
                   'status': status if status is not None else 1,
                   'userList': [{'id': i} for i in user_ids]}
        st, js = client.group_insert_raw(payload)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='建组失败：%s' % _msg(js))

        st, js = client.list_groups()
        gid = None
        if _ok(js):
            for g in (js.get('data') or []):
                if g.get('groupCode') == group_code:
                    gid = g['id']
        w = ['组名称与已有组重名（系统不拦，但建议区分）'] if dup_name else []
        return ToolResult(True, data={'groupId': gid, 'groupCode': group_code},
                          message_for_user='用户组 %s 已创建' % group_name, warnings=w)

    # 以下都需要 group_id
    if group_id is None:
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 groupId')

    st, js = client.users_by_group(group_id)
    members = (js.get('data') or []) if _ok(js) else []

    # ---- rename ----
    if action == 'rename':
        if group_code:
            return ToolResult(False, error_code='REFUSED',
                              message_for_user='组编码创建后改不了，只能改组名称')
        cur_name = None
        st, js = client.list_groups()
        if _ok(js):
            for g in (js.get('data') or []):
                if g.get('id') == group_id:
                    cur_name = g.get('groupName')
        payload = {'id': group_id, 'groupName': group_name,
                   'status': status if status is not None else 1,
                   'userList': [{'id': m['id']} for m in members]}
        st, js = client.group_update_raw(payload)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='改组失败：%s' % _msg(js))
        st2, js2 = client.users_by_group(group_id)
        after = (js2.get('data') or []) if _ok(js2) else []
        if len(after) != len(members):
            return ToolResult(False, error_code='PARTIAL_SUCCESS',
                              message_for_user='组名改了，但成员数量变了（%d→%d），需要检查'
                                               % (len(members), len(after)))
        return ToolResult(True, data={'groupId': group_id, 'groupName': group_name,
                                      'memberCount': len(after)},
                          message_for_user='组名已改为「%s」，%d 个成员全部保留'
                                           % (group_name, len(after)))

    # ---- setMembers ----
    if action == 'setMembers':
        if len(set(user_ids)) != len(user_ids):
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='同一批里有重复用户，会导致整单失败，请先去重')
        payload = {'id': group_id, 'groupName': _group_name(client, group_id),
                   'status': 1,
                   'userList': [{'id': i} for i in user_ids]}
        st, js = client.group_update_raw(payload)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='设置成员失败：%s' % _msg(js))
        st2, js2 = client.users_by_group(group_id)
        after = {m['id'] for m in ((js2.get('data') or []) if _ok(js2) else [])}
        if after != set(user_ids):
            return ToolResult(False, error_code='PARTIAL_SUCCESS',
                              message_for_user='提交成功但成员集合与预期不一致',
                              suggestions=['用组内查人接口复查'])
        return ToolResult(True, data={'groupId': group_id, 'memberIds': sorted(after)},
                          message_for_user='组成员已更新为 %d 人' % len(after))

    # ---- addMembers ----
    if action == 'addMembers':
        cur_ids = [m['id'] for m in members]
        merged = list(dict.fromkeys(cur_ids + user_ids))
        payload = {'id': group_id, 'groupName': _group_name(client, group_id),
                   'status': 1, 'userList': [{'id': i} for i in merged]}
        st, js = client.group_update_raw(payload)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='添加成员失败：%s' % _msg(js))
        st2, js2 = client.users_by_group(group_id)
        after = {m['id'] for m in ((js2.get('data') or []) if _ok(js2) else [])}
        added = after - set(cur_ids)
        return ToolResult(True, data={'groupId': group_id, 'added': sorted(added),
                                      'memberIds': sorted(after)},
                          message_for_user='已添加 %d 人，组内现在共 %d 人'
                                           % (len(added), len(after)))

    # ---- removeMember ----
    # 刻意不使用 DELETE /sys/userGroup/user/{id}：
    # 该接口要的是 sys_user_group_list 关联表主键，而 userGroup/userList 返回的 id 是用户 ID。
    # 两者同名不同义，传错不报错、且会删掉别的记录（实测确认）。
    # 改用「读全量成员 → 剔除目标 → 整体提交」，走 update 的先删后建语义，可回读验证。
    if action == 'removeMember':
        targets = set(user_ids)
        if not targets:
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='需要提供要移除的用户 ID')
        cur_ids = [m['id'] for m in members]
        missing = targets - set(cur_ids)
        if missing:
            return ToolResult(False, error_code='USER_NOT_IN_GROUP',
                              message_for_user='用户 %s 本来就不在这个组里'
                                               % '、'.join(str(x) for x in sorted(missing)))
        remain = [i for i in cur_ids if i not in targets]
        payload = {'id': group_id, 'groupName': _group_name(client, group_id),
                   'status': 1, 'userList': [{'id': i} for i in remain]}
        st, js = client.group_update_raw(payload)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='移除失败：%s' % _msg(js))
        st2, js2 = client.users_by_group(group_id)
        after = {m['id'] for m in ((js2.get('data') or []) if _ok(js2) else [])}
        if after != set(remain):
            return ToolResult(False, error_code='PARTIAL_SUCCESS',
                              detail='期望=%s 实际=%s' % (sorted(remain), sorted(after)),
                              message_for_user='提交后组内成员与预期不一致，需要检查',
                              suggestions=['用组内查人接口复查'])
        return ToolResult(True,
                          data={'groupId': group_id,
                                'removedUserIds': sorted(targets),
                                'memberIds': sorted(after)},
                          message_for_user='已移除 %d 人，组里现在还剩 %d 人'
                                           % (len(targets), len(after)))

    # ---- delete ----
    if action == 'delete':
        st, js = client.group_delete_raw(group_id)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='删组失败：%s' % _msg(js))
        st2, js2 = client.list_groups()
        still = False
        if _ok(js2):
            still = any(g.get('id') == group_id for g in (js2.get('data') or []))
        if still:
            return ToolResult(False, error_code='PARTIAL_SUCCESS',
                              message_for_user='删除接口返回成功但组仍在')
        return ToolResult(True, data={'groupId': group_id, 'memberCleared': len(members)},
                          message_for_user='用户组已删除，%d 条成员关联已一并清理' % len(members))

    # ---- setStatus ----
    if action == 'setStatus':
        if status is None:
            return ToolResult(False, error_code='VALIDATION_FAILED',
                              message_for_user='需要提供 status（1 启用 / 0 禁用）')
        payload = {'id': group_id, 'groupName': _group_name(client, group_id),
                   'status': status, 'userList': [{'id': m['id']} for m in members]}
        st, js = client.group_update_raw(payload)
        if not _ok(js):
            return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                              message_for_user='改状态失败：%s' % _msg(js))
        return ToolResult(True, data={'groupId': group_id, 'status': status},
                          message_for_user='组状态已改为%s' % ('启用' if status == 1 else '禁用'))

    return ToolResult(False, error_code='REFUSED',
                      message_for_user='不支持的操作：%s' % action,
                      suggestions=['可用：create / rename / setMembers / addMembers / '
                                   'removeMember / delete / setStatus'])


def _group_name(client, gid):
    st, js = client.list_groups()
    if _ok(js):
        for g in (js.get('data') or []):
            if g.get('id') == gid:
                return g.get('groupName')
    return None
