"""A network failure on the GitHub path is a plain refusal, never a bare
500 (functional testing, cycle 160, F1).

``installer.download_github_zip`` (install and upgrade) and
``update_check.download_release_asset`` (**Update to X.Y.Z**) turn a
connect error, a timeout, a TLS failure or a dropped connection into the
installer's usual envelope: ``github_unreachable`` with a plain sentence.
The update check itself already reads such a failure as "can't check".

DB-free. No network: every request is answered by an
``httpx.MockTransport`` that raises.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import HTTPException

from domovoi import egress
from domovoi.plugins_runtime import installer, update_check

ERRORS = [
    httpx.ConnectError("Name or service not known"),
    httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
    httpx.ConnectTimeout("timed out"),
    httpx.ReadTimeout("timed out"),
    httpx.RemoteProtocolError("peer closed connection"),
]


def _failing(error: Exception):
    def answer(request: httpx.Request) -> httpx.Response:
        raise error
    return httpx.MockTransport(answer)


@pytest.fixture
def internet_on(monkeypatch):
    monkeypatch.setattr(installer.egress, "internet_turned_off", lambda: False)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
async def test_github_download_failure_is_a_plain_refusal(monkeypatch, internet_on, error) -> None:
    def client(**kwargs):
        return httpx.AsyncClient(transport=_failing(error), **kwargs)

    monkeypatch.setattr(installer.egress, "async_client", client)
    with pytest.raises(installer.InstallError) as ei:
        await installer.download_github_zip("https://github.com/alex/plugin@v1.0.0")
    assert ei.value.code == "github_unreachable"
    assert str(ei.value) == installer.GITHUB_UNREACHABLE_SENTENCE
    http = installer._install_error_response(ei.value)
    assert http.status_code == 422
    assert http.detail["error"] == {"code": "github_unreachable",
                                    "message": installer.GITHUB_UNREACHABLE_SENTENCE,
                                    "details": {}}


@pytest.mark.asyncio
async def test_a_failure_while_reading_the_default_branch_too(monkeypatch, internet_on) -> None:
    def client(**kwargs):
        return httpx.AsyncClient(transport=_failing(httpx.ConnectError("refused")), **kwargs)

    monkeypatch.setattr(installer.egress, "async_client", client)
    with pytest.raises(installer.InstallError) as ei:
        await installer.download_github_zip("https://github.com/alex/plugin")
    assert ei.value.code == "github_unreachable"


@pytest.mark.asyncio
async def test_the_install_route_answers_422_not_500(monkeypatch, internet_on) -> None:
    def client(**kwargs):
        return httpx.AsyncClient(transport=_failing(httpx.ConnectError("down")), **kwargs)

    async def no_freeze(_op):
        return None

    class Req:
        headers = {"content-type": "application/json"}

        async def json(self):
            return {"github_url": "https://github.com/alex/plugin@v1.0.0"}

    monkeypatch.setattr(installer.egress, "async_client", client)
    monkeypatch.setattr(installer, "_require_unfrozen", no_freeze)
    with pytest.raises(HTTPException) as http:
        await installer.api_install(Req())
    assert http.value.status_code == 422
    assert http.value.detail["error"]["code"] == "github_unreachable"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
async def test_release_asset_failure_is_a_plain_refusal(monkeypatch, internet_on, error) -> None:
    monkeypatch.setattr(update_check.egress, "internet_turned_off", lambda: False)
    monkeypatch.setattr(update_check, "_TRANSPORT", _failing(error))
    with pytest.raises(installer.InstallError) as ei:
        await update_check.download_release_asset(
            "https://github.com/alex/plugin@v1.2.0", "plugin")
    assert ei.value.code == "github_unreachable"
    assert str(ei.value) == installer.GITHUB_UNREACHABLE_SENTENCE


def test_the_egress_gates_refusal_stays_internet_off() -> None:
    err = egress.InternetTurnedOffConnectError("https://github.com/alex/plugin")
    assert installer.github_network_error(err).code == "internet_off"
