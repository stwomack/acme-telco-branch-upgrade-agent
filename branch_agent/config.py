import json
import os
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
DOTENV = dotenv_values(ROOT / ".env")
for name, value in DOTENV.items():
    if name != "OPENAI_API_KEY" and value is not None:
        os.environ.setdefault(name, value)
DATA = Path(os.getenv("APP_DATA_DIR", str(ROOT / ".data"))).expanduser().resolve()
CONFIG_PATH = DATA / "runtime.json"


def requested_config(mode: str) -> dict:
    temporal_address = os.getenv("TEMPORAL_ADDRESS") or "localhost:7233"
    namespace = os.getenv("TEMPORAL_NAMESPACE") or "default"
    return {
        "mode": mode,
        "address": temporal_address,
        "namespace": namespace,
        "temporal_ui": (os.getenv("TEMPORAL_UI_URL") or "http://localhost:8233").rstrip("/"),
        "queue": os.getenv("TASK_QUEUE") or "telecom-branch-upgrade-agent",
        "prefix": os.getenv("WORKFLOW_ID_PREFIX") or "branch-upgrade",
        "web_port": int(os.getenv("WEB_PORT") or 8000),
        "telecom_port": int(os.getenv("TELECOM_PORT") or 8001),
        "model": os.getenv("OPENAI_MODEL") or "gpt-4.1-mini",
        "test_mode": os.getenv("APP_TEST_MODE") == "1",
    }


def config() -> dict:
    return json.loads(CONFIG_PATH.read_text())


def telecom_url(settings: dict) -> str:
    return f"http://127.0.0.1:{settings['telecom_port']}"


def openai_key() -> str:
    return (os.environ.get("OPENAI_API_KEY", DOTENV.get("OPENAI_API_KEY") or "")).strip()
