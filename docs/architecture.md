# 架构与工作原理

本仓库由两层组成：可被任意宿主加载的 **Skill 层**，以及可选的 **Python 运行时原型**。

## 1. Skill 层（宿主无关）

目录：`scientific-workflow-guard/`

- `SKILL.md`：唯一入口，说明通用任务流程：定义成果 → 检查输入与能力 → 执行并保留状态 → 按实际结果验收。仅在需要时链接参考文件（按需披露）。
- `references/`：编排与检查点链、质量门、续跑、审批策略、模型与提示词路由、跨宿主适配、科研规范等。
- `scripts/`：只依赖标准库的确定性检查脚本（任务合同、证据账、检查点链、运行清单、审查队列、进度审计、路由选择、评测预算估算）。
- `assets/`：提示词路线、工作流规则与 JSON 模板（任务合同、任务图、检查点链、证据账、审查队列、运行清单、宿主能力、模型评测配置等）。

Skill 只声明流程与能力需求；文件读写、命令执行、检索、并行、审批、持久化由宿主实际提供。缺少的能力按 `references/host-adapters.md` 降级并在记录中披露。通用 Skill 树内不含特定厂商、模型或平台名称。

## 2. 运行时原型（`orchestrator/`）

仅使用 Python 标准库（Python ≥ 3.10）。核心闭环：

```text
原始请求/材料
  → 任务表规范化与关键澄清        task_intake.py
  → 子任务 DAG + 多检查点链        task_intake.to_task_graph / to_checkpoint_chain
  → 依赖释放与并发执行             dag_scheduler.DAGScheduler
  → 独立校验器判定检查点           validators.py（程序/语义/人工）
  → 失败后带证据的定向返工         dag_scheduler rework_context / attempt_history
  → 原子快照与幂等恢复             persistence.StateStore
  → 跨会话续跑计划                 resume.build_resume_plan
  → 成果与运行清单                 assets/templates + scripts/check_run_manifest.py
```

### 调度语义

- 节点必须声明 ≥1 个必需检查点；缺检查点、检查点未报、状态非法、渠道自报通过但检查点未全过，均不能算通过。
- 必需检查点缺失时自动判失败；`pending` 保持待人工复核，不会自动升级为完成。
- 检查点失败携带失败原因、前次输出摘要和修复目标进入下一次尝试；连续两次无进展则阻断并要求重规划。
- 鉴权失败、无效请求、无合格渠道等阻断状态不自动重试。
- 快照原子落盘，保存合同/任务图版本、节点状态、尝试历史、成果哈希与成本；恢复时校验哈希，上游变化使下游重新排队。
- 外部副作用记录幂等键；恢复前先核对是否已发生，结果不确定时阻断而不是重试。

### 渠道接口

`orchestrator/channel_adapter.py` 定义 `AgentChannel` 约定，内置实现：

| 渠道 | 说明 |
|---|---|
| `ConfigurableOpenAIChannel` | 任意 OpenAI 兼容 `/chat/completions` 端点；显式配置 provider、`api_key_env`、`base_url`/`base_url_env`、模型 profile 与价格 |
| `CommandAgentChannel` | 把任意本地 Agent CLI 包装成渠道：提示词经 stdin 或末位参数传入，stdout 为成果内容；非零退出/超时/命令缺失归为传输失败 |
| `ChannelProfile` | 调度器内置的离线/模拟渠道，用于并发、失败注入与成本测试 |
| `ChannelRegistry` | 从配置构建渠道；`kind: "openai_compatible"` 或 `kind: "command"` |

渠道不自评验收。`generate(node)` 返回的检查点默认是 `pending`，由调度器的 `validators` 独立判定；结果缺检查点不能通过。

## 3. 离线端到端示例

`validation/` 下有两组合成示例（文献证据综述、数据分析审计），由 `run_validation.py` 驱动，全部使用确定性本地脚本与合成材料，不联网、不调用真实模型 API：

```bash
python -B -X utf8 run_validation.py
```

## 4. 跨宿主移植

- 支持 `SKILL.md` 发现的宿主（Agent Skills 约定）：把 `scientific-workflow-guard/` 放进该宿主的技能目录，或作为项目技能加载。
- 不支持技能发现的宿主：把 `SKILL.md` 作为系统/项目指令加载，并按需附加 `references/` 与 `scripts/`。
- 开始前填写 `assets/templates/host-capabilities.json`，记录宿主实际可用的能力；缺失项按 `references/host-adapters.md` 降级披露。
- 运行时不依赖宿主私有 API；任何模型接口或 CLI Agent 通过 `AgentChannel` 接入。

## 5. 目录

```text
scientific-workflow-guard/   通用 Skill（入口、参考、检查脚本、模板）
orchestrator/                运行时原型与测试
tests/                       Skill 与路由/评测预算测试
validation/                  两组合成离线端到端示例
run_validation.py            运行离线示例并输出报告
docs/                        架构与路线图
```
