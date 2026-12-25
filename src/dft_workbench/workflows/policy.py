"""Unified Policy Seam and state-transition checks for local scientific workflows."""

from __future__ import annotations

from ..core.errors import ErrorCode, WorkbenchError
from .models import ActorKind, JudgmentGate, ReviewDecision, WorkflowState, WorkflowStateRecord

ALLOWED_TRANSITIONS: dict[WorkflowState, frozenset[WorkflowState]] = {
    WorkflowState.draft: frozenset(
        {
            WorkflowState.draft,
            WorkflowState.pending_approval,
            WorkflowState.running,
            WorkflowState.fetched,
            WorkflowState.rejected,
        }
    ),
    WorkflowState.pending_approval: frozenset({WorkflowState.approved, WorkflowState.rejected}),
    WorkflowState.approved: frozenset({WorkflowState.running, WorkflowState.fetched, WorkflowState.rejected}),
    WorkflowState.fetched: frozenset(
        {
            WorkflowState.fetched,
            WorkflowState.pending_approval,
            WorkflowState.approved,
            WorkflowState.running,
            WorkflowState.pending_review,
            WorkflowState.failed,
            WorkflowState.rejected,
        }
    ),
    WorkflowState.running: frozenset(
        {
            WorkflowState.running,
            WorkflowState.pending_review,
            WorkflowState.archived,
            WorkflowState.failed,
        }
    ),
    WorkflowState.pending_review: frozenset(
        {
            WorkflowState.pending_review,
            WorkflowState.archived,
            WorkflowState.rejected,
        }
    ),
    WorkflowState.failed: frozenset({WorkflowState.running, WorkflowState.rejected}),
    WorkflowState.archived: frozenset(),
    WorkflowState.rejected: frozenset(),
}

_INITIAL_STATES: frozenset[WorkflowState] = frozenset({WorkflowState.draft, WorkflowState.pending_approval})
_HUMAN_GATED_SOURCE_STATES: frozenset[WorkflowState] = frozenset(
    {WorkflowState.pending_approval, WorkflowState.pending_review}
)


def validate_transition(
    from_state: WorkflowState | None,
    to_state: WorkflowState,
    *,
    actor_kind: ActorKind,
) -> None:
    """Enforce state-machine edges and actor restrictions at the Policy Seam."""
    if from_state is None:
        if to_state not in _INITIAL_STATES:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_STATE_INVALID,
                f"Workflow cannot start in state {to_state.value}.",
            )
        return

    allowed = ALLOWED_TRANSITIONS.get(from_state, frozenset())
    if to_state not in allowed:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            f"Workflow transition {from_state.value} -> {to_state.value} is not allowed.",
        )

    if from_state in _HUMAN_GATED_SOURCE_STATES and actor_kind != ActorKind.trusted_local_human:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            f"Transition from {from_state.value} requires a trusted local human action.",
        )

    if to_state == WorkflowState.approved and actor_kind != ActorKind.trusted_local_human:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "Approval transition requires a trusted local human action.",
        )


def require_valid_approval(
    state: WorkflowStateRecord,
    spec_sha256: str,
    *,
    allow_consumed_for_resume: bool = False,
) -> None:
    """Verify an unconsumed approval matching the frozen specification digest."""
    approval = state.approval
    if approval is None:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
            "Workflow requires explicit approval before execution.",
        )
    if approval.spec_sha256 != spec_sha256:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "Recorded workflow approval does not match the specification digest.",
        )
    if approval.actor_kind != ActorKind.trusted_local_human:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "Recorded workflow approval was not granted by a trusted local human action.",
        )
    if approval.consumed and not allow_consumed_for_resume:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
            "Workflow approval has already been consumed; prepare a new task to re-run.",
        )


def cleared_gates_for_manifest(
    state: WorkflowStateRecord,
    manifest_sha256: str,
) -> set[JudgmentGate]:
    """Return gates cleared for the exact current recipe manifest digest."""
    cleared: set[JudgmentGate] = set()
    for review in state.reviews:
        if review.manifest_sha256 != manifest_sha256:
            continue
        if review.actor_kind != ActorKind.trusted_local_human:
            continue
        if review.decision in {ReviewDecision.approved, ReviewDecision.approved_with_caveats}:
            cleared.add(review.gate)
    return cleared


def check_review_completion(
    state: WorkflowStateRecord,
    manifest_sha256: str,
) -> list[JudgmentGate]:
    """Return pending gates not yet cleared for ``manifest_sha256``."""
    cleared = cleared_gates_for_manifest(state, manifest_sha256)
    return [gate for gate in state.pending_gates if gate not in cleared]
