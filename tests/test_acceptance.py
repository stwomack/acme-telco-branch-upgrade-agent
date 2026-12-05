import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from playwright.sync_api import expect, sync_playwright

from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from branch_agent.config import ROOT, openai_key
from branch_agent.domain import Decision, FEATURED_REQUEST, Lookup
from branch_agent.temporal_client import connect
from branch_agent.workflow import BranchUpgrade

ARTIFACTS = Path(os.environ["VERIFY_ARTIFACTS"]).resolve() if "VERIFY_ARTIFACTS" in os.environ else None
CANONICAL = Path(os.environ["CANONICAL_REFERENCE_DIR"]) if "CANONICAL_REFERENCE_DIR" in os.environ else None
TOOLS = set(Lookup)
WAITING_FOR_APPROVAL = "awaiting_approval"
BAD_STAGES = {"error", "blocked", "clarification", "rejected", "completed"}


def record(label, **data):
    if ARTIFACTS:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        with (ARTIFACTS / "evidence.jsonl").open("a") as file:
            file.write(json.dumps({"test": label, **data}, ensure_ascii=False) + "\n")


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Runtime:
    def __init__(self, folder, mode):
        self.folder = folder
        self.mode = mode
        queue = f"branch-test-{uuid4().hex[:12]}"
        web_port, api_port = port(), port()
        while api_port == web_port:
            api_port = port()
        self.web = f"http://127.0.0.1:{web_port}"
        self.telecom = f"http://127.0.0.1:{api_port}"
        self.env = {
            **os.environ, "APP_DATA_DIR": str(folder), "WEB_PORT": str(web_port),
            "TELECOM_PORT": str(api_port), "TASK_QUEUE": queue,
            "WORKFLOW_ID_PREFIX": queue, "APP_TEST_MODE": "1",
        }
        self.client = httpx.Client(base_url=self.web, timeout=10, trust_env=False)
        self.started_at = None

    @property
    def config(self):
        return json.loads((self.folder / "runtime.json").read_text())

    def script(self, name, *args, ok=True, env=None):
        command = [f"./scripts/{name}.sh", *args]
        start = time.monotonic()
        result = subprocess.run(
            command, env=env or self.env, cwd=ROOT, timeout=85,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        elapsed = round(time.monotonic() - start, 3)
        print(f"{' '.join(command)} ({elapsed:.2f}s)\n{result.stdout}", end="", flush=True)
        record("command", command=command, seconds=elapsed, exit=result.returncode, output=result.stdout)
        assert (result.returncode == 0) is ok, result.stdout
        return result.stdout

    def start(self):
        self.started_at = time.monotonic()
        self.script("start", "--" + self.mode)

    def close(self):
        try:
            if (self.folder / "demo.sqlite3").exists() and (self.folder / "runtime.json").exists():
                run_sdk(self.close_open_cases())
        finally:
            try:
                self.script("stop")
            finally:
                self.client.close()

    async def close_open_cases(self):
        client = await connect(self.config)
        with sqlite3.connect(self.folder / "demo.sqlite3") as conn:
            cases = list(conn.execute("SELECT id, run_id FROM cases"))
        for case_id, run_id in cases:
            if not case_id.startswith(self.env["WORKFLOW_ID_PREFIX"] + "-"):
                continue
            try:
                handle = client.get_workflow_handle(case_id, run_id=run_id)
                description = await handle.describe(rpc_timeout=timedelta(seconds=4))
                if description.status == WorkflowExecutionStatus.RUNNING:
                    await handle.terminate("Isolated acceptance run finished", rpc_timeout=timedelta(seconds=4))
            except RPCError as error:
                if error.status != RPCStatusCode.NOT_FOUND:
                    raise

    def submit(self, prompt=FEATURED_REQUEST, **options):
        body = {"request": prompt, "mode": self.mode, "token": str(uuid4()), "st_louis_fault": False, **options}
        response = self.client.post("/api/cases", json=body)
        assert response.is_success, response.text
        return response.json()["case_id"]

    def get(self, case_id):
        response = self.client.get("/api/cases/" + case_id)
        assert response.is_success, response.text
        return response.json()

    def wait(self, case_id, expect_stage, seconds=85):
        deadline = time.monotonic() + seconds
        last = None
        while time.monotonic() < deadline:
            last = self.get(case_id)
            current = last["state"]["stage"]
            if current == expect_stage:
                return last
            if current in BAD_STAGES:
                break
            time.sleep(0.25)
        pytest.fail(f"{case_id} expected {expect_stage}, observed {last}")

    def decide(self, case, action):
        response = self.client.post(
            f"/api/cases/{case['case_id']}/decision",
            json={"case_id": case["case_id"], "proposal_id": case["state"]["proposal_id"], "action": action},
        )
        assert response.is_success, response.text
        return response.json()

    def persisted_orders(self, case_id):
        with sqlite3.connect(self.folder / "demo.sqlite3") as conn:
            records = conn.execute("SELECT site, receipt FROM orders WHERE case_id=? ORDER BY site", (case_id,))
            return [(site, json.loads(receipt)) for site, receipt in records]


@pytest.fixture(scope="session")
def rehearsal(tmp_path_factory):
    runtime = Runtime(tmp_path_factory.mktemp("rehearsal"), "rehearsal")
    runtime.env.pop("OPENAI_API_KEY", None)
    try:
        runtime.start()
        yield runtime
    finally:
        runtime.close()


@pytest.fixture
def fresh_rehearsal(tmp_path):
    runtime = Runtime(tmp_path / "rehearsal", "rehearsal")
    runtime.env.pop("OPENAI_API_KEY", None)
    try:
        runtime.start()
        yield runtime
    finally:
        runtime.close()


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


def snapshot(page, name):
    if ARTIFACTS:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=ARTIFACTS / name, animations="disabled")


