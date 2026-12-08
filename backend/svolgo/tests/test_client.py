"""The HTTP client: what it retries, how it slows down, what it raises."""

import json
from unittest.mock import MagicMock

import pytest
import requests

from svolgo.client import (
    AuthError,
    Conflict,
    NotFound,
    SvolgoClient,
    Unavailable,
    ValidationFailed,
)


def _resp(status, body=None, headers=None):
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status
    resp.headers = headers or {}
    resp.reason = "reason"
    payload = json.dumps(body) if body is not None else ""
    resp.content = payload.encode()
    resp.text = payload
    resp.json.side_effect = (lambda: json.loads(payload)) if payload else ValueError
    return resp


def _client(*responses):
    session = MagicMock()
    session.headers = {}
    session.request.side_effect = list(responses)
    sleeps = []
    client = SvolgoClient("https://office.dev.svolgo.ai/", "k", "s", session=session, sleep=sleeps.append)
    return client, session, sleeps


def test_token_header_and_quoted_module_path():
    client, session, _ = _client(_resp(200, {"data": {"name": "x"}}))
    client.get("CRM Organization", "Danza / Milano")
    assert session.headers["Authorization"] == "token k:s"
    url = session.request.call_args.args[1]
    assert url == "https://office.dev.svolgo.ai/api/resource/CRM%20Organization/Danza%20%2F%20Milano"


def test_429_waits_retry_after_then_succeeds():
    client, session, sleeps = _client(_resp(429, {}, {"Retry-After": "7"}), _resp(200, {"data": {"name": "a"}}))
    assert client.insert("Booking", {"external_id": "a"})["name"] == "a"
    assert sleeps == [7]
    assert session.request.call_count == 2


def test_5xx_backs_off_and_gives_up_as_unavailable():
    client, session, sleeps = _client(*[_resp(502, {"exception": "bad gateway"})] * 6)
    with pytest.raises(Unavailable):
        client.update("Booking", "a", {})
    assert session.request.call_count == 6
    assert sleeps == [1, 2, 4, 8, 16]


def test_connection_error_is_retried():
    client, _, sleeps = _client(requests.ConnectionError("down"), _resp(200, {"data": {"name": "a"}}))
    assert client.get("Booking", "a") == {"name": "a"}
    assert sleeps == [1]


@pytest.mark.parametrize("status,error", [(401, AuthError), (409, Conflict), (417, ValidationFailed)])
def test_client_errors_are_raised_at_once(status, error):
    client, session, sleeps = _client(_resp(status, {"exception": "nope"}))
    with pytest.raises(error):
        client.insert("Booking", {})
    assert session.request.call_count == 1
    assert sleeps == []


def test_404_on_get_is_none_and_on_update_is_notfound():
    client, _, _ = _client(_resp(404, {}), _resp(404, {}))
    assert client.get("Booking", "a") is None
    with pytest.raises(NotFound):
        client.update("Booking", "a", {})


def test_validation_message_is_read_from_server_messages():
    body = {"_server_messages": json.dumps([json.dumps({"message": "Could not find Lesson: 42"})])}
    client, _, _ = _client(_resp(417, body))
    with pytest.raises(ValidationFailed, match="Could not find Lesson: 42"):
        client.insert("Booking", {})


def test_link_exists_is_recognised():
    client, _, _ = _client(_resp(417, {"exc_type": "LinkExistsError", "exception": "Lesson is linked with Booking"}))
    with pytest.raises(ValidationFailed) as info:
        client.delete("Lesson", "1")
    assert info.value.is_link_exists


def test_slows_down_before_the_burst_runs_dry():
    headers = {"X-RateLimit-Remaining": "1", "X-RateLimit-Reset": "4"}
    client, _, sleeps = _client(_resp(200, {"data": {"name": "a"}}, headers))
    client.get("Booking", "a")
    assert sleeps == [4]


def test_insert_many_refuses_more_than_200():
    client, session, _ = _client()
    with pytest.raises(ValueError):
        client.insert_many([{"doctype": "Booking"}] * 201)
    session.request.assert_not_called()


def test_credentials_are_required():
    with pytest.raises(ValueError):
        SvolgoClient("https://x.dev.svolgo.ai", "", "s")
