import asyncio
import signal
import sys
from pathlib import Path

import uvicorn
from agents import set_tracing_disabled
from temporalio.worker import Worker

from .activities import INVENTORY, publish_state, submit_change
from .config import config
from .provider import DemoProvider
from .temporal_client import connect
from .workflow import BranchUpgrade


async def run_worker(ready: Path, settings: dict):
    set_tracing_disabled(True)
    provider = DemoProvider(settings["mode"] == "live")
    client = await connect(settings, provider)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    async with Worker(
        client, task_queue=settings["queue"], workflows=[BranchUpgrade],
        activities=[*INVENTORY.values(), publish_state, submit_change],
    ):
        await asyncio.sleep(0)
        ready.touch()
        print(f"Worker ready on {settings['queue']} ({settings['mode']})", flush=True)
        await stop.wait()


def main():
    component, token = sys.argv[1:]
    settings = config()
    if component == "worker":
        asyncio.run(run_worker(Path(token), settings))
    else:
        module, port = {
            "web": ("web", settings["web_port"]), "telecom-api": ("telecom", settings["telecom_port"]),
        }[component]
        uvicorn.run(f"branch_agent.{module}:app", host="127.0.0.1", port=port, access_log=False)


if __name__ == "__main__":
    main()
