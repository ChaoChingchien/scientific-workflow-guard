# 质量门与最终验收

## 三层检查

### 程序检查

检查文件存在、JSON 可解析、Schema 和必填字段、来源映射、代码测试、预算及必需成果。脚本通过只表示确定性条件满足。

### 语义与专业检查

检查证据是否支持主张、是否遗漏反例和限制、是否把相关性写成因果、是否把作者声明当成独立事实，以及术语、数值和结论是否跨分支一致。

### 人工检查

高风险结论、真实实验和外部副作用、对外发布、多种合理路线的重大取舍，以及连续返工无改善的节点必须保留人工复核。

## 验证报告与检查点链

复制 `assets/templates/verification-report.json`。每项检查记录：

- `check_id`：唯一标识；
- `target`：被检查成果或节点；
- `kind`：`programmatic`、`semantic` 或 `human`；
- `status`：`passed`、`failed`、`blocked` 或 `skipped`；
- `details`：实际观察结果；
- `evidence`：日志、输出、来源定位或复核记录。

`overall_status` 使用 `passed`、`failed` 或 `blocked`。未执行的检查不得写成 `passed`。主链检查点不得使用 `skipped`；主链之外的可选省略进入 `open_issues` 或审查队列。

将检查状态同步到 `checkpoint-chain.json`。只有每个子任务的全部检查点通过，才能通过该子任务；只有全部子任务与最终验收通过，才能完成主链：

```bash
python scripts/validate_checkpoint_chain.py checkpoint-chain.json --require-complete --json
```

## 最终状态

| 状态 | 使用条件 |
|---|---|
| `completed` | 主链全部通过，核心成果齐全，无隐藏省略 |
| `completed_with_omissions` | 主链全部通过，但存在主链之外已披露的可选省略 |
| `partial` | 只有部分核心目标完成 |
| `blocked` | 核心分支因材料、权限或审批无法继续 |
| `failed` | 执行或验收失败，无法形成约定核心成果 |

`completed_with_omissions` 必须在运行清单中列出 `omissions`。核心成果缺失或主链检查点未通过时，不得因为其他步骤完成而标记 `completed`。

最后运行：

```bash
python scripts/check_run_manifest.py run-manifest.json --json
```
