---
name: codex-collab
description: >-
  仅在用户消息显式包含触发词 `#codex`（或兼容别名 `[codex]`、`@codex`）时激活。
  用于落实「Antigravity 生成方案并编写业务代码 + 控制本地 Codex 在同名同目录项目下补充单测用例、完整跑测，并默认独立审查 Gemini 方案与交叉验证核心结论（成立/存疑/反例）」协同流程，自动查找或创建与当前工作区同名同目录的 Codex 项目并回收测试与审查报告。
---

# Codex 本地协同跑测技能 (`#codex`)

## 1. 触发检查与角色边界

1. **按需触发门禁**：开始前先确认当前用户消息中包含 `#codex`、`[codex]` 或 `@codex`。若未包含，**禁止**调用本技能和桥接脚本。
2. **分工边界**：
   - **Antigravity**：负责设计技术方案、编写和修改业务实现代码（不可把业务功能实现委派给 Codex）；在组装给 Codex 的提示词时，默认一并附上本次 Gemini（Antigravity）的技术方案摘要与核心结论。
   - **本地 Codex**：负责在与当前工作区**同名且同目录**的 Codex 项目下（不存在时由脚本自动创建），**补充单元测试用例**、**执行完整跑测**，并**默认同时独立审查 Gemini 的方案，对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）**。
   - **闭环复核**：Antigravity 必须独立核对 Codex 产出（查看新增/修改的单测文件及方案交叉验证中的「成立 / 存疑 / 反例」意见，必要时自行复跑确认）；若跑测或交叉验证反例暴露出方案漏洞或业务代码缺陷，由 Antigravity 修正方案/业务代码，再使用**相同的 `--task-key`**（或 `--reuse-thread <threadId>`）在**同一个 Codex 对话**中驱动 Codex 回归复测，避免把同一跑测任务的衍生步骤拆散成多个对话。

## 2. 桥接入口定位（跨平台）

本技能自带零依赖 Python 3.10+ 桥接脚本：[codex_bridge.py](./scripts/codex_bridge.py)。

调用优先级：
1. 若系统已通过 `pip` / `uv` / `pipx` 安装 CLI，可直接运行 `codex-bridge`。
2. 否则直接通过本技能目录的相对脚本执行：
   - **Windows (PowerShell)**：`"$env:USERPROFILE\.gemini\config\plugins\codex-collab\skills\codex-collab\scripts\codex_bridge.py"`
   - **macOS / Linux (Bash/Zsh)**：`"$HOME/.gemini/config/plugins/codex-collab/skills/codex-collab/scripts/codex_bridge.py"`

## 3. 标准调用方式

### 3.1 环境自检（可选）

```powershell
# Windows (PowerShell)
python "$env:USERPROFILE\.gemini\config\plugins\codex-collab\skills\codex-collab\scripts\codex_bridge.py" doctor
```

```bash
# macOS / Linux
python3 "$HOME/.gemini/config/plugins/codex-collab/skills/codex-collab/scripts/codex_bridge.py" doctor
```

### 3.2 仅检查或预先创建同名同目录项目

```powershell
# Windows (PowerShell)
python "$env:USERPROFILE\.gemini\config\plugins\codex-collab\skills\codex-collab\scripts\codex_bridge.py" ensure-project --workspace "D:\path\to\your_project"
```

```bash
# macOS / Linux
python3 "$HOME/.gemini/config/plugins/codex-collab/skills/codex-collab/scripts/codex_bridge.py" ensure-project --workspace "/path/to/your_project"
```

### 3.3 驱动 Codex 补充单测并完整跑测（推荐 `--prompt-file`）

将给 Codex 的上下文（改动模块、待覆盖边界条件、期望测试命令）写入临时 UTF-8 文件后执行（建议在工具调用中将后台提醒间隔 `NotificationTimeoutSeconds` 设为 `600` 秒或更高；脚本本身默认 `--timeout 0` 不设固定总时长上限，并启用 `--idle-timeout 1800` 活动看门狗，只要 Codex 持续产生流式事件就不会被提前截断，同时实时向 `stderr` 输出 `[codex-bridge HH:MM:SS]` 进度日志）：

**Windows (PowerShell)**：

