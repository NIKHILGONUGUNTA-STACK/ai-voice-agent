"""Explicit workflow state machine for sensitive banking journeys."""

from __future__ import annotations

from enum import StrEnum


class WorkflowState(StrEnum):
    IDLE = "IDLE"
    REQUESTED = "REQUESTED"
    IDENTIFIED = "IDENTIFIED"
    AUTHENTICATED = "AUTHENTICATED"
    AUTHORIZED = "AUTHORIZED"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    ESCALATED = "ESCALATED"


ALLOWED_TRANSITIONS: dict[WorkflowState, set[WorkflowState]] = {
    WorkflowState.IDLE: {
        WorkflowState.REQUESTED,
        WorkflowState.IDENTIFIED,
        WorkflowState.AUTHENTICATED,
        WorkflowState.ESCALATED,
    },
    WorkflowState.REQUESTED: {
        WorkflowState.IDENTIFIED,
        WorkflowState.AUTHENTICATED,
        WorkflowState.AWAITING_CONFIRMATION,
        WorkflowState.CANCELLED,
        WorkflowState.ESCALATED,
        WorkflowState.FAILED,
    },
    WorkflowState.IDENTIFIED: {
        WorkflowState.AUTHENTICATED,
        WorkflowState.REJECTED,
        WorkflowState.CANCELLED,
        WorkflowState.ESCALATED,
        WorkflowState.FAILED,
    },
    WorkflowState.AUTHENTICATED: {
        WorkflowState.AUTHORIZED,
        WorkflowState.AWAITING_CONFIRMATION,
        WorkflowState.REQUESTED,
        WorkflowState.CANCELLED,
        WorkflowState.ESCALATED,
        WorkflowState.FAILED,
    },
    WorkflowState.AUTHORIZED: {
        WorkflowState.AWAITING_CONFIRMATION,
        WorkflowState.EXECUTED,
        WorkflowState.REJECTED,
        WorkflowState.CANCELLED,
        WorkflowState.ESCALATED,
        WorkflowState.FAILED,
    },
    WorkflowState.AWAITING_CONFIRMATION: {
        WorkflowState.EXECUTED,
        WorkflowState.CANCELLED,
        WorkflowState.FAILED,
        WorkflowState.REJECTED,
        WorkflowState.ESCALATED,
    },
    WorkflowState.EXECUTED: {
        WorkflowState.REQUESTED,
        WorkflowState.AUTHENTICATED,
        WorkflowState.IDLE,
        WorkflowState.ESCALATED,
    },
    WorkflowState.REJECTED: {WorkflowState.IDLE, WorkflowState.ESCALATED},
    WorkflowState.FAILED: {WorkflowState.IDLE, WorkflowState.REQUESTED, WorkflowState.ESCALATED},
    WorkflowState.CANCELLED: {WorkflowState.IDLE, WorkflowState.REQUESTED, WorkflowState.AUTHENTICATED, WorkflowState.ESCALATED},
    WorkflowState.ESCALATED: set(),
}


class IllegalStateTransitionError(Exception):
    """Raised when attempting an illegal workflow state transition."""


def transition_state(current: str | WorkflowState, target: WorkflowState) -> WorkflowState:
    cur = WorkflowState(current)
    if cur == target:
        return target
    if target not in ALLOWED_TRANSITIONS.get(cur, set()):
        raise IllegalStateTransitionError(f"Illegal transition: {cur} -> {target}")
    return target