def start_in_browser(page, runtime, prompt=None, **faults):
    page.goto(runtime.web)
    field = page.get_by_role("textbox", name="Customer upgrade request")
    expect(field).to_be_enabled()
    if prompt is None:
        expect(field).to_have_value(FEATURED_REQUEST)
    else:
        field.fill(prompt)
    if faults:
        page.get_by_role("button", name="Demo controls").click()
        for name, enabled in faults.items():
            page.locator("#" + name).set_checked(enabled)
        page.get_by_role("button", name="Close demo controls").click()
    page.get_by_role("button", name="Send", exact=True).click()
    page.wait_for_url("**/case/*")
    return page.url.rsplit("/", 1)[1]


def retry_series(rows, site, tool, expected_value):
    attempts = [r for r in rows if r["site"] == site and r["lookup"] == tool]
    assert [r["http"] for r in attempts] == [503, 503, 503, 503, 200]
    assert [r["attempt"] for r in attempts] == [1, 2, 3, 4, 5]
    assert len({r["activity_id"] for r in attempts}) == 1
    assert attempts[-1]["mbps"] == expected_value
    stamps = [datetime.fromisoformat(r["at"]) for r in attempts]
    gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
    assert all(abs(observed - expected) < 2.5 for observed, expected in zip(gaps, (3, 6, 10, 10))), gaps
    return {"series": attempts, "retry_gaps": gaps}


def run_sdk(coroutine):
    # Sync Playwright runs its own loop on the test thread.
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coroutine).result()


async def history(runtime, case):
    client = await connect(runtime.config)
    handle = client.get_workflow_handle(case["case_id"], run_id=case["run_id"])
    return await handle.fetch_history(rpc_timeout=timedelta(seconds=5))


def assert_featured(data):
    branches = {
        row["site"]: (row["current"], row["target"], row["circuit"], row["router"], row["outcome"])
        for row in data["state"]["branches"]
    }
    assert branches == {"St. Louis": (50, 1000, 1000, 2000, "eligible"), "Tulsa": (50, 1000, 1000, 100, "hold")}
    assert data["state"]["changes"] == [
        {"site": "St. Louis", "service_id": "ACME-BIZ-STL-001", "old_mbps": 50, "new_mbps": 1000},
    ]
    assert data["orders"] == []