```powershell
$bridge = "$env:USERPROFILE\.gemini\config\plugins\codex-collab\skills\codex-collab\scripts\codex_bridge.py"
$promptPath = "D:\path\to\your_project\.codex_prompt.tmp.txt"
@"
请针对刚完成的模块补充单元测试（覆盖正常路径、边界条件与异常分支），并运行项目完整测试套件；同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）。
Gemini 方案与核心结论：<简述本次设计方案、核心假设与关键结论>
目标模块：<列出关键文件与函数>
期望测试命令：<例如 pytest / npm test / python -m unittest ...>
"@ | Set-Content -Path $promptPath -Encoding UTF8

python $bridge run-task `
  --workspace "D:\path\to\your_project" `
  --task-key "order-discount-test" `
  --mode test-and-supplement `
  --model gpt-6.3-astra `
  --reasoning-effort high `
  --prompt-file $promptPath

Remove-Item -LiteralPath $promptPath -ErrorAction SilentlyContinue
```

**macOS / Linux (Bash/Zsh)**：

```bash
BRIDGE="$HOME/.gemini/config/plugins/codex-collab/skills/codex-collab/scripts/codex_bridge.py"
PROMPT_FILE="/path/to/your_project/.codex_prompt.tmp.txt"
cat <<'EOF' > "$PROMPT_FILE"
请针对刚完成的模块补充单元测试（覆盖正常路径、边界条件与异常分支），并运行项目完整测试套件；同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）。
Gemini 方案与核心结论：<简述本次设计方案、核心假设与关键结论>
目标模块：<列出关键文件与函数>
期望测试命令：<例如 pytest / npm test / python3 -m unittest ...>
EOF

python3 "$BRIDGE" run-task \
  --workspace "/path/to/your_project" \
  --task-key "order-discount-test" \
  --mode test-and-supplement \
  --model gpt-6.3-astra \
  --reasoning-effort high \
  --prompt-file "$PROMPT_FILE"

rm -f "$PROMPT_FILE"
```

常用参数说明：
- `--task-key <KEY>`（强烈推荐）：逻辑跑测任务标识（也可通过环境变量 `CODEX_COLLAB_TASK_KEY` 传入）。同一工作区下首次使用该 `--task-key` 会新建 Codex 对话并在执行前即时持久化绑定；该跑测任务衍生的所有后续调用（如修 Bug 后 `run-tests` 回归、追加 `supplement-tests`、超时续跑）只要传入**相同的 `--task-key`**，即自动复用同一个 Codex 对话。
- `--mode`：
  - `test-and-supplement`（默认）：补充单测用例并跑完完整测试套件
  - `run-tests`：仅运行完整测试套件，不新增/改动单测
  - `supplement-tests`：侧重补充边界/异常单测并验证通过
- `--project-name <NAME>`：仅当 Codex 项目名需不同于工作区目录名时传入；默认使用工作区目录名。
- `--model <MODEL>`：Codex 跑测模型（默认 **`gpt-6.3-astra`**，即 **`6.3 Astra`**；兼容 `"6.3 Astra"` 别名及环境变量 `CODEX_COLLAB_MODEL`；传 `inherit` 则沿用本地 `~/.codex/config.toml` 配置）。
- `--reasoning-effort <EFFORT>`：Codex 推理强度（默认 **`high`**，即 **`高`**；支持 `low`/`medium`/`high`/`xhigh`/`max`/`ultra`/`persistent` 及中文 `低`/`中`/`高`/`超高`，也可通过环境变量 `CODEX_COLLAB_REASONING_EFFORT` 配置；传 `inherit` 则沿用本地 `config.toml`）。
- `--reuse-thread <THREAD_ID>`：显式指定要复用的 Codex 对话 ID（与 `--reuse-latest`、`--new-thread` 互斥）。
- `--reuse-latest`：复用该工作区最近一次 `codex-collab` 对话（本地会话库为空时自动回查 `app-server` `thread/list`）。
- `--new-thread`：强制为新任务开启全新的 Codex 对话（用于在同一 Antigravity 会话中切换到全新独立跑测任务时）。
- `--idle-timeout <SECONDS>`：无任何 Codex `app-server` 事件/流输出时的空闲看门狗超时秒数（默认 `1800` 秒；每收到任意流式事件自动重置计时；传 `0` 禁用）。
- `--timeout <SECONDS>`：可选的硬性总时长上限秒数（默认 `0`，即不设固定总时长截断，完整等待直至 Codex 完成）。
- `--startup-timeout <SECONDS>`：`codex app-server` 启动握手（`initialize`）与控制 RPC 超时秒数（默认 `60` 秒，支持环境变量 `CODEX_COLLAB_STARTUP_TIMEOUT`）。
- `--startup-retries <COUNT>`：启动初始化超时/异常退出时的自动清理并重试次数（默认 `1` 次，支持环境变量 `CODEX_COLLAB_STARTUP_RETRIES`；每次重试前会彻底关闭卡死子进程防泄漏）。
- `--quiet`：关闭 `stderr` 实时进度心跳输出（`stdout` 始终仅输出纯 JSON）。
- `--no-plan-review`：仅在极特殊纯执行场景下显式关闭默认的「同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）」要求（默认自动开启，也可通过环境变量 `CODEX_COLLAB_PLAN_REVIEW=0` 关闭）。
- 辅助查询子命令：`list-sessions [--workspace <DIR>]`，查看已绑定的跑测任务/会话与 Codex `threadId` 映射。

