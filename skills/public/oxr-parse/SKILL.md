---
name: oxr-parse
description: >-
  Use this skill when the user asks to parse, extract, or convert a document
  (PDF / scanned page / patent / paper / report / contract) into Markdown,
  especially when math formulas, tables, or layout fidelity matter — e.g.
  "解析这个 PDF", "把这份专利转成 Markdown", "文档里有公式，别丢",
  "提取这份报告的表格", "上传知识库前先解析", "OXR 解析", "parse this PDF",
  "convert to markdown". Also trigger when a previous knowledge-base upload
  lost formulas or truncated content and the user wants a faithful re-parse.
---

# OXR Document Parsing (local service)

## Overview

本机已部署 OXR 文档解析服务（SoMarkAI OXR-1.0：SigLIP2 视觉编码器 + Qwen3-0.6B 解码器，vLLM 承载），专门把 PDF/扫描页转成**保留公式、表格、版面层级**的 Markdown。你（agent）可以直接在 bash 里调用它，不需要任何额外配置。

## 服务事实（必须遵守）

1. **入口**：`POST http://127.0.0.1:8080` 不对——正确入口是 API 网关 **`http://127.0.0.1:8300/v1/parse/sync`**
2. **调用方式**（multipart/form-data）：
   ```bash
   curl -s --noproxy '*' --max-time 540 http://127.0.0.1:8300/v1/parse/sync \
     -F 'file=@/path/to/document.pdf' \
     -F 'api_key=dummy' \
     -F 'output_formats=markdown' \
     -o /tmp/oxr_result.json
   ```
   - `api_key` 固定填 `dummy`（本机部署未开鉴权，但字段必填）
   - **必须带 `--noproxy '*'`**（本机代理会造成假失败）
3. **耗时预期**：单文档 1–4 分钟属正常（10240 token 上下文、eager 模式）。`curl --max-time` 至少给 540s，**不要在 60s 内判定失败**
4. **结果提取**：JSON 结构 `data.result.outputs.markdown`：
   ```bash
   python3 -c "
   import json
   d = json.load(open('/tmp/oxr_result.json'))
   assert d.get('code') == 0, d.get('message')
   md = d['data']['result']['outputs']['markdown']
   open('/mnt/user-data/outputs/parsed.md','w').write(md)
   print('chars:', len(md))
   "
   ```
5. **大文档走异步**（超过 20 页或 sync 超时）：
   - 提交：`POST /v1/parse/async`（同参数）→ 返回 `task_id`
   - 轮询：`POST /v1/parse/async_check`，JSON body `{"task_id": "...", "api_key": "dummy"}`，间隔 15s
6. **图片资产**：markdown 里的 `![](outputs/<file>/imgs/x.png)` 是**服务端工作目录的相对路径**，文件本体不在沙箱。如需图片，向用户说明图片保留在 OXR 服务端（`/home/pc/oss/repos/OXR` 下 outputs/），文本内容已完整
7. **禁止事项**：
   - 不要把全文回显到对话——写入 `/mnt/user-data/outputs/` 并告知路径
   - 不要截断或「摘要式」转存——用户要的就是完整解析（此前知识库 80 行截断是被明确否定过的行为）
   - 解析失败时如实报告 `message` 字段原文，不要编造成功
8. **上下文上限**：单次请求 10240 token（约 15–20 页图文）；更长文档分文件或走异步

## 与知识库的配合

用户要求「把文档存进知识库」时：**先用本技能解析出 markdown，再把 markdown 内容上传**，而不是直接传 .pdf/.docx 二进制——公式和表格才能保留。
