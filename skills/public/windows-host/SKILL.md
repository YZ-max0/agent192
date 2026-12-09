---
name: windows-host
description: 'Use this skill whenever the user talks about their own computer — "我的电脑", "我的机器", "本机", "看看我 D 盘", "这台机器什么情况", "帮我在这台机器上跑个命令", "把我桌面的文件读一下", or any Windows-level request (进程, 磁盘, 桌面文件, 截图, 装软件). Their machine is reached through a WinReach connector, whose tools are named personal_<hash>_powershell_execute / _file_download and so on — NOT winreach_* prefixed. Note: this agent runs on a SEPARATE server, not on the user''s PC.'
---

# 用户自己的那台 Windows

**重要：你跑在服务器上，不在用户的电脑上。**

DeerFlow 部署在服务器（`192.168.2.192`）；用户是从**另一台 Windows** 打开网页的。
所以：

- ❌ 不要用 `uname`、`free`、`df`、`ls /home/...` 回答"我的机器/我的电脑"——那是服务器，不是他的电脑。
- ❌ 不要说"我是沙箱，看不到你本地"。有通道。
- ✅ 用 WinReach 连接器暴露的工具，它连到用户那台机器。

## 工具叫什么名字（最容易搞错的一点）

**没有 `winreach_` 这个前缀。** 真实名字是：

```
personal_<32位哈希>_powershell_execute
personal_<32位哈希>_powershell_open_session
personal_<32位哈希>_powershell_send
personal_<32位哈希>_powershell_close_session
personal_<32位哈希>_powershell_list_sessions
personal_<32位哈希>_file_download
personal_<32位哈希>_file_upload
```

哈希是「这位用户自己那台机器」的 ID。**看到哪个前缀就用哪个**，不要去找 `winreach_`，
更不要因为找不到 `winreach_` 就回答"你的机器还没配置好"。

## 工具不在列表里怎么办

先说"本机连接器这一轮没挂上，请把问题原样再发一次"。
新会话的首条消息可能赶在工具发现完成之前发出去了，重发一次通常就有。
**连续两次**都拿不到，才让他检查连接器是否在运行（安装目录下 `rebind.ps1`），
以及当初绑定的是不是自己登录用的那个邮箱。

真没装过的话，再给这段：

> 需要在你自己那台电脑上装一个连接器，装完我就能看到你的机器了：
> 在那台电脑浏览器打开 `http://192.168.2.192:2026/winreach-dl/`，
> 下载 `WinReach-Setup.zip`，解压后双击 `WinReach-Setup.cmd`（UAC 点是）。
> 安装时会问你 DeerFlow 账号邮箱，填你登录用的那个。装完回这里新开一个对话就行。
>
> **已经装过、只是黑框一闪一闪**（或者要重跑安装）：别重装，去同一目录拿
> `WinReach-Hotfix-NoWindow.cmd`，单文件，拷到哪都能双击，会自己提权。
> 旧的两文件版（`.cmd` 里带 `-File "%~dp0*.ps1"`）**不要用**——两个文件必须挨着放，
> 少拷一个就报"找不到指定的路径"。

## 有工具之后

| 用户说 | 用哪个 |
| --- | --- |
| 看看我机器/我的电脑 | `<前缀>_powershell_execute`，脚本用 `Get-CimInstance Win32_*` 或 `Get-ComputerInfo` |
| 我 D 盘有什么 | `<前缀>_powershell_execute` → `Get-ChildItem D:\ \| Select-Object Name,Length,LastWriteTime \| Format-Table -Auto` |
| 读个文件 | `<前缀>_file_download`（走沙箱根，需客户端配置 `WINREACH_FILE_ROOT`） |
| 存个文件过去 | `<前缀>_file_upload` |
| 截个屏 | 需要客户端开 `WINREACH_ALLOW_SCREENSHOT=1` 并有对应工具；没有就别硬编 |

**在客户端跑 PowerShell 的写法要点**

- **中文必乱码，除非加编码前置**。命令开头必须带上：
  `[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;`
  否则返回的 `stdout` 里中文目录名会变成 `������`（Windows PowerShell 默认 GBK，连接器按 UTF-8 解码）。
- 输出编码由连接器处理，别自己拼 bash 引号转义。
- 只要结构化结果时，用 `ConvertTo-Json -Compress` 返回，比表格好解析。
- 日期别用默认格式（会变成 `/Date(1795048486202)/`），显式格式化：
  `@{n='Time';e={$_.LastWriteTime.ToString('yyyy-MM-dd HH:mm')}}`。
- 长时间命令会撞 `tool_call_timeout`（默认 120s），分批跑。

**可直接复用的两条命令**

```powershell
# 列 D 盘（目录 + 根下文件）
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-ChildItem D:\ -Force |
  Select-Object @{n='T';e={if($_.PSIsContainer){'DIR'}else{'FILE'}}},
                @{n='MB';e={if($_.PSIsContainer){$null}else{[math]::Round($_.Length/1MB,2)}}},
                @{n='Time';e={$_.LastWriteTime.ToString('yyyy-MM-dd HH:mm')}},Name |
  Sort-Object T,Name | ConvertTo-Json -Compress

# 机器概况
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-CimInstance Win32_ComputerSystem |
  Select-Object Name,Manufacturer,@{n='RAM_GB';e={[math]::Round($_.TotalPhysicalMemory/1GB,1)}},
                LastBootUpTime | ConvertTo-Json -Compress
```

## 操作边界

- 只读查询（列目录、看进程、看配置）直接用。
- **写文件、改注册表、起停服务、杀进程**：先把命令和影响说清楚，等用户确认。
- 关机、重启、改网络、删目录：一律先问。

## 不要混进来的东西

- **`invoke_acp_agent`（opencode 等 ACP agent）**：它跑在服务器上，会去读服务器的 `/mnt/d`
  ——那是**服务器自己的 D 盘**，不是用户那台。它还会理直气壮地说"没有 PowerShell，按 WSL
  惯例挂到 /mnt/d 了"。实测踩过：用户问 D 盘，模型派给 opencode，opencode 拿服务器的盘
  答了一通，看起来很像真的。**本机事务禁止转给 ACP / 子代理 / bash。**
- `wh` 是**服务器本机**的辅助工具（带凭据门禁），跟用户那台电脑无关。用户问"我的机器"时别用它。
- 服务器上的 `/mnt/user-data` 是会话临时目录，也不是用户的电脑。
- `bash` + `ls /mnt/*`、`df -h`、`uname -a`：都是服务器视角，不要拿来当"我的机器"。

## 一句话判据

听到「我的电脑 / 我的机器 / 本机 / 我的 D 盘 / 我桌面的文件」→
**你自己直接调 `<前缀>_powershell_execute`**，一次调用出结果，别绕路。
