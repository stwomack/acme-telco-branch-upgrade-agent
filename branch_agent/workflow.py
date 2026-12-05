import json
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from agents import Agent, RunConfig, Runner
    from temporalio.openai_agents.workflow import activity_as_tool

    from .activities import INVENTORY, publish_state, submit_change
    from .domain import CaseInput, Change, Decision, Evidence, Intent, Lookup, Order, Site, assess

LOOKUP_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=3), backoff_coefficient=2,
    maximum_interval=timedelta(seconds=10), maximum_attempts=6,
)
SHORT_RETRY = RetryPolicy(initial_interval=timedelta(seconds=1), maximum_attempts=4)
RUN_CONFIG = RunConfig(tracing_disabled=True)
PARSE_INSTRUCTIONS = """Interpret the operator's network upgrade request. Supported locations are
St. Louis and Tulsa. Convert Gbps to Mbps using 1 Gbps = 1000 Mbps. All sites must share a single
positive target in whole Mbps. Read city aliases in context, and do not assume unspecified
locations or a missing speed. If an unsupported city is requested, even alongside a supported
site, or the input is ambiguous, return a short specific clarification and do not proceed.
Otherwise return the named sites, target_mbps and null clarification."""
INVENTORY_INSTRUCTIONS = """Collect the subscribed speed, circuit and router limits for each exact
site in the JSON request. Call each of the three tools exactly once per site, preferably in
parallel. Never call a tool again if its result says the inventory is unavailable. Once you
have the results, give a one-line recommendation based on them. Use exactly one of these
values for the whole line: 'upgrade', 'partial', or 'hold'. Use 'upgrade' if every site needs
an upgrade and current speed and both limits verify eligibility, 'partial' if only some
are eligible, and 'hold' when none are eligible. Approval and submission are handled elsewhere."""
RECOMMENDATIONS = {
    "upgrade": "The requested branches qualify for an upgrade using their existing equipment.",
    "partial": "Only part of the request can proceed with the existing equipment.",
    "hold": "The requested upgrades cannot proceed. The branch checks explain the outcome.",
}


