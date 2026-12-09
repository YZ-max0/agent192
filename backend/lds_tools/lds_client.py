# -*- coding: utf-8 -*-
"""
LDS 用户模块工具层 —— 按《工具规格书》实现

设计原则：
1. 写操作必须先读后写、写前校验、写完回读
2. 拒绝条件必须硬拦，不能静默忽略
3. 所有返回值带 message_for_user，AI 直接使用

安全边界：仅连接 lds-ai-verify（隔离库），不碰 lds-s60-b
"""
import json
import hashlib
import time
import urllib.request
import urllib.error

# ---------- 配置 ----------
import os

BASE = os.environ.get('LDS_BASE_URL', 'http://127.0.0.1:18090')

# 凭据一律从环境变量读取，源码里不留明文密码
DEFAULT_LOGIN = {
    "userName": os.environ.get('LDS_USERNAME', 'admin'),
    "password": os.environ.get('LDS_PASSWORD', ''),
    "factory": os.environ.get('LDS_FACTORY', '7'),
}


# ---------- 错误码应对表 ----------
# 设计要点：这些指引嵌在返回值里，随每次调用出现，不占任何常驻上下文。
# AI 拿到 ok=false 时直接读 next_steps / forbidden，不需要去别处检索。
_ERROR_PLAYBOOK = {
    # ---- 库位控制信息（L1~L3）专用码 ----
    'CONFLICT_REJECTED': {
        'next_steps': [
            '把 data.conflicts 里每条冲突的说明和涉及字段原样转述给用户',
            '让用户从互斥组合里选一个',
            '改完重新调 preview_location_control',
        ],
        'forbidden': [
            '不要自己删一个冲突字段凑合过去',
            '不要告诉用户「都开上没关系」',
        ],
        'why': ('后端自动处理是 if-else 链，命中即 return，'
                '同时开互斥项时排在后面的永远不执行，'
                '用户会以为配好了但实际不生效'),
    },
    'NOTHING_TO_DO': {
        'next_steps': [
            '把 data.skipped 里每个库位的原因说给用户',
            '库位禁用的，先问该不该启用，不要自己去改启用状态',
            '没挂库区的，说明改了也不生效',
        ],
        'forbidden': [
            '不要忽略 skipped 直接说「已完成」',
            '不要改用另一个库位凑数',
        ],
        'why': ('这些库位写了也不会执行，报成功等于让用户'
                '以为已配好，现场实际不动'),
    },
    # 【2026-12-07】这张表只按错误码索引，不区分工具，所以措辞必须与工具无关。
    # 原来写死了「preview_location_control / 查库位」，导致建规则的工具一报
    # TOKEN_EXPIRED 就被指去调库位工具、查库位，做不通只能重试，
    # 实测因此连续 5 次相同调用被框架判为死循环、整轮强制中断。
    'TOKEN_EXPIRED': {
        'next_steps': [
            '⛔ 先用同一个 token 重试是无效的，参数不变就永远失败——停手',
            '回到产生这个 token 的那个 preview_* 工具，重新预演拿一个新 token',
            '如果不确定上一轮是否已经写进去了，先查目标对象（规则 / 库位）的现状，再决定要不要重做',
        ],
        'forbidden': ['不要拿老 token 反复重试', '不要绕过预演直接写',
                      '不要连续提交参数完全相同的调用——会被判为死循环并强制中断整轮'],
        'why': 'token 一次性且 10 分钟过期，重试旧 token 永远失败；'
               '连续相同调用会被 loop detection 记为 identical_call_set',
    },
    'AMBIGUOUS_NAME': {
        'next_steps': [
            '把 data.candidates 里每个候选的 编码/名称/ID 列给用户',
            '让用户明确指定用哪一个',
            '用户选定后再重跑一次同名操作',
        ],
        'forbidden': [
            '不要自己挑一个最像的',
            '不要用 A1 去猜 A10',
            '不要跳过确认直接执行',
        ],
        'why': '库区/库位编码大量互为前缀，猜错就会把货配到错误的库区，且不会报错',
    },
    'REF_NOT_FOUND': {
        'next_steps': [
            '让用户确认名称是否写错',
            '建议改用更短的词再搜一次',
            '必要时先列出全部可选值让用户挑',
        ],
        'forbidden': ['不要凭空编一个 id 填进去'],
        'why': '引用悬空会让后续写操作在后端直接 NPE',
    },
    'TOO_MANY_CANDIDATES': {
        'next_steps': ['请用户提供更精确的名称或完整编码'],
        'forbidden': ['不要随便取前几个当候选'],
        'why': '候选太多说明搜索条件太宽，强行选择风险极高',
    },
    'INEFFECTIVE_FIELD': {
        'next_steps': [
            '从匹配条件里删掉这些字段',
            '如果要按库龄或物料分类筛选，改填到命中顺序 sequences 里',
            '按物料筛选请用 materialCode，这个是生效的',
        ],
        'forbidden': ['不要换个字段名硬塞', '不要说先填着以后会生效'],
        'why': '匹配条件里物料分类/物料组/物料id/库龄 全部被后端静默忽略，填了等于没填',
    },
    'DUPLICATE_CODE': {
        'next_steps': ['换一个编码', '或先确认老规则是否该保留'],
        'forbidden': ['不要自动加后缀重试'],
        'why': '编码是人工识别入口，自动改名会让人对不上',
    },
    'DUPLICATE_NAME': {
        'next_steps': [
            '先查清占用的是谁：把冲突对象的 id 和名称告诉用户',
            '给用户几个选项：换个名称 / 复用已有对象 / 删除重建（不推荐）',
            '不要替用户做决定',
        ],
        'forbidden': [
            '不要自动加后缀重试（test0012、test001_1）',
            '不要自动删除冲突的已有对象',
            '不要说「名字冲突了我换个试试」',
        ],
        'why': '名称是人工识别入口，自动改名会让人找不到、对不上',
    },
    'REF_NOT_EXISTS': {
        'next_steps': [
            '立刻调 list_refs 列出现有可用项',
            '说明可能原因：被删了，或 ID 记错了',
            '问用户要用哪个，或要不要新建',
        ],
        'forbidden': [
            '不要随便挑一个「看起来最像的」填进去',
            '不要只报「角色不存在」就结束',
        ],
        'why': '引用悬空会导致绑定无效，但接口不会拦',
    },
    'PARTIAL_SUCCESS': {
        'next_steps': [
            '立刻停下，不要再调任何写操作',
            '明确告诉用户「现在状态是未知的」',
            '调 diagnose_user 查实际状态',
            '让用户到 LDS 界面人工核对',
        ],
        'forbidden': [
            '不要再调一次 update 试图「修好」',
            '不要说「应该是成功了」',
            '不要继续下一步操作',
        ],
        'why': '数据在半完成状态，再操作一次可能把问题放大两倍',
    },
    'VALIDATION_FAILED': {
        'next_steps': [
            '直接说清楚哪里不合规',
            '给出修正要求',
            '让用户提供修正后的值',
        ],
        'forbidden': [
            '不要自己编一个值凑进去（除非用户明确授权）',
        ],
        'why': '输入不合规是最好处理的一类，改对就行',
    },
    'USER_NOT_FOUND': {
        'next_steps': [
            '先模糊查一次（很可能是口误或拼写问题）',
            '列出相近的候选让人确认',
            '问清楚是记错了，还是这个人还没建账号',
        ],
        'forbidden': [
            '不要直接说「查不到」就结束',
            '不要猜一个建新的',
        ],
        'why': '「李四」可能是「李思」的口误，模糊查一次就能分辨',
    },
    'WRITE_DISABLED': {
        'next_steps': [
            '说明现在是只读模式，只能查询和分析',
            '可以提供配置方案让人手动配',
            '或让管理员把只读模式关掉（LDS_ALLOW_WRITE=true）',
        ],
        'forbidden': [
            '不要换个写工具再试',
            '不要说「权限不足」（其实是模式开关，不是权限问题）',
        ],
        'why': '只读模式是有意的保护，不是故障',
    },
    'REFUSED': {
        'next_steps': [
            '原样转述 message_for_user（工具已解释清楚）',
            '给出替代路径（比如改密码要走重置，且只能改自己）',
        ],
        'forbidden': [
            '不要想办法绕过（换个字段名再试）',
            '不要说「系统限制」这种敷衍的话',
        ],
        'why': '工具主动拒绝是为了保护，说明这条路走不通，要换路',
    },
    'USER_NOT_IN_GROUP': {
        'next_steps': [
            '查一下该用户实际在哪些组',
            '说明情况并让人确认是不是记错组了',
        ],
        'forbidden': [
            '不要猜一个组操作',
        ],
        'why': '用户可能被移到别的组了',
    },
    'API_ERROR': {
        'next_steps': [
            '如实说明是技术故障（不是参数问题）',
            '问用户要不要重试一次',
            '若仍失败，建议查服务端日志',
        ],
        'forbidden': [
            '不要连续自动重试 3 次',
            '不要编造原因（「可能是网络问题」）',
        ],
        'why': '底层故障要如实说，猜原因会误导排查方向',
    },
    'TOOL_ERROR': {
        'next_steps': [
            '如实说明工具执行异常',
            '把 detail 里的技术信息简要说明',
        ],
        'forbidden': [
            '不要假装成功',
        ],
        'why': '工具自身异常，需要开发介入',
    },
}


