# 子任务检查点链

## 核心定义

将最终目标拆成子任务，为每个子任务设置多个质量检查点。**所有登记在主链中的检查点都是必需项**：只有全部通过，子任务才为 `passed`；只有所有子任务和最终验收检查点均通过，整个任务才为 `completed`。

主链不接受“跳过检查点后仍算完成”。可选工作应放在主链之外；其省略可按规则标记为 `completed_with_omissions`，不得借此移除核心验收。

## 结构

```text
任务合同与最终验收
        ↓
子任务 A
  ├─ 检查点 A1：输入与结构
  ├─ 检查点 A2：证据与语义
  └─ 检查点 A3：输出与复现
        ↓ 全部通过后释放
子任务 B
  ├─ 检查点 B1
  └─ 检查点 B2
        ↓
最终验收检查点
        ↓
completed
```

`task-graph.json` 保存计划，`checkpoint-chain.json` 保存实际检查状态。`chain_order` 按验收顺序列出每个检查点且不得遗漏；依赖节点的检查点必须排在后继节点之前，最终验收位于末尾。

## 检查点字段

- `id`：全局唯一标识；
- `kind`：`programmatic`、`semantic` 或 `human`；
- `acceptance`：可观察、可复核的通过条件；
- `status`：`pending`、`running`、`passed`、`failed`、`waiting_review` 或 `blocked`；
- `attempts`：实际检查次数；
- `evidence`：通过时的实际输出、日志、来源定位或复核记录；
- `rework_target`：失败时负责修复的节点或动作。

子任务另记录 `depends_on`、`attempts` 和 `rework_history`。返工历史至少说明失败检查点、原因、所作变化和结果，不能只增加计数。

## 闭环执行

1. 从最终成果倒推子任务和检查点，先定义通过条件再执行。
2. 只有依赖子任务的全部检查点通过，才释放后继子任务。
3. 任一检查点失败时，定位 `rework_target`，保留无关且仍有效的已通过成果。
4. 修改输入、证据、代码、工具或主张后，重跑失败检查点。
5. 上游输出变化时，使依赖该输出的下游检查点失效并重验，不能沿用旧通过状态。
6. 重复上述过程，直到主链全部通过。

## 持续返工不是原样死循环

`rework_policy.continue_until_passed` 固定为 `true`，不设置“两次后把未完成当作完成”的退出捷径。但每次返工必须有新证据、具体修复或路线变化。

连续 `max_consecutive_no_improvement` 次无改善时，必须重规划、更换方法或请求人工判断。缺材料、缺权限或等待审批时标为 `blocked` 或 `waiting_review`，只暂停受影响分支；条件满足后继续。用户取消或无法继续时可标记 `blocked` 或 `failed`，但不得标记 `completed`。

## 校验

结构更新后运行：

```bash
python scripts/validate_checkpoint_chain.py checkpoint-chain.json --json
```

要求主链全部完成时运行：

```bash
python scripts/validate_checkpoint_chain.py checkpoint-chain.json --require-complete --json
```

脚本检查结构、依赖、顺序、证据和完成状态；语义与专业检查是否真正通过，仍须由对应评审或人工复核提供证据。

## 跨会话续跑

关掉终端、隔天再来或换机器后，**不要靠回忆判断做到哪一步**，也不要直接把
`checkpoint-chain.json` 里的 `passed` 当成可信结论。续跑前必须先重建状态。

如果宿主提供了运行目录与状态存储（`persistence.py` 落盘的 `state_snapshot.json`
和 `idempotency_records.json`），先生成续跑计划：

```bash
python <orchestrator>/resume.py <运行目录> \
  --contract task-contract.json --graph task-graph.json --chain checkpoint-chain.json
```

该命令**只读**，不执行任何动作，输出四件事：

| 输出 | 含义 | 必须如何处理 |
| --- | --- | --- |
| `ready_nodes` | 依赖已满足、可立即推进的节点及其待验／失败检查点 | 按此推进，不要另起顺序 |
| `stale_checkpoints` | 因上游返工而必须重验的已通过检查点 | 逐个重验，不能沿用旧结论 |
| `blockers` | 状态不可信或存在未确认外部动作 | **先清阻断项**，存在阻断时退出码非 0 |
| `next_step` | 下一步该做什么 | 直接照做 |

三类阻断项必须清掉才能继续：

1. `stale_snapshot`——合同或任务图已变化，旧检查点全部失效，需重新确认验收条件并重验受影响节点；
2. `unresolved_external_actions`——有外部动作结果未确认（`started` / `unknown`），**必须先对账**，直接重试可能造成重复发送、付费或覆盖；
3. `status_contradiction`——链声称 `completed` 但仍有未通过节点或最终验收未通过，以检查点实际状态为准，不得按完成交付。

没有运行目录或宿主不支持状态存储时，仍按本文件规则手工核对：确认合同与任务图
未变、上游返工是否使下游结论失效、外部动作是否已确认结果。宿主不具备持久恢复
能力时必须明确说明，不得声称已恢复。
