"""Error-envelope enforcement.

The contract says *every* non-2xx body is `{"error": {"code", "message"}}`. The
framework's own failures do not obey that by default, so these tests pin each way out:

- FastAPI request validation, by default a raw `{"detail": [...]}` **422**;
- Starlette's unknown-path 404 and wrong-method 405, by default `{"detail": "Not Found"}`;
- an `HTTPException` FastAPI raises internally at any other status;
- an uncaught exception, by default **plain text** `Internal Server Error`;
- an oversized body, including the bodies of requests the application never reads.

The last two need a throwaway app: there is no route that reliably raises, and `TestClient`
re-raises server exceptions by default (`raise_server_exceptions=False` is what lets us observe
the *response* the handler produced rather than the exception itself).
"""

import json
import uuid

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.errors import register_error_handlers
from app.core.limits import BodySizeLimitMiddleware
from app.core.security import create_access_token
from app.db.models import User

SEARCH_URL = "/api/v1/utilities/search"
DETAIL_URL = "/api/v1/utilities/{}"
TAGS_URL = "/api/v1/tags"


def _assert_envelope(resp, status: int, code: str) -> None:
    """The whole body must be exactly the envelope — no stray `detail` key alongside it."""
    assert resp.status_code == status
    body = resp.json()
    assert set(body) == {"error"}, body
    assert set(body["error"]) == {"code", "message"}, body
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str)
    assert body["error"]["message"]


# --- framework-generated failures -------------------------------------------------------


def test_body_validation_failure_is_enveloped(client) -> None:
    """A Pydantic body failure is a 400 VALIDATION_ERROR, not FastAPI's raw 422."""
    resp = client.post(SEARCH_URL, json={"pagination": {"limit": -1}})
    _assert_envelope(resp, 400, "VALIDATION_ERROR")
    # The message locates the offending field so a client knows what to fix.
    assert "limit" in resp.json()["error"]["message"]


def test_malformed_json_is_enveloped(client) -> None:
    resp = client.post(
        SEARCH_URL, content=b"{not json", headers={"Content-Type": "application/json"}
    )
    _assert_envelope(resp, 400, "VALIDATION_ERROR")


def test_path_param_validation_failure_is_enveloped(client) -> None:
    """A non-integer path param fails in the router, before any handler code runs."""
    _assert_envelope(client.get(DETAIL_URL.format("not-an-int")), 400, "VALIDATION_ERROR")


def test_query_param_validation_failure_is_enveloped(client, db_session) -> None:
    user = User(email=f"{uuid.uuid4().hex}@example.com", username=uuid.uuid4().hex[:12])
    db_session.add(user)
    db_session.flush()
    token = create_access_token(user.id, user.role, user.token_version)

    resp = client.get(
        "/api/v1/me/suggestions?limit=0", headers={"Authorization": f"Bearer {token}"}
    )
    _assert_envelope(resp, 400, "VALIDATION_ERROR")
    assert "limit" in resp.json()["error"]["message"]


def test_auth_is_checked_before_query_validation(client) -> None:
    """An anonymous caller gets 401, not a 400 that would confirm the route exists and how its
    parameters are shaped."""
    _assert_envelope(client.get("/api/v1/me/suggestions?limit=0"), 401, "UNAUTHENTICATED")


def test_unknown_path_is_enveloped(client) -> None:
    _assert_envelope(client.get("/api/v1/does-not-exist"), 404, "NOT_FOUND")


def test_wrong_method_is_enveloped(client) -> None:
    _assert_envelope(client.delete(TAGS_URL), 405, "METHOD_NOT_ALLOWED")


# --- unhandled exceptions ---------------------------------------------------------------


def test_unhandled_exception_is_enveloped_and_leaks_nothing() -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("secret connection string: postgres://user:pw@host/db")

    # raise_server_exceptions=False: observe the rendered response, not the exception.
    resp = TestClient(app, raise_server_exceptions=False).get("/boom")
    _assert_envelope(resp, 500, "INTERNAL_ERROR")
    assert "postgres://" not in resp.text
    assert "RuntimeError" not in resp.text


# --- framework-raised HTTPExceptions -----------------------------------------------------


@pytest.fixture
def raising_client() -> TestClient:
    """An app whose routes raise `HTTPException` the way FastAPI itself does internally."""
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/parse-failure")
    def parse_failure() -> None:
        # Verbatim what FastAPI raises when `request.body()` fails for a non-JSON reason —
        # e.g. a client disconnecting mid-request on a flaky connection.
        raise HTTPException(400, "There was an error parsing the body")

    @app.get("/teapot")
    def teapot() -> None:
        raise HTTPException(418, "i am a teapot")

    return TestClient(app, raise_server_exceptions=False)


def test_framework_400_is_a_validation_error_without_the_raw_detail(raising_client) -> None:
    """400 always means `VALIDATION_ERROR` (API contract), and the framework's own wording — which
    describes internals, not something a caller can act on — never reaches the client."""
    resp = raising_client.get("/parse-failure")
    _assert_envelope(resp, 400, "VALIDATION_ERROR")
    assert "parsing the body" not in resp.text