# ---------- 幂等重放：同一个 token 不重复执行 ----------
# 为什么需要（2026-12-07 实测踩过两次）：
#   token 一次性，apply 一进来就把它弹掉。若调用方在拿到结果前被打断
#   （强制停机 / 进程重启 / 超时），它只会看到 TOKEN_EXPIRED，于是拿同一个
#   token 反复重试；参数不变的重试会被框架的 loop detection 判成
#   identical_call_set，累计 5 次就强制中断整轮。
# 做法：apply 结束后把当时的 ToolResult 按 token 存一份（10 分钟）；
#   同一个 token 再来，原样返回上次结果并注明「未重复执行」。
_CONSUMED_CACHE = {}
_CONSUMED_TTL = 600


def _remember_consumed(token, result):
    if not token:
        return
    now = time.time()
    for k in [k for k, v in _CONSUMED_CACHE.items() if v['expire_at'] < now]:
        _CONSUMED_CACHE.pop(k, None)
    _CONSUMED_CACHE[token] = {'expire_at': now + _CONSUMED_TTL, 'result': result}


def token_expiry_fields(ttl_seconds):
    """给 preview 返回值补两个过期字段。

    为什么：原来只报了 tokenExpiresInSeconds（比如 600），模型拿到的是一个
    「相对秒数」，它无从知道这个 600 是从什么时候开始算的——实测出现过
    preview 后隔 24 分钟才 apply，token 早过期，它还以为是好的，
    于是拿同一个 token 连调 5 次被判死循环、整轮强制中断。

    补上绝对时间戳后，模型（或人）可以自己算「现在还能用多久」。
    """
    now = time.time()
    return {
        'tokenExpiresInSeconds': ttl_seconds,
        'tokenIssuedAt': time.strftime('%Y-%m-%d %H:%M:%S',
                                       time.localtime(now)),
        'tokenExpiresAt': time.strftime('%Y-%m-%d %H:%M:%S',
                                        time.localtime(now + ttl_seconds)),
        'tokenIssuedAtEpoch': int(now),
        'tokenExpiresAtEpoch': int(now + ttl_seconds),
    }


