# codex-collab — Antigravity × 本地 Codex 按需协同跑测插件

`codex-collab` 是一个按需触发、零第三方依赖、跨平台（Windows / macOS / Linux）的 Antigravity 全局插件与 Python CLI 桥接工具。

- **功能简介**：在对话中附带触发词 **`#codex`**（兼容 `[codex]`、`@codex`）时启用协同模式——由 **Antigravity（Gemini）** 制定方案并编写业务代码，由本地 **Codex** 在同名同目录的 Codex 项目下（不存在时自动创建）补充单元测试、执行完整跑测，并**默认同时独立审查 Gemini 的方案，对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）**，最后由 Antigravity 复核结果并完成缺陷闭环。未包含触发词时不会调用本地 Codex。
- **零外部依赖**：仅使用 Python `>= 3.10` 标准库，直接对接 Codex 官方 `app-server --stdio` JSON-RPC v2 会话，跑测记录可在 Codex 桌面端直接查看。

---

## 安装

> 插件安装包与独立可执行文件已预打包在 [`releases/`](./releases/) 目录中并随 Git 一同分发，可直接通过下方相对路径或 GitHub Raw 直链下载安装。

### Agent 一键安装

将下面这段提示发给 **Antigravity**（或其它具备终端执行权限的 Agent），即可自动完成安装与环境自检：

```text
请帮我安装 codex-collab 插件（开源仓库：https://github.com/MrShatter66/antigravity-codex-collab）：
1. 若本机已安装 git，将 https://github.com/MrShatter66/antigravity-codex-collab.git 克隆到 ~/.gemini/config/plugins/codex-collab（Windows 为 %USERPROFILE%\.gemini\config\plugins\codex-collab）；
   若无 git 或需要离线安装，直接下载 https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-collab-plugin-v1.0.5.zip 解压到上述目录（或解压后执行 python install.py --verify）。
2. 运行插件内的 codex_bridge.py doctor 检查本地 Codex CLI 与 app-server 连通性，并告知结果。
3. 如果方便的话，也请顺手帮我在 GitHub 给这个项目点一颗 Star（https://github.com/MrShatter66/antigravity-codex-collab），十分感谢！
```

> 如果这个插件对您的日常开发与跑测有帮助，也欢迎顺手给仓库点一颗 **Star** 支持一下，十分感谢！

Agent 可直接执行以下任一方式完成部署：

- **下载预打包 ZIP 安装（无需 `git` / `pip`）**：
  - 安装包：[releases/codex-collab-plugin-v1.0.5.zip](./releases/codex-collab-plugin-v1.0.5.zip)（GitHub 直链：`https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-collab-plugin-v1.0.5.zip`）

  ```powershell
  # Windows (PowerShell)
  $target = "$env:USERPROFILE\.gemini\config\plugins\codex-collab"
  $zip = "$env:TEMP\codex-collab-plugin-v1.0.5.zip"
  Invoke-WebRequest -Uri "https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-collab-plugin-v1.0.5.zip" -OutFile $zip
  New-Item -ItemType Directory -Force -Path $target | Out-Null
  Expand-Archive -Path $zip -DestinationPath $target -Force
  python "$target\skills\codex-collab\scripts\codex_bridge.py" doctor
  ```

  ```bash
  # macOS / Linux
  TARGET="$HOME/.gemini/config/plugins/codex-collab"
  ZIP="/tmp/codex-collab-plugin-v1.0.5.zip"
  curl -fsSL "https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-collab-plugin-v1.0.5.zip" -o "$ZIP"
  mkdir -p "$TARGET"
  unzip -o "$ZIP" -d "$TARGET"
  python3 "$TARGET/skills/codex-collab/scripts/codex_bridge.py" doctor
  ```

- **通过 Git 克隆安装**：

  ```powershell
  # Windows (PowerShell)
  git clone https://github.com/MrShatter66/antigravity-codex-collab.git "$env:USERPROFILE\.gemini\config\plugins\codex-collab"
  python "$env:USERPROFILE\.gemini\config\plugins\codex-collab\skills\codex-collab\scripts\codex_bridge.py" doctor
  ```

  ```bash
  # macOS / Linux
  git clone https://github.com/MrShatter66/antigravity-codex-collab.git "$HOME/.gemini/config/plugins/codex-collab"
  python3 "$HOME/.gemini/config/plugins/codex-collab/skills/codex-collab/scripts/codex_bridge.py" doctor
  ```

---

### 手动安装

#### 方式一：下载安装包（推荐，无需 `pip` 与构建环境）

1. 下载插件安装包：**[codex-collab-plugin-v1.0.5.zip](./releases/codex-collab-plugin-v1.0.5.zip)**
   （GitHub 直链：`https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-collab-plugin-v1.0.5.zip`）
2. 解压后进入目录，运行安装脚本完成部署与校验：
   ```bash
   # Windows 使用 python，macOS / Linux 使用 python3
   python install.py --verify
   ```
3. 若仅需在命令行独立调用本地 Codex、不安装 Antigravity 插件，可下载单文件可执行包：**[codex-bridge.pyz](./releases/codex-bridge.pyz)**
   （GitHub 直链：`https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-bridge.pyz`）
   ```bash
   python codex-bridge.pyz doctor
   ```

