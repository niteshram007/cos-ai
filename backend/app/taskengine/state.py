"""Task state machine — the single source of truth for legal transitions.

    Created → Planning → Ready → Running → Completed
    Planning → AwaitingApproval (plan sign-off)      Running → AwaitingApproval (step sign-off)
    AwaitingApproval → Ready | Rejected              Running ⇄ Paused
    Running → Failed → Retry → Running

`cancelled` is an extension of the diagram: the CEO can cancel any unfinished task.
"""

from __future__ import annotations

CREATED = "created"
PLANNING = "planning"
READY = "ready"
RUNNING = "running"
AWAITING_APPROVAL = "awaiting_approval"
PAUSED = "paused"
FAILED = "failed"
RETRY = "retry"
COMPLETED = "completed"
REJECTED = "rejected"
CANCELLED = "cancelled"

ALL = frozenset(
    {
        CREATED,
        PLANNING,
        READY,
        RUNNING,
        AWAITING_APPROVAL,
        PAUSED,
        FAILED,
        RETRY,
        COMPLETED,
        REJECTED,
        CANCELLED,
    }
)
TERMINAL = frozenset({COMPLETED, REJECTED, CANCELLED})
FINISHED = TERMINAL | {FAILED}
ACTIVE = ALL - FINISHED

ALLOWED: dict[str, frozenset[str]] = {
    CREATED: frozenset({PLANNING, CANCELLED}),
    PLANNING: frozenset({READY, AWAITING_APPROVAL, FAILED, CANCELLED}),
    READY: frozenset({RUNNING, PAUSED, CANCELLED}),
    RUNNING: frozenset({AWAITING_APPROVAL, PAUSED, FAILED, COMPLETED, CANCELLED}),
    AWAITING_APPROVAL: frozenset({READY, REJECTED, CANCELLED}),
    PAUSED: frozenset({RUNNING, CANCELLED}),
    FAILED: frozenset({RETRY}),
    RETRY: frozenset({RUNNING, CANCELLED}),
    COMPLETED: frozenset(),
    REJECTED: frozenset(),
    CANCELLED: frozenset(),
}

# States from which the runner may start executing (moving to RUNNING).
RUNNABLE = frozenset({READY, PAUSED, RETRY})


class IllegalTransition(Exception):
    def __init__(self, frm: str, to: str) -> None:
        super().__init__(f"illegal task transition {frm} → {to}")
        self.frm = frm
        self.to = to


def can_transition(frm: str, to: str) -> bool:
    return to in ALLOWED.get(frm, frozenset())


def check(frm: str, to: str) -> None:
    if not can_transition(frm, to):
        raise IllegalTransition(frm, to)
