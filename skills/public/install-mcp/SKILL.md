---
name: install-mcp
description: >-
  Use this skill when the user provides an MCP server configuration (JSON with
  mcpServers, url, apikey, command etc.) in conversation and wants it installed,
  enabled, or used — e.g. "把这个 MCP 配置装上", "帮我配置企业微信邮箱 MCP",
  "install this MCP server", "加上这个工具配置". Also trigger when the user asks
  why a previously discussed MCP configuration is not working.
---

# Install MCP Server Configuration

## Overview

DeerFlow 的 MCP 工具由配置文件装配，且**支持热加载**：改写配置文件后，用户下一次对话自动生效，**不需要也不允许重启服务**。你的职责是把用户在对话中给出的 MCP 配置，规范化后写入正确的配置文件。

## 核心事实（必须遵守）

1. **唯一装配入口**：`/home/pc/deer-flow/backend/extensions_config.json`
   - 结构：`{"mcpServers": {"<server_name>": {<config>}}}`
   - 写入后下一句对话自动生效（每次工具装配都会做配置文件 sha256 签名检查）
2. **三条铁律**（违反任一条工具会被静默丢弃或装配失败）：
   - `type` 只允许 `stdio` / `sse` / `http` 三种值。用户配置里常见 `"streamable-http"`，必须改写为 `"http"`
   - server 名（mcpServers 的 key）必须匹配 `^[A-Za-z0-9_-]+$`——**禁止中文名**，工具名会带此前缀，中文名导致工具被静默丢弃。中文名改写为拼音或英文短名（如 `企业微信邮箱` → `wecom-mail`）
   - HTTP/SSE 类型必须有 `url`；stdio 类型必须有 `command`
3. **写前必读旧文件并合并**：绝不能覆盖已有 server；用 bash 读取现有 JSON → 合并 mcpServers → 原子写（先写临时文件再 mv）
4. **禁止事项**：
   - 不要把配置写到 `/mnt/user-data/outputs/` 或任何沙箱工件目录——那里只是产物存档，永远不会被装配
   - 不要建议重启服务（热加载已覆盖）
   - 不要自行发明字段；只保留 DeerFlow 认识的字段（enabled/type/url/headers/command/args/env/description）

## 操作步骤

1. **提取与规范化**：从用户消息（或其指定文件）中提取 mcpServers 配置；执行三条铁律的改写；为每个 server 补 `"enabled": true` 和一句 `description`
2. **握手预检（推荐）**：对 http/sse 类型，先在 bash 里用 python 快速探测该 URL 是否可达并发现工具（超时 20s），把发现到的工具名告诉用户。若探测失败，如实告知失败原因，不要写配置
3. **合并写入**：
   ```bash
   python3 - <<'PY'
   import json, os, tempfile
   p = "/home/pc/deer-flow/backend/extensions_config.json"
   old = {}
   if os.path.exists(p):
       old = json.load(open(p))
   servers = old.get("mcpServers", {})
   servers.update(<规范化后的新 servers>)
   tmp = p + ".tmp"
   json.dump({"mcpServers": servers}, open(tmp, "w"), ensure_ascii=False, indent=2)
   os.replace(tmp, p)
   print("written:", list(servers.keys()))
   PY
   ```
4. **回读校验**：重新读取文件，打印确认新 server 已在且 JSON 合法
5. **告知用户**：列出装好的 server 与发现的工具名，说明「从你的下一句话开始生效，直接说你的任务即可」

## 安全提醒

- apikey/secret 以明文存在配置文件中；如用户贴出的 key 可能已泄露，建议其在管理后台重置
- 不要把 apikey 写进对话回复正文（回显打码）

## 用户级（个人）配置的说明

若用户希望配置**只对自己生效**（而非全服务器），告知其路径为 DeerFlow 用户目录下的 `integrations/mcp.json`（Web 端 Settings → 集成/MCP 中保存），该文件同样热加载；但没有 bash 之外的用户级写入通道时，走全局配置文件是唯一自主通道，需向用户说明这是管理员级变更。