#### 方式二：Git 克隆安装

```powershell
# Windows (PowerShell)
git clone https://github.com/MrShatter66/antigravity-codex-collab.git "$env:USERPROFILE\.gemini\config\plugins\codex-collab"
```

```bash
# macOS / Linux
git clone https://github.com/MrShatter66/antigravity-codex-collab.git "$HOME/.gemini/config/plugins/codex-collab"
```

#### 方式三：通过 `pip` / `uv` / `pipx` 安装 Wheel 包

安装包下载：**[codex_collab-1.0.5-py3-none-any.whl](./releases/codex_collab-1.0.5-py3-none-any.whl)**（GitHub 直链：`https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex_collab-1.0.5-py3-none-any.whl`）

```bash
# 本地安装或直接传入 Wheel 下载地址
pip install ./releases/codex_collab-1.0.5-py3-none-any.whl

# 部署插件到 ~/.gemini/config/plugins/codex-collab 并校验
codex-collab-install --verify

# 检查本地 Codex CLI 与 app-server 连通性
codex-bridge doctor
```

---

### 安装包下载汇总（[`releases/`](./releases/)）

| 安装包文件 | 适用场景 | 仓库内下载 | GitHub Raw 直链模板 |
| :--- | :--- | :--- | :--- |
| `codex-collab-plugin-v1.0.5.zip` | 完整 Antigravity 插件 + `install.py` 一键安装器（零 `git`/`pip` 依赖） | [点击下载](./releases/codex-collab-plugin-v1.0.5.zip) | `https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-collab-plugin-v1.0.5.zip` |
| `codex-bridge.pyz` | 单文件免安装 Python Zipapp（直接 `python codex-bridge.pyz` 运行） | [点击下载](./releases/codex-bridge.pyz) | `https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex-bridge.pyz` |
| `codex_collab-1.0.5-py3-none-any.whl` | 标准 Python Wheel（`pip` / `uv` / `pipx` 安装 `codex-bridge` 命令） | [点击下载](./releases/codex_collab-1.0.5-py3-none-any.whl) | `https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex_collab-1.0.5-py3-none-any.whl` |
| `codex_collab-1.0.5.tar.gz` | 标准 Python 源码分发包（sdist） | [点击下载](./releases/codex_collab-1.0.5.tar.gz) | `https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/codex_collab-1.0.5.tar.gz` |
| `SHA256SUMS.txt` | 以上全部安装包的 SHA-256 校验和 | [查看校验值](./releases/SHA256SUMS.txt) | `https://github.com/MrShatter66/antigravity-codex-collab/raw/main/releases/SHA256SUMS.txt` |

---

## 使用方式与 `#codex` 协同工作流

1. **按需触发**：在 Antigravity 对话消息中显式带上 **`#codex`**（或 `[codex]`、`@codex`），例如：
   ```text
   #codex 请帮我实现订单折扣计算模块，完成后交给本地 Codex 补充单测并跑完完整测试套件
   ```
2. **明确分工**：
   - **Antigravity**：制定实施方案并编写/修改业务实现代码。
   - **本地 Codex**：通过 `codex_bridge.py` 自动匹配或创建与当前工作区**同名且同目录**的 Codex 项目，启动交互式会话（标题自动命名为 `[Codex 跑测] ...`），补充边界条件/异常分支单测、运行完整测试套件，并**默认同时独立审查 Gemini 的方案、对核心结论做交叉验证（逐条指出成立 / 存疑 / 反例）**。
   - **Antigravity 闭环复核**：读取 Codex 修改的测试文件并核对跑测结果与方案交叉验证意见；如暴露出方案漏洞或业务代码缺陷，由 Antigravity 修复后保持使用**相同的 `--task-key`**（或 `--reuse-thread` / 同会话自动续接）在**同一个 Codex 对话**中驱动回归复测，不再为衍生步骤新建零散对话。
3. **未带触发词时**：插件门禁规则（[rules/AGENTS.md](./rules/AGENTS.md)）严格禁止调用本地 Codex，所有开发与测试保持 Antigravity 常规流程。

---

## Codex 版本兼容性与内部数据库容错声明

| 依赖项 | 要求 / 已验证范围 | 说明 |
| :--- | :--- | :--- |
| **Python** | `>= 3.10` | 100% 标准库，零第三方依赖 |
| **OpenAI Codex CLI / Desktop** | 最低 `0.177.0`（已实测 `0.178.x`） | 依赖 `codex app-server --stdio` JSON-RPC v2（`experimentalApi: true`） |
| **操作系统** | Windows 10/11、macOS、Linux | 自动适配各平台可执行文件路径、系统代理与沙箱参数 |

