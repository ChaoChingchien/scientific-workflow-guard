---
name: scientific-workflow-guard
description: Execute and verify multi-step tasks, research deliverables and handoffs with concrete evidence and verification. Use for end-to-end research, ongoing progress checks, targeted repairs and resuming interrupted work. 适用于自动科研、按约定逐项验收、持续跟进与断点续跑。
---

# General Task Workflow

For continued execution, multi-deliverable research, or resuming work, follow [continuous review](references/continuous-review.md). Within the active session, keep executing, checking and repairing until the original requirements pass or all remaining work has a concrete blocker. After every step, check both the step output and the original goals. Add and run missing work, including goals omitted by the plan. Reconcile saved evidence against the actual files before resuming.

## Working rules

- Preserve the user’s requested outcome, scope, format, and constraints. Use available tools and skills for their established capabilities.
- Start with the simplest sufficient approach. A direct, verifiable task needs no formal task graph. Decompose only when there are meaningful dependencies, parallel branches, distinct deliverables, reviews, or a likely pause and resume.
- Treat plans as descriptions of intended work. A planned or requested operation counts as complete only after it actually runs and its outcome is checked.
- Separate claims supported by observed data, deterministic results, external sources, model judgment, and assumptions when that distinction affects the deliverable.
- Ask only when missing information materially affects the outcome, permissions, risk, or acceptance. Otherwise proceed with a sensible stated assumption.
- Use deterministic tools for repeatable transformations and checks when they materially improve correctness or reproducibility. Use models for interpretation and synthesis where judgment is required. Use external tools for current facts and capabilities.
- Apply the host’s approval and permission model to consequential external actions, publication, payments, deletion, and sensitive data. When approval is needed, defer that branch and complete independent work. Request approval only when it is a necessary remaining dependency and no other useful authorized work can advance, unless asking earlier would materially reduce a critical delay. Then present a consolidated, specific review queue. Never perform the action before approval. Do not retry an uncertain side effect before checking whether it already happened.
- Prefer existing tools and specialized skills over rebuilding their functionality. Check that the needed capability is actually available before relying on it.

## Workflow

### 1. Define the outcome

Identify the requested result, required deliverables, success conditions, scope, constraints, and important exclusions. Choose `DIRECT` for one-step work. Otherwise use a small sequential or parallel plan based on real dependencies. For a multi-step task, record a concise goal, steps, required inputs and outputs, dependencies, and observable acceptance checks.

### 2. Check inputs and capabilities

Confirm that required materials are accessible and complete enough to proceed. Identify which available tools or skills can do the work and where human decisions are needed. Mark required but unavailable capabilities as blocked or unknown. Do not treat an absence of errors, a tool call, or model confidence as proof of the requested outcome.

### 3. Execute and preserve useful state

Run steps only after their required inputs are ready. Preserve valid outputs and previous evidence. If a check fails, record the observed result and the smallest affected part. Rework that part using the concrete failure reason, expected result, and repair target, then rerun the relevant acceptance check. Avoid repeating identical attempts with unchanged inputs and method. Replan or report a blocker when attempts stop making progress.

### 4. Verify before reporting completion

Run available checks against the actual final output and compare them with the requested acceptance conditions. Separate mechanical checks, content judgment, and any required human approval. Treat missing or pending required checks as incomplete. Distinguish `completed`, `partial`, `blocked`, and `failed` in accordance with what actually happened. State important omissions, assumptions, and unverified items.

## When the task needs more structure

For task-table formats, dependency graphs, checkpoints, or cross-session resumption, read [references/orchestration.md](references/orchestration.md).

For domain-specific work, use the relevant specialist skill and read [references/domain-work.md](references/domain-work.md) only when it applies.

For scientific and research tasks, read [references/scientific-workflow-v1.md](references/scientific-workflow-v1.md).

For host capability checks, or to reuse this skill in another host or agent runtime, read [references/host-adapters.md](references/host-adapters.md).

Keep routine outputs concise. Provide a detailed plan, logs, or evidence ledger when the task needs handoff, audit, or resumption.
