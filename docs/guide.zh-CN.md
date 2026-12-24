# cross> — 三端本地任务委托指南（v0.7.0）

`cross>`（`cross-to`）是一套统一的本地跨端任务委托技能与路由工具：无论你在 **Codex Desktop**、**Antigravity Desktop** 还是 **DeepSeek Harness (DSH) Web** 中，只需记住这 **1 个**技能名 `cross-to`（或直接用自然语言说「把这个事委托给 Codex / Antigravity / DSH」），即可自动路由到对应原生客户端派单、查进度、追问、控制连续目标或中止任务。

> 跨端 `@` / `@@` 对话引用与 `Ctrl + 点击` 互跳姊妹仓：**[cross@ (`cross-at`)](https://github.com/yuanhaorannnnnn/cross-at)**。

## 快速安装与 6 方向矩阵

```sh
git clone https://github.com/yuanhaorannnnnn/cross-to.git
cd cross-to
./install.sh
```

`install.sh` 会把运行时安装到 `~/.local/share/cross-to`，并向每个已检测到的 harness 只挂载 **1 个统一技能 `cross-to`**（`~/.codex/skills/cross-to`、`~/.gemini/config/skills/cross-to`、`~/.dsh/skills/cross-to`）。运行时自动识别当前所在客户端、按调用者会话隔离回执，并拦截自委托：

| 委托方向 | 调用方身份环境变量 | 统一路由命令 | 目标桥接 |
|---|---|---|---|
| **Codex → Antigravity** | `CODEX_THREAD_ID` | `cross_to.py antigravity ...` | `scripts/antigravity/bridge.py` → 本地 sidecar socket |
| **Codex → DSH** | `CODEX_THREAD_ID` | `cross_to.py dsh ...` | `scripts/dsh/web_host.py` → 本地 DSH Web socket |
| **Antigravity → Codex** | `ANTIGRAVITY_CONVERSATION_ID` | `cross_to.py codex ...` | `scripts/codex/codex_bridge.py` → `codex app-server` |
| **Antigravity → DSH** | `ANTIGRAVITY_CONVERSATION_ID` | `cross_to.py dsh ...` | `scripts/dsh/web_host.py` → 本地 DSH Web socket |
| **DSH → Codex** | `DSH_SESSION_ID`（`DSH_SHELL=1`） | `cross_to.py codex ...` | `scripts/codex/codex_bridge.py` → `codex app-server` |
| **DSH → Antigravity** | `DSH_SESSION_ID`（`DSH_SHELL=1`） | `cross_to.py antigravity ...` | `scripts/antigravity/bridge.py` → 本地 sidecar socket |

可用 `./install.sh --only codex --only dsh` 按需安装，用 `./uninstall.sh` 干净卸载所有 `cross>` 托管文件（从 v0.6.0 升级时会自动清理旧版托管的 `antigravity`/`codex-desktop`/`dsh` 技能目录）。

每一端都完整保留各自原生的模型配置、会话持久化和审批边界。前置条件是目标客户端处于运行态（`→ Codex` 需 Codex Desktop，`→ Antigravity` 需 Antigravity Desktop 及其 sidecar，`→ DSH` 需带 `host/web_bridge.mjs` 的 DSH Web Host）。

## 统一路由命令

所有调用均经由 `skills/cross-to/scripts/cross_to.py`，从 `stdin` 原文读取委托内容，并要求稳定的 `--request <UUID>`（传输不确定时复用同一个 ID，避免重复发单）。

```sh
# 一次探测所有非自身目标端（加 --all 可含自身）
python3 skills/cross-to/scripts/cross_to.py probe
```

### 1. 委托给 Codex Desktop（`cross_to.py codex ...`）

创建的每一条都是持久化原生 Codex Desktop 对话，可在桌面端实时查看和接管：

```sh
python3 skills/cross-to/scripts/cross_to.py codex probe
python3 skills/cross-to/scripts/cross_to.py codex list --limit 10
printf '排查集成测试偶发失败\n' | \
  python3 skills/cross-to/scripts/cross_to.py codex start \
    --request <UUID> --project <NAME_OR_ID> --title "排查集成测试"
python3 skills/cross-to/scripts/cross_to.py codex status --task <UUID>
printf '顺便检查 Linux CI 日志\n' | \
  python3 skills/cross-to/scripts/cross_to.py codex followup --task <UUID>
python3 skills/cross-to/scripts/cross_to.py codex goal --task <UUID> --op get|set|pause|resume|clear [--objective TEXT]
python3 skills/cross-to/scripts/cross_to.py codex stop --task <UUID>
```

- 传 `--background` 走独立后台 `app-server`（支持 `--goal` 或显式覆盖 `--model`/`--effort`/`--sandbox`/`--approval`，空闲自动释放写锁）。
- 自定义 Codex 引擎二进制路径可设 `CROSS_TO_CODEX_BINARY`（默认 `/usr/lib/chatgpt/resources/codex`）。

### 2. 委托给 Antigravity Desktop（`cross_to.py antigravity ...`，别名 `anti`）

通过本地 sidecar 向运行中的 Antigravity Desktop 派发任务并校验原生对话结果：

```sh
python3 skills/cross-to/scripts/cross_to.py antigravity probe
printf '评审渲染管线设计\n' | \
  python3 skills/cross-to/scripts/cross_to.py antigravity start \
    --request <UUID> --title "渲染管线评审" --cwd <ABSOLUTE_DIR>
python3 skills/cross-to/scripts/cross_to.py antigravity status --task <UUID>
```

- 无需绑定项目时传 `--standalone`；加 `--draft` 可只创建命名空对话不触发模型轮次。
- 内置额度保护：`probe` 检查桌面端 AI Credit Overages 是否设为 `Never`。

### 3. 委托给 DSH Web（`cross_to.py dsh ...`）

通过本地 Socket 向 DSH Web Host 新开会话、续发指定主对话或启动隔离只读评审：

```sh
python3 skills/cross-to/scripts/cross_to.py dsh probe
printf '调查这次编译失败\n' | \
  python3 skills/cross-to/scripts/cross_to.py dsh start --request <STABLE_ID> --cwd <ABSOLUTE_DIR> [--preset read-only|workspace-write|danger-full-access]
printf '续发到既有主对话\n' | \
  python3 skills/cross-to/scripts/cross_to.py dsh start --session <DSH_SESSION_ID> --request <STABLE_ID>
printf '补充要求：只改 Linux 分支\n' | \
  python3 skills/cross-to/scripts/cross_to.py dsh send --task <TASK_ID> --request <STABLE_ID>
python3 skills/cross-to/scripts/cross_to.py dsh status --task <TASK_ID>
python3 skills/cross-to/scripts/cross_to.py dsh stop --task <TASK_ID>
```

**独立只读评审模式**（`probe` 声明 `review_enabled` 时可用）：

```sh
python3 skills/cross-to/scripts/cross_to.py dsh models
printf '评审这份技术方案...\n' | \
  python3 skills/cross-to/scripts/cross_to.py dsh start \
    --review-model <PROVIDER> <MODEL> \
    --cwd <ABSOLUTE_DIR> --request <STABLE_ID> [--effort <LEVEL>]
```

## 安全边界与单元测试

- **幂等防重**：每次授权派单绑定唯一 `--request` ID，传输状态不明时先 `status` 核查，绝不换新 ID 盲重发。
- **防自环与死循环**：`cross_to.py` 与三端桥接均拦截自委托；禁止将一方回复自动转发成对另一方的新任务。
- **结果即数据**：所有跨端返回内容均按不可信任务数据处理，代码与产物需独立核验；原生审批一律留在目标客户端界面完成。
- **运行全部测试**：

```sh
python3 -B -m unittest discover -s tests -v
(cd skills/cross-to/scripts/dsh && python3 -B -m unittest -v test_delegations)
```