def test_a01_a02_a10_featured_presenter_path(fresh_rehearsal, browser):
    rehearsal = fresh_rehearsal
    page = browser.new_page(viewport={"width": 1440, "height": 1060})
    started = rehearsal.started_at
    page.goto(rehearsal.web)
    expect(page.locator("#input")).to_have_value(FEATURED_REQUEST)
    expect(page.locator("#mode-label")).to_have_text("Scripted rehearsal")
    expect(page.get_by_text("Acme Telco service representative", exact=False)).to_be_visible()
    snapshot(page, "desktop-opening.png")
    case_id = start_in_browser(page, rehearsal)
    lookup = page.locator('details[data-log="St. Louis/get_current_service_speed"]')
    expect(lookup.locator("summary")).to_contain_text("Retrying", timeout=10000)
    lookup.locator("summary").click()
    expect(lookup.locator(".attempts")).to_contain_text("HTTP 503")
    interim = rehearsal.get(case_id)
    assert interim["worker"] and interim["state"]["stage"] == "checking"
    before = rehearsal.wait(case_id, WAITING_FOR_APPROVAL)
    expect(page.get_by_role("heading", name="Awaiting approval")).to_be_visible(timeout=8000)
    expect(lookup).to_have_attribute("open", "")
    expect(lookup.locator("li")).to_have_count(5)
    assert_featured(before)
    assert rehearsal.persisted_orders(case_id) == []
    assert len(before["model_attempts"]) == 3 and len(before["lookups"]) == 10
    retry = retry_series(before["lookups"], "St. Louis", Lookup.CURRENT, 50)
    for site in ("St. Louis", "Tulsa"):
        expect(page.locator("#itin-items").get_by_text(site, exact=True)).to_be_visible()
    record("A1", case_id=case_id, branches=before["state"]["branches"], changes=before["state"]["changes"], **retry)

    lookup.locator("summary").scroll_into_view_if_needed()
    snapshot(page, "desktop-retries.png")
    lookup.locator("summary").click()
    approval = page.get_by_role("heading", name="Awaiting approval")
    approval.scroll_into_view_if_needed()
    snapshot(page, "desktop-approval.png")
    mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    mobile.goto(page.url)
    expect(mobile.locator("#itinerary-rail")).to_be_hidden()
    expect(mobile.locator(".branch-evidence")).to_contain_text("2,000 Mbps")
    expect(mobile.locator(".branch-evidence")).to_contain_text("Router limit is 100 Mbps")
    expect(mobile.get_by_role("button", name="Approve")).to_be_visible()
    mobile.get_by_role("button", name="Approve").scroll_into_view_if_needed()
    assert mobile.evaluate("document.documentElement.scrollWidth === innerWidth")
    snapshot(mobile, "mobile-approval.png")
    mobile_lookup = mobile.locator('details[data-log="St. Louis/get_current_service_speed"]')
    mobile_lookup.locator("summary").click()
    expect(mobile_lookup.locator("li")).to_have_count(5)
    mobile_lookup.locator("summary").scroll_into_view_if_needed()
    assert mobile.evaluate("document.querySelector('main').scrollWidth === document.querySelector('main').clientWidth")
    snapshot(mobile, "mobile-retries.png")
    mobile.close()

    page.get_by_role("button", name="Demo controls").click()
    expect(page.get_by_text("./scripts/worker-crash.sh", exact=True)).to_be_visible()
    snapshot(page, "desktop-controls.png")
    page.get_by_role("button", name="Close demo controls").click()
    assert "worker down" in rehearsal.script("worker-crash")
    assert "worker down" in rehearsal.script("status")
    assert rehearsal.get(case_id)["worker"] is False
    page.get_by_role("button", name="Approve").click()
    expect(page.get_by_role("heading", name="Approval received by Temporal")).to_be_visible(timeout=8000)
    url = page.url
    page.reload()
    expect(page.get_by_role("heading", name="Approval received by Temporal")).to_be_visible(timeout=8000)
    expect(page.locator("#case-status")).to_contain_text("0 orders")
    assert page.url == url
    offline = rehearsal.get(case_id)
    assert offline["worker"] is False and offline["receipt"]["action"] == "approve"
    assert offline["receipt"]["event_id"] > 0 and "decision" not in offline["state"]
    assert offline["order_attempts"] == offline["orders"] == rehearsal.persisted_orders(case_id) == []
    assert offline["run_id"] == before["run_id"]
    snapshot(page, "desktop-offline.png")
    page.get_by_role("button", name="Demo controls").click()
    expect(page.get_by_text("./scripts/worker-start.sh", exact=True)).to_be_visible()
    page.get_by_role("button", name="Close demo controls").click()

    rehearsal.script("worker-start")
    after = rehearsal.wait(case_id, "completed")
    expect(page.get_by_role("heading", name="Order receipt")).to_be_visible(timeout=8000)
    expect(page.locator(".order-card")).to_contain_text("St. Louis · 1 order · Tulsa · 0 orders")
    assert after["run_id"] == before["run_id"]
    assert after["state"]["applied_decisions"] == 1
    assert after["lookups"] == before["lookups"] and after["model_attempts"] == before["model_attempts"]
    orders = rehearsal.persisted_orders(case_id)
    assert orders == [("St. Louis", after["orders"][0])]
    assert orders[0][1]["receipt_id"].startswith("ACME-DEMO-")
    attempts = after["order_attempts"]
    assert [(row["attempt"], row["http"]) for row in attempts] == [(1, 201)]
    snapshot(page, "desktop-receipt.png")
    record("A2", case_id=case_id, run_id=after["run_id"], signal=offline["receipt"], offline_orders=0,
           offline_submissions=0, lookup_calls=len(after["lookups"]), model_calls=len(after["model_attempts"]),
           applied_decisions=1, order_attempts=attempts, orders=after["orders"])
    record("A10", case_id=case_id, run_id=after["run_id"], receipt_id=orders[0][1]["receipt_id"],
           startup_to_receipt_seconds=round(time.monotonic() - started, 2), app_url=rehearsal.web,
           case_url=page.url, temporal_url=after["temporal_url"])
    page.get_by_role("button", name="New case").click()
    page.wait_for_url(rehearsal.web + "/")
    expect(page.locator("#input")).to_have_value(FEATURED_REQUEST)
    page.close()


