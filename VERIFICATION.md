# Acme Telco verification report

December 5, 2026 · macOS 26.7.1 arm64 · CPython 3.12.11 · uv 0.7.17 · Playwright 1.65.3 with Chromium 159.0.8154.6. The app connected to the presenter-managed Temporal Service at `localhost:7233` in `default`. Temporal CLI 1.10.0 reported **SERVING** and Temporal Web UI returned HTTP 200 at `http://localhost:8233`.

The Acme Telco suite passed all **22 tests**, covering **A1–A13**, in **202.60 seconds**. The featured browser path took **47.93 seconds** from starting rehearsal to verifying the order receipt, advancing on visible states without the presenter’s speaking pauses. Startup for that run took **3.79 seconds**, warm startup after stopping all three components took **3.40 seconds**, and restarting only the Worker took **1.76 seconds**. Linux, Intel macOS, other browsers and other live models remain untested.

| ID | Status | Observed evidence |
| --- | --- | --- |
| A1 | Pass | Both branches showed 50 Mbps subscribed and 1,000 Mbps requested. St. Louis circuit and router limits were 1,000 and 2,000 Mbps. Tulsa’s were 1,000 and 100 Mbps. The sole proposal was St. Louis service `ACME-BIZ-STL-001` at 50 → 1,000 Mbps. SQLite held zero orders. |
| A2 | Pass | At the visible approval card, SIGKILL stopped the Worker. Temporal recorded the approval at event **77**. The same refreshed URL showed the Signal receipt while SQL and downstream evidence showed zero orders and zero submissions. After restart the Workflow and Run IDs were unchanged. One decision was applied and the three completed model invocations and ten lookup attempts remained unchanged. SQLite held one St. Louis order and zero Tulsa orders. |
| A3 | Pass | A fresh case with lookup faults off and the Worker online recorded attempt 1 as HTTP 503 after commit and attempt 2 as HTTP 200 with the existing receipt. Both shared an Activity ID, order key and receipt. SQLite held one St. Louis order and zero Tulsa orders. The happy path in A2 had one submission with HTTP 201. |
| A4 | Pass | Double-clicks produced one submission and one approval send. Replaying the submit token concurrently found the same case. Temporal also received a stale-proposal Signal, a duplicate approve and a later reject. The first valid decision was applied once and one order was recorded. |
| A5 | Pass | Rejection produced zero orders. Tulsa at 1 Gbps was held by its 100 Mbps router. St. Louis at 2 Gbps was held by its 1,000 Mbps circuit. Both hold cases finished without approval controls or orders. |
| A6 | Pass | Tulsa alone qualified at its 100 Mbps router limit, used only Tulsa’s three tools and submitted one Tulsa order. Missing speed, unsupported site and missing site produced clarification before any lookup. Editing and resubmitting worked. A missing circuit record returned one HTTP 404 and blocked the upgrade. |
| A7 | Pass | The transient model failure recovered on SDK attempt two for the same Activity. An unavailable router exhausted all six HTTP 503 attempts and showed an operator-visible reason with zero orders. Invalid and repeated tool choices stopped with an error and zero orders. |
| A8 | Pass | All three components stopped while a proposal waited. Temporal remained reachable, and the same execution accepted approval after warm startup. Individual and repeated component commands, stale PIDs, runtime-mode mismatch, scoped reset, retained history, and rollback after an occupied web port passed. Startup on an unused Temporal port named that address and launched no process. The isolation exercise preserved a presenter case in a different local runtime. |
| A9 | Pass | Two real OpenAI browser cases used `gpt-4.1-mini` and registered tools. The featured case submitted only St. Louis at 1,000 Mbps. The Tulsa-only paraphrase submitted Tulsa at 100 Mbps. Activity history, concrete tool data and both receipts are recorded below. |
| A10 | Pass | Rehearsed the featured path in Chromium with empty app data. Followed the browser cues, used the presenter crash and restart scripts, refreshed offline after approving, reached the receipt, and used **New case**. The suite then exercised the separate lost-response case. |
| A11 | Pass | St. Louis at 50 Mbps was already subscribed, 25 Mbps was a downgrade, and an unavailable current-speed record yielded unknown eligibility. All three had zero orders and no approval prompt. |
| A12 | Pass | With both faults enabled, St. Louis current speed and Tulsa router each returned 503, 503, 503, 503, then 200 on SDK attempts 1–5 for the same respective Activity. A concurrent independent case started with fresh counters. All six fault-off requests succeeded on attempt one. All three cases used three model calls each. |
| A13 | Pass | Compared actual Chromium captures against the pinned canonical assets at 1440 × 1060 and 390 × 844. Both used the same background, purple accent, 760 px chat and composer limits, and 430 px desktop drawer. The 300 px sidebar hid at the narrow width. Opening prompt, messages, retries, branch evidence, approval and receipt remained accessible. The narrow page and transcript had no horizontal scrolling. |