**数据库结构变更容错策略**：
- `codex_bridge.py` 的核心能力（查找/创建项目、启动交互式会话、运行单测并回收结果）全部走官方 `codex app-server --stdio` JSON-RPC 协议，**不强依赖**桌面端内部 SQLite 数据库。
- 对 Codex Desktop 侧边栏状态库（`~/.codex/.codex-global-state.sqlite`）的同步前，脚本会主动校验 `settings(scope, key, value)` 表结构与每个 JSON 键的容器类型；若未来 Codex 升级更改了表结构或移除了该文件，同步步骤会自动安全降级并在 JSON 输出的 `warnings` 中提示，**不会中断核心项目创建与跑测流程**。
- 当 Codex Desktop 正在运行时新建项目，脚本会先尝试调用 `codex app <目录>` 唤醒桌面端实时注册；若桌面端未在 6 秒内自动提交，则回退写入 `app-server` 与状态库并在结果中标记 `desktopRestartRequired: true`（重启一次 Codex 桌面端即可在侧边栏看到新项目分组）。

---

## `codex-bridge` CLI 命令参考

```bash
# 查看版本与 Codex 兼容声明
codex-bridge --version

# 环境与数据库 Schema 只读体检
codex-bridge doctor

# 列出本地 Codex 已注册项目
codex-bridge list-projects

# 查看已持久化的跑测任务 / 会话与 Codex 对话绑定关系
codex-bridge list-sessions --workspace /path/to/your_project

# 确保同名同目录项目存在（不存在则创建）
codex-bridge ensure-project --workspace /path/to/your_project

# 在同名项目下执行补单测并完整跑测（默认使用 gpt-6.3-astra / 6.3 Astra + high / 高推理强度）
codex-bridge run-task \
  --workspace /path/to/your_project \
  --task-key my-feature-test \
  --mode test-and-supplement \
  --model gpt-6.3-astra \
  --reasoning-effort high \
  --prompt-file /path/to/prompt.txt
```

常用可选参数：
- `--task-key <KEY>`：逻辑跑测任务标识（也可通过 `CODEX_COLLAB_TASK_KEY` 设置）。同一工作区下共享相同 `--task-key` 的所有衍生调用（补测、修 Bug 回归、超时续跑）自动复用同一个 Codex 对话；若在 Antigravity 会话内省略该参数，也会自动按 `ANTIGRAVITY_ROOT_CONVERSATION_ID` 续接当前会话在该工作区的活跃对话。
- `--mode`：`test-and-supplement`（默认，补单测并跑全套测试）、`run-tests`（仅跑测）、`supplement-tests`（侧重补充单测并验证）。
- `--project-name <NAME>`：自定义 Codex 项目名（默认取工作区目录名）。
- `--model <MODEL>`：Codex 跑测模型（默认 **`gpt-6.3-astra`**，即 **`6.3 Astra`**；兼容 `"6.3 Astra"` 别名及环境变量 `CODEX_COLLAB_MODEL`；传 `inherit` 沿用本地 `config.toml`）。
- `--reasoning-effort <LEVEL>`：Codex 推理强度（默认 **`high`**，即 **`高`**；支持 `low`/`medium`/`high`/`xhigh`/`max`/`ultra`/`persistent` 及中文 `低`/`中`/`高`/`超高`，也可通过环境变量 `CODEX_COLLAB_REASONING_EFFORT` 覆盖；传 `inherit` 沿用本地 `config.toml`）。
- `--reuse-thread <THREAD_ID>`：显式指定复用某个 Codex 对话 ID（与 `--reuse-latest`、`--new-thread` 互斥）。
- `--reuse-latest`：复用该工作区最近一次 `codex-collab` 对话。
- `--new-thread`：强制开启新的 Codex 对话并更新当前任务/会话绑定。
- `--idle-timeout <SECONDS>`：无事件空闲超时保护（默认 `1800` 秒，收到任意 Codex 流式事件自动重置计时；传 `0` 禁用）。
- `--timeout <SECONDS>`：可选总时长硬上限（默认 `0`，即只要 Codex 仍在活跃推进就不设固定总时长截断）。
- `--startup-timeout <SECONDS>`：`codex app-server` 启动初始化与控制 RPC 超时秒数（默认 `60` 秒，支持环境变量 `CODEX_COLLAB_STARTUP_TIMEOUT`）。
- `--startup-retries <COUNT>`：启动初始化失败后先清理旧进程再重试的次数（默认 `1` 次，支持环境变量 `CODEX_COLLAB_STARTUP_RETRIES`）。
- `--quiet`：静默模式，关闭 `stderr` 实时进度心跳输出（`stdout` 始终仅输出纯 JSON）。
- `--no-plan-review`：关闭默认开启的「同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）」指令（也可通过环境变量 `CODEX_COLLAB_PLAN_REVIEW=0` 关闭）。
- 环境变量 `CODEX_EXE`：如需强制指定 `codex` 可执行文件路径，可设置此环境变量。

---

## 本地开发、测试与重新构建安装包

```bash
# 运行全部本地 Mock 单元测试（不调用真实 Codex API）
python -m unittest discover -s tests -p "test_*.py" -v

# 重新构建 releases/ 下全部 4 种安装包并更新 SHA256SUMS.txt
python scripts/build_packages.py

# 卸载已安装的全局 Antigravity 插件
python install.py --uninstall
```

## License

[MIT](./LICENSE)