# ---------- 过期自动续期：内容一致才执行，不一致就重构 ----------
# 为什么需要（2026-12-08 04:36 实测）：
#   preview 生成 token → 用户看了 23 分钟才回「确认」→ token 10 分钟就过期。
#   此时模型只能看到 TOKEN_EXPIRED，它要么拿旧 token 重试（撞死循环硬停），
#   要么重新 preview 再问一遍用户（用户已经确认过，等于白等 20 分钟）。
# 做法：token 过期时只要 payload 还在，就用**同一份 payload** 重新预演，
#   通过一次性 token 的 SHA256 摘要判断新旧是否一致：
#     - 一致 → 静默续期，直接执行
#     - 不一致 → 不执行，把差异列出来，交给用户重新确认
#   为了能判一致性，_PREVIEW_CACHE 的过期条目不再立刻丢弃，而是保留一个
#   墓碑（有效内容清空、只留摘要），直到 AUTO_RENEW_KEEP 秒后才真正清除。
_CONSUMED_KEEP = 600      # 已执行 token 的结果保留多久（幂等重放）
_AUTO_RENEW_KEEP = 3600   # 过期 token 的摘要保留多久（自动续期窗口）
_DEAD_CACHE = {}


def fingerprint(payload):
    """payload 的稳定摘要。用来判断两次预演是不是同一份东西。"""
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         default=str)
    except Exception:
        return None
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def remember_dead(token, payload, issued_at=None, ttl=None):
    """token 失效后留墓碑。

    **必须留完整 payload**：自动续期要拿它重新预演一遍。
    之前只留指纹，导致过期后无材料可重演，自动续期根本做不成。
    留了 payload 也只是内存里一份 dict，不涉及写库，风险可控。

    issued_at / ttl 用于过期时把话说清楚（「生成于 X，已超时 N 分钟」），
    让模型能分清「过期」和「不存在」，别去重试。
    """
    if not token:
        return
    now = time.time()
    for k in [k for k, v in _DEAD_CACHE.items() if v['expire_at'] < now]:
        _DEAD_CACHE.pop(k, None)
    _DEAD_CACHE[token] = {'expire_at': now + _AUTO_RENEW_KEEP,
                          'fingerprint': fingerprint(payload),
                          'payload': payload,
                          'issued_at': issued_at,
                          'ttl': ttl,
                          'died_at': now,
                          'kind': (payload or {}).get('action')}