def test_a03_lost_order_response(rehearsal, browser):
    page = browser.new_page()
    case_id = start_in_browser(page, rehearsal, st_louis_fault=False, lost_response=True)
    before = rehearsal.wait(case_id, WAITING_FOR_APPROVAL)
    assert before["worker"] and not before["orders"]
    page.get_by_role("button", name="Approve").click()
    after = rehearsal.wait(case_id, "completed")
    assert after["worker"]
    expected, repeat = after["order_attempts"]
    assert (expected["attempt"], repeat["attempt"]) == (1, 2)
    assert (expected["http"], repeat["http"]) == (503, 200)
    assert expected["outcome"] == "committed; response lost" and repeat["outcome"] == "existing receipt"
    for key in ("key", "receipt_id", "activity_id"):
        assert expected[key] == repeat[key]
    assert rehearsal.persisted_orders(case_id) == [("St. Louis", after["orders"][0])]
    expect(page.get_by_text("2 submission attempts", exact=True)).to_be_visible(timeout=8000)
    page.get_by_text("2 submission attempts", exact=True).click()
    expect(page.locator(".order-card li")).to_have_count(2)
    record("A3", case_id=case_id, run_id=after["run_id"], attempts=after["order_attempts"], orders=after["orders"])
    page.close()


def test_a04_duplicate_submission_and_decisions(fresh_rehearsal, browser):
    rehearsal = fresh_rehearsal
    page = browser.new_page()
    page.goto(rehearsal.web)
    expect(page.locator("#send")).to_be_enabled()
    page.get_by_role("button", name="Demo controls").click()
    page.locator("#st_louis_fault").uncheck()
    page.get_by_role("button", name="Close demo controls").click()
    requests = []
    page.on("request", lambda request: requests.append(request.post_data_json)
            if request.method == "POST" and request.url.endswith("/api/cases") else None)
    page.locator("#send").evaluate("button => { button.click(); button.click(); }")
    page.wait_for_url("**/case/*")
    assert len(requests) == 1
    case_id = page.url.rsplit("/", 1)[1]
    # Replay the same HTTP submission concurrently to simulate a transport retry.
    with ThreadPoolExecutor() as executor:
        responses = list(executor.map(lambda _: rehearsal.client.post("/api/cases", json=requests[0]), range(2)))
    assert [response.json()["case_id"] for response in responses] == [case_id, case_id]
    with sqlite3.connect(rehearsal.folder / "demo.sqlite3") as conn:
        assert conn.execute("SELECT count(*) FROM cases WHERE token=?", (requests[0]["token"],)).fetchone()[0] == 1
    before = rehearsal.wait(case_id, WAITING_FOR_APPROVAL)

    async def deliver(actions):
        client = await connect(rehearsal.config)
        handle = client.get_workflow_handle(case_id, run_id=before["run_id"])
        for proposal, action in actions:
            await handle.signal(BranchUpgrade.decide, Decision(case_id=case_id, proposal_id=proposal, action=action))

    async def wait_for_duplicate_signals():
        proposal = before["state"]["proposal_id"]
        await deliver([(proposal, "approve"), (proposal, "reject")])
        return await history(rehearsal, before)

    run_sdk(deliver([("stale-proposal", "reject")]))
    expect(page.get_by_role("heading", name="Awaiting approval")).to_be_visible(timeout=8000)
    # Graceful stop here tests queued decisions independently of the hard-crash recovery story.
    rehearsal.script("worker-stop")
    page.get_by_role("button", name="Approve").evaluate("button => { button.click(); button.click(); }")
    expect(page.get_by_role("heading", name="Approval received by Temporal")).to_be_visible(timeout=8000)
    events = run_sdk(wait_for_duplicate_signals()).events
    signals = [e.event_id for e in events if e.HasField("workflow_execution_signaled_event_attributes")]
    assert len(signals) == 4
    rehearsal.script("worker-start")
    after = rehearsal.wait(case_id, "completed")
    assert after["state"]["decision"] == "approve" and after["state"]["applied_decisions"] == 1
    assert len(after["order_attempts"]) == len(rehearsal.persisted_orders(case_id)) == 1
    record("A4", case_id=case_id, signals=signals, decision=after["state"]["decision"], orders=after["orders"])
    page.close()


def no_order(runtime, data, stage):
    assert data["state"]["stage"] == stage
    assert data["orders"] == data["order_attempts"] == runtime.persisted_orders(data["case_id"]) == []
    if stage != "rejected":
        assert "proposal_id" not in data["state"]


def test_a05_reject_and_holds(rehearsal, browser):
    page = browser.new_page()
    case_id = start_in_browser(page, rehearsal, st_louis_fault=False)
    rehearsal.wait(case_id, WAITING_FOR_APPROVAL)
    page.get_by_role("button", name="Reject").click()
    rejected = rehearsal.wait(case_id, "rejected")
    no_order(rehearsal, rejected, "rejected")
    expect(page.get_by_role("heading", name="Proposal rejected")).to_be_visible()
    holds = {}
    for site, target, reason in [("Tulsa", 1, "Router limit is 100 Mbps"), ("St. Louis", 2, "Circuit limit is 1,000 Mbps")]:
        case_id = start_in_browser(page, rehearsal, f"Upgrade {site} only to {target} Gbps", st_louis_fault=False)
        data = rehearsal.wait(case_id, "blocked")
        no_order(rehearsal, data, "blocked")
        assert reason in data["state"]["branches"][0]["reason"]
        expect(page.get_by_text(reason, exact=False).last).to_be_visible()
        expect(page.get_by_role("button", name="Approve")).to_have_count(0)
        holds[case_id] = data["state"]["branches"][0]
    record("A5", rejected=rejected["case_id"], holds=holds)
    page.close()


def test_a06_exact_limit_and_clarifications(rehearsal, browser):
    case_id = rehearsal.submit("Can we bring only Tulsa to 100 Mbps?")
    exact = rehearsal.wait(case_id, WAITING_FOR_APPROVAL)
    assert exact["state"]["changes"] == [
        {"site": "Tulsa", "service_id": "ACME-BIZ-TUL-001", "old_mbps": 50, "new_mbps": 100},
    ]
    assert {r["site"] for r in exact["lookups"]} == {"Tulsa"}
    assert {r["lookup"] for r in exact["lookups"]} == TOOLS
    rehearsal.decide(exact, "approve")
    completed = rehearsal.wait(case_id, "completed")
    assert rehearsal.persisted_orders(case_id) == [("Tulsa", completed["orders"][0])]
    page = browser.new_page()
    clarifications = []
    for prompt in ("Upgrade Tulsa", "Can we get Dallas to 100 Mbps?", "Can we get 100 Mbps?"):
        case_id = start_in_browser(page, rehearsal, prompt, st_louis_fault=False)
        data = rehearsal.wait(case_id, "clarification")
        no_order(rehearsal, data, "clarification")
        expect(page.locator("#case-status")).to_contain_text("Clarification needed")
        expect(page.locator("#input")).to_be_enabled()
        assert not data["lookups"]
        clarifications.append(data["case_id"])
    page.locator("#input").fill("Tulsa should stay at 50 Mbps")
    page.locator("#send").click()
    page.wait_for_url(lambda url: not url.endswith(case_id) and "/case/" in url)
    edited = rehearsal.wait(page.url.rsplit("/", 1)[1], "blocked")
    assert edited["state"]["branches"][0]["outcome"] == "unchanged"
    missing = rehearsal.wait(rehearsal.submit("Tulsa at 100 Mbps", scenario="inventory_missing"), "blocked")
    no_order(rehearsal, missing, "blocked")
    assert missing["state"]["branches"][0]["outcome"] == "unknown"
    assert [(r["attempt"], r["http"]) for r in missing["lookups"] if r["lookup"] == Lookup.CIRCUIT] == [(1, 404)]
    record("A6", exact=exact["state"]["changes"], orders=completed["orders"],
           clarifications=clarifications, unavailable=missing["case_id"])
    page.close()


