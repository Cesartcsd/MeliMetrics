from uuid import UUID

import httpx
import pytest

from melimetrics_pipeline.broker import EdgeTokenBroker
from melimetrics_pipeline.logging import JsonFormatter, sync_log_context
from melimetrics_pipeline.meli import MeliApiError, MeliClient

ACCOUNT = UUID("20000000-0000-0000-0000-000000000001")
AUTH_CANARY = "never-print-this-credential"


@pytest.fixture
def orders_log_context():
    handle = sync_log_context.set({"jobId": "test-job", "domain": "orders", "requestId": "test"})
    try:
        yield
    finally:
        sync_log_context.reset(handle)


@pytest.mark.parametrize("source", ["reused", "refreshed"])
async def test_broker_reports_credential_source(source, orders_log_context, caplog):
    result = {"credentialSource": source, "accessToken": AUTH_CANARY}
    caplog.set_level("INFO", logger="melimetrics.pipeline")
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=result)
    )) as client:
        broker = EdgeTokenBroker(client, "https://edge.local/oauth-token-broker", "test-key")
        assert await broker.lease(ACCOUNT, ACCOUNT) == AUTH_CANARY

    event = next(record for record in caplog.records if record.msg == "meli_sync_stage")
    assert event.event["stage"] == "credential"
    assert event.event["credentialSource"] == source
    assert event.event["jobId"] == "test-job"
    assert AUTH_CANARY not in JsonFormatter().format(event)


async def test_broker_reports_refresh_refusal(orders_log_context, caplog):
    result = {
        "code": "REFRESH_REQUIRED", "upstreamCode": "invalid_grant",
        "upstreamStatus": 400, "message": AUTH_CANARY,
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(401, json=result)
    )) as client:
        broker = EdgeTokenBroker(client, "https://edge.local/oauth-token-broker", "test-key")
        with pytest.raises(httpx.HTTPStatusError):
            await broker.lease(ACCOUNT, ACCOUNT)

    event = next(record for record in caplog.records if record.msg == "meli_sync_stage")
    assert event.event["errorCode"] == "REFRESH_REQUIRED"
    assert event.event["upstreamCode"] == "invalid_grant"
    assert event.event["upstreamStatus"] == 400
    assert AUTH_CANARY not in JsonFormatter().format(event)


@pytest.mark.parametrize("endpoint,stage", [
    ("/users/me", "identity"), ("/orders/search", "orders_search"),
])
async def test_403_identifies_the_rejected_endpoint(endpoint, stage, orders_log_context, caplog):
    result = {"code": "PA_UNAUTHORIZED_RESULT_FROM_POLICIES", "message": AUTH_CANARY}
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(403, json=result)
    )) as http_client:
        client = MeliClient(http_client, "https://meli.local")
        with pytest.raises(MeliApiError) as failure:
            await client.get_json(endpoint, token=AUTH_CANARY, params={"value": AUTH_CANARY})

    event = next(record for record in caplog.records if record.msg == "meli_sync_stage")
    assert event.event["stage"] == stage
    assert event.event["endpoint"] == endpoint
    assert event.event["httpStatus"] == 403
    assert failure.value.upstream_code == "PA_UNAUTHORIZED_RESULT_FROM_POLICIES"
    assert AUTH_CANARY not in JsonFormatter().format(event)