def describe_expired(dead):
    """把「这个 token 过期了」说清楚：什么时候发的、活了多久、超时多久。

    为什么要说这么细：原来只报「已失效或不存在」，模型分不清是
    「我记错了 token」还是「token 只是超时」。它会选后者去重试，
    然后被框架判成 identical_call_set 强制中断整轮。
    """
    if not dead:
        return ''
    ttl = dead.get('ttl')
    issued = dead.get('issued_at')
    died = dead.get('died_at') or time.time()
    parts = []
    if issued:
        parts.append('生成于 %s'
                     % time.strftime('%Y-%m-%d %H:%M:%S',
                                     time.localtime(issued)))
    if ttl:
        parts.append('有效期 %d 秒' % int(ttl))
    if issued and ttl:
        over = max(0, died - issued - ttl)
        if over >= 60:
            parts.append('已经超时 %.0f 分钟' % (over / 60.0))
        elif over > 0:
            parts.append('已经超时 %d 秒' % int(over))
    detail = ('、'.join(parts)) if parts else '已超过有效期'
    return ('\n（这个 token 是**真实生成过的**，%s。'
            '它没被用过、也不是你记错——只是超过了有效期。'
            '不要拿它重试：同一个 token 重试结果不会变，'
            '连续几次会被框架判成死循环并把整轮中断。'
            '正确做法：立刻重新预演一次拿新 token，'
            '拿到后马上执行，中间不要停顿。用户此前的确认仍然有效。）'
            % detail)


def lookup_dead(token):
    """这个 token 是否曾存在过（已过期）。返回墓碑或 None。"""
    if not token:
        return None
    ent = _DEAD_CACHE.get(token)
    if not ent:
        return None
    if ent['expire_at'] < time.time():
        _DEAD_CACHE.pop(token, None)
        return None
    return ent


def cleanup_dead():
    now = time.time()
    for k in [k for k, v in _DEAD_CACHE.items() if v['expire_at'] < now]:
        _DEAD_CACHE.pop(k, None)


