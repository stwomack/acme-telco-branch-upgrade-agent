# Acme Telco branch upgrade agent · five-minute presenter guide

With setup complete and your Temporal Service reachable, run `./scripts/start.sh --live` and open [the presenter screen](http://127.0.0.1:8000). For an offline run, use `./scripts/start.sh --rehearsal`. The screen shows the active mode. Leave **St. Louis current service speed** on and the other faults off.

| Time | Presenter action | What to show |
| --- | --- | --- |
| 0:00 | Say that the customer’s IT manager has requested 1 Gbps where existing equipment supports it. Send the prefilled request. | You are the Acme Telco service representative releasing a prepared order on the customer’s behalf. |
| 0:25 | Expand **St. Louis · Current service speed**. Keep the Worker running. | Four real HTTP 503s appear in the same Activity, followed by HTTP 200 on SDK attempt five. The retry gaps are about 3, 6, 10 and 10 seconds. |
| 1:10 | Wait for **Awaiting approval** and review the proposal. | Both sites subscribe at 50 Mbps. St. Louis qualifies for 1,000 Mbps and Tulsa’s 100 Mbps router holds it back. The proposal identifies service `ACME-BIZ-STL-001`. There are **0 orders**. |
| 2:00 | With the approval card on screen, run `./scripts/worker-crash.sh`. Wait for `worker down`. Click **Approve** and refresh. | **Approval received by Temporal** remains on the same case URL. Keep the Worker offline while showing **0 orders** and the Signal event number. |
| 3:00 | Run `./scripts/worker-start.sh`. | The same execution completes. Show the receipt, one St. Louis order and zero Tulsa orders. The case link opens Temporal history. The order is a submitted demo record and leaves the subscribed speed unchanged. |
| 4:00 | Click **New case**. Disable both lookup faults, enable **Lost order response**, and send the prefilled request. Approve with the Worker online. | Expand **2 submission attempts**. The first committed and returned 503. The second returned 200 with the original receipt and the same key. Show one persisted St. Louis order. |

Advance when the case reaches the visible state. You can pause indefinitely at approval or leave the Worker offline after Temporal receives the decision. **Demo controls** displays the crash or restart command at the relevant step.

If asked for another example, open a fresh case for **Tulsa only at 100 Mbps** or **St. Louis at 50 Mbps**. Tulsa qualifies at its exact router limit. St. Louis is already subscribed at the requested speed.
