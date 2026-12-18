# scientific-workflow-guard

可移植的**全流程 AI 任务工作流**：一个宿主无关的 Agent Skill，加上一套仅依赖 Python 标准库的任务编排运行时原型。

A portable workflow guard for multi-step AI tasks: a host-neutral Agent Skill (progressive references + deterministic check scripts + templates) plus a small stdlib-only Python runtime for task intake, DAG scheduling, checkpoint validation, targeted rework, persistence and resume.

> 状态：**早期原型**。本地测试与离线端到端示例全部通过，但尚未在真实宿主的多节点生产任务上验收，存在若干已记录的完成判定缺口。详见 [docs/roadmap.md](docs/roadmap.md)。

## 它解决什么问题

长任务容易在目标、材料、步骤和最终交付之间丢失可追溯性。本仓库把流程拆成可验证的四段，并让每一步的产出都有可核对的状态：

1. **定义成果**：固定目标、必交清单、验收条件、范围与约束。
2. **检查输入与能力**：确认材料、工具、权限和宿主能力；缺失项显式降级或进入等待。
3. **执行并保留状态**：任务表 → DAG → 检查点链 → 并发/顺序执行 → 状态快照。
4. **按实际结果验收**：程序检查、语义复核、人工审批分开；缺检查点不得完成；失败携带证据定向返工。

## 仓库内容

| 路径 | 内容 |
|---|---|
| `scientific-workflow-guard/` | 通用 Skill：`SKILL.md`、按需参考、8 个确定性脚本、10 份 JSON 模板与路由资产 |
| `orchestrator/` | Python 运行时原型：任务摄入、DAG 调度、校验器、持久化、续跑、渠道适配与 80 项测试 |
| `tests/` | Skill 结构/脚本测试、提示词路由测试、模型预算与宿主无关性测试（40 项） |
| `validation/` | 两组合成离线端到端示例：文献证据综述、数据分析审计 |
| `run_validation.py` | 运行离线示例并输出报告 |
| `docs/architecture.md` | 架构、调度语义、渠道接口与跨宿主移植 |
| `docs/roadmap.md` | 已完成项、已知缺口与 P0/P1 路线图 |

## 快速开始

要求：运行 Skill 的检查脚本只需 Python 3；运行 `orchestrator` 需要 **Python ≥ 3.10**，无第三方依赖。

### 1. 运行测试与离线示例

```bash
python -B -X utf8 -m unittest discover -s orchestrator -p "test_*.py"
python -B -X utf8 -m unittest discover -s tests -p "test_*.py"
python -B -X utf8 run_validation.py
```

当前本地结果（Windows，Python 3.12）：orchestrator **80/80**、Skill/路由/预算 **40/40**、两个离线示例 **passed**。仓库附带 GitHub Actions（Ubuntu + Windows × Python 3.10/3.12）。

### 2. 在任意 Agent 宿主中使用 Skill

- **支持 Agent Skills 发现的宿主**（Codex、Claude Code、WorkBuddy、DSH 等）：把 `scientific-workflow-guard/` 目录放到该宿主的技能目录（具体路径以宿主文档为准），加载后确认宿主已识别，而不是手工粘贴全文。
- **不支持技能发现的宿主**：把 `SKILL.md` 作为系统/项目指令加载，按需附加 `references/` 与 `scripts/`。
- **开始前**：按 `scientific-workflow-guard/references/host-adapters.md` 核对宿主能力，并用 `assets/templates/host-capabilities.json` 记录；缺失能力要降级并披露。
- **模型/渠道**：由用户配置提供者、端点、凭据环境变量与价格（模板 `assets/templates/model-evaluation-config.json`）；不在配置里保存明文 Key，也不假设任何特定厂商。

检查脚本示例：

```bash
python scientific-workflow-guard/scripts/validate_task_contract.py \
  scientific-workflow-guard/assets/templates/task-contract.json --json
python scientific-workflow-guard/scripts/validate_checkpoint_chain.py chain.json --require-complete --json
python scientific-workflow-guard/scripts/check_run_manifest.py run-manifest.json --json
python scientific-workflow-guard/scripts/select_prompt_route.py task.json --json
```

