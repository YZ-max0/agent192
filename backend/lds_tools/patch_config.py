#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 config.yaml 的 lds-updown 段补 4 个工具裸名 + SOUL 口径 11->15

修正版（v2）：
  - 锚点改成「缩进无关」匹配，用正则匹配整行
  - 每一处替换都逐条报告，任何一处失败都不写文件
  - 只动 lds-updown 这一段
"""
import re, sys, io, difflib
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

CFG = '/home/pc/deer-flow/config.yaml'
TMP = '/tmp/lds_updown/config_patched.yaml'
NEW_TOOLS = ['preview_delete_rule', 'apply_delete_rule',
             'preview_create_order_flow', 'apply_create_order_flow']

raw = open(CFG, encoding='utf-8').read()
orig = raw

# ---- 1) 定位 lds-updown 段 ----
m = re.search(r'^(\s*)lds-updown:\s*$', raw, re.M)
if not m:
    sys.exit('ABORT: 找不到 lds-updown: 段')
ind = m.group(1)
print('lds-updown 段缩进 = %d 空格' % len(ind))
start = m.start()
nxt = re.search(r'^' + ind + r'[a-zA-Z0-9_-]+:\s*$', raw[m.end():], re.M)
end = m.end() + nxt.start() if nxt else len(raw)
seg = raw[start:end]
print('段长度 = %d 字符' % len(seg))

fails = []

# ---- 2) tools 追加 ----
anchor = 'apply_update_rule'
lines = seg.split(chr(10))
idx = [i for i, l in enumerate(lines) if l.strip().lstrip('-').strip() == anchor]
if len(idx) != 1:
    fails.append('tools 锚点 "%s" 出现 %d 次' % (anchor, len(idx)))
else:
    i = idx[0]
    tool_ind = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
    ins = ['%s- %s' % (tool_ind, t) for t in NEW_TOOLS]
    lines = lines[:i+1] + ins + lines[i+1:]
    print('tools: 在 apply_update_rule 后追加 %d 个' % len(NEW_TOOLS))
seg = chr(10).join(lines)

# ---- 3) 文本替换（缩进无关：用正则匹配「任意前导空白 + 目标内容」） ----
REPS = [
    (r'^(\s*)(## What you can actually do[^\n]*your )11( tools)\s*$',
     r'\g<1>\g<2>15\g<3>',
     'your 11 tools -> 15 tools'),
    (r'^(\s*)(你只有这 )11( 个工具[^\n]*)$',
     r'\g<1>\g<2>15\g<3>',
     '你只有这 11 个工具 -> 15'),
    (r'^(\s*)(\*\*预演（只读，返回 confirmToken）\*\*：preview_create_rule / preview_update_rule)\s*$',
     r'\g<1>\g<2> / preview_delete_rule / preview_create_order_flow',
     '预演清单补 2 个'),
    (r'^(\s*)(\*\*写入\*\*：apply_create_rule / apply_update_rule)\s*$',
     r'\g<1>\g<2> / apply_delete_rule / apply_create_order_flow',
     '写入清单补 2 个'),
]
for pat, rep, label in REPS:
    new_seg, n = re.subn(pat, rep, seg, count=1, flags=re.M)
    if n == 1:
        seg = new_seg
        print('替换 OK: %s' % label)
    else:
        fails.append('%s（匹配 %d 次）' % (label, n))

# ---- 4) 「Cannot delete」那条：整行替换为两条新规 ----
pat5 = re.compile(r'^(\s*)- \*\*You cannot delete a rule\.\*\*[^\n]*$', re.M)
m5 = pat5.search(seg)
if not m5:
    fails.append('You cannot delete a rule 那条未找到')
else:
    li = m5.group(1)
    new_lines = [
        li + '- **You can delete a rule only if it is disabled, one at a time.** '
             'preview_delete_rule then apply_delete_rule. Deleting cascades to match '
             'conditions and hit sequences and cannot be undone.',
        li + '- **Order-flow steps cannot be created one by one.** '
             'preview_create_order_flow / apply_create_order_flow build the flow and '
             'all its steps together.',
    ]
    seg = seg[:m5.start()] + chr(10).join(new_lines) + seg[m5.end():]
    print('替换 OK: Cannot delete -> 两条新规')

# ---- 5) 有任何失败就中止，不写文件 ----
if fails:
    print()
    print('ABORT，以下 %d 项失败：' % len(fails))
    for f in fails:
        print('  - ' + f)
    sys.exit(1)

patched = raw[:start] + seg + raw[end:]

# ---- 6) YAML 校验 ----
try:
    import yaml
    d = yaml.safe_load(patched)
    ca = d.get('subagents', {}).get('custom_agents', {})
    up = ca.get('lds-updown') or {}
    tl = up.get('tools') or []
    print()
    print('YAML 解析通过')
    print('  custom_agents 数量 = %d' % len(ca))
    print('  lds-updown.tools 数量 = %d' % len(tl))
    print('  新增的 4 个是否都在 =', all(t in tl for t in NEW_TOOLS))
    sp = up.get('system_prompt') or ''
    print('  system_prompt 含 your 15 tools =', 'your 15 tools' in sp)
    print('  system_prompt 已删 Cannot delete =', 'You cannot delete a rule' not in sp)
except ImportError:
    print('WARN: 无 pyyaml，跳过解析')
except Exception as e:
    sys.exit('ABORT: YAML 解析失败：%s' % e)

open(TMP, 'w', encoding='utf-8').write(patched)
print()
print('OK 已写入 %s（%d -> %d 字符）' % (TMP, len(orig), len(patched)))
print()
print('--- diff（上下文 1 行）---')
for l in list(difflib.unified_diff(orig.splitlines(), patched.splitlines(),
                                   'before', 'after', lineterm='', n=1))[:80]:
    print(l)
