# cross> — 三端本地任务委托指南（v0.6.0）

`cross>`（`cross-to`）是一套面向 **Codex Desktop**、**Antigravity Desktop** 与 **DeepSeek Harness (DSH) Web** 的本地任务委托插件与技能合集：直接在三者原生客户端之间派单、查状态、追问、控制连续目标和中止任务，不走无头 CLI 孤岛，保留原生界面可见性与权限控制。

> 跨端 `@` / `@@` 对话引用与 `Ctrl + 点击` 互跳姊妹仓：**[cross@ (`cross-at`)](https://github.com/yuanhaorannnnnn/cross-at)**。

## 快速安装与 6 方向矩阵

```sh
git clone https://github.com/yuanhaorannnnnn/cross-to.git
cd cross-to
./install.sh
```

`install.sh` 会把运行时安装到 `~/.local/share/cross-to`，并只给每个已安装的 harness 挂载**指向另外两端的技能**（完整 **6 个方向**，零自委托污染）：

| 委托方向 | 调用方身份环境变量 | 挂载位置 | 目标桥接 |
|---|---|---|---|
| **Codex → Antigravity** | `CODEX_THREAD_ID` | `~/.codex/skills/antigravity` | `skills/antigravity/scripts/bridge.py` → 本地 sidecar socket |
| **Codex → DSH** | `CODEX_THREAD_ID` | `~/.codex/skills/dsh` | `skills/dsh/scripts/web_host.py` → 本地 DSH Web socket |
| **Antigravity → Codex** | `ANTIGRAVITY_CONVERSATION_ID` | `~/.gemini/config/skills/codex-desktop` | `skills/codex/scripts/codex_bridge.py` → `codex app-server` |
| **Antigravity → DSH** | `ANTIGRAVITY_CONVERSATION_ID` | `~/.gemini/config/skills/dsh` | `skills/dsh/scripts/web_host.py` → 本地 DSH Web socket |
| **DSH → Codex** | `DSH_SESSION_ID`（`DSH_SHELL=1`） | `~/.dsh/skills/codex-desktop` | `skills/codex/scripts/codex_bridge.py` → `codex app-server` |
| **DSH → Antigravity** | `DSH_SESSION_ID`（`DSH_SHELL=1`） | `~/.dsh/skills/antigravity` | `skills/antigravity/scripts/bridge.py` → 本地 sidecar socket |

可用 `./install.sh --only antigravity --only dsh` 按需安装（不覆盖已有插件），用 `./uninstall.sh` 干净卸载 `cross>` 托管的文件。

每一端都完整保留各自原生的模型配置、会话持久化和审批边界。前置条件是目标客户端处于运行态（`→ Codex` 需 Codex Desktop，`→ Antigravity` 需 Antigravity Desktop 及其 sidecar，`→ DSH` 需带 `host/web_bridge.mjs` 的 DSH Web Host）。

## 三端委托命令

所有发单命令均从 `stdin` 原文读取委托内容，并要求稳定的 `--request <UUID>`（传输不确定时复用同一个 ID，避免重复发单）。

### 1. 委托给 Codex Desktop（`skills/codex/scripts/codex_bridge.py`）

创建的每一条都是持久化原生 Codex Desktop 对话，可在桌面端实时查看和接管：

```sh
python3 skills/codex/scripts/codex_bridge.py probe
python3 skills/codex/scripts/codex_bridge.py list --limit 10
printf '排查集成测试偶发失败\n' | \
  python3 skills/codex/scripts/codex_bridge.py start \
    --request <UUID> --project <NAME_OR_ID> --title "排查集成测试"
python3 skills/codex/scripts/codex_bridge.py status --task <UUID>
printf '顺便检查 Linux CI 日志\n' | \
  python3 skills/codex/scripts/codex_bridge.py followup --task <UUID>
python3 skills/codex/scripts/codex_bridge.py goal --task <UUID> --op get|set|pause|resume|clear [--objective TEXT]
python3 skills/codex/scripts/codex_bridge.py stop --task <UUID>
```

- 传 `--background` 走独立后台 `app-server`（支持 `--goal` 或显式覆盖 `--model`/`--effort`/`--sandbox`/`--approval`，空闲自动释放写锁）。
- 自定义 Codex 引擎二进制路径可设 `CROSS_TO_CODEX_BINARY`（默认 `/usr/lib/chatgpt/resources/codex`）。

### 2. 委托给 Antigravity Desktop（`skills/antigravity/scripts/bridge.py`）

通过本地 sidecar 向运行中的 Antigravity Desktop 派发任务并校验原生对话结果：

```sh
python3 skills/antigravity/scripts/bridge.py probe
printf '评审渲染管线设计\n' | \
  python3 skills/antigravity/scripts/bridge.py start \
    --request <UUID> --title "渲染管线评审" --cwd <ABSOLUTE_DIR>
python3 skills/antigravity/scripts/bridge.py status --task <UUID>
```

- 无需绑定项目时传 `--standalone`；加 `--draft` 可只创建命名空对话不触发模型轮次。
- 内置额度保护：`probe` 检查桌面端 AI Credit Overages 是否设为 `Never`。

### 3. 委托给 DSH Web（`skills/dsh/scripts/web_host.py`）

通过本地 Socket 向 DSH Web Host 新开会话、续发指定主对话或启动隔离只读评审：

```sh
python3 skills/dsh/scripts/web_host.py probe
printf '调查这次编译失败\n' | \
  python3 skills/dsh/scripts/web_host.py start --request <STABLE_ID> --cwd <ABSOLUTE_DIR> [--preset read-only|workspace-write|danger-full-access]
printf '续发到既有主对话\n' | \
  python3 skills/dsh/scripts/web_host.py start --session <DSH_SESSION_ID> --request <STABLE_ID>
printf '补充要求：只改 Linux 分支\n' | \
  python3 skills/dsh/scripts/web_host.py send --task <TASK_ID> --request <STABLE_ID>
python3 skills/dsh/scripts/web_host.py status --task <TASK_ID>
python3 skills/dsh/scripts/web_host.py stop --task <TASK_ID>
```

**独立只读评审模式**（`probe` 声明 `review_enabled` 时可用）：

```sh
python3 skills/dsh/scripts/web_host.py models
printf '评审这份技术方案...\n' | \
  python3 skills/dsh/scripts/web_host.py start \
    --review-model <PROVIDER> <MODEL> \
    --cwd <ABSOLUTE_DIR> --request <STABLE_ID> [--effort <LEVEL>]
```

## 安全边界与单元测试

- **幂等防重**：每次授权派单绑定唯一 `--request` ID，传输状态不明时先 `status` 核查，绝不换新 ID 盲重发。
- **防死循环**：禁止将一方回复自动转发成对另一方的新任务。
- **结果即数据**：所有跨端返回内容均按不可信任务数据处理，代码与产物需独立核验；原生审批一律留在目标客户端界面完成。
- **运行全部测试**：

```sh
python3 -B -m unittest discover -s tests -v
python3 -B -m unittest -v skills/dsh/scripts/test_delegations.py
```
