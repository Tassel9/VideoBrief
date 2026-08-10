"""Low-cardinality Prometheus metrics for HITL release gates."""

from prometheus_client import Counter, Gauge, Histogram

RISK_DECISIONS = Counter(
    "docflow_hitl_risk_decisions_total",
    "Dynamic HITL risk decisions",
    ("mode", "action"),
)
GATES_CREATED = Counter(
    "docflow_hitl_gates_created_total",
    "Durable human gates created",
    ("gate_type",),
)
GATE_DECISIONS = Counter(
    "docflow_hitl_gate_decisions_total",
    "Human gate decisions",
    ("gate_type", "decision"),
)
GATE_WAIT_SECONDS = Histogram(
    "docflow_hitl_gate_wait_seconds",
    "Time from Gate creation to a human decision",
    ("gate_type",),
    buckets=(1, 5, 15, 30, 60, 300, 900, 3600, 21600, 86400, float("inf")),
)
RESUME_ATTEMPTS = Counter(
    "docflow_hitl_resume_attempts_total",
    "Durable resume attempts",
    ("outcome",),
)
OUTBOX_DEAD_LETTERS = Counter(
    "docflow_hitl_outbox_dead_letters_total",
    "HITL outbox events sent to dead letter",
)
PENDING_GATES = Gauge(
    "docflow_hitl_pending_gates",
    "Pending human gates observed by the service",
)
OUTBOX_BACKLOG = Gauge(
    "docflow_hitl_outbox_backlog",
    "Claimable HITL outbox events in the latest worker batch",
)
DUPLICATE_SIDE_EFFECTS = Counter(
    "docflow_hitl_duplicate_side_effects_total",
    "Detected duplicate external side effects; release target is zero",
)


def observe_risk(mode: str, action: str) -> None:
    RISK_DECISIONS.labels(mode=mode, action=action).inc()


def observe_gate_created(gate_type: str) -> None:
    GATES_CREATED.labels(gate_type=gate_type).inc()


def observe_gate_decision(gate_type: str, decision: str, wait_seconds: float) -> None:
    GATE_DECISIONS.labels(gate_type=gate_type, decision=decision).inc()
    GATE_WAIT_SECONDS.labels(gate_type=gate_type).observe(max(0.0, wait_seconds))
