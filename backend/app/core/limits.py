"""Request body-size limiting.

No binary ever flows through this API — images go direct-to-S3 via presigned POSTs — so
every request body is small JSON. Without a ceiling, `suggested_data` lands in an unconstrained
JSONB column and a single request can pin memory while Pydantic parses it, which is cheap abuse
that neither field-level validation nor a request-rate limit catches.

Implemented as **pure ASGI middleware**, not `BaseHTTPMiddleware`, because it must see the raw byte
stream: a chunked body has no `Content-Length` to trust, so the only honest number is the one it
counts itself.

The verdict is reached **before the application is called**. Counting
lazily, as the app reads the body, would exempt every endpoint that reads no body at all
(`POST /auth/logout`, an unmatched route, a 405), since `receive` is then never called. The cap has
to hold for *any* request, not only the ones with a body parameter, so the guard reads the body
itself and hands the app a replay of it.

Both rejection paths render the envelope through `error_response`, because middleware runs
*outside* FastAPI's exception handlers: an `APIError` raised here would escape as a 500.
"""

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_response


class BodySizeLimitMiddleware:
    """Reject request bodies larger than `max_bytes` with a 413 envelope.

    Two checks, because a client controls both signals:

    1. A declared `Content-Length` over the limit is rejected **before** the body is read, so an
       oversized upload is refused without being transferred or parsed.
    2. A body with no (or an understated) `Content-Length` is read here and counted — otherwise the
       header check is trivially bypassed by switching to chunked transfer encoding.

    Buffering the body is safe precisely because of the cap: at most `max_bytes` (64 KiB) is held,
    and reading stops the moment the running total passes it. Starlette buffers the whole body
    anyway to parse JSON, so on the accepted path this costs nothing extra.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if self._declares_oversized_body(scope):
            await self._reject(scope, receive, send)
            return

        body, exceeded = await self._read_bounded(receive)
        if exceeded:
            await self._reject(scope, receive, send)
            return

        await self.app(scope, _replaying(body, receive), send)

    def _declares_oversized_body(self, scope: Scope) -> bool:
        raw = Headers(scope=scope).get("content-length")
        if raw is None:
            return False
        try:
            return int(raw) > self.max_bytes
        except ValueError:
            # A malformed Content-Length is the protocol layer's to reject, not ours to guess at.
            return False

    async def _read_bounded(self, receive: Receive) -> tuple[list[Message], bool]:
        """Read the body, stopping early once it exceeds the limit.

        Returns the consumed messages (to be replayed to the app) and whether the limit was passed.
        A `http.disconnect` ends the read and is replayed too, so the app still sees the
        disconnect it needs to abandon the request.
        """
        messages: list[Message] = []
        total = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                return messages, False
            total += len(message.get("body", b""))
            if total > self.max_bytes:
                return messages, True
            if not message.get("more_body", False):
                return messages, False

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit_kib = self.max_bytes // 1024
        response = error_response(
            413,
            "PAYLOAD_TOO_LARGE",
            f"Request body exceeds the {limit_kib} KiB limit.",
        )
        await response(scope, receive, send)


def _replaying(messages: list[Message], receive: Receive) -> Receive:
    """A `receive` that yields the already-consumed messages, then defers to the real one.

    The tail matters: after the body is exhausted the app may still await a `http.disconnect`.
    """
    pending = iter(messages)

    async def replayed() -> Message:
        message = next(pending, None)
        return message if message is not None else await receive()

    return replayed
