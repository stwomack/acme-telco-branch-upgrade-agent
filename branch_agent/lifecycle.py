import argparse
import asyncio
import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import psutil

from .config import CONFIG_PATH, DATA, ROOT, config, openai_key, requested_config, telecom_url
from .store import active_cases, db, initialize
from .temporal_client import connect

COMPONENTS = ("telecom-api", "worker", "web")


def pidfile(component):
    return DATA / f"{component}.pid.json"


def identity(component):
    try:
        record = json.loads(pidfile(component).read_text())
        process = psutil.Process(record["pid"])
        if process.status() == psutil.STATUS_ZOMBIE or process.create_time() != record["started"]:
            return None
        try:
            command = process.cmdline()
        except psutil.AccessDenied:
            # macOS may deny argv access while a process is exiting.
            if process.status() in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD):
                return None
            raise
        expected = ["-m", "branch_agent.process", component, record["token"]]
        if command[1:] != expected:
            return None
        return process
    except (FileNotFoundError, KeyError, TypeError, ValueError, psutil.NoSuchProcess, psutil.ZombieProcess):
        return None
    except psutil.AccessDenied as error:
        raise RuntimeError(f"Cannot verify {component} process identity (PID {record['pid']}).") from error


def atomic_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value) + "\n")
    temp.replace(path)


@contextmanager
def lock():
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "lifecycle.lock").open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def health_url(component, settings):
    if component == "telecom-api":
        return telecom_url(settings) + "/health"
    return f"http://127.0.0.1:{settings['web_port']}/health"


def process_ready(component, token, settings):
    if component == "worker":
        return Path(token).exists()
    try:
        with httpx.Client(timeout=0.65, trust_env=False) as client:
            response = client.get(health_url(component, settings))
            return response.status_code == 200 and response.json()["component"] == component
    except (httpx.HTTPError, ValueError, KeyError):
        return False


def check_port(component, settings):
    if component == "worker":
        return
    port = settings["web_port" if component == "web" else "telecom_port"]
    with socket.socket() as probe:
        try:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
        except OSError as error:
            raise RuntimeError(f"{component} port 127.0.0.1:{port} is unavailable: {error}") from error


def start_component(component, settings):
    if identity(component):
        print(f"{component} already running")
        return False
    pidfile(component).unlink(missing_ok=True)
    check_port(component, settings)
    token = str(DATA / f"{component}.{uuid4().hex}.ready")
    log_path = DATA / f"{component}.log"
    env = os.environ.copy()
    if settings["mode"] == "live" and component == "worker":
        env["OPENAI_API_KEY"] = openai_key()
    else:
        env.pop("OPENAI_API_KEY", None)
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "branch_agent.process", component, token],
            cwd=ROOT, start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
        )
    try:
        started = psutil.Process(process.pid).create_time()
        atomic_json(pidfile(component), {"pid": process.pid, "started": started, "token": token})
        until = time.monotonic() + 18
        while time.monotonic() < until and process.poll() is None:
            if process_ready(component, token, settings) and identity(component):
                print(f"{component} ready (PID {process.pid})")
                return True
            time.sleep(0.15)
        raise RuntimeError(f"{component} did not become ready. See {log_path}")
    except BaseException:
        # Popen owns this child even if it exited before the PID record could be written.
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        pidfile(component).unlink(missing_ok=True)
        Path(token).unlink(missing_ok=True)
        raise


def stop_component(component, crash=False):
    process = identity(component)
    if process is None:
        pidfile(component).unlink(missing_ok=True)
        print(f"{component} already down")
        return
    record = json.loads(pidfile(component).read_text())
    try:
        process.send_signal(signal.SIGKILL if crash else signal.SIGTERM)
    except psutil.NoSuchProcess:
        pass
    try:
        process.wait(timeout=12)
    except psutil.TimeoutExpired as error:
        raise RuntimeError(f"{component} is still running (PID {process.pid})") from error
    except psutil.NoSuchProcess:
        pass
    Path(record["token"]).unlink(missing_ok=True)
    pidfile(component).unlink(missing_ok=True)
    print(f"{component} down")


def urls(settings):
    print(f"App http://127.0.0.1:{settings['web_port']}")
    print(f"Telecom API {telecom_url(settings)}")
    print(f"Temporal UI {settings['temporal_ui']}")


def check_worker_credentials(settings):
    if settings["mode"] != "live":
        return
    model = settings["model"]
    if not re.fullmatch(r"[A-Za-z0-9._:-]+", model) or model == "telecom-scripted-rehearsal":
        raise RuntimeError("Set OPENAI_MODEL to a valid OpenAI model identifier.")
    if not identity("worker") and openai_key() in {"", "your-openai-api-key", "replace-me"}:
        raise RuntimeError("Live OpenAI requires OPENAI_API_KEY in the environment or project .env.")


