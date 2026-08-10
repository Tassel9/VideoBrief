"""Low-cardinality coordination metrics."""

from prometheus_client import Counter, Gauge, Histogram

RUNS = Counter("docflow_coordination_runs_total", "EvidenceBoard runs", ["mode", "status"])
WORK_ITEMS = Counter(
    "docflow_coordination_work_items_total", "EvidenceBoard work item transitions", ["status", "capability"]
)
CLAIM_CONFLICTS = Counter(
    "docflow_coordination_claim_conflicts_total", "EvidenceBoard claim conflicts", ["reason"]
)
LEASE_EXPIRED = Counter(
    "docflow_coordination_lease_expired_total", "EvidenceBoard expired leases", ["phase"]
)
REVIEW_DECISIONS = Counter(
    "docflow_coordination_review_decisions_total", "EvidenceBoard review decisions", ["decision", "policy"]
)
EVENT_RETRIES = Counter(
    "docflow_coordination_event_retries_total", "Coordination delivery retries", ["event_type"]
)
DEAD_LETTERS = Counter(
    "docflow_coordination_dead_letters_total", "Coordination delivery dead letters", ["event_type"]
)
DELIVERY_BACKLOG = Gauge(
    "docflow_coordination_delivery_backlog", "Claimable coordination deliveries", ["consumer_group"]
)
DURATION = Histogram(
    "docflow_coordination_duration_seconds", "EvidenceBoard run duration", ["mode"]
)
