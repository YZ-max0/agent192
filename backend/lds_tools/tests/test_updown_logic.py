# -*- coding: utf-8 -*-
"""上下料 / 库位控制 判定逻辑回归测试。

只测纯函数，不需要 LDS 服务、不写任何数据。

跑法：
    cd /home/pc/deer-flow/backend/lds_tools && python tests/test_updown_logic.py

覆盖的是「改一次判定就会伤到别处」的那几块：
  类型判定 / 库区角色判定 / 端点映射 / 标签一致性 / 控制信息冲突
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_env():
    """尝试读 deer-flow/.env。读不到就跳过需要登录的用例，纯函数用例不受影响。"""
    here = os.path.dirname(os.path.abspath(__file__))
    envfile = os.path.join(here, '..', '..', '..', '.env')
    envfile = os.path.normpath(envfile)
    if not os.path.exists(envfile):
        return False
    for line in open(envfile, encoding='utf-8'):
        line = line.strip()
        if line.startswith('LDS_') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k, v)
    return bool(os.environ.get('LDS_PASSWORD'))


_HAS_CREDS = _load_env()

import tools_updown_write as W
import tools_updown as W2


def _hits(text, names):
    """按库区名在归一化文本里的真实位置造 hits，供 _classify_area_roles 用。"""
    t = W._normalize_text(text)
    out = []
    for i, n in enumerate(names):
        p = t.find(n)
        if p >= 0:
            out.append({'id': i + 1, 'name': n, 'pos': p, 'len': len(n)})
    out.sort(key=lambda x: x['pos'])
    return out


def _a(id_, name, code=None):
    return {'id': id_, 'name': name, 'code': code or name}


# ---------------------------------------------------------------- 类型判定
def test_detect_type_explicit():
    assert W._detect_type('类型：上料 匹配条件：A')[0] == 0
    assert W._detect_type('类型：下料 匹配条件：A')[0] == 1
    assert W._detect_type('类型：空满交换 匹配条件：A')[0] == 2


def test_detect_type_signal():
    assert W._detect_type('收到机台上料信号，从架上取满料')[0] == 0
    assert W._detect_type('收到机台下料信号')[0] == 1


def test_detect_type_recycle():
    # 场景22：空托盘回收 = 把东西取走 = 下料
    assert W._detect_type('收到切叠上机台空托盘回收信号')[0] == 1
    assert W._detect_type('把空托盘搬回缓存架')[0] == 1


def test_detect_type_state_only_is_not_intent():
    # 只有状态、没有动作意愿 -> 判不出，必须追问
    assert W._detect_type('卸货区库位有满料库存，原材料区库位有空库位')[0] is None


def test_detect_type_tag_not_stolen_by_compound():
    # 「上下料顺序」里的「下料」不能把「类型：上料」抢走
    assert W._detect_type('类型：上料 匹配条件：A 上下料顺序：B')[0] == 0


# ------------------------------------------------------------ 库区角色判定
def test_classify_signal_phrase():
    # 场景19/21 的句式：「收到 X 上料信号」-> X 是目的地
    txt = '收到正极切叠上机台1的上料信号，从正极切叠上缓存架1取满料'
    dest, src = W._classify_area_roles(txt, _hits(txt, ['正极切叠上机台1', '正极切叠上缓存架1']))
    # 2026-12-08 起返回列表（一条规则可挂多条匹配条件）
    assert dest and [x['name'] for x in dest] == ['正极切叠上机台1']
    assert src and [x['name'] for x in src] == ['正极切叠上缓存架1']


def test_classify_state_phrase():
    txt = '卸货区库位有满料库存，原材料区库位有空库位'
    dest, src = W._classify_area_roles(txt, _hits(txt, ['卸货区', '原材料区']))
    assert [x['name'] for x in dest] == ['原材料区']
    assert [x['name'] for x in src] == ['卸货区']


def test_classify_recycle_phrase():
    # 「X 回收信号」-> X 是来源
    txt = '收到切叠上机台空托盘回收信号，切叠上缓存架有空库位'
    dest, src = W._classify_area_roles(txt, _hits(txt, ['切叠上机台', '切叠上缓存架']))
    assert dest and [x['name'] for x in dest] == ['切叠上缓存架']
    assert src and [x['name'] for x in src] == ['切叠上机台']


def test_classify_unknown_returns_none():
    txt = '甲库区和乙库区之间搬运'
    assert W._classify_area_roles(txt, _hits(txt, ['甲库区', '乙库区'])) == (None, None)


# -------------------------------------------------------------- 端点映射
def test_map_by_type_direction():
    S, E = _a(1, '架1'), _a(2, '机台1')
    m, s, note = W._map_endpoints_by_type(0, S, E, None, None)
    assert [x['name'] for x in m] == ['机台1']
    assert [x['name'] for x in s] == ['架1']
    assert '上料' in note

    m, s, _ = W._map_endpoints_by_type(1, S, E, None, None)
    assert [x['name'] for x in m] == ['架1']
    assert [x['name'] for x in s] == ['机台1']


def test_map_one_side_label():
    S, E = _a(1, '架1'), _a(2, '机台1')
    # 只给匹配条件：上料 -> 顺序补取货库区
    m, s, _ = W._map_endpoints_by_type(0, S, E, [E], [])
    assert [x['name'] for x in s] == ['架1']
    # 只给命中顺序：上料 -> 匹配补目的库区
    m, s, _ = W._map_endpoints_by_type(0, S, E, [], [S])
    assert [x['name'] for x in m] == ['机台1']


def test_map_multi_match():
    S = _a(1, '架1')
    M = [_a(2, '机台8'), _a(3, '机台9')]
    m, s, _ = W._map_endpoints_by_type(0, S, None, M, [S])
    assert len(m) == 2 and len(s) == 1


def test_map_incomplete():
    assert W._map_endpoints_by_type(0, None, None, [], [])[0] is None


# ---------------------------------------------------- 标签与类型一致性校验
def test_label_conflict_rejected():
    S, E = _a(1, '架1'), _a(2, '机台1')
    try:
        W._map_endpoints_by_type(0, S, E, [S], [E], roles_confident=True)
    except W._LabelTypeConflict:
        return
    raise AssertionError('上料把匹配条件写成货源端，应当被拒')


def test_label_correct_passes():
    S, E = _a(1, '架1'), _a(2, '机台1')
    m, s, _ = W._map_endpoints_by_type(0, S, E, [E], [S], roles_confident=True)
    assert [x['name'] for x in m] == ['机台1']


def test_label_no_false_reject_when_roles_guessed():
    # 角色靠出现顺序兜底时 start/end 没有语义，不能拿它否定用户标签
    S, E = _a(1, '机台1'), _a(2, '架1')
    m, s, _ = W._map_endpoints_by_type(0, S, E, [E], [S], roles_confident=False)
    assert [x['name'] for x in m] == ['架1']


# ---------------------------------------------------------- 控制信息冲突
def test_control_conflicts_blocking():
    from tools_location_control import _check_conflicts
    assert _check_conflicts({'emptyContainerIn': 1, 'containerEmptyOut': 1})
    assert _check_conflicts({'fullContainerOut': 1, 'containerFullOut': 1})
    assert _check_conflicts({'inLocation': 1, 'emptyLocationIn': 1})


def test_control_conflicts_legal_pair():
    from tools_location_control import _check_conflicts
    assert not _check_conflicts({'fullLocationOut': 1, 'emptyLocationIn': 1})


# -------------------------------------------------------- 控制信息语义映射
def test_control_semantic_business_phrase():
    from tools_location_control import _match_semantic
    hits, _ = _match_semantic('上机台空了要补满卷')
    assert 'emptyLocationIn' in hits
    hits, _ = _match_semantic('空卷筒留在机台上要收走')
    assert 'containerEmptyOut' in hits


def test_plan_does_not_crash_without_area_hints():
    """没有起终点标签、也解析不到两个库区时，plan 不能崩（曾 NameError: _dest）。

    用假客户端跑，不碰真实 LDS：这条用例原先会真的登录，
    库区一被清空就偶发失败，属于测试自己的脆弱，不是被测代码的问题。
    """
    class _Fake:
        def _raw(self, path, body=None, method='POST'):
            if 'area' in path:
                return 200, {'code': 200, 'data': []}
            return 200, {'code': 200, 'data': {'records': [], 'total': 0}}

        def list_rules_raw(self, **k):
            return 200, {'code': 200, 'data': {'records': [], 'total': 0}}

        def get(self, *a, **k):
            return 200, {'code': 200, 'data': None}

        def post(self, *a, **k):
            return 200, {'code': 200, 'data': None}

    W._AREA_CACHE.clear()
    r = W._impl_lds_plan_updown_rule(_Fake(), '收到一个不存在的库区甲乙丙的上料信号')
    # 不关心它给出什么结论，只要求它返回而不是抛异常
    assert r is not None


def _main():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith('test_') and callable(f)]
    ok = fail = 0
    for n, f in tests:
        try:
            f()
            ok += 1
            print('  OK   %s' % n)
        except Exception as e:
            fail += 1
            print('  FAIL %s -> %s' % (n, str(e)[:160]))
    print()
    print('%d passed, %d failed' % (ok, fail))
    return 1 if fail else 0


def test_classify_bare_signal_phrase():
    """「<库区>上料，从<库区>取货」——裸信号词。

    实测事故（2026-12-07 场景19）：原先一个都没认出来，退回按出现顺序，
    上料的匹配条件被填成缓存架、命中顺序填成机台，方向整个反了。
    """
    txt = '正极切叠上机台1上料，从正极切叠上缓存架1取货'
    dest, src = W._classify_area_roles(txt, _hits(txt, ['正极切叠上机台1', '正极切叠上缓存架1']))
    assert dest and [x['name'] for x in dest] == ['正极切叠上机台1']
    assert src and [x['name'] for x in src] == ['正极切叠上缓存架1']


def test_classify_connector_groups_destinations():
    """「机台8和机台9上料」——两端用连接词并列时，两个机台都是目的地。"""
    txt = '正极切叠上机台8和正极切叠上机台9上料，从正极切叠上缓存架8取货'
    dest, src = W._classify_area_roles(
        txt, _hits(txt, ['正极切叠上机台8', '正极切叠上机台9', '正极切叠上缓存架8']))
    assert dest and [x['name'] for x in dest] == ['正极切叠上机台8', '正极切叠上机台9']
    assert src and [x['name'] for x in src] == ['正极切叠上缓存架8']


def test_classify_empty_full_exchange_trigger():
    """「X 空满交换」——紧跟它的库区是触发方，也就是取货方。

    依据 handoff/上下料配置模板_v1.md 场景7：
    类型=空满交换、匹配=正极涂布上机台、顺序=正极箔材拆包间。
    两端原先都会被判成来源，只能退回出现顺序。
    """
    txt = '正极涂布下机台空满交换，空筒从正极涂布下缓存区取，容器状态：空闲'
    dest, src = W._classify_area_roles(
        txt, _hits(txt, ['正极涂布下机台', '正极涂布下缓存区']))
    assert dest and [x['name'] for x in dest] == ['正极涂布下缓存区']
    assert src and [x['name'] for x in src] == ['正极涂布下机台']


def test_classify_one_sided_infers_the_other():
    """只判出一端、另一端只剩唯一候选时，直接归到剩下那端。

    场景14：「机台下料至缓存架，下料目标为缓存架1-6」——
    反向匹配给的位置在「下料目标为」后面，前面没有「至」，目的地判不出来。
    """
    txt = '正极辊分上机台下料至正极辊分下缓存架1，下料目标为正极辊分下缓存架1-6'
    dest, src = W._classify_area_roles(
        txt, _hits(txt, ['正极辊分上机台', '正极辊分下缓存架1']))
    assert src and [x['name'] for x in src] == ['正极辊分上机台']
    assert dest and [x['name'] for x in dest] == ['正极辊分下缓存架1']


def test_tag_sep_accepts_equals():
    """标签分隔符必须接受等号，不只是冒号。

    实测事故（2026-12-08，走 agent 回路才发现）：模型写的是
    「匹配条件=正极切叠上机台1，上下料顺序=正极切叠上缓存架1」，
    而 _TAG_PATTERNS 原来只认 [:：]，标签一个都没解析出来，
    于是退回「按出现顺序猜」，把上料方向配反了——
    草稿给 match=缓存架/seq=机台，而库里已有的规则 1364 是
    match=机台/Sequence=缓存架。模型自己发现不对，停下来追问用户。
    """
    import re as _re
    cases = [
        '匹配条件=正极切叠上机台1，上下料顺序=正极切叠上缓存架1',
        '匹配条件：正极切叠上机台1，上下料顺序：正极切叠上缓存架1',
        '匹配条件: 正极切叠上机台1，上下料顺序: 正极切叠上缓存架1',
    ]
    for txt in cases:
        got = {}
        for pat, key in W._TAG_PATTERNS:
            m = _re.search(pat, txt)
            if m:
                got.setdefault(key, m.group(1))
        assert got.get('match') == '正极切叠上机台1', (txt, got)
        assert got.get('sequence') == '正极切叠上缓存架1', (txt, got)


def _fake_client_with(*pairs):
    """构造一个只含指定库区的假客户端，供纯函数用例使用。"""
    areas = []
    for code, name in pairs:
        areas.append({'id': len(areas) + 900, 'areaCode': code, 'areaName': name,
                      'isShelfMove': 0, 'containerTypeId': None, 'lockEnable': 1,
                      'factoryAreaId': 340, 'factoryAreaName': '车间', 'manageSysId': 37,
                      'storeEmptyContainer': 1, 'isDeleted': 0})

    class _Fake:
        def _raw(self, path, body=None, method='POST'):
            if 'area' in path:
                return 200, {'code': 200, 'data': areas}
            return 200, {'code': 200, 'data': {'records': [], 'total': 0}}

        def list_rules_raw(self, **k):
            return 200, {'code': 200, 'data': {'records': [], 'total': 0}}

        def get(self, *a, **k):
            return 200, {'code': 200, 'data': None}

        def post(self, *a, **k):
            return 200, {'code': 200, 'data': None}

    return _Fake()


_PAIRS = (('JCQ', '机台区'), ('HCQ', '缓存区'))


def test_container_status_default_for_upfeed():
    """需求没写容器状态时，上料按默认「占用(1)」，并标记来源为 default。

    期望值来源：配置约定「上料/空满交换不写就默认占用，下料不填」。
    """
    W._AREA_CACHE.clear()
    r = W._impl_lds_plan_updown_rule(
        _fake_client_with(*_PAIRS),
        '类型：上料 匹配条件：机台区 上下料顺序：缓存区')
    draft = (r.data or {}).get('draftRules') or []
    assert draft, (r.message_for_user or '')[:120]
    seq = draft[0]['sequences'][0]
    assert seq['containerStatus'] == 1
    assert seq.get('_statusFrom') == 'default'
    assert any('默认填' in w for w in (r.warnings or []))


def test_container_status_no_default_for_downfeed():
    """需求没写容器状态时，下料不填（落点是空库位，本来就没有容器）。"""
    W._AREA_CACHE.clear()
    r = W._impl_lds_plan_updown_rule(
        _fake_client_with(*_PAIRS),
        '类型：下料 匹配条件：机台区 上下料顺序：缓存区')
    draft = (r.data or {}).get('draftRules') or []
    assert draft, (r.message_for_user or '')[:120]
    seq = draft[0]['sequences'][0]
    assert seq.get('containerStatus') is None


def test_container_status_input_wins_over_default():
    """需求写了「空闲」时按需求走，不许被默认的占用覆盖。"""
    W._AREA_CACHE.clear()
    r = W._impl_lds_plan_updown_rule(
        _fake_client_with(*_PAIRS),
        '类型：上料 匹配条件：机台区 上下料顺序：缓存区；容器状态：空闲')
    draft = (r.data or {}).get('draftRules') or []
    assert draft, (r.message_for_user or '')[:120]
    seq = draft[0]['sequences'][0]
    assert seq['containerStatus'] == 0
    assert seq.get('_statusFrom') == 'input'


def _audit_fake(rules_with_sub):
    """只供 audit 对账用例：给定 [(rule, {match:[],Sequence:[]}), ...]。"""
    class _Fake:
        def _raw(self, path, body=None, method='POST'):
            if 'area' in path:
                return 200, {'code': 200, 'data': [
                    {'id': 1, 'areaCode': 'A', 'areaName': '机台区'},
                    {'id': 2, 'areaCode': 'B', 'areaName': '缓存区'},
                ]}
            return 200, {'code': 200, 'data': {'records': [], 'total': 0}}

        def list_rules_raw(self, **k):
            return 200, {'code': 200, 'data': {'records': [r for r, _ in rules_with_sub]}}

        def get_rule_sub_raw(self, rid):
            for r, sub in rules_with_sub:
                if r.get('id') == rid:
                    return 200, {'code': 200, 'data': sub}
            return 200, {'code': 200, 'data': {}}

    return _Fake()


_EXPECT_ONE = [{'ruleType': 0,
                'matchConditions': [{'areaId': 1}],
                'sequences': [{'areaId': 2, 'containerStatus': 1}]}]


def test_verify_expected_pass():
    """线上与期望完全一致时，对账返回 PASS。"""
    live = [({'id': 100, 'ruleType': 0, 'ruleCode': 'X-SL'},
             {'match': [{'areaId': 1}], 'Sequence': [{'areaId': 2, 'containerStatus': 1}]})]
    r = W2._impl_lds_audit_updown_rules(_audit_fake(live), expected=_EXPECT_ONE)
    d = r.data or {}
    assert d.get('verdict') == 'PASS'
    assert d.get('matchedCount') == 1
    assert d.get('mismatchCount') == 0


def test_verify_expected_detects_wrong_status():
    """容器状态写错时必须报 mismatch —— 这正是回读「与报文一致」抓不到的那类错。"""
    live = [({'id': 101, 'ruleType': 0, 'ruleCode': 'Y-SL'},
             {'match': [{'areaId': 1}], 'Sequence': [{'areaId': 2, 'containerStatus': 0}]})]
    r = W2._impl_lds_audit_updown_rules(_audit_fake(live), expected=_EXPECT_ONE)
    d = r.data or {}
    assert d.get('verdict') == 'FAIL'
    assert d.get('mismatchCount') == 1
    mm = d['mismatch'][0]
    assert mm['expectStatus'] == [1] and mm['actualStatus'] == [0]


def test_verify_expected_detects_missing():
    """期望里有、线上没有 → 报 missing。"""
    r = W2._impl_lds_audit_updown_rules(_audit_fake([]), expected=_EXPECT_ONE)
    d = r.data or {}
    assert d.get('verdict') == 'FAIL'
    assert d.get('missingCount') == 1


if __name__ == '__main__':
    sys.exit(_main())