def _replay_prefix(src):
    """重放时的前缀。成功和失败要说不同的话，别把失败说成「执行过」。"""
    if getattr(src, 'ok', False):
        return ('（同一个 token 之前已经执行成功，下面是当时的执行结果，'
                '本次没有重复执行。要再执行一次必须重新预演拿新 token）\n')
    if getattr(src, 'error_code', None) == 'TOKEN_EXPIRED':
        return ('（这个 token 已经判定失效，重复提交结果不会改变。'
                '不要再重试——重新调用 preview_* 拿新 token，或停下来问用户）\n')
    return ('（同一个 token 之前已经处理过，下面是当时的执行结果，本次没有重复执行）\n')


def _replay_consumed(token):
    """执行过 -> 返回带注释的副本；没执行过 -> None。"""
    if not token:
        return None
    ent = _CONSUMED_CACHE.get(token)
    if not ent:
        return None
    if ent['expire_at'] < time.time():
        _CONSUMED_CACHE.pop(token, None)
        return None
    src = ent['result']
    return ToolResult(
        src.ok,
        data=src.data,
        error_code=src.error_code,
        detail=src.detail,
        message_for_user=_replay_prefix(src) + (src.message_for_user or ''),
        suggestions=list(src.suggestions or []),
        warnings=list(src.warnings or []),
    )


def idempotent_apply(impl, client, args, kwargs, token_at=0):
    """apply_* 的统一入口：先看 token 是否重放，否则执行并记住结果。"""
    token = args[token_at] if len(args) > token_at else None
    if token is None:
        token = (kwargs.get('confirm_token') or kwargs.get('batch_token')
                 or kwargs.get('control_token') or kwargs.get('token'))
    replay = _replay_consumed(token)
    if replay is not None:
        return replay
    res = impl(client, *args, **kwargs)
    # 【2026-12-08 修正】原先是「TOKEN_EXPIRED 不记缓存」，理由是「token 本来就不存在」。
    # 这个理由错了：token 确实存在过，只是过了 10 分钟 TTL 被判失效。
    # 不记 → 每次重试都走一遍 impl → 同一个 token 被调 5 次 →
    # 框架判 identical_call_set 硬停。实测 12-08 04:36 就是这么停的。
    # 现在：不论成功、过期、校验失败，一律记住。同一个 token 第二次就命中重放。
    _remember_consumed(token, res)
    return res


class ToolResult:
    """统一返回结构。

    失败时自动附带 next_steps / forbidden / why，让 AI 不用去别处检索就知道怎么办。
    """

    def __init__(self, ok, data=None, error_code=None, detail=None,
                 message_for_user='', suggestions=None, warnings=None):
        self.ok = ok
        self.data = data
        self.error_code = error_code
        self.detail = detail
        self.message_for_user = message_for_user
        self.suggestions = suggestions or []
        self.warnings = warnings or []

    def to_dict(self):
        if self.ok:
            return {
                'ok': True,
                'data': self.data,
                'warnings': self.warnings,
                'message_for_user': self.message_for_user,
            }
        out = {
            'ok': False,
            'error_code': self.error_code,
            'detail': self.detail,
            'message_for_user': self.message_for_user,
            'suggestions': self.suggestions,
        }
        # 失败时也要能带数据：像 AMBIGUOUS_NAME 必须把候选列表给出去，
        # 否则模型无从选择，只能瞎猜。
        if self.data is not None:
            out['data'] = self.data
        if self.warnings:
            out['warnings'] = self.warnings
        playbook = _ERROR_PLAYBOOK.get(self.error_code)
        if playbook:
            out['next_steps'] = list(playbook['next_steps'])
            out['forbidden'] = list(playbook['forbidden'])
            out['why'] = playbook['why']
        return out