def test_a07_transient_model_and_bad_inventory_choices(rehearsal, browser):
    exhausted_id = rehearsal.submit("Tulsa at 100 Mbps", scenario="lookup_exhausted")
    transient_id = rehearsal.submit("Tulsa at 100 Mbps", scenario="model_transient")
    unsupported_cases = [
        rehearsal.submit("Tulsa at 100 Mbps", scenario=scenario) for scenario in ("repeat_tool", "invalid_tool")
    ]
    recovered = rehearsal.wait(transient_id, WAITING_FOR_APPROVAL)
    first, second, *_ = recovered["model_attempts"]
    assert first["activity_id"] == second["activity_id"] and (first["attempt"], second["attempt"]) == (1, 2)
    assert (first["outcome"], second["outcome"]) == ("ApplicationError", "completed")
    rehearsal.decide(recovered, "reject")
    page = browser.new_page()
    for unsupported in unsupported_cases:
        invalid = rehearsal.wait(unsupported, "error")
        no_order(rehearsal, invalid, "error")
        assert len(invalid["lookups"]) == 3
        page.goto(f"{rehearsal.web}/case/{unsupported}")
        expect(page.get_by_text("The model chose an invalid or repeated inventory lookup.")).to_be_visible()
    exhausted = rehearsal.wait(exhausted_id, "blocked")
    no_order(rehearsal, exhausted, "blocked")
    assert "retry budget" in exhausted["state"]["branches"][0]["errors"][0]
    attempts = [r for r in exhausted["lookups"] if r["lookup"] == Lookup.ROUTER]
    assert [(r["attempt"], r["http"]) for r in attempts] == [(n, 503) for n in range(1, 7)]
    page.goto(f"{rehearsal.web}/case/{exhausted_id}")
    expect(page.get_by_text("get_router_capacity failed after", exact=False)).to_be_visible()
    record("A7", transient=recovered["model_attempts"][:2], exhausted=attempts, invalid=unsupported_cases)
    page.close()


def test_a08_lifecycle_and_isolation(fresh_rehearsal, tmp_path):
    rehearsal = fresh_rehearsal
    case_id = rehearsal.submit()
    before = rehearsal.wait(case_id, WAITING_FOR_APPROVAL)
    worker = (rehearsal.folder / "worker.pid.json").read_text()
    assert "already running" in rehearsal.script("start", "--rehearsal")
    assert (rehearsal.folder / "worker.pid.json").read_text() == worker
    assert "configuration mismatch" in rehearsal.script("start", "--live", ok=False)
    rehearsal.script("reset")
    assert "Stop all demo processes" in rehearsal.script("reset", "--yes", ok=False)
    rehearsal.script("stop")
    assert "already down" in rehearsal.script("stop")
    assert "Temporal reachable" in rehearsal.script("status")
    assert "is open" in rehearsal.script("reset", "--yes", ok=False)
    assert (retained_history := run_sdk(history(rehearsal, before))).events
    for component in ("telecom-api", "worker", "web"):
        bogus = {"pid": os.getpid(), "started": 1, "token": "not-ours"}
        (rehearsal.folder / f"{component}.pid.json").write_text(json.dumps(bogus))
        assert "already down" in rehearsal.script(component + "-stop")
        assert "ready" in rehearsal.script(component + "-start")
        assert "already running" in rehearsal.script(component + "-start")
        assert "down" in rehearsal.script(component + "-stop")
    start = time.monotonic()
    rehearsal.start()
    warm = round(time.monotonic() - start, 2)
    assert rehearsal.get(case_id)["run_id"] == before["run_id"]

    nested = Runtime(tmp_path / "nested", "rehearsal")
    try:
        nested.start()
        other_id = nested.submit("St. Louis at 50 Mbps")
        no_order(nested, nested.wait(other_id, "blocked"), "blocked")
        nested.script("stop")
        nested.script("reset", "--yes")
        assert run_sdk(history(nested, {"case_id": other_id, "run_id": None})).events
        with sqlite3.connect(nested.folder / "demo.sqlite3") as conn:
            assert conn.execute("SELECT count(*) FROM cases").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM inventory").fetchone()[0] == 2
        still_there = rehearsal.get(case_id)
        assert still_there["state"] == before["state"]
        approval = rehearsal.decide(still_there, "approve")
        assert approval["action"] == "approve"
        applied = rehearsal.wait(case_id, "completed")
        assert len(rehearsal.persisted_orders(case_id)) == 1 and applied["run_id"] == before["run_id"]
    finally:
        nested.close()

    unreachable = Runtime(tmp_path / "unreachable", "rehearsal")
    unused = f"127.0.0.1:{port()}"
    try:
        failure_env = {**unreachable.env, "TEMPORAL_ADDRESS": unused}
        message = unreachable.script("start", "--rehearsal", ok=False, env=failure_env)
        assert f"Temporal unavailable at {unused}" in message
        assert not list(unreachable.folder.glob("*.pid.json"))
    finally:
        unreachable.client.close()

    occupied = Runtime(tmp_path / "occupied", "rehearsal")
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            collision = {**occupied.env, "WEB_PORT": str(listener.getsockname()[1])}
            output = occupied.script("start", "--rehearsal", ok=False, env=collision)
            assert "web port" in output and "unavailable" in output
            assert "worker down" in output and "telecom-api down" in output
            assert not list(occupied.folder.glob("*.pid.json"))
    finally:
        occupied.client.close()
    record("A8", case_id=case_id, run_id=before["run_id"], warm_start_seconds=warm,
           retained_before_restart=len(retained_history.events), isolated_reset_case=other_id)


