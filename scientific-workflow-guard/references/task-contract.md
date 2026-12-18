# 任务合同

## 字段

| 字段 | 必需 | 要求 |
|---|---|---|
| `goal` | 是 | 非空字符串，说明真正要解决的问题 |
| `materials` | 是 | 数组；元素可为路径字符串或带 `id`、`path_or_uri`、`required` 的对象 |
| `scope` | 是 | 对象，记录研究问题、纳入范围等 |
| `exclusions` | 是 | 数组，明确排除范围 |
| `deliverable` | 是 | 对象，至少含非空 `artifact`；可含 `format`、`required` |
| `constraints` | 是 | 数组，记录语言、篇幅、预算、权限等 |
| `acceptance` | 是 | 非空字符串数组，每项可观察或可检查 |
| `assumptions` | 是 | 数组，记录已采用的默认假设 |
| `available_capabilities` | 是 | 数组，只列当前实际可用能力 |
| `pending_questions` | 是 | 数组，登记非阻塞问题；核心阻塞问题应先向用户提出 |
| `risk_level` | 是 | `low`、`medium` 或 `high` |
| `version` | 否 | 当前为 `1.0` |

允许添加任务特定字段，不用未知字段绕过必填检查。

## 编写规则

1. 从用户请求和已有材料提取信息，不为了填表重复提问。
2. 将验收条件写成可观察结果，例如“每条关键主张均有证据 ID 和原文定位”，避免“质量较高”。
3. 将材料权限、联网限制、费用上限和人工复核要求放入 `constraints`。
4. 将无依据的推测留在 `assumptions`，不得写成事实。
5. 研究范围、核心交付或风险变化后更新合同，并重新运行校验脚本。

## 最小命令

```bash
python scripts/validate_task_contract.py task-contract.json --json
```

脚本只检查结构和引用前条件，不判断研究设计是否科学。