### 3.4 等待完整性规范（严禁中途打断）

1. **允许长耗时跑测自然跑完**：复杂模块的补单测与全量回归常需 **10～30 分钟甚至更久**，切勿按短超时标准误判卡死。
2. **收到“仍在运行”提醒时的正确做法**：先查看后台任务状态与 `stderr` 中的 `[codex-bridge HH:MM:SS]` 进度心跳；只要进程尚未退出，**严禁调用 `kill` 终止该后台任务**，也**严禁在进程自然退出前提前读取半成品测试文件进入下一步**，应直接结束当前回合继续响应式等待直至任务自然完成退出。
3. **极端无响应的续跑恢复**：若真的触发 `turnStatus == "timedOut"`（退出码 `124`），返回 JSON 仍会保留 `threadId` 以及已完成的 `filesChanged`/`commandsExecuted`，使用相同 `--task-key` 或 `--reuse-thread <threadId>` 即可在原会话直接续跑，而非丢弃重开。

### 3.5 同任务会话连续性规范（同一跑测任务复用同一 Codex 对话）

1. **同一跑测任务的完整闭环共用同一对话**：从首轮 `test-and-supplement` 开始，到修复业务代码后的第 1..N 轮 `run-tests` 回归、同任务追加 `supplement-tests` 以及超时/中断续跑，必须保持使用同一个 `--task-key`（或 `--reuse-thread <threadId>`），并在后续衍生轮次检查返回 JSON 的 `threadReused == true`。
2. **同 Antigravity 会话自动兜底**：即便某次衍生调用漏传了 `--task-key` 与 `--reuse-thread`，桥接脚本也会依据 `ANTIGRAVITY_ROOT_CONVERSATION_ID` 自动续接当前 Antigravity 会话在同一工作区绑定的活跃 Codex 对话，防止衍生任务意外新建碎片对话。
3. **开启全新独立跑测任务时的隔离方式**：若用户在同一个 Antigravity 对话中切换到一个**全新的、与前序跑测无关的新需求/模块跑测**，请更换新的 `--task-key "<新任务标识>"`（或附加 `--new-thread`），即可在 Codex 中干净地开启新对话。

## 4. 结果核验与缺陷闭环

`codex_bridge.py` 会在 stdout 输出结构化 JSON：
- 检查 `ok == true`、`turnStatus == "completed"` 与 `exitCode == 0`。
- 检查 `threadReused` / `threadResolution`：首轮新任务为 `false`，同一跑测任务的衍生回归/补测轮次应为 `true`（`task-key`、`reuse-thread` 或 `conversation-auto`）。
- 检查 `project.name` 与 `project.workspace` 是否与当前工作区同名同目录；若出现 `warnings` 字段（例如桌面端侧边栏数据库降级提示），将其作为非阻塞提示告知用户即可。
- 检查 `commandsExecuted` 确认 Codex 确实运行了完整测试命令且退出码为 `0`。
- 使用文件读取工具审查 `filesChanged` 中 Codex 新增或修改的测试文件，并独立复核测试结果。
- 逐条核对 `summary` 中 Codex 对 Gemini 方案的独立审查与核心结论交叉验证（成立 / 存疑 / 反例）。
- 若 `summary` 中指出方案存在反例/漏洞或业务代码存在缺陷：由 Antigravity 修正方案与业务代码，再使用**相同的 `--task-key`**（或 `--reuse-thread <threadId>`）搭配 `--mode run-tests` 在原对话中驱动 Codex 重新完整跑测与复核，直到全部通过。