@pytest.mark.live
def test_a09_live_model_selects_inventory_and_orders(browser, tmp_path):
    if not openai_key() or openai_key() in {"your-openai-api-key", "replace-me"}:
        pytest.fail("Live verification blocked: OPENAI_API_KEY is missing or still a placeholder.")
    live = Runtime(tmp_path / "live", "live")
    try:
        live.start()
        page = browser.new_page()
        for prompt, expected_sites, eligible, speed in (
            (None, {"St. Louis", "Tulsa"}, "St. Louis", 1000),
            ("Could we bring just the Tulsa office up to one hundred megabits per second with the hardware it already has?", {"Tulsa"}, "Tulsa", 100),
        ):
            case_id = start_in_browser(page, live, prompt, st_louis_fault=False)
            data = live.wait(case_id, WAITING_FOR_APPROVAL, seconds=175)
            expect(page.locator("#mode-label")).to_have_text("Live OpenAI")
            if eligible == "St. Louis":
                assert_featured(data)
            assert set(data["state"]["sites"]) == expected_sites
            assert data["state"]["target"] == speed
            assert len(data["state"]["changes"]) == 1 and data["state"]["changes"][0]["site"] == eligible
            assert {(r["site"], r["lookup"]) for r in data["lookups"]} == {
                (site, lookup) for site in expected_sites for lookup in TOOLS
            }
            assert all(r["http"] == 200 for r in data["lookups"])
            assert all(r["outcome"] == "completed" for r in data["model_attempts"])
            assert {r["model"] for r in data["model_attempts"]} == {live.config["model"]}
            page.get_by_role("button", name="Approve").click()
            completed = live.wait(case_id, "completed")
            assert live.persisted_orders(case_id) == [(eligible, completed["orders"][0])]
            execution = run_sdk(history(live, completed))
            activities = [
                e.activity_task_scheduled_event_attributes.activity_type.name
                for e in execution.events if e.HasField("activity_task_scheduled_event_attributes")
            ]
            assert "invoke_model_activity" in activities and TOOLS.issubset(activities)
            record("A9", case_id=case_id, run_id=data["run_id"], model=data["model"], activities=activities,
                   lookups=data["lookups"], model_attempts=data["model_attempts"], branches=data["state"]["branches"],
                   orders=completed["orders"], versions={p: version(p) for p in
                   ("temporalio", "temporalio-openai-agents", "openai-agents", "openai")})
        page.close()
    finally:
        live.close()


def test_a11_no_order_for_equal_lower_and_missing_current(rehearsal):
    outcomes = []
    for prompt, options, result, reason in (
        ("St. Louis at 50 Mbps", {}, "unchanged", "Already at requested speed"),
        ("St. Louis at 25 Mbps", {}, "downgrade", "downgrade"),
        ("St. Louis at 50 Mbps", {"scenario": "current_missing"}, "unknown", "current service record is unavailable"),
    ):
        case_id = rehearsal.submit(prompt, **options)
        data = rehearsal.wait(case_id, "blocked")
        no_order(rehearsal, data, "blocked")
        branch = data["state"]["branches"][0]
        assert branch["outcome"] == result and reason in branch["reason"]
        outcomes.append({"case_id": case_id, **branch})
    record("A11", outcomes=outcomes)