### 3. 使用 Python 运行时

最小闭环（使用本地命令行渠道 + 独立校验器）：

```python
import sys
sys.path.insert(0, "orchestrator")
from dag_scheduler import DAGScheduler, TaskNode
from channel_adapter import CommandAgentChannel
from validators import CallableCheckpointValidator

node = TaskNode(
    id="draft",
    goal="Return the word OK.",
    depends_on=[],
    route_requirements={
        "prompt": "Return the word OK.",
        "estimated_input_tokens": 20,
        "estimated_output_tokens": 10,
        "capabilities": ["text"],
        "min_quality": 0.0,
    },
    checkpoints=["has_content"],
)
channel = CommandAgentChannel(
    "local-cli",
    [sys.executable, "-c", "print('OK')"],
)
validator = CallableCheckpointValidator(
    lambda result, _node: bool(result.get("content", "").strip()),
    kind="programmatic",
)
snapshot = DAGScheduler([node], [channel], validators={"has_content": validator}).run()
print(snapshot["status"])  # completed
```

渠道可通过 `ChannelRegistry.from_config()` 配置：

```json
{
  "channels": [
    {
      "kind": "command",
      "id": "local-agent",
      "command": ["<AGENT_CLI>", "<PROMPT_FLAGS>"],
      "prompt_via": "stdin",
      "capabilities": ["text"],
      "quality_score": 0.5,
      "timeout_seconds": 600
    },
    {
      "provider_id": "openai-compatible",
      "api_key_env": "LLM_API_KEY",
      "base_url_env": "LLM_BASE_URL",
      "model_profile": {
        "model_id": "your-model",
        "capabilities": ["text"],
        "quality_score": 0.7,
        "tokens_per_second": 80,
        "pricing": {"cached_input": null, "uncached_input": 0, "output": 0}
      }
    }
  ]
}
```

各 CLI 的提示词传参方式以其文档为准；OpenAI 兼容渠道支持显式 `base_url` 或 `base_url_env`，凭据只从环境变量读取。

## 工作流要点

- **必需检查点优先**：每个任务节点至少声明一个必需检查点；渠道自报通过而检查点未全过、检查点缺失或状态非法，都不能标记通过。
- **失败定向返工**：把原任务、失败项、证据、前次输出和修复目标交给下一次尝试；连续无进展则阻断并标记需要重规划。
- **状态与恢复**：原子快照保留节点状态、尝试历史、哈希与成本；恢复时重新校验当前成果，不把静态检查点冒充真实恢复。
- **外部副作用**：不重复执行未确认结果的动作，先对账；幂等键记录在状态中。
- **审批**：外部副作用、发布、付费、删除按宿主权限模型处理；未批准分支保持 `deferred`，继续其他授权内工作。
- **成本**：记录实际 usage 与可核算成本；未知价格/未知用量保留 unknown，不按零成本处理。

更多细节见 [docs/architecture.md](docs/architecture.md) 与 Skill 内 `references/`。

## 已知限制

这是研究与工程原型，不是生产级无人值守系统。当前最重要的缺口：

1. 缺交付文件仍可能被调度器标为 `completed`（缺"项目级终检"与约定覆盖检查）。
2. 直接 restore 后再 run 不强制重验被改写的成果。
3. 一个分支阻塞时，仍可运行的并行分支未继续推进。
4. 引文支持关系、数值独立复算与方案偏离检查尚未接入。
5. 定时唤醒、心跳、超时与待审任务唤醒尚未实现。
6. 真实宿主（非本地模拟）上的多节点任务尚未完成验收。

完整清单与优先级见 [docs/roadmap.md](docs/roadmap.md)。

## 安全与隐私

- 仓库不包含 API Key、令牌或真实患者数据；示例材料均为合成材料。
- 运行真实模型或外部写入前，请按宿主能力配置凭据与审批；本仓库的 Skill 文本不代替宿主侧的沙箱、权限和审批门。

## 许可证

[MIT](LICENSE)
