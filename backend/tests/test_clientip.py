"""The caller's IP behind a proxy, and that the limiter and the access log agree on it."""

import logging

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.clientip import client_address
from app.core.config import Settings, get_settings
from app.core.ratelimit import hash_identity

PEER = "10.0.0.1"
HEADER = "X-Forwarded-For"
SEARCH = "/api/v1/utilities/search"


def _scope(*values: str, client: tuple[str, int] | None = (PEER, 1234)) -> dict:
    headers = [(HEADER.lower().encode(), value.encode()) for value in values]
    return {"type": "http", "headers": headers, "client": client}


@pytest.fixture
def trusted_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "client_ip_header", HEADER)


def test_the_header_is_ignored_by_default() -> None:
    assert Settings().client_ip_header is None
    assert client_address(_scope("203.0.113.7")) == PEER


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (["203.0.113.7"], "203.0.113.7"),
        # The left entry is whatever the client sent; the proxy appended the right one.
        (["1.2.3.4, 203.0.113.7"], "203.0.113.7"),
        (["1.2.3.4", "203.0.113.7"], "203.0.113.7"),
        (["2001:DB8:0:0::1"], "2001:db8::1"),
        (["::ffff:203.0.113.7"], "203.0.113.7"),
        ([], PEER),
        ([""], PEER),
        (["unknown"], PEER),
        (["203.0.113.7,"], PEER),
        # No falling back to an entry the client could have written.
        (["1.2.3.4, garbage"], PEER),
    ],
)
def test_one_trusted_proxy(trusted_header: None, values: list[str], expected: str) -> None:
    assert client_address(_scope(*values)) == expected


def test_two_trusted_proxies(trusted_header: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "client_ip_trusted_hops", 2)
    assert client_address(_scope("1.2.3.4, 203.0.113.7, 198.51.100.2")) == "203.0.113.7"
    assert client_address(_scope("198.51.100.2")) == PEER  # it did not pass both


def test_no_address_at_all(trusted_header: None) -> None:
    assert client_address(_scope(client=None)) is None


def test_settings_reject_zero_hops_and_accept_a_blank_header() -> None:
    assert Settings(client_ip_header="  ").client_ip_header is None
    with pytest.raises(ValidationError):
        Settings(client_ip_trusted_hops=0)


def test_visitors_behind_a_proxy_have_their_own_limit_and_hash(
    client: TestClient,
    trusted_header: None,
    monkeypatch: pytest.MonkeyPatch,
    log_records: list[logging.LogRecord],
) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_search_ip_limit", 1)

    def search(ip: str) -> int:
        return client.post(SEARCH, json={}, headers={HEADER: ip}).status_code

    assert [search("203.0.113.7"), search("203.0.113.7"), search("203.0.113.8")] == [200, 429, 200]

    access = [r.client_ip_hash for r in log_records if hasattr(r, "client_ip_hash")]
    refused = [r.identity_hash for r in log_records if hasattr(r, "identity_hash")]
    first, second = hash_identity("203.0.113.7"), hash_identity("203.0.113.8")
    assert access == [first, first, second]
    assert refused == [first]


def test_a_forged_header_does_not_escape_the_limit_by_default(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_search_ip_limit", 1)
    codes = [
        client.post(SEARCH, json={}, headers={HEADER: f"203.0.113.{n}"}).status_code
        for n in range(2)
    ]
    assert codes == [200, 429]