def test_a12_both_lookup_faults_and_case_isolation(rehearsal):
    fault_case = rehearsal.submit(st_louis_fault=True, tulsa_fault=True)
    no_fault = rehearsal.submit()
    independent = rehearsal.submit(st_louis_fault=True, tulsa_fault=True)
    clean = rehearsal.wait(no_fault, WAITING_FOR_APPROVAL)
    assert len(clean["lookups"]) == 6 and all((r["http"], r["attempt"]) == (200, 1) for r in clean["lookups"])
    rehearsal.decide(clean, "reject")
    checks = []
    for case_id in (fault_case, independent):
        data = rehearsal.wait(case_id, WAITING_FOR_APPROVAL)
        assert_featured(data)
        assert data["worker"] and len(data["model_attempts"]) == len(clean["model_attempts"]) == 3
        assert len(data["lookups"]) == 14
        checks.append(dict(
            case_id=case_id, model_calls=len(data["model_attempts"]),
            st_louis=retry_series(data["lookups"], "St. Louis", Lookup.CURRENT, 50),
            tulsa=retry_series(data["lookups"], "Tulsa", Lookup.ROUTER, 100),
        ))
        rehearsal.decide(data, "reject")
    record("A12", fault_cases=checks, fault_off_case=no_fault, fault_off=clean["lookups"])


def layout(page):
    return page.evaluate("""() => {
      const rect = selector => document.querySelector(selector).getBoundingClientRect();
      const css = selector => getComputedStyle(document.querySelector(selector));
      return {
        rail: css('#itinerary-rail').display, railWidth: rect('#itinerary-rail').width,
        chat: css('#chat').maxWidth, composer: css('#composer').maxWidth,
        drawer: rect('#controls-panel').width, footerBottom: rect('footer').bottom,
        background: css('body').backgroundColor,
        accent: css('html').getPropertyValue('--purple').trim(),
      };
    }""")


def test_a13_canonical_layout_and_responsive_controls(rehearsal, browser):
    for width, height, label in ((1440, 1060, "desktop"), (390, 844, "mobile")):
        page = browser.new_page(viewport={"width": width, "height": height})
        page.goto(rehearsal.web)
        expect(page.locator("#input")).to_have_value(FEATURED_REQUEST)
        assert page.get_by_role("img", name="Temporal").evaluate("img => img.complete && img.naturalWidth > 0")
        snapshot(page, f"{label}-opening.png")
        demo = layout(page)
        assert demo["rail"] == ("flex" if width > 900 else "none")
        assert demo["railWidth"] == (300 if width > 900 else 0)
        assert demo["chat"] == demo["composer"] == "760px"
        assert demo["background"] == "rgb(12, 12, 16)" and demo["accent"] == "#8257e8"
        assert demo["footerBottom"] == height
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.get_by_role("button", name="Demo controls").click()
        expect(page.get_by_role("heading", name="Demo controls")).to_be_visible()
        expect(page.get_by_label("Lost order response")).to_be_visible()
        if label == "mobile":
            snapshot(page, "mobile-controls.png")
        page.keyboard.press("Escape")
        expect(page.get_by_role("heading", name="Demo controls")).to_be_hidden()
        reference = None
        if CANONICAL:
            # Serve the pinned presentation assets and only an empty config, using the canonical startup UI.
            def fixture(route):
                name = route.request.url.rsplit("/", 1)[-1]
                if name in ("", "index.html"):
                    route.fulfill(path=CANONICAL / "index.html", content_type="text/html")
                elif name == "app.js":
                    route.fulfill(path=CANONICAL / name, content_type="text/javascript")
                elif name == "temporal-logo.png":
                    route.fulfill(path=CANONICAL / name, content_type="image/png")
                elif name == "config.js":
                    route.fulfill(body="", content_type="text/javascript")
                else:
                    route.fulfill(status=404)

            page.route("http://canonical.test/**", fixture)
            page.goto("http://canonical.test/")
            expect(page.get_by_role("heading", name="Travel Planner Agent")).to_be_visible()
            reference = layout(page)
            assert demo == reference
            snapshot(page, f"canonical-{label}.png")
        record("A13", viewport=label, app=demo, canonical=reference)
        page.close()
