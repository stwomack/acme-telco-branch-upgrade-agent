import hashlib
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from temporalio.client import WorkflowHandle
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from .config import ROOT, config, telecom_url
from .domain import CaseInput, Decision, FEATURED_REQUEST, Submission
from .lifecycle import identity
from .provider import SCRIPTED_MODEL
from .store import case_row, db, encode
from .temporal_client import connect
from .workflow import BranchUpgrade

WEB = ROOT / "web"
RPC_TIMEOUT = timedelta(seconds=4)


@asynccontextmanager
async def lifespan(app):
    app.state.settings = config()
    app.state.client = await connect(app.state.settings)
    yield


app = FastAPI(lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=WEB), name="assets")


@app.get("/")
@app.get("/case/{case_id}")
async def page(case_id: str = ""):
    return FileResponse(WEB / "index.html")


@app.get("/health")
async def health():
    return {"component": "web"}


@app.get("/api/settings")
async def settings():
    return {
        "mode": app.state.settings["mode"], "featured": FEATURED_REQUEST,
        "worker": identity("worker") is not None,
    }


@app.post("/api/cases")
async def create_case(submission: Submission):
    settings = app.state.settings
    if submission.mode == "live" and settings["mode"] != "live":
        raise HTTPException(409, "Live OpenAI requires starting the app in live mode.")
    if submission.scenario and (not settings["test_mode"] or submission.mode != "rehearsal"):
        raise HTTPException(422, "Test scenario is disabled.")
    if not submission.request.strip():
        raise HTTPException(422, "Enter a request.")
    case_id = f"{settings['prefix']}-{hashlib.sha256(submission.token.encode()).hexdigest()[:24]}"
    case = CaseInput(
        case_id=case_id, submission=submission,
        model=settings["model"] if submission.mode == "live" else SCRIPTED_MODEL,
    )
    with db(write=True) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO cases(id,token,input,state) VALUES (?,?,?,?)",
            (case_id, submission.token, case.model_dump_json(), encode({"stage": "queued"})),
        )
        row = conn.execute("SELECT * FROM cases WHERE token=?", (submission.token,)).fetchone()
    original = CaseInput.model_validate_json(row["input"])
    if original.submission != submission:
        raise HTTPException(409, "This submission token already belongs to a different request.")
    case_id = original.case_id
    run_id = row["run_id"]
    if run_id is None:
        try:
            handle = await app.state.client.start_workflow(
                BranchUpgrade.run, original, id=case_id, task_queue=settings["queue"],
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE, rpc_timeout=RPC_TIMEOUT,
            )
            run_id = handle.result_run_id
        except WorkflowAlreadyStartedError as error:
            run_id = error.run_id
        except RPCError as error:
            raise HTTPException(503, "Temporal did not confirm the case start. Retry the same request.") from error
        if not run_id:
            description = await app.state.client.get_workflow_handle(case_id).describe(rpc_timeout=RPC_TIMEOUT)
            run_id = description.run_id
        with db(write=True) as conn:
            conn.execute("UPDATE cases SET run_id=? WHERE id=? AND run_id IS NULL", (run_id, case_id))
    return {"case_id": case_id, "run_id": run_id}


def get_case(case_id):
    row = case_row(case_id)
    if row is None:
        raise HTTPException(404, "Case not found")
    case = CaseInput.model_validate_json(row["input"])
    state = json.loads(row["state"])
    handle = app.state.client.get_workflow_handle(case_id, run_id=row["run_id"])
    return case, row["run_id"], state, handle


async def signal_receipt(handle: WorkflowHandle, case_id: str, proposal_id: str) -> dict | None:
    client = app.state.client
    async for event in handle.fetch_history_events(rpc_timeout=RPC_TIMEOUT):
        if not event.HasField("workflow_execution_signaled_event_attributes"):
            continue
        signal = event.workflow_execution_signaled_event_attributes
        if signal.signal_name != "decide" or len(signal.input.payloads) != 1:
            continue
        try:
            decision, = await client.data_converter.decode(signal.input.payloads, [Decision])
        except (ValueError, TypeError):
            continue
        if decision.case_id == case_id and decision.proposal_id == proposal_id:
            return {"action": decision.action, "event_id": event.event_id, "recorded_at": event.event_time.ToJsonString()}
    return None


@app.get("/api/cases/{case_id}")
async def read_case(case_id: str):
    case, run_id, state, handle = get_case(case_id)
    settings = app.state.settings
    receipt = None
    if state["stage"] == "awaiting_approval":
        try:
            receipt = await signal_receipt(handle, case_id, state["proposal_id"])
        except RPCError:
            # The last published proposal and the telecom ledger remain readable.
            pass
        latest = case_row(case_id)
        state = json.loads(latest["state"])
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            response = await client.get(f"{telecom_url(settings)}/cases/{case_id}/ledger")
            response.raise_for_status()
            observed = response.json()
    except httpx.HTTPError as error:
        raise HTTPException(503, "Telecom API ledger is unavailable.") from error
    ui = f"{settings['temporal_ui']}/namespaces/{quote(settings['namespace'], safe='')}/workflows"
    return {
        "case_id": case_id, "run_id": run_id, "request": case.submission.request,
        "mode": case.submission.mode, "model": case.model, "state": state, "receipt": receipt,
        "options": case.submission.model_dump(exclude={"token", "request", "mode", "scenario"}),
        "worker": identity("worker") is not None,
        "temporal_url": f"{ui}/{quote(case_id, safe='')}/{run_id}/history" if run_id else None,
        **observed,
    }


@app.post("/api/cases/{case_id}/decision")
async def emit_decision(case_id: str, decision: Decision):
    _, run_id, state, handle = get_case(case_id)
    if not run_id or decision.case_id != case_id or state.get("proposal_id") != decision.proposal_id:
        raise HTTPException(409, "This decision does not match the published proposal.")
    try:
        receipt = await signal_receipt(handle, case_id, decision.proposal_id)
        if receipt:
            return receipt
        if state["stage"] != "awaiting_approval":
            raise HTTPException(409, "This proposal is no longer awaiting a decision.")
        await handle.signal(BranchUpgrade.decide, decision, rpc_timeout=RPC_TIMEOUT)
        receipt = await signal_receipt(handle, case_id, decision.proposal_id)
    except RPCError as error:
        if error.status == RPCStatusCode.NOT_FOUND:
            raise HTTPException(409, "This execution is no longer accepting decisions.") from error
        raise HTTPException(503, "Temporal did not confirm the decision. Retry to check its receipt.") from error
    if receipt is None:
        raise HTTPException(503, "The decision was sent. Retry to check its Temporal receipt.")
    return receipt
