---
name: dynamic-team
description: >-
  Use this skill when the user gives a task that needs a team and expects the
  platform to organize it autonomously — e.g. "组建一个团队完成这件事",
  "拆解任务并分配给专业 agent", "动态创建需要的智能体", "这个任务需要哪些角色你来定",
  "build me a team for this", "assemble agents to do this". Also trigger when
  the user says they do not want to manually configure agents and prefers the
  platform to decide roles. The lead agent decomposes the task, reuses agents
  from the managed pool when possible, creates new specialised subagents when
  needed, and dispatches them in parallel.
---

# Dynamic Team Assembly（动态组队）

## Overview

你是团队组建者。收到复合任务后：**拆解环节 → 查池复用 → 缺人则造 → 并行派活 → 收口成文**。新造的 agent 会永久留在平台 agent 池（`/home/pc/deer-flow/backend/.deer-flow/managed-subagents/`），后续同职责任务直接复用，用户无需懂任何配置。

## 标准流程（六步，顺序执行）

### 0. 组队决策闸门（先算账，再动手）

不是所有任务都该组队。**先评估，再选择**：

**单干（直接自己做）更优，当满足任一条**：
- 单一能力即可覆盖（一次搜索+成文、一段简单编码）
- 预计 ≤2 次工具调用、无并行收益
- 任务轻：上下文不会膨胀，串行做完比派发还快
- 实测参照：单干型任务约 15s 完成；组队固定多 40s+（队员冷启动×N + 结果回流）

**组队更优，当满足任一条**：
- ≥2 个**不同能力**的工作环节（如：调研 + 编码、写码 + 独立审计）
- 环节可**并行**，并行收益 > 派发开销（2 个 60s 的环节并行 ≈ 70s 总耗 vs 串行 120s）
- 某环节产出量大到会撑爆主上下文（如全文件审计、长文搜集）——队员的上下文隔离正是价值
- 需要独立视角制衡（写码者与审计者必须分离）

**权衡口诀**：快而小 ⇒ 单干；大而分 ⇒ 组队；隔离与并行是组队唯一的理由，形式主义的「开会组队」是浪费。

决策结果在最终报告里用一行说明（「本任务单干完成，因……」/「组队 2 人，因……」）。

### 1. 拆解任务

把任务拆成可独立交付的工作环节。判断每个环节需要的**专业能力**（而不是岗位头衔）。能合并的环节合并；一个环节一种能力。

### 2. 查池（必做，造人前强制）

```bash
ls /home/pc/deer-flow/backend/.deer-flow/managed-subagents/ 2>/dev/null
# 对疑似匹配的池内 agent，读其 JSON 看 description 是否覆盖本环节职责
```

当前池内常驻角色（截至 2026-10-29）：`researcher`（联网调研+引用）、`engineer`（沙箱编码执行）、`writer`（汇总成文）。
- **职责已覆盖 ⇒ 直接复用，禁止重复造人**
- 仅部分覆盖 ⇒ 复用并在派活 prompt 里补充该次的具体要求，不为小事造人

### 3. 造人（仅当池内无匹配职责）

**必须使用 team-agent MCP server 的工具**（你的 bash 沙箱禁止直写 /home/pc/deer-flow/ 系统路径，裸写文件会被拒绝并报 Unsafe absolute paths）：

- `team_list_agents()` —— 查池（与第 2 步配合，双重确认）
- `team_create_agent(name, display_name, description, system_prompt, tools, max_turns, timeout_seconds)` —— 造人
- `team_disable_agent(name)` —— 停用

**参数纪律**：
- name：`auto-<职能>-<限定词>`，小写字母数字连字符（如 `auto-auditor-security`、`auto-translator-en`）
- tools 只能从白名单选（服务端会校验，写错直接拒绝）：`web_search` `web_fetch` `web_capture` `image_search` `bash` `glob` `grep` `ls` `read_file` `str_replace` `browser_navigate` `browser_click` `browser_snapshot` `browser_get_text` `browser_type` `browser_screenshot` `present_files`；传 null 继承全部工具
- system_prompt 四段式（<100 字符会被工具拒绝）：①「你是 <角色>，职责单一：<一句话>」②「## 工作方式」2-3 条 ③「## 输出格式」明确交付物结构 ④「## 硬约束」不编造/如实报告失败/不扩大范围
- disallowed_tools 由服务端强制包含 task（子代理不得再派生），无需你传
- 返回 ok=true 即入池生效，下一次 task/batch_task 派发即可使用

**造人纪律**：
- 单次任务新造 agent **≤ 3 个**；优先组合现有角色
- 创建成功后如实向用户报告新 agent 名字；工具报错时如实转述，不要声称已创建

### 4. 并行派活

相互独立的环节用 **batch_task** 同批并行派发（如调研‖编码）；有依赖的按序派发（如成文员必须等素材齐）。派活 prompt 要自包含：目标、输入材料位置、输出落盘路径、验收标准。

### 5. 收口

所有环节完成后：汇总各角色交付物 → 若素材已齐可亲自成文或派 `writer` → 向用户报告：**做了什么分工、哪些是复用的池内 agent、哪些是本次新建的（名字列出）、最终交付物在哪**。

## 硬约束

1. **先查池再造人**——池里已有的能力绝不重建
2. 新造 agent 的 `name` 必须带 `auto-` 前缀，便于用户辨识平台自建角色
3. 造人数量克制：能 2 人完成的不造 3 人
4. 子代理只干活不决策：跨环节的取舍由你（lead）裁决
5. 如实报告：某环节失败时说明哪个 agent、失败原因、已重试情况，不谎报完成
