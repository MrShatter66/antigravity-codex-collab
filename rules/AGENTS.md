# Codex 本地协同跑测触发规则 (`#codex`)

1. **严格按需触发**：仅当用户在当前任务消息中**显式输入触发词 `#codex`**（或兼容触发词 `[codex]`、`@codex`）时，才启用「Antigravity 方案与编码 + 本地 Codex 同名项目补单测与完整跑测」模式。
2. **未触发时严禁调用**：如果用户消息未包含上述触发词，**严禁**调用 `codex_bridge.py`、`codex-bridge` 或本地 Codex，所有开发与测试均由 Antigravity 自行按常规流程完成。
3. **触发后的标准分工**：
   - 先激活并读取本插件内置的 `codex-collab` 技能（位于插件目录下的 `skills/codex-collab/SKILL.md`）。
   - **Antigravity 职责**：制定具体技术方案、编写或修改业务实现代码（不要把业务代码实现推给 Codex）；在向 Codex 下发跑测提示词时，默认一并附上本次 Gemini（Antigravity）的方案摘要与核心结论，供 Codex 独立审查与交叉验证。
   - **本地 Codex 职责**：通过桥接脚本（`skills/codex-collab/scripts/codex_bridge.py` 或已安装的 `codex-bridge` 命令）在与当前工作区**同名且同目录**的 Codex 项目下（不存在则自动创建）**补充单元测试用例**、**执行完整跑测**，并**默认同时独立审查 Gemini 的方案，对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）**；默认使用 **`GPT-6.3-Astra`（`gpt-6.3-astra`）模型 + `高`（`high`）推理强度**（除非用户在当前消息中显式指定其他模型或推理强度）。
   - **闭环验收**：Antigravity 检查 Codex 新增/更新的单测、跑测报告以及对方案核心结论的「成立 / 存疑 / 反例」交叉验证意见；若跑测或反例暴露出方案漏洞或业务代码缺陷，由 Antigravity 修正方案与业务代码后再次调用 Codex 回归跑测直至全部通过。
4. **严禁中途暂停或提前终止 Codex 任务**：
   - 大型模块的单元测试补充与完整回归通常耗时 **10～30+ 分钟**。启动 `codex_bridge.py` / `codex-bridge` 后，Antigravity **必须完整等待该进程自然退出并拿到最终 JSON 结果（`turnStatus == "completed"`）**。
   - 在进程仍在运行或持续向 `stderr` 输出 `[codex-bridge ...]` 进度心跳期间，**绝对禁止主动终止/杀死后台任务（`kill`）**，也禁止在 Codex 未执行完毕时提前读取半成品测试文件或跳过等待直接向用户汇报。
5. **同一跑测任务及衍生任务必须共用同一 Codex 对话**：
   - 凡属于**同一个跑测任务**衍生出的后续 Codex 调用（包括：暴露业务 Bug 修复后的多轮回归复测、同任务分阶段补充边界/集成单测、超时或中断后的恢复续跑、用户围绕当前跑测任务的追问补测），**必须始终复用同一个 Codex 任务对话（Thread）**，严禁为同一跑测任务的衍生步骤反复新建多个 Codex 对话。
   - 调用规范：开启一项跑测任务时传入稳定的 `--task-key <任务标识>`（该跑测任务的所有衍生调用保持相同 `--task-key` 或传入 `--reuse-thread <threadId>`）；仅当开启全新的独立跑测任务时才更换新的 `--task-key`（或传 `--new-thread`）。
