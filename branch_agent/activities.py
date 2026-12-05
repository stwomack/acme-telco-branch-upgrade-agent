from urllib.parse import quote

import httpx
from temporalio import activity
from temporalio.exceptions import ApplicationError

from .config import config, telecom_url
from .domain import Evidence, Lookup, Order, Site
from .store import db, encode


async def call(method: str, path: str, **kwargs) -> httpx.Response:
    info = activity.info()
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            response = await client.request(
                method, telecom_url(config()) + path,
                headers={"X-Activity-ID": info.activity_id, "X-Temporal-Attempt": str(info.attempt)},
                **kwargs,
            )
    except httpx.TransportError as error:
        raise ApplicationError("Telecom API could not be reached.", type="TelecomTransport") from error
    if response.status_code >= 500:
        raise ApplicationError(
            f"Telecom API returned HTTP {response.status_code}.", type="TelecomServiceUnavailable"
        )
    return response


async def read(site: Site, lookup: Lookup) -> str:
    case_id = activity.info().workflow_id
    response = await call("GET", f"/cases/{case_id}/inventory/{quote(site, safe='')}/{lookup}")
    if response.status_code == 404:
        return Evidence(site=site, lookup=lookup, mbps=None, error="Inventory record unavailable (HTTP 404).").model_dump_json()
    if response.status_code != 200:
        raise ApplicationError("Inventory request was rejected.", type="InventoryInputError", non_retryable=True)
    return Evidence.model_validate(response.json()).model_dump_json()


@activity.defn
async def get_current_service_speed(site: Site) -> str:
    """Read the subscribed speed and existing service identifier for the given site."""
    return await read(site, Lookup.CURRENT)


@activity.defn
async def get_circuit_capacity(site: Site) -> str:
    """Read the carrier circuit capacity in Mbps for the given site."""
    return await read(site, Lookup.CIRCUIT)


@activity.defn
async def get_router_capacity(site: Site) -> str:
    """Read the installed router capacity in Mbps for the given site."""
    return await read(site, Lookup.ROUTER)


INVENTORY = {
    Lookup.CURRENT: get_current_service_speed,
    Lookup.CIRCUIT: get_circuit_capacity,
    Lookup.ROUTER: get_router_capacity,
}


@activity.defn
async def publish_state(seq: int, projection: dict) -> None:
    info = activity.info()
    with db(write=True) as conn:
        conn.execute(
            """UPDATE cases SET state=?, seq=?, run_id=?
               WHERE id=? AND seq<? AND (run_id IS NULL OR run_id=?)""",
            (encode(projection), seq, info.workflow_run_id, info.workflow_id, seq, info.workflow_run_id),
        )


@activity.defn
async def submit_change(order: Order) -> dict:
    response = await call("POST", "/orders", json=order.model_dump(mode="json"))
    if response.status_code not in (200, 201):
        raise ApplicationError("The order service rejected the change.", type="OrderRejected", non_retryable=True)
    return response.json()
