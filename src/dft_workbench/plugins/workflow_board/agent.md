# workflow_board

Read-only projection of local deterministic workflow task boards and pause gates
([ADR 0030](../../../../docs/adr/0030-readonly-mcp-workflow-board.md)).
This plugin is **disabled by default**; enable it explicitly with
`dftw plugins enable workflow_board`.

## Tools

- `workflow_board.list` — enumerates workflow task boards under a registered user
  workspace's `runs/` partition, with optional `state` and `recipe_name` filters
  and bounded pagination (`limit`, `offset`). Corrupted or unparseable task
  directories are reported in `issues` with `status="partial"`.
- `workflow_board.status` — returns a sanitized projection of one task board,
  including `pause_reasons`, step summaries, artifact/manifest SHA-256 digests,
  approval/review metadata, and linked compute run digests. When
  `include_events=true`, it verifies the `events.jsonl` hash chain and state
  tail before returning the bounded trailing event slice (`events_limit`).

## Boundaries

- **Strictly read-only:** cannot prepare, approve, reject, execute, resume,
  review, or link workflow tasks. Those transitions remain trusted local
  `dftw workflow` CLI actions.
- **Frozen snapshot isolation:** workspace resolution checks the active
  session's frozen `WorkspaceRegistry` snapshot before reading layout metadata,
  so live MCP connections cannot observe workspaces registered after startup.
- **Non-disclosure:** free-text human fields (`approval.reason`, `reviews[].note`,
  `events[].note`) and absolute host paths (`inbox_path`, `runs_path`,
  `deliverables_path`) are never emitted.
- **No silent repair:** tampered or mismatched event logs fail with
  `WORKFLOW_STATE_INVALID`. A status projection does not replace independent
  `dftw workflow verify --verify-exports` or scientific/visual review.
