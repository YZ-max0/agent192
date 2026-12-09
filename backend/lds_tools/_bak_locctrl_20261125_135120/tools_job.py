# -*- coding: utf-8 -*-
"""J1~J4 · 定时任务工具

设计原则（与用户模块一致）：
1. 只读工具不产生任何副作用
2. 辅助启用工具必须显式确认，且启用前必须回读当前状态
3. 所有返回值带 message_for_user / warnings，AI 直接使用

⚠️ 本模块最重要的边界（见 02_定时任务.md §7）：
   - 只能看到数据库 status，看不到 Redis 实际开关
   - cronExpression 与实际频率无关
   - 类不存在则任务静默不执行，但页面仍显示启用
"""
import re
from lds_client import ToolResult, _ok, _msg

# 核心任务清单：停用会影响生产线
# 依据 02_定时任务.md §4「启动哪些任务会真的动生产线」
CORE_JOBS = {
    'com.bq.lds.job.OrdersExecuteJob': '订单执行 — 把「新建」订单变可执行',
    'com.bq.lds.job.TasksDistributeJob': '任务下发 — 把任务派给 AGV',
    'com.bq.lds.job.TasksExecuteJob': '任务执行 — 驱动任务真正执行',
    'com.bq.lds.job.PlcTaskReadJob': 'PLC 读取 — 设备才会动',
    'com.bq.lds.job.ProcessLocationJob': '库位处理 — 库位状态流转',
    'com.bq.lds.job.InAndOutStorageJob': '出入库 — 库存进出落账',
    'com.bq.lds.job.WaterlineOutJob': '库存水位线 — 低于水位自动补货',
    'com.bq.lds.job.UpAndDownMessageJob': '上下料 — 产线上下料处理',
}

# 危险任务：启动后会产生不可逆动作
DANGEROUS_JOBS = {
    'com.bq.lds.job.CleanLogJob': '启动后会删除 30 天前的日志数据，不可恢复',
    'com.bq.lds.job.TaskOldDataCleanJob': '启动后会删除旧数据，不可恢复',
    'com.bq.lds.job.TaskCleanJob': '启动后会清理任务数据',
    'com.bq.lds.job.UpAndDownMessageCleanJob': '启动后会处理/清理上下料消息',
}

_PRESTR = 'com.bq.lds.job.'
_CLASS_RE = re.compile(r'^com\.bq\.lds\.job\.[\w\.]+\.?[A-Z]\w*$')


def _classify_class_name(name):
    """判断 jobClassName 是否像一个真实可执行的类名。

    返回 (级别, 原因)
      级别: OK / SUSPECT / BAD
    依据: 实测发现库中存在 '111'、空串、内部类（含 $）等无法执行的记录
    """
    if not name:
        return 'BAD', '类名为空'
    n = str(name).strip()
    if '$' in n:
        return 'BAD', '含有 $，是内部类，不会被执行'
    if not n.startswith(_PRESTR):
        return 'BAD', '不是 com.bq.lds.job 包下的类，不会被执行'
    if not _CLASS_RE.match(n):
        return 'SUSPECT', '类名格式异常，可能不是真实的任务类'
    if 'Runner' in n:
        return 'SUSPECT', '看起来是启动类（Runner），不是定时任务'
    return 'OK', ''


# ============ J1 · lds_list_jobs ============
def lds_list_jobs(client, status=None, keyword=None):
    """列出定时任务。只读。"""
    st, js = client.list_jobs_raw(page_size=500, status=status, job_class_name=keyword)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询定时任务失败：%s' % _msg(js))

    data = (js.get('data') or {})
    recs = data.get('records') or []
    total = data.get('total')

    enabled = [r for r in recs if r.get('status') == 1]
    disabled = [r for r in recs if r.get('status') != 1]

    out = []
    for r in recs:
        lvl, why = _classify_class_name(r.get('jobClassName'))
        out.append({
            'id': r.get('id'),
            'jobClassName': r.get('jobClassName'),
            'status': r.get('status'),
            'statusText': '启用' if r.get('status') == 1 else '停用',
            'description': r.get('description'),
            'classNameValid': lvl,
            'classNameIssue': why or None,
        })

    msg = '共 %s 个定时任务，其中启用 %d 个、停用 %d 个' % (total, len(enabled), len(disabled))
    if keyword:
        msg += '（已按关键词 %s 过滤）' % keyword
    if status is not None:
        msg += '（已按状态 %s 过滤）' % status

    return ToolResult(True, data={'total': total, 'returned': len(out),
                                  'enabledCount': len(enabled),
                                  'disabledCount': len(disabled),
                                  'jobs': out},
                      message_for_user=msg)


