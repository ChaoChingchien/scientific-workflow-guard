# Structured task execution

Use this reference only when a concrete task benefits from structured task data, dependencies, checkpoints, review, or recovery. A plan does not itself run a step.

## Compact task record

Record only fields that affect execution or acceptance:

- `task_id`, `goal`, and requested deliverables.
- Input files, sources, and verified access.
- Relevant scope, exclusions, and constraints.
- Steps with stable IDs, outputs, dependencies, and acceptance checks.
- Assumptions, unresolved questions, and human decisions.
- Observed execution results, verification evidence, and final status.

Do not add a formal graph for cosmetic structure. Split an operation when it has distinct inputs or outputs, a real dependency, an independently checkable result, or a useful separate failure boundary.

## Execution method

Choose a primary method for each step according to the work:

- `LLM` for interpretation, synthesis, prioritization, or non-deterministic language work.
- `APP` for calculations, transformations, tests, schema checks, and repeatable operations.
- `TOOL` for external services, current information, APIs, or connected applications.

Record whether a required capability is available, unknown, or needs access. Prefer an existing suitable tool or specialist skill over building an alternative. Keep user approvals tied to the actual action and its material parameters.

## Dependency and gate rules

- Run independent steps in parallel only if the host supports concurrency and parallel execution helps the task.
- Validate that task IDs are unique, every dependency references an existing task, and the dependency graph is acyclic before scheduling work.
- Do not run a dependent step until its required inputs and upstream acceptance checks pass.
- Derive completion from the declared required checks. If any required check is missing, pending, or failed, the step cannot be marked passed. Optional checks are explicitly labelled optional.
- Keep mechanical checks (schema, files, arithmetic, tests), semantic review, and human decisions distinguishable.

## Targeted rework

For each failure, pass the next attempt the observed output, failed criterion, expected result, evidence locator, and repair target when available. Preserve successful independent work. Reuse the failed criterion for revalidation and record the new evidence.

For a non-idempotent operation, determine whether it already occurred before retrying. Stop if the action state is uncertain and reconciliation cannot establish the result. Replan or report blocked when safe retries are exhausted or repeated attempts show no progress.

## Resume

When restarting a persisted task, reconcile the saved goal and deliverables against the current request, inspect the latest state and outputs, and verify relevant hashes or changed inputs where supported. Reopen checks affected by changed upstream outputs. Verify external actions before repeating them. A missing, corrupt, or mismatched snapshot requires revalidation. Continue from proven state and report important omissions. Do not automatically reopen a node blocked for mandatory replanning from a saved snapshot. Resume it only after the task plan is explicitly revised.

## Final status

- `completed` means every required deliverable and required acceptance check has current passing evidence.
- `partial` means useful outputs exist while required work remains.
- `blocked` means required work cannot proceed until a dependency, access, or decision is resolved.
- `failed` means execution did not achieve its core outcome.
- Use host-defined status values when required, keeping their meaning consistent with actual evidence.

Report what ran, what checks passed or failed, unverified work, and where outputs were saved when the task needs an audit or handoff.
