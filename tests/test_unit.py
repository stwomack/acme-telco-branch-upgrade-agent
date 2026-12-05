import pytest

from branch_agent.domain import Evidence, Lookup, Site, assess
from branch_agent.provider import interpret


@pytest.mark.parametrize(("target", "current", "router", "expected"), [
    (100, 50, 100, "eligible"),
    (1000, 50, 100, "hold"),
    (50, 50, None, "unchanged"),
    (25, 50, 100, "downgrade"),
    (50, None, 100, "unknown"),
    (100, 50, None, "unknown"),
])
def test_eligibility(target, current, router, expected):
    site = Site.TULSA
    records = {
        kind: Evidence(site=site, lookup=kind, mbps=mbps, service_id="test-service")
        for kind, mbps in ((Lookup.CURRENT, current), (Lookup.CIRCUIT, 1000), (Lookup.ROUTER, router))
    }
    assert assess(site, target, records)["outcome"] == expected


@pytest.mark.parametrize(("text", "sites", "target"), [
    ("Bring the Tulsa office up to 0.1 Gbps", [Site.TULSA], 100),
    ("Could we bring Saint Louis to 1,000 Mbps?", [Site.ST_LOUIS], 1000),
    ("St. Louis and Tulsa at 1 gig", [Site.ST_LOUIS, Site.TULSA], 1000),
    ("Check Denver for 100 Mbps", [], None),
    ("St. Louis with no target speed given", [Site.ST_LOUIS], None),
])
def test_scripted_interpretation(text, sites, target):
    intent = interpret(text)
    assert intent.sites == sites
    assert intent.target_mbps == target
    assert bool(intent.clarification) == (target is None)
