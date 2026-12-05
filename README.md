# Acme Telco branch upgrade agent

A local demo for an Acme Telco service representative. The operator enters a customer’s request, reviews evidence from the two fictional customer sites, and releases an eligible change for submission. The telecom API records a demo order and leaves the subscribed speed unchanged.

## Start the demo

Requires Python 3.12, `uv`, and a running Temporal Service with access to its Namespace. Setup installs the locked Python dependencies and downloads Playwright Chromium and its test binaries. Setup needs external network access. On Linux, Chromium also needs the usual Playwright system libraries. Verification was performed on macOS arm64 with Python 3.12.11. Linux, Intel macOS and other browsers remain untested.

```sh
./scripts/setup.sh
./scripts/start.sh --rehearsal
```

Open [Branch upgrade agent](http://127.0.0.1:8000) and follow the [five-minute presenter guide](PRESENTER.md). The default [Temporal Web UI](http://localhost:8233) is linked from each case. The presenter manages the Temporal Service, its persistence and its Namespace. The app checks connectivity and the Namespace before starting.

For live mode, set `OPENAI_API_KEY` in the Worker environment or make a private `.env` from [`.env.example`](.env.example). Start the live runtime with the following commands.

```sh
./scripts/stop.sh
./scripts/start.sh --live
```

`./scripts/start.sh` also defaults to Live OpenAI. The default model is `gpt-4.1-mini`. Set `OPENAI_MODEL` to override it with a tool-capable OpenAI model. The Workflow input records the model name at submission, so an open case keeps its original model. The **Demo controls** drawer can select **Scripted rehearsal** for an individual case in a live runtime. An app started in rehearsal mode serves only rehearsal cases and makes zero OpenAI requests. A live model error appears as a case error.

| Environment setting | Default |
| --- | --- |
| `TEMPORAL_ADDRESS` | `localhost:7233` |
| `TEMPORAL_NAMESPACE` | `default` |
| `TEMPORAL_UI_URL` | `http://localhost:8233` |
| `WEB_PORT` | `8000` |
| `TELECOM_PORT` | `8001` |
| `APP_DATA_DIR` | Project-local `.data/` |
| `TASK_QUEUE` | `telecom-branch-upgrade-agent` |
| `WORKFLOW_ID_PREFIX` | `branch-upgrade` |

The web app and telecom API bind to `127.0.0.1`. Use separate data directories, ports, queues and ID prefixes for simultaneous app instances. Pin the same Temporal address, Namespace and task queue for the life of an open case. The app uses the saved runtime configuration when restarting one component. The Worker reads its API key again at startup. Scripts resolve paths from their own location, so they also work from another directory.

## Operate and test

| Command | Effect |
| --- | --- |
| `./scripts/status.sh` | Report process identities, configured mode, URLs, active case IDs and Temporal connectivity. |
| `./scripts/web-start.sh` / `./scripts/web-stop.sh` | Manage the presenter web app. |
| `./scripts/telecom-api-start.sh` / `./scripts/telecom-api-stop.sh` | Manage the telecom API. |
| `./scripts/worker-start.sh` / `./scripts/worker-stop.sh` | Manage the agent Worker. |
| `./scripts/worker-crash.sh` | At **Awaiting approval**, kill the verified Worker PID with SIGKILL and wait for it to exit. |
| `./scripts/stop.sh` | Stop all three local components gracefully. |
| `./scripts/reset.sh --yes` | With the app stopped and no open cases, clear this app’s SQLite business data and reseed inventory. Temporal retains its history. |
| `./scripts/test.sh` | Run unit and scripted browser, integration and recovery tests. |
| `./scripts/test.sh --live` | Also run both live prompts through OpenAI. |

Each process writes a log in the app data directory. Starts check process ownership, endpoint availability and readiness. A repeated start preserves existing cases. The approval prompt can wait indefinitely. A stopped app can resume from the same case URL when restarted against the same Temporal Service and data directory.

Each integration test invocation allocates its own ports, SQLite data, task queue and Workflow ID prefix. Its cleanup stops its own app processes. Set `VERIFY_ARTIFACTS` to an output directory to capture screenshots and JSON Lines evidence. For direct browser comparisons, set `CANONICAL_REFERENCE_DIR` to a directory containing `index.html`, `app.js` and `temporal-logo.png` from the pinned frontend’s `web/` directory. Without that directory, the tests check the telecom UI’s dimensions, colors and responsive behavior against the specified contract. [Pinned canonical frontend](https://github.com/temporal-sa/canonical-ai-demo/tree/5c81ec37c96767a885901d7a08bc3467b485fadb/web)

## How it works

- The web app reserves a case using the browser’s submission token, starts one Temporal Workflow, and serves a stable case URL. SQLite holds the last versioned projection. Temporal history supplies the receipt for a matching Signal, even with the Worker down. The Workflow applies the first valid decision for its proposal.
- The Worker calls `Runner.run` inside the Workflow. The official `OpenAIAgentsPlugin` runs model calls as Activities. The rehearsal provider substitutes deterministic model responses at that boundary and consumes the same tool results. Each read-only inventory tool wraps its own HTTP Activity with `activity_as_tool`.
- Eligibility code checks the returned subscription and capacity records. Inventory retries are scheduled by Temporal with six total attempts, a 3-second initial delay, a coefficient of 2 and a 10-second cap. The browser reads HTTP attempt logs through the telecom API.
- The order endpoint requires the exact change approved by the representative. SQLite commits a single order for each case, site and proposal key. In the lost-response scenario the commit precedes the first HTTP 503. The repeat returns the original receipt. Submitted orders never update the subscription fixture.

Versioned references for the implementation and verification. [Temporal Python 1.37.0](https://pypi.org/project/temporalio/1.37.0/) · [Temporal OpenAI Agents integration 2.0.0](https://pypi.org/project/temporalio-openai-agents/2.0.0/) · [OpenAI Agents 0.24.0](https://pypi.org/project/openai-agents/0.24.0/) · [Integration guide](https://docs.temporal.io/develop/python/integrations/openai-agents) · [Signals](https://docs.temporal.io/develop/python/workflows/message-passing) · [Activity timeouts](https://docs.temporal.io/develop/python/activities/timeouts) · [Retry policies](https://docs.temporal.io/encyclopedia/retry-policies) · [CLI health command](https://docs.temporal.io/cli/command-reference/operator)

See the [verification report](VERIFICATION.md) for results, receipt IDs, commands and screenshots.