## Feature traces

**Inventory retries.** The featured St. Louis service lookup used a single Temporal Activity for all five HTTP attempts. The measured retry gaps were **3.015 s, 6.015 s, 10.021 s and 10.021 s**. The final response reported **50 Mbps**.

**Worker recovery and sample receipt.** Workflow `branch-test-7e5dbc4a9db3-0c9f0899a028941e5ecd2179` and Run `01a2480a-14ae-712c-b595-81600bf77521` issued **`ACME-DEMO-29AAD2E9D02D`** at `2026-12-05T21:09:52.557+00:00`. The order recorded St. Louis service `ACME-BIZ-STL-001`, 50 → 1,000 Mbps. The rehearsal app was at `http://127.0.0.1:60931`. [Temporal execution history](http://localhost:8233/namespaces/default/workflows/branch-test-7e5dbc4a9db3-0c9f0899a028941e5ecd2179/01a2480a-14ae-712c-b595-81600bf77521/history)

**Lost order response.** Workflow `branch-test-1983367a2a14-830dc50ab0939a35e9eef112`, Run `01a2480a-d492-77ef-877d-a6440f21934e`, used Activity `14`. Both ledger entries referenced receipt `ACME-DEMO-55BC1EDDEE9C`. The ledger recorded one order under key `branch-test-1983367a2a14-830dc50ab0939a35e9eef112/e83b6b21-d3d6-44ec-9c1b-63fef4e3160a/St. Louis`.

## Live OpenAI

The Worker sent model ID `gpt-4.1-mini` through `OpenAIAgentsPlugin` with Temporal Python **1.37.0**, Temporal OpenAI Agents integration **2.0.0**, OpenAI Agents SDK **0.24.0** and OpenAI Python **3.65.0**. Each run contained three completed `invoke_model_activity` calls and registered inventory Activities `get_current_service_speed`, `get_circuit_capacity` and `get_router_capacity`. All live inventory attempts returned HTTP 200. [Model documentation](https://developers.openai.com/api/docs/models/gpt-4.1-mini) · [Official integration guide](https://docs.temporal.io/develop/python/integrations/openai-agents)

| Live prompt | Workflow ID | Run ID | Inventory and result |
| --- | --- | --- | --- |
| Featured St. Louis and Tulsa | `branch-test-a1aeb6bf5acc-47c8d51410f80459b8d63cf7` | `01a2480c-6369-7733-9cb6-a4305d2bae7a` | St. Louis returned 50 / 1,000 / 2,000 Mbps for subscribed / circuit / router. Tulsa returned 50 / 1,000 / 100 Mbps. St. Louis alone qualified. Receipt `ACME-DEMO-41ACD2552809`. |
| “Could we bring just the Tulsa office up to one hundred megabits per second with the hardware it already has?” | `branch-test-a1aeb6bf5acc-4345159def7c44c4cc4f1af3` | `01a2480c-7b7e-77bc-b0da-6ff31b4f3692` | Tulsa returned 50 / 1,000 / 100 Mbps. The requested 100 Mbps qualified at the router limit. Receipt `ACME-DEMO-68823FE96455`. |

## Screenshots and commands

| State | Desktop | Mobile |
| --- | --- | --- |
| Canonical reference | [Opening](verification/canonical-desktop.png) | [Opening](verification/canonical-mobile.png) |
| Telecom opening | [Prefilled prompt](verification/desktop-opening.png) | [Prefilled prompt](verification/mobile-opening.png) |
| Lookup attempts | [St. Louis retries](verification/desktop-retries.png) | [St. Louis retries](verification/mobile-retries.png) |
| Proposal | [Evidence and approval](verification/desktop-approval.png) | [Evidence and approval](verification/mobile-approval.png) |
| Demo controls | [Controls drawer](verification/desktop-controls.png) | [Controls drawer](verification/mobile-controls.png) |
| Worker recovery | [Offline Signal receipt](verification/desktop-offline.png) · [Order receipt](verification/desktop-receipt.png) | |

At narrow width the presenter scrolls between the retry log, branch evidence and approval. The canonical comparison served the pinned reference assets locally with an empty config. The Acme Telco browser tests used the running app and captured its opening, inventory, approval and receipt states.

The rebrand verification used these commands.

```sh
UV_CACHE_DIR=/tmp/telecom-uv-cache uv lock --offline --check
VERIFY_ARTIFACTS="$evidence" CANONICAL_REFERENCE_DIR="$reference" ./scripts/test.sh --live -s
./scripts/stop.sh
./scripts/start.sh --live
./scripts/status.sh
```

The test evidence records lifecycle commands, exit codes, timings, history identifiers, retry series and receipt contents. The run produced one upstream OpenTelemetry deprecation warning. [Machine-readable verification evidence](verification/evidence.jsonl)
