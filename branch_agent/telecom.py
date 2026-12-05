import json

from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from .domain import CaseInput, Lookup, Order, Site
from .store import COLUMNS, case_row, db, encode, ledger, stamp

app = FastAPI(title="Fictional telecom API")
ActivityID = Annotated[str, Header(alias="X-Activity-ID")]
Attempt = Annotated[int, Header(alias="X-Temporal-Attempt", ge=1)]


def case_input(case_id: str) -> CaseInput:
    row = case_row(case_id)
    if row is None:
        raise HTTPException(404, "Unknown case")
    return CaseInput.model_validate_json(row["input"])


@app.get("/health")
def health():
    return {"component": "telecom-api"}


@app.get("/cases/{case_id}/ledger")
def read_ledger(case_id: str):
    case_input(case_id)
    return ledger(case_id)


@app.get("/cases/{case_id}/inventory/{site}/{lookup}")
def lookup_inventory(case_id: str, site: Site, lookup: Lookup, activity_id: ActivityID, attempt: Attempt):
    options = case_input(case_id).submission
    injected = (
        (site == Site.ST_LOUIS and lookup == Lookup.CURRENT and options.st_louis_fault)
        or (site == Site.TULSA and lookup == Lookup.ROUTER and options.tulsa_fault)
    )
    with db(write=True) as conn:
        requests = conn.execute(
            "SELECT count(*) FROM lookup_attempts WHERE case_id=? AND site=? AND lookup=?",
            (case_id, site, lookup),
        ).fetchone()[0]
        record = conn.execute("SELECT * FROM inventory WHERE site=?", (site,)).fetchone()
        mbps = record[COLUMNS[lookup]] if record else None
        if options.scenario == "lookup_exhausted" and lookup == Lookup.ROUTER:
            status = 503
        elif injected and requests < 4:
            status = 503
        elif (
            mbps is None or (options.scenario == "current_missing" and lookup == Lookup.CURRENT)
            or (options.scenario == "inventory_missing" and lookup == Lookup.CIRCUIT)
        ):
            status = 404
        else:
            status = 200
        result = {
            "site": site, "lookup": lookup, "mbps": mbps if status == 200 else None,
            "service_id": record["service_id"] if status == 200 and lookup == Lookup.CURRENT else None,
        }
        conn.execute(
            """INSERT INTO lookup_attempts
               (case_id,site,lookup,activity_id,attempt,http,at,mbps,service_id)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (case_id, site, lookup, activity_id, attempt, status, stamp(), result["mbps"], result["service_id"]),
        )
    return JSONResponse(result, status_code=status)


@app.post("/orders")
def submit_order(order: Order, activity_id: ActivityID, attempt: Attempt):
    case = case_input(order.case_id)
    body = order.model_dump(mode="json")
    key = f"{order.case_id}/{order.proposal_id}/{order.change.site}"
    at = stamp()
    with db(write=True) as conn:
        row = conn.execute("SELECT state FROM cases WHERE id=?", (order.case_id,)).fetchone()
        state = json.loads(row["state"])
        authorized = (
            state.get("decision") == "approve" and state.get("proposal_id") == order.proposal_id
            and body["change"] in state.get("changes", [])
        )
        existing = conn.execute("SELECT * FROM orders WHERE key=?", (key,)).fetchone()
        receipt_id = None
        if existing:
            if existing["body"] != encode(body):
                status, outcome, result = 409, "conflict", {"detail": "Order key contents differ"}
            else:
                result = json.loads(existing["receipt"])
                receipt_id = result["receipt_id"]
                status, outcome = 200, "existing receipt"
        elif not authorized:
            status, outcome, result = 409, "unauthorized", {"detail": "Order does not match an approved change"}
        else:
            receipt_id = f"ACME-DEMO-{uuid4().hex[:12].upper()}"
            receipt = {**body, "key": key, "receipt_id": receipt_id, "submitted_at": at}
            conn.execute(
                "INSERT INTO orders VALUES (?,?,?,?,?,?)",
                (key, order.case_id, order.change.site, order.proposal_id, encode(body), encode(receipt)),
            )
            if case.submission.lost_response:
                status, outcome, result = 503, "committed; response lost", {"detail": "Injected lost order response"}
            else:
                status, outcome, result = 201, "created", receipt
        conn.execute(
            """INSERT INTO order_attempts (case_id,site,key,activity_id,attempt,http,outcome,at,receipt_id)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (order.case_id, order.change.site, key, activity_id, attempt, status, outcome, at, receipt_id),
        )
    return JSONResponse(result, status_code=status)