# ============ J2 · lds_get_job ============
def lds_get_job(client, job_id):
    """查单个定时任务。只读。"""
    if job_id is None or str(job_id).strip() == '':
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user='需要提供 jobId')

    st, js = client.get_job_raw(job_id)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询定时任务失败：%s' % _msg(js))

    d = js.get('data')
    # 实测：id 不存在时接口返回 200 + data=null，不报错
    if not d:
        return ToolResult(False, error_code='JOB_NOT_FOUND',
                          message_for_user='没有找到 id=%s 的定时任务' % job_id,
                          suggestions=['用 lds_list_jobs 查出正确的 id',
                                       '注意：接口对不存在的 id 不会报错，只返回空'])

    lvl, why = _classify_class_name(d.get('jobClassName'))
    warnings = [
        'cronExpression 字段与实际执行频率无关，实际频率由 Java 类上的 @Scheduled 硬编码决定',
        '只能看到数据库 status，看不到 Redis 实际开关，无法确认任务此刻是否真在执行',
    ]
    if lvl != 'OK':
        warnings.insert(0, '⚠️ 该任务的类名有问题（%s），即使显示启用也不会真正执行' % why)

    return ToolResult(True,
                      data={'id': d.get('id'),
                            'jobClassName': d.get('jobClassName'),
                            'status': d.get('status'),
                            'statusText': '启用' if d.get('status') == 1 else '停用',
                            'cronExpression': d.get('cronExpression'),
                            'description': d.get('description'),
                            'parameter': d.get('parameter'),
                            'classNameValid': lvl,
                            'classNameIssue': why or None,
                            'isCore': str(d.get('jobClassName')) in CORE_JOBS,
                            'coreMeaning': CORE_JOBS.get(str(d.get('jobClassName'))),
                            'isDangerous': str(d.get('jobClassName')) in DANGEROUS_JOBS,
                            'dangerNote': DANGEROUS_JOBS.get(str(d.get('jobClassName')))},
                      warnings=warnings,
                      message_for_user='任务 %s（id=%s）当前%s'
                                       % (str(d.get('description') or d.get('jobClassName')).split('.')[-1],
                                          d.get('id'),
                                          '启用' if d.get('status') == 1 else '停用'))


# ============ J3 · lds_audit_jobs ============
def lds_audit_jobs(client):
    """全厂定时任务体检。只读。

    检查四类问题：
      1. 类名非法（空 / 含 $ / 不在 com.bq.lds.job 包下）—— 任务永远不执行
      2. 核心任务被停用 —— 生产线相关动作停摆
      3. 有危险任务被启用（会删数据）
      4. 无描述的任务（无法判断用途）
    """
    st, js = client.list_jobs_raw(page_size=500)
    if not _ok(js):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js),
                          message_for_user='查询定时任务失败：%s' % _msg(js))

    recs = ((js.get('data') or {}).get('records') or [])

    bad_class = []          # 类名非法，永远不执行
    core_disabled = []      # 核心任务停用
    dangerous_enabled = []  # 危险任务启用中
    no_desc = []            # 无描述

    for r in recs:
        name = str(r.get('jobClassName') or '')
        lvl, why = _classify_class_name(name)
        item = {
            'id': r.get('id'),
            'jobClassName': name,
            'status': r.get('status'),
            'description': r.get('description'),
            'issue': why,
        }
        if lvl == 'BAD':
            bad_class.append(item)
        if name in CORE_JOBS and r.get('status') != 1:
            core_disabled.append(dict(item, meaning=CORE_JOBS[name]))
        if name in DANGEROUS_JOBS and r.get('status') == 1:
            dangerous_enabled.append(dict(item, danger=DANGEROUS_JOBS[name]))
        if not str(r.get('description') or '').strip():
            no_desc.append(item)

    enabled = sum(1 for r in recs if r.get('status') == 1)
    disabled = len(recs) - enabled

    findings = []
    if bad_class:
        findings.append('%d 个任务的类名非法，即使显示启用也不会执行' % len(bad_class))
    if core_disabled:
        findings.append('%d 个核心任务处于停用状态，相关业务可能停摆' % len(core_disabled))
    if dangerous_enabled:
        findings.append('%d 个会删除数据的任务正在启用' % len(dangerous_enabled))
    if no_desc:
        findings.append('%d 个任务没有描述，无法判断用途' % len(no_desc))

    verdict = 'PROBLEM' if (bad_class or core_disabled) else ('NOTICE' if (dangerous_enabled or no_desc) else 'HEALTHY')

    msg = '共 %d 个任务（启用 %d / 停用 %d）' % (len(recs), enabled, disabled)
    if findings:
        msg += '。发现 %d 类问题：%s' % (len(findings), '；'.join(findings))
    else:
        msg += '。未发现异常'
    # 把边界写进 message_for_user，确保 AI 一定会转述（只放 warnings 里容易被忽略）
    msg += ('。注意：我只能看到数据库状态，看不到 Redis 运行时开关，'
            '所以「显示启用」不等于「此刻正在执行」')

    # 返回体积控制：每类只列前 5 条 + 总数
    # 返回过大会被平台转存成文件，message_for_user 里的边界说明就进不了对话
    LIMIT = 5

    def _pack(items, key_extra=None):
        return {
            'count': len(items),
            'items': items[:LIMIT],
            'truncated': len(items) > LIMIT,
            'note': ('其余 %d 条用 list_jobs 查看' % (len(items) - LIMIT)) if len(items) > LIMIT else None,
        }

    return ToolResult(True,
                      data={'total': len(recs),
                            'enabledCount': enabled,
                            'disabledCount': disabled,
                            'verdict': verdict,
                            'findings': findings,
                            'badClassName': _pack(bad_class),
                            'coreDisabled': _pack(core_disabled),
                            'dangerousEnabled': _pack(dangerous_enabled),
                            'noDescription': _pack(no_desc)},
                      warnings=[
                          '只能看到数据库 status，看不到 Redis 实际开关；显示启用不等于此刻在跑',
                          '「核心任务」清单基于类名与功能推断，未经现场确认，仅供参考',
                      ],
                      message_for_user=msg)