class LdsClient:
    """LDS HTTP 客户端。只管发请求，不管业务。"""

    def __init__(self, base=BASE, login=None):
        self.base = base.rstrip('/')
        self.login = login or DEFAULT_LOGIN
        self.token = None
        self._login()

    def _login(self):
        if not self.login.get('password'):
            raise RuntimeError(
                '未配置 LDS_PASSWORD 环境变量。'
                'LDS 登录密码不再硬编码在源码里，请通过环境变量传入。')
        st, js = self._raw('/sys/login/userLogin', self.login, 'POST', token=None)
        if not js or js.get('code') != 200:
            raise RuntimeError('登录失败: HTTP=%s %s' % (st, js))
        self.token = js['data']['token']

    def _raw(self, path, body=None, method='GET', token='__use__'):
        url = self.base + path
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header('Content-Type', 'application/json')
        tok = self.token if token == '__use__' else token
        if tok:
            req.add_header('Authorization-Lds', tok)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode('utf-8'))
            except Exception:
                return e.code, None
        except Exception as e:
            return 0, {'_transport_error': str(e)}

    # ---------- 原始接口封装 ----------
    def get_user_detail_raw(self, user_id):
        """调 getByIdQueryUser。注意：无角色用户会 500，必须由调用方处理"""
        return self._raw('/sys/user/getByIdQueryUser?userId=%s' % user_id)

    def get_user_bindings(self, user_id):
        """调 getUserFactoryAndRole。稳定接口"""
        return self._raw('/sys/user/getUserFactoryAndRole?userId=%s' % user_id)

    def list_users_raw(self, page_no=1, page_size=50, **filters):
        body = {'pageNo': page_no, 'pageSize': page_size}
        body.update(filters)
        return self._raw('/sys/user/getUserList', body, 'POST')

    def list_all_users(self):
        """全量用户（status=1）。注意：只返回启用的"""
        return self._raw('/sys/user/list', None, 'GET')

    def users_by_factory(self, factory_id):
        """getUsers。返回 Map<userId, name>"""
        return self._raw('/sys/user/getUsers', {'factoryId': factory_id}, 'GET')

    def users_by_group(self, group_id):
        """userGroup/userList。返回含关联记录 id"""
        return self._raw('/sys/userGroup/userList?groupId=%s' % group_id)

    def list_menu_roles(self):
        return self._raw('/sys/role/menuRoleList', {'pageNo': 1, 'pageSize': 500}, 'POST')

    def list_data_roles(self):
        return self._raw('/sys/role/dataRoleList', {'pageNo': 1, 'pageSize': 500}, 'POST')

    def list_factories(self):
        return self._raw('/base/factory/list', {'pageNo': 1, 'pageSize': 200}, 'POST')

    def list_areas(self, page_no=1, page_size=200):
        """分页查库区。⚠️ 带数据权限过滤：登录人数据角色没绑库区时 total=0。
        依据 LdsAreaManageServiceImpl.getAreaManagePage 第 94-100、110 行。"""
        return self._raw('/storage/area/page', {'pageNo': page_no, 'pageSize': page_size}, 'POST')

    def list_all_areas(self):
        """全部未锁定、未删除的库区，不做数据权限过滤。

        依据 LdsAreaManageServiceImpl.getAllArea 第 142-149 行：
          eq(lockEnable, NOT_LOCK) + eq(isDeleted, NOT_DELETE)
        与 LDS 界面「角色绑库区」那个树（getGeneralTree 第 252 行）同源，
        所以这里拿到的就是要勾选的清单。

        注意：接口只挂了 @PostMapping（LdsAreaManageController 第 233 行），
        GET 会返回 405，所以必须 POST。
        """
        return self._raw('/storage/area/getAllArea', {}, 'POST')

    def get_area_by_id(self, area_id):
        """按 id 查单个库区，不做 lockEnable / 数据权限过滤。

        依据 LdsAreaManageController 第 76 行 getAreaManage：
          areaManageService.getById(id)
        没有 lock_enable 条件，也没有角色过滤，所以能查到锁定库区
        和登录人无权访问的库区。

        为什么需要它：getAllArea 源码里硬过滤了 lock_enable=NOT_LOCK(1)
        （LdsAreaManageServiceImpl 第 142-149 行），lock_enable=0 或 NULL
        的库区永远查不到。而角色绑定里确实存在这类库区，
        不补这一步，它们会被翻译成 null，并在写入时被误判为「不存在」。
        """
        return self._raw('/storage/area/getAreaManage?id=%s' % int(area_id), None, 'GET')

    # ---------- 定时任务（J1~J4 用） ----------
    def list_jobs_raw(self, page_no=1, page_size=200, job_class_name=None, status=None):
        """分页查定时任务。status=1 启用 / 0 停用。jobClassName 是模糊匹配。"""
        body = {'pageNo': page_no, 'pageSize': page_size}
        if job_class_name:
            body['jobClassName'] = job_class_name
        if status is not None:
            body['status'] = status
        return self._raw('/lds/quartzJob/list', body, 'POST')

    def get_job_raw(self, job_id):
        """按 id 查单个任务。

        ⚠️ 实测：id 不存在或非数字时，接口返回 HTTP 200 + code 200 + data=null，
        不会报错。调用方必须自己判空。
        """
        return self._raw('/lds/quartzJob/queryById?id=%s' % job_id, None, 'GET')

    def resume_job_raw(self, job_id):
        """启动任务：同时改库 status=1 和 Redis 开关 true。

        依据 LdsQuartzJobServiceImpl.resumeJob 第 100-115 行。
        """
        return self._raw('/lds/quartzJob/resume?id=%s' % job_id, None, 'GET')

    def pause_job_raw(self, job_id):
        """停止任务：同时改库 status=0 和 Redis 开关 false。

        依据 LdsQuartzJobServiceImpl.pause 第 119-132 行。
        """
        return self._raw('/lds/quartzJob/pause?id=%s' % job_id, None, 'GET')

    # ---------- 上下料规则 / 订单流程（U1~U5 用） ----------
    def list_rules_raw(self, page_no=1, page_size=500, rule_type=None, keyword=None):
        """分页查上下料规则 lds_rule_manage。ruleType: 0上料 1下料 2空满。"""
        body = {'pageNo': page_no, 'pageSize': page_size}
        if rule_type is not None:
            body['ruleType'] = rule_type
        if keyword:
            body['ruleName'] = keyword
        return self._raw('/storage/ruleManage/page', body, 'POST')

    def get_rule_raw(self, rule_id):
        """按 id 查一条上下料规则主表。

        ⚠️ 响应只是 LdsRuleManage 本身，不含匹配条件和命中顺序。
        要拿子表请用 get_rule_sub_raw()。
        """
        return self._raw('/storage/ruleManage/getRuleManage?id=%s' % rule_id, None, 'GET')

    def get_rule_sub_raw(self, rule_id):
        """一次拿到某条规则的「匹配条件 + 命中顺序」。

        依据 LdsRuleMatchController /storage/ruleMatch/getByRuleManageId，
        返回 Map：{'ruleType':.., 'match':[LdsRuleMatch..], 'Sequence':[LdsRuleSequence..]}
        ⚠️ 注意键名是大写的 Sequence，与源码 LdsRuleMatchServiceImpl 第 82 行一致。

        lds_rule_sequence 没有任何独立 Controller，这是唯一能读到命中顺序的 HTTP 入口。
        """
        return self._raw('/storage/ruleMatch/getByRuleManageId?ruleManageId=%s' % rule_id,
                         None, 'GET')

    def list_order_types_raw(self, start_area_id=None, end_area_id=None):
        """查订单流程 lds_order_type。按库区过滤。

        依据 LdsOrderTypeController /order/type/getOrderTypeByAreaCode，
        源码用 like 模糊匹配 start_area_ids / end_area_ids。
        """
        body = {}
        if start_area_id is not None:
            body['startAreaId'] = start_area_id
        if end_area_id is not None:
            body['endAreaId'] = end_area_id
        return self._raw('/order/type/getOrderTypeByAreaCode', body, 'POST')

    def list_all_order_types_raw(self):
        """查全部订单流程（不过滤库区）。

        用于没有指定起终点库区的场景——因为 getOrderTypeByAreaCode 在起终点都为空时
        会抛「库区id为空」返回 500（源码 LdsOrderTypeServiceImpl 第 144-146 行）。
        """
        return self._raw('/order/type/getAllOrderType', None, 'POST')

    def list_order_process_raw(self, order_type_id):
        """查某订单流程下的全部步骤 lds_order_process。"""
        return self._raw('/order/process/getProcessByOrderTypeId?orderTypeId=%s' % order_type_id,
                         None, 'GET')

    def list_groups(self):
        return self._raw('/sys/userGroup/listAll', None, 'GET')

    def create_user_raw(self, payload):
        return self._raw('/sys/user/insert', payload, 'POST')

    def update_user_raw(self, payload):
        return self._raw('/sys/user/update', payload, 'POST')

    def delete_users_raw(self, ids):
        return self._raw('/sys/user/%s' % ','.join(str(i) for i in ids), None, 'DELETE')

    def group_insert_raw(self, payload):
        return self._raw('/sys/userGroup/insert', payload, 'POST')

    def group_update_raw(self, payload):
        return self._raw('/sys/userGroup/update', payload, 'POST')

    def group_delete_raw(self, gid):
        return self._raw('/sys/userGroup/%s' % gid, None, 'DELETE')

    def group_remove_member_raw(self, link_id):
        return self._raw('/sys/userGroup/user/%s' % link_id, None, 'DELETE')

    # ---------- 数据角色-库区绑定（T11/T12 用） ----------
    def get_role_areas(self, role_id):
        """查角色绑定的资源 id 列表。返回形如 ["R1725514691", "A123"]"""
        return self._raw('/sys/roleArea/getRoleArea?roleId=%s' % role_id, None, 'GET')

    def get_role_detail(self, role_id):
        """按 id 查单个角色。

        ⚠️ 不能用 /sys/role/getByIdQueryRole：
        SysRoleController 第 186 行的方法只接受 type / factoryId 两个参数，
        根本没有 id 参数，传 id 会被忽略并返回「全部启用角色」的 List
        （实测 id=36 和 id=2 都返回同样的 41 条），拿它当单个角色用会崩。

        改用角色列表按 id 匹配。列表接口本身按登录人工厂过滤
        （SysRoleServiceImpl.list 第 91 行），所以跨工厂的角色查不到。
        """
        for path in ('/sys/role/dataRoleList', '/sys/role/menuRoleList'):
            st, js = self._raw(path, {'pageNo': 1, 'pageSize': 500}, 'POST')
            if not _ok(js):
                continue
            for r in ((js.get('data') or {}).get('records') or []):
                if r.get('id') == role_id:
                    return st, {'code': 200, 'data': r}
        return 404, {'code': 404,
                     'message': '角色 id=%s 不存在，或不属于当前登录工厂' % role_id}

    def update_role_areas_raw(self, role_id, area_tokens):
        """设置数据角色绑定的库区。⚠️ 全量覆盖，不是追加。

        源码 SysRoleServiceImpl.updateAreaRole：
          先 remove 掉该 role_id 的全部 SysRoleArea，再 saveBatch 传入的列表。
        """
        st, js = self.get_role_detail(role_id)
        info = {}
        if _ok(js) and js.get('data'):
            info = js['data']
        payload = {
            'id': role_id,
            'roleCode': info.get('roleCode'),
            'roleName': info.get('roleName'),
            'roleType': info.get('roleType', 1),
            'status': info.get('status', 1),
            'remark': info.get('remark'),
            'factoryId': info.get('factoryId'),
            'areaList': area_tokens,
        }
        return self._raw('/sys/role/updateRole', payload, 'POST')



def _ok(js):
    return bool(js) and js.get('code') == 200


def _msg(js):
    """把后端返回里的错误原因抠成人话。

    注意：code 为 None 时不能 str(None)，那会得到字符串 'None'，
    落到用户面前就是「失败：None」这种没用的提示。
    """
    if not js:
        return '接口无返回'
    m = js.get('message') or js.get('msg')
    if m:
        return str(m)
    code = js.get('code')
    if code is None or str(code).strip() in ('', 'None', 'null'):
        return '后端未返回原因'
    return '后端返回错误码 %s（无文字说明）' % code