import asyncio
from datetime import timedelta

from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import Client
from temporalio.common import RetryPolicy
from temporalio.openai_agents import ModelActivityParameters, OpenAIAgentsPlugin


async def connect(settings: dict, provider=None) -> Client:
    plugin = OpenAIAgentsPlugin(
        model_provider=provider, add_temporal_spans=False,
        model_params=ModelActivityParameters(
            start_to_close_timeout=timedelta(seconds=52), heartbeat_timeout=timedelta(seconds=12),
            schedule_to_close_timeout=timedelta(seconds=160),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=3),
        ),
    )
    try:
        async with asyncio.timeout(5):
            client = await Client.connect(settings["address"], namespace=settings["namespace"], plugins=[plugin])
            await client.workflow_service.describe_namespace(
                DescribeNamespaceRequest(namespace=settings["namespace"]), timeout=timedelta(seconds=3),
            )
    except Exception as error:
        raise RuntimeError(
            f"Temporal unavailable at {settings['address']} (namespace {settings['namespace']}): {error}"
        ) from error
    return client