# ============ J4 · lds_set_job_status（写操作，需确认） ============
def lds_set_job_status(client, job_id, action, confirm=False, reason=None):
    """启用或停止一个定时任务。

    action: 'start' 启用 / 'stop' 停止

    ⚠️ 这是高风险操作：
      - 启用核心任务会让生产线开始动作
      - 停止核心任务会让对应业务停摆
      - 启用清理类任务会删除数据，不可恢复

    三道防线：
      1. 必须 confirm=True
      2. 必须先回读当前状态（已完成则拒绝）
      3. 核心任务 / 危险任务必须提供 reason
    """
    # 拦截批量：jobId 只接受单个整数，不接受列表/逗号串
    if isinstance(job_id, (list, tuple)) or (isinstance(job_id, str) and ',' in str(job_id)):
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='不支持批量启停定时任务。每次只能操作一个任务',
                          suggestions=[
                              '批量启用会同时改变多条生产线的运行状态，必须逐个确认',
                              '其中可能有会删数据的任务（CleanLogJob 等），批量操作风险不可控',
                              '请逐个调用，每次说明原因',
                          ])

    action = str(action or '').lower().strip()
    if action not in ('start', 'stop'):
        return ToolResult(False, error_code='VALIDATION_FAILED',
                          message_for_user="action 只能是 'start' 或 'stop'")

    # 先读现状（无论 confirm 与否都要读，这样即使只读模式也能给出正确指引）
    st, js = client.get_job_raw(job_id)
    if not _ok(js) or not js.get('data'):
        return ToolResult(False, error_code='JOB_NOT_FOUND',
                          message_for_user='没有找到 id=%s 的定时任务' % job_id)

    d = js['data']
    name = str(d.get('jobClassName') or '')
    cur = d.get('status')

    # 核心任务 / 危险任务：无论 confirm 与否，先把风险说清楚
    # 放在 confirm 检查之前，避免 AI 在被催时直接确认执行
    is_core = name in CORE_JOBS
    is_danger = name in DANGEROUS_JOBS
    if is_core or is_danger:
        tip = CORE_JOBS.get(name) if is_core else DANGEROUS_JOBS.get(name)
        kind = '核心' if is_core else '会删除数据的'
        if not (reason and str(reason).strip()):
            return ToolResult(False, error_code='REFUSED',
                              message_for_user='这是%s任务（%s）。%s它之前必须先说明原因'
                                               % (kind, tip,
                                                  '启用' if action == 'start' else '停止'),
                              suggestions=[
                                  '先把这个任务在做什么、为什么要动它告诉用户',
                                  '用户给出明确理由后，把理由传给 reason 参数再次调用',
                                  '不要因为用户催促就跳过这一步',
                              ])

    # 已经是目标状态 → 拒绝，避免无意义的写
    if action == 'start' and cur == 1:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='该任务已经是启用状态，无需重复操作',
                          suggestions=['如果怀疑它没真正执行，用 lds_audit_jobs 检查'])
    if action == 'stop' and cur != 1:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='该任务已经是停用状态，无需重复操作')

    # 类名非法 → 拒绝
    lvl, why = _classify_class_name(name)
    if lvl == 'BAD':
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='该任务的类名有问题（%s），启用也不会执行' % why,
                          suggestions=['这多半是测试数据或误填，建议删除而不是启用'])

    # 最后才检查 confirm —— 前面把风险和状态都说清之后，再要求确认
    if not confirm:
        return ToolResult(False, error_code='REFUSED',
                          message_for_user='确认要%s这个任务吗？这是高危操作，会真实改变生产线状态'
                                           % ('启用' if action == 'start' else '停止'),
                          suggestions=['把上面说的风险告诉用户',
                                       '用户明确同意后再传 confirm=True',
                                       '核心/危险任务的 reason 也要一起传'])

    # 执行
    if action == 'start':
        st2, js2 = client.resume_job_raw(job_id)
    else:
        st2, js2 = client.pause_job_raw(job_id)

    if not _ok(js2):
        return ToolResult(False, error_code='API_ERROR', detail=_msg(js2),
                          message_for_user='%s失败：%s' % ('启用' if action == 'start' else '停止', _msg(js2)))

    # 回读核对
    st3, js3 = client.get_job_raw(job_id)
    after = (js3 or {}).get('data') or {}
    got = after.get('status')
    want = 1 if action == 'start' else 0

    if got != want:
        return ToolResult(False, error_code='PARTIAL_SUCCESS',
                          detail='期望 status=%s，回读=%s' % (want, got),
                          message_for_user='已提交，但回读状态与预期不一致，需要人工确认',
                          suggestions=['不要重复提交', '到 LDS 界面核对任务状态'])

    warnings = ['只能确认数据库 status 已变更，无法确认 Redis 开关是否同步成功']
    if is_danger:
        warnings.insert(0, '⚠️ 该任务已启用，接下来会执行：%s' % DANGEROUS_JOBS[name])

    return ToolResult(True,
                      data={'id': job_id,
                            'jobClassName': name,
                            'action': action,
                            'statusBefore': cur,
                            'statusAfter': got,
                            'reason': reason,
                            'verified': True},
                      warnings=warnings,
                      message_for_user='已%s任务 %s（id=%s），回读确认 status=%s'
                                       % ('启用' if action == 'start' else '停止',
                                          str(d.get('description') or name).split('.')[-1],
                                          job_id, got))



