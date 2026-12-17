import httpx
import pytest

from shortlist import monid

KEY = "monid_live_test_key_123"


def client(handler):
    return monid.MonidClient(KEY, transport=httpx.MockTransport(handler), poll_every=0, max_wait=5)


def test_allowlist_refuses_other_endpoints():
    with pytest.raises(monid.NotAllowed):
        monid.check_allowed("sft", "/paid/people/enrich")
    monid.check_allowed(*monid.LINKEDIN_ENRICH)


@pytest.mark.anyio
async def test_disallowed_endpoint_makes_no_request():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={})

    async with client(handler) as c:
        with pytest.raises(monid.NotAllowed):
            await c.run("sft", "/paid/anything", {})
    assert calls == []


def test_rejects_non_monid_key():
    with pytest.raises(monid.MonidError):
        monid.MonidClient("sk-something")


@pytest.mark.parametrize(
    ("http_status", "outcome"),
    [(200, monid.Outcome.OK), (404, monid.Outcome.NOT_FOUND), (429, monid.Outcome.RATE_LIMITED), (500, monid.Outcome.FAILED), (403, monid.Outcome.FAILED)],
)
def test_completed_is_judged_by_provider_status(http_status, outcome):
    data = {"runId": "r1", "status": "COMPLETED", "providerResponse": {"httpStatus": http_status}, "output": {"people": []}}
    assert monid._parse_run(data).outcome is outcome


def test_failed_run_is_failed():
    assert monid._parse_run({"status": "FAILED"}).outcome is monid.Outcome.FAILED


@pytest.mark.anyio
async def test_polls_after_202_and_sends_key_only_in_header():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/v1/run":
            return httpx.Response(202, json={"runId": "abc", "status": "RUNNING"})
        if len([r for r in seen if r.url.path == "/v1/runs/abc"]) < 2:
            return httpx.Response(200, json={"runId": "abc", "status": "RUNNING"})
        return httpx.Response(200, json={"runId": "abc", "status": "COMPLETED", "providerResponse": {"httpStatus": 200}, "output": {"ok": 1}})

    async with client(handler) as c:
        result = await c.run(*monid.LINKEDIN_ENRICH, {"url": "https://www.linkedin.com/in/someone-invented"})
    assert result.outcome is monid.Outcome.OK and result.output == {"ok": 1}
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(seen[0].url) and KEY.encode() not in seen[0].content


@pytest.mark.anyio
async def test_error_messages_never_contain_key():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    async with client(handler) as c:
        with pytest.raises(monid.MonidError) as exc:
            await c.run(*monid.LINKEDIN_SEARCH, {"title": "x", "limit": 1})
    assert KEY not in str(exc.value)
