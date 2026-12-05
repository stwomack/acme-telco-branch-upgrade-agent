from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Site(StrEnum):
    ST_LOUIS = "St. Louis"
    TULSA = "Tulsa"


class Lookup(StrEnum):
    CURRENT = "get_current_service_speed"
    CIRCUIT = "get_circuit_capacity"
    ROUTER = "get_router_capacity"


Mode = Literal["live", "rehearsal"]
TEST_SCENARIOS = {
    "model_transient", "lookup_exhausted", "current_missing",
    "inventory_missing", "repeat_tool", "invalid_tool",
}
FEATURED_REQUEST = (
    "My customer wants 1 Gbps at their St. Louis and Tulsa branches. "
    "Which sites can we upgrade using their existing equipment? Prepare the eligible orders for my review."
)
TERMINAL = {"clarification", "blocked", "rejected", "completed", "error"}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Submission(StrictModel):
    token: str = Field(pattern=r"^[a-zA-Z0-9-]{16,80}$")
    request: str = Field(min_length=1, max_length=2000)
    mode: Mode
    st_louis_fault: bool = True
    tulsa_fault: bool = False
    lost_response: bool = False
    scenario: Literal[
        "", "model_transient", "lookup_exhausted", "current_missing",
        "inventory_missing", "repeat_tool", "invalid_tool",
    ] = ""


class CaseInput(StrictModel):
    case_id: str
    submission: Submission
    model: str


class Intent(StrictModel):
    sites: list[Site]
    target_mbps: int | None
    clarification: str | None


class Decision(StrictModel):
    case_id: str
    proposal_id: str
    action: Literal["approve", "reject"]


class Evidence(StrictModel):
    site: Site
    lookup: Lookup
    mbps: int | None
    service_id: str | None = None
    error: str | None = None


class Change(StrictModel):
    site: Site
    service_id: str
    old_mbps: int
    new_mbps: int


class Order(StrictModel):
    case_id: str
    proposal_id: str
    change: Change


def assess(site: Site, target: int, evidence: dict[Lookup, Evidence]) -> dict:
    current_record = evidence.get(Lookup.CURRENT)
    current = current_record.mbps if current_record else None
    circuit = evidence[Lookup.CIRCUIT].mbps if Lookup.CIRCUIT in evidence else None
    router = evidence[Lookup.ROUTER].mbps if Lookup.ROUTER in evidence else None
    service_id = current_record.service_id if current_record else None
    limit = min(circuit, router) if circuit is not None and router is not None else None

    if current is None or not service_id:
        outcome, reason = "unknown", "Eligibility unknown because the current service record is unavailable."
    elif target == current:
        outcome, reason = "unchanged", "Already at requested speed."
    elif target < current:
        outcome, reason = "downgrade", "Requested speed is a downgrade, outside this upgrade request."
    elif limit is None:
        outcome, reason = "unknown", "Eligibility unknown because a capacity record is unavailable."
    elif target > limit:
        if router == circuit:
            component = "Router and circuit"
        else:
            component = "Router" if router == limit else "Circuit"
        outcome, reason = "hold", f"{component} limit is {limit:,} Mbps. Upgrade the limiting equipment first."
    else:
        outcome, reason = "eligible", "Existing equipment supports the requested upgrade."
    return {
        "site": site, "target": target, "current": current, "circuit": circuit,
        "router": router, "limit": limit, "service_id": service_id,
        "outcome": outcome, "reason": reason,
        "errors": [record.error for record in evidence.values() if record.error],
    }