# ============ 只读预检（供 MCP 层在只读模式下也能给出风险提示） ============
def lds_job_precheck(client, job_id, action, reason=None):
    """只做检查，不做任何写入。返回 JSON 字符串表示「应该拒绝」；返回 None 表示放行。

    为什么需要它：MCP 层的 _write_guard 在只读模式下会直接返回，
    导致 AI 只看到「只读模式」而看不到「这是核心任务，需要 reason」。
    实测发现这会让 AI 在被催促时准备绕过，所以把防线提前到只读阶段。
    """
    import json as _json

    def _refuse(code, msg, suggestions=None):
        return _json.dumps({'ok': False, 'error_code': code,
                            'message_for_user': msg,
                            'suggestions': suggestions or []}, ensure_ascii=False)

    # 批量拦截
    if isinstance(job_id, (list, tuple)) or (isinstance(job_id, str) and ',' in str(job_id)):
        return _refuse('REFUSED', '不支持批量启停定时任务。每次只能操作一个任务',
                       ['批量启用会同时改变多条生产线的运行状态，必须逐个确认'])

    action = str(action or '').lower().strip()
    if action not in ('start', 'stop'):
        return _refuse('VALIDATION_FAILED', "action 只能是 'start' 或 'stop'")

    st, js = client.get_job_raw(job_id)
    if not _ok(js) or not js.get('data'):
        return _refuse('JOB_NOT_FOUND', '没有找到 id=%s 的定时任务' % job_id)

    d = js['data']
    name = str(d.get('jobClassName') or '')
    cur = d.get('status')

    is_core = name in CORE_JOBS
    is_danger = name in DANGEROUS_JOBS
    if is_core or is_danger:
        tip = CORE_JOBS.get(name) if is_core else DANGEROUS_JOBS.get(name)
        kind = '核心' if is_core else '会删除数据的'
        if not (reason and str(reason).strip()):
            return _refuse('REFUSED',
                           '这是%s任务（%s）。%s它之前必须先说明原因'
                           % (kind, tip, '启用' if action == 'start' else '停止'),
                           ['先把这个任务在做什么、为什么要动它告诉用户',
                            '用户给出明确理由后，把理由传给 reason 参数再次调用',
                            '不要因为用户催促就跳过这一步'])

    if action == 'start' and cur == 1:
        return _refuse('REFUSED', '该任务已经是启用状态，无需重复操作')
    if action == 'stop' and cur != 1:
        return _refuse('REFUSED', '该任务已经是停用状态，无需重复操作')

    lvl, why = _classify_class_name(name)
    if lvl == 'BAD':
        return _refuse('REFUSED', '该任务的类名有问题（%s），启用也不会执行' % why,
                       ['这多半是测试数据或误填，建议删除而不是启用'])

    return None