def test_undocumented_status_falls_back_to_a_generic_500(raising_client) -> None:
    """A status outside the contract's table has no code to render, so it must not invent one."""
    resp = raising_client.get("/teapot")
    _assert_envelope(resp, 500, "INTERNAL_ERROR")
    assert "teapot" not in resp.text


# --- body-size limit --------------------------------------------------------------------


@pytest.fixture
def limited_client() -> TestClient:
    """A tiny app with a 1 KiB body limit — small enough to exceed without huge fixtures.

    `/ignore` mirrors the real routes that declare no body parameter (`POST /auth/logout`): the
    application never reads the stream, so the cap has to be decided before it is called.
    """
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=1024)

    @app.post("/echo")
    def echo(payload: dict) -> dict:
        return {"received": len(payload)}

    @app.post("/ignore")
    def ignore() -> dict:
        return {"ok": True}

    return TestClient(app)


def _oversized_chunks():
    """~2 KiB of JSON, streamed — no `Content-Length` for the header check to catch."""

    def chunks():
        yield b'{"blob": "'
        for _ in range(8):
            yield b"x" * 256
        yield b'"}'

    return chunks()


def test_oversized_declared_body_is_rejected(limited_client) -> None:
    """Rejected on the declared Content-Length, before the body is parsed."""
    payload = json.dumps({"blob": "x" * 2048})
    resp = limited_client.post(
        "/echo", content=payload, headers={"Content-Type": "application/json"}
    )
    _assert_envelope(resp, 413, "PAYLOAD_TOO_LARGE")


def test_oversized_chunked_body_is_rejected(limited_client) -> None:
    """A chunked body has no Content-Length to check, so the guard reads and counts it —
    otherwise the header check is bypassed by switching transfer encoding."""
    resp = limited_client.post(
        "/echo", content=_oversized_chunks(), headers={"Content-Type": "application/json"}
    )
    _assert_envelope(resp, 413, "PAYLOAD_TOO_LARGE")


def test_oversized_chunked_body_is_rejected_when_the_route_reads_no_body(limited_client) -> None:
    """The cap cannot depend on the application consuming the stream.

    A route with no body parameter never calls `receive`, so a guard that counted lazily saw
    nothing and passed an unbounded chunked payload straight through — the real-world case being
    `POST /auth/logout`.
    """
    resp = limited_client.post(
        "/ignore", content=_oversized_chunks(), headers={"Content-Type": "application/json"}
    )
    _assert_envelope(resp, 413, "PAYLOAD_TOO_LARGE")


def test_oversized_chunked_body_is_rejected_before_routing(limited_client) -> None:
    """Same bypass one layer earlier: a body on a method/path that resolves to 404 or 405 is
    still a body that crossed the wire."""
    resp = limited_client.request(
        "GET", "/echo", content=_oversized_chunks(), headers={"Content-Type": "application/json"}
    )
    _assert_envelope(resp, 413, "PAYLOAD_TOO_LARGE")


def test_body_within_limit_passes(limited_client) -> None:
    resp = limited_client.post("/echo", json={"blob": "x" * 100})
    assert resp.status_code == 200


def test_body_exactly_at_the_limit_passes(limited_client) -> None:
    """The cap is exclusive — 1024 bytes is within a 1 KiB limit, 1025 is not."""
    filler = 1024 - len(json.dumps({"blob": ""}))
    payload = json.dumps({"blob": "x" * filler})
    assert len(payload) == 1024
    resp = limited_client.post(
        "/echo", content=payload, headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 200


def test_bodyless_request_is_not_blocked(limited_client) -> None:
    """GET carries no body; the guard must not stall waiting for one."""
    assert limited_client.get("/echo").status_code == 405


# --- auth failures stay generic ---------------------------------------------------------


def test_401_carries_www_authenticate(client) -> None:
    resp = client.get("/api/v1/me")
    _assert_envelope(resp, 401, "UNAUTHENTICATED")
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_401_message_is_identical_for_absent_and_invalid_tokens(client) -> None:
    """A caller must not be able to tell "no token" from "bad token" by reading the message."""
    absent = client.get("/api/v1/me")
    invalid = client.get("/api/v1/me", headers={"Authorization": "Bearer not-a-real-token"})
    assert absent.status_code == invalid.status_code == 401
    assert absent.json() == invalid.json()


# --- OpenAPI ----------------------------------------------------------------------------


def test_openapi_documents_the_envelope_and_no_422(client) -> None:
    """FastAPI auto-adds a 422 to every operation with a body; since those now answer 400, the
    schema must not advertise a status the API never returns."""
    schema = client.get("/openapi.json").json()
    assert "ErrorEnvelope" in schema["components"]["schemas"]
    assert "HTTPValidationError" not in schema["components"]["schemas"]

    suggest = schema["paths"]["/api/v1/utilities/suggest"]["post"]["responses"]
    assert "422" not in suggest
    assert suggest["400"]["content"]["application/json"]["schema"]["$ref"].endswith("ErrorEnvelope")

    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            assert "422" not in operation.get("responses", {}), f"{method} {path}"