def start_all(mode):
    settings = requested_config(mode)
    if any(identity(name) for name in COMPONENTS) and config() != settings:
        running_mode = config()["mode"]
        raise RuntimeError(f"Runtime configuration mismatch (running {running_mode}, requested {mode}). Stop the app first.")
    check_worker_credentials(settings)
    asyncio.run(connect(settings))
    initialize()
    if not any(identity(name) for name in COMPONENTS):
        if CONFIG_PATH.exists():
            previous = config()
            for row in active_cases():
                immutable = ("address", "namespace", "queue")
                if any(previous[name] != settings[name] for name in immutable):
                    raise RuntimeError(f"Temporal configuration is tied to open case {row['id']}.")
                if previous["mode"] == "live" and settings["mode"] == "rehearsal":
                    with db() as conn:
                        case = conn.execute("SELECT input FROM cases WHERE id=?", (row["id"],)).fetchone()
                    if json.loads(case["input"])["submission"]["mode"] == "live":
                        raise RuntimeError(f"Open live case {row['id']} requires starting in live mode.")
        atomic_json(CONFIG_PATH, settings)
    started = []
    try:
        for component in COMPONENTS:
            if start_component(component, settings):
                started.append(component)
    except BaseException:
        for component in reversed(started):
            stop_component(component)
        raise
    urls(settings)


async def verify_reset(settings):
    from datetime import timedelta

    from temporalio.client import WorkflowExecutionStatus
    from temporalio.service import RPCError, RPCStatusCode

    client = await connect(settings)
    with db() as conn:
        records = list(conn.execute("SELECT id, run_id FROM cases"))
    for row in records:
        try:
            result = await client.get_workflow_handle(row["id"], run_id=row["run_id"]).describe(
                rpc_timeout=timedelta(seconds=4)
            )
        except RPCError as error:
            if error.status == RPCStatusCode.NOT_FOUND and row["run_id"] is None:
                continue
            raise RuntimeError(f"Cannot verify Temporal state for {row['id']}.") from error
        if result.status == WorkflowExecutionStatus.RUNNING:
            raise RuntimeError(f"Reset refused while case {row['id']} is open.")


def reset():
    if any(identity(name) for name in COMPONENTS):
        raise RuntimeError("Stop all demo processes before resetting this demo's data.")
    if CONFIG_PATH.exists():
        initialize()
        asyncio.run(verify_reset(config()))
    elif (DATA / "demo.sqlite3").exists():
        raise RuntimeError("Cannot verify the Temporal environment for this demo database.")
    else:
        asyncio.run(connect(requested_config("live")))
        initialize()
    with db(write=True) as conn:
        for table in ("cases", "lookup_attempts", "orders", "order_attempts", "model_attempts", "inventory"):
            conn.execute(f"DELETE FROM {table}")
        from .store import FIXTURES
        conn.executemany("INSERT INTO inventory VALUES (?, ?, ?, ?, ?)", FIXTURES)
    print("Demo business data reset and fixtures reseeded. Temporal history retained.")


def status():
    settings = config() if CONFIG_PATH.exists() else requested_config("live")
    for name in COMPONENTS:
        process = identity(name)
        print(f"{name} {'running (PID ' + str(process.pid) + ')' if process else 'down'}")
    print(f"Mode {settings['mode']}")
    urls(settings)
    if (DATA / "demo.sqlite3").exists():
        print("Active cases " + (", ".join(row["id"] for row in active_cases()) or "none"))
    asyncio.run(connect(settings))
    print(f"Temporal reachable at {settings['address']} ({settings['namespace']})")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "status", "reset", "start-component", "stop-component", "crash"])
    parser.add_argument("component", nargs="?", choices=COMPONENTS)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--rehearsal", action="store_true")
    modes.add_argument("--live", action="store_true")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    if args.action == "reset" and not args.yes:
        print("Reset clears this demo's local cases, attempts and orders and reseeds inventory. Run with --yes to proceed.")
        return
    try:
        with lock():
            if args.action == "start":
                start_all("rehearsal" if args.rehearsal else "live")
            elif args.action == "stop":
                for name in reversed(COMPONENTS):
                    stop_component(name)
            elif args.action == "status":
                status()
            elif args.action == "reset":
                reset()
            elif args.action == "start-component":
                settings = config() if CONFIG_PATH.exists() else requested_config("live")
                if args.component == "worker":
                    check_worker_credentials(settings)
                if args.component in ("worker", "web"):
                    asyncio.run(connect(settings))
                initialize()
                if not CONFIG_PATH.exists():
                    atomic_json(CONFIG_PATH, settings)
                start_component(args.component, settings)
            elif args.action == "stop-component":
                stop_component(args.component)
            else:
                stop_component("worker", crash=True)
                print("Restart with ./scripts/worker-start.sh")
    except (RuntimeError, OSError, ValueError, psutil.Error) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