@workflow.defn
class BranchUpgrade:
    def __init__(self):
        self.case_id = ""
        self.proposal_id = None
        self.decision = None
        self.sequence = 0
        self.state = {}

    @workflow.signal
    def decide(self, decision: Decision):
        if (
            self.proposal_id is not None and self.decision is None
            and decision.case_id == self.case_id and decision.proposal_id == self.proposal_id
        ):
            self.decision = decision.action

    async def publish(self, stage: str, **updates):
        self.sequence += 1
        self.state = {**self.state, **updates, "stage": stage}
        await workflow.execute_activity(
            publish_state, args=[self.sequence, self.state],
            start_to_close_timeout=timedelta(seconds=5), schedule_to_close_timeout=timedelta(seconds=30),
            retry_policy=SHORT_RETRY,
        )

    def inventory_tools(self, sites: list[Site], evidence: dict, invalid: list):
        seen = set()

        def guard(tool, kind):
            invoke = tool.on_invoke_tool

            async def read(ctx, arguments):
                try:
                    site = Site(json.loads(arguments)["site"])
                except (TypeError, ValueError, KeyError, IndexError):
                    site = None
                if site not in sites or (site, kind) in seen:
                    invalid.append(kind)
                    return "Invalid or repeated inventory choice. Stop and report the error."
                seen.add((site, kind))
                try:
                    result = await invoke(ctx, json.dumps({"site": site}))
                    record = Evidence.model_validate_json(result)
                    if record.site != site or record.lookup != kind:
                        raise ValueError("Inventory result does not match the requested lookup.")
                except ActivityError:
                    record = Evidence(
                        site=site, lookup=kind, mbps=None,
                        error=f"{kind} failed after the inventory retry budget or was rejected.",
                    )
                evidence[site][kind] = record
                return record.model_dump_json()

            tool.on_invoke_tool = read
            return tool

        return [
            guard(activity_as_tool(
                fn, start_to_close_timeout=timedelta(seconds=5),
                schedule_to_close_timeout=timedelta(seconds=85), retry_policy=LOOKUP_RETRY,
                failure_error_function=None,
            ), kind)
            for kind, fn in INVENTORY.items()
        ]

    async def prepare(self, case: CaseInput):
        parser = Agent(name="Request interpretation", instructions=PARSE_INSTRUCTIONS, model=case.model, output_type=Intent)
        intent = (await Runner.run(parser, case.submission.request, max_turns=1, run_config=RUN_CONFIG)).final_output
        sites = list(dict.fromkeys(intent.sites))
        if intent.clarification or not sites or not intent.target_mbps or intent.target_mbps < 0:
            await self.publish(
                "clarification",
                reason=intent.clarification or "Enter a supported branch and a positive speed in Mbps or Gbps.",
            )
            return []
        target = intent.target_mbps
        await self.publish("checking", sites=sites, target=target)
        evidence = {site: {} for site in sites}
        invalid = []
        agent = Agent(
            name="Branch inventory", instructions=INVENTORY_INSTRUCTIONS, model=case.model,
            tools=self.inventory_tools(sites, evidence, invalid),
        )
        model_input = json.dumps({"sites": sites, "target": target})
        response = await Runner.run(agent, model_input, max_turns=8, run_config=RUN_CONFIG)
        if invalid:
            await self.publish("error", reason="The model chose an invalid or repeated inventory lookup.")
            return []
        if any(set(records) != set(Lookup) for records in evidence.values()):
            await self.publish("error", reason="The model did not complete all required inventory checks.")
            return []
        branches = [assess(site, target, evidence[site]) for site in sites]
        changes = [
            Change(site=row["site"], service_id=row["service_id"], old_mbps=row["current"], new_mbps=target)
            for row in branches if row["outcome"] == "eligible"
        ]
        summary = "upgrade" if len(changes) == len(sites) else "partial" if changes else "hold"
        recommendation = response.final_output.strip().lower()
        # Render only recommendations verified against the returned inventory.
        if recommendation == summary:
            summary = recommendation
        updates = {"branches": branches, "recommendation": RECOMMENDATIONS[summary]}
        if not changes:
            await self.publish("blocked", **updates)
        else:
            self.proposal_id = str(workflow.uuid4())
            await self.publish(
                "awaiting_approval", **updates, proposal_id=self.proposal_id,
                changes=[change.model_dump(mode="json") for change in changes],
            )
        return changes

    @workflow.run
    async def run(self, case: CaseInput) -> dict:
        self.case_id = case.case_id
        await self.publish("interpreting")
        try:
            changes = await self.prepare(case)
        except Exception as error:
            # Provider diagnostics are classified without copying keys, request URLs or model responses.
            pending = error
            error_types = []
            while pending is not None and len(error_types) < 12:
                error_types.extend([type(pending).__name__, str(getattr(pending, "type", ""))])
                pending = getattr(pending, "cause", None) or pending.__cause__
            description = "/".join(item for item in error_types if item)
            await self.publish("error", reason=f"Agent could not complete the request ({description}).")
            return self.state
        if not changes:
            return self.state

        await workflow.wait_condition(lambda: self.decision is not None)
        if self.decision == "reject":
            await self.publish("rejected", decision=self.decision, applied_decisions=1)
            return self.state
        await self.publish("submitting", decision=self.decision, applied_decisions=1)
        try:
            for change in changes:
                await workflow.execute_activity(
                    submit_change, Order(case_id=self.case_id, proposal_id=self.proposal_id, change=change),
                    start_to_close_timeout=timedelta(seconds=5), schedule_to_close_timeout=timedelta(seconds=45),
                    retry_policy=SHORT_RETRY,
                )
        except ActivityError:
            await self.publish("error", reason="Order submission could not be confirmed. Review the order service ledger.")
        else:
            await self.publish("completed")
        return self.state
