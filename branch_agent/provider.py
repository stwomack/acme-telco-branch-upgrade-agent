import json
import re
from decimal import Decimal

from agents import Model, ModelProvider, ModelResponse, Usage
from agents.models.openai_provider import OpenAIProvider
from openai import AsyncOpenAI
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText
from temporalio import activity
from temporalio.exceptions import ApplicationError

from .domain import Evidence, Intent, Lookup, Site, assess
from .store import case_row, db, stamp

SCRIPTED_MODEL = "telecom-scripted-rehearsal"
ALIASES = {Site.ST_LOUIS: r"\b(?:st\.?\s+louis|saint\s+louis|stl)\b", Site.TULSA: r"\btulsa\b"}
SPEED = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(g(?:iga)?b(?:it)?(?:ps|/s|its? per second)|m(?:ega)?b(?:it)?(?:ps|/s|its? per second)|gigs?)\b", re.I)


def interpret(request: str) -> Intent:
    sites = [site for site, pattern in ALIASES.items() if re.search(pattern, request, re.I)]
    target_candidates = set()
    for digits, unit in SPEED.findall(request):
        speed = Decimal(digits.replace(",", "")) * (1000 if unit.lower()[0] == "g" else 1)
        target_candidates.add(speed)
    target = next(iter(target_candidates)) if len(target_candidates) == 1 else None
    unmatched = request
    for pattern in ALIASES.values():
        unmatched = re.sub(pattern, "the supported site", unmatched, flags=re.I)
    extra_city = re.search(r"\b(?:Tulsa|Chicago|Dallas|Boston|Denver|Seattle|Houston|Austin|Kansas City|New York|Atlanta)\b", unmatched, re.I)
    if not sites or extra_city:
        reason = "Which supported customer site should I check? Enter St. Louis, Tulsa, or both."
    elif target is None or target <= 0 or target != target.to_integral_value():
        reason = "What target speed should I check? Enter a single positive speed in Mbps or Gbps."
    else:
        return Intent(sites=sites, target_mbps=int(target), clarification=None)
    return Intent(sites=sites, target_mbps=None, clarification=reason)


def item_text(item: dict) -> str:
    content = item["content"]
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content)


def output(text: str) -> ModelResponse:
    message = ResponseOutputMessage(
        id="scripted-message", role="assistant", status="completed", type="message",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )
    return ModelResponse(output=[message], usage=Usage(), response_id=None)


class ScriptedModel(Model):
    def __init__(self, scenario: str):
        self.scenario = scenario

    async def get_response(self, **kwargs):
        items = kwargs["input"]
        prompt = items if isinstance(items, str) else next(item_text(i) for i in items if i.get("role") == "user")
        info = activity.info()
        if not kwargs["tools"]:
            if self.scenario == "model_transient" and info.attempt == 1:
                raise ApplicationError("Injected temporary model failure.", type="TransientModelFailure")
            return output(interpret(prompt).model_dump_json())

        data = json.loads(prompt)
        sites = [Site(name) for name in data["sites"]]
        results = [i["output"] for i in items if i.get("type") == "function_call_output"]
        if results:
            evidence = {site: {} for site in sites}
            for result in results:
                if result.startswith("{"):
                    record = Evidence.model_validate_json(result)
                    evidence[record.site][record.lookup] = record
            eligible = sum(assess(site, data["target"], evidence[site])["outcome"] == "eligible" for site in sites)
            return output("upgrade" if eligible == len(sites) else "partial" if eligible else "hold")

        choices = [(site, tool.name) for site in sites for tool in kwargs["tools"]]
        if self.scenario == "repeat_tool":
            choices.append(choices[0])
        elif self.scenario == "invalid_tool":
            choices.append(("Seattle", Lookup.CURRENT))
        return ModelResponse(
            output=[
                ResponseFunctionToolCall(
                    type="function_call", name=name, arguments=json.dumps({"site": site}),
                    id=f"scripted-{i}", call_id=f"call-{i}", status="completed",
                )
                for i, (site, name) in enumerate(choices)
            ],
            usage=Usage(), response_id=None,
        )

    async def stream_response(self, **kwargs):
        raise RuntimeError("The branch agent uses non-streaming model calls.")


class RecordedModel(Model):
    def __init__(self, name: str, model: Model):
        self.name = name
        self.model = model

    async def get_response(self, **kwargs):
        info = activity.info()
        with db(write=True) as conn:
            event = conn.execute(
                """INSERT INTO model_attempts (case_id,activity_id,attempt,model,outcome,at)
                   VALUES (?,?,?,?,?,?)""",
                (info.workflow_id, info.activity_id, info.attempt, self.name, "started", stamp()),
            ).lastrowid
        outcome = "completed"
        try:
            return await self.model.get_response(**kwargs)
        except BaseException as error:
            outcome = type(error).__name__
            raise
        finally:
            with db(write=True) as conn:
                conn.execute("UPDATE model_attempts SET outcome=? WHERE id=?", (outcome, event))

    async def stream_response(self, **kwargs):
        return self.model.stream_response(**kwargs)


class DemoProvider(ModelProvider):
    def __init__(self, allow_openai: bool):
        self.live = OpenAIProvider(openai_client=AsyncOpenAI(max_retries=0, timeout=45)) if allow_openai else None

    def get_model(self, model_name):
        if model_name == SCRIPTED_MODEL:
            row = case_row(activity.info().workflow_id)
            scenario = json.loads(row["input"])["submission"]["scenario"]
            model = ScriptedModel(scenario)
        elif self.live is None:
            raise ApplicationError("Live OpenAI is unavailable in the rehearsal Worker.", non_retryable=True)
        else:
            model = self.live.get_model(model_name)
        return RecordedModel(model_name, model)
