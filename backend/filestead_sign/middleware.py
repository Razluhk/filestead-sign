"""Small ASGI middleware used by the Filestead Sign application."""

from __future__ import annotations

from starlette.responses import JSONResponse


class RequestBodyLimitMiddleware:
    """Reject oversized mutation bodies even without ``Content-Length``.

    Signing requests get the larger image-aware limit; PDF multipart routes
    get a bounded allowance above the file cap; small public JSON mutations
    and decline requests get a tighter one. Reading at most the applicable
    limit before invoking the application prevents chunked requests from
    bypassing a header-only guard or filling multipart spool storage.
    """

    def __init__(
        self,
        app,
        *,
        max_bytes: int,
        upload_max_bytes: int,
        public_json_max_bytes: int,
        json_max_bytes: int,
    ):
        self.app = app
        self.max_bytes = max_bytes
        self.upload_max_bytes = upload_max_bytes
        self.public_json_max_bytes = public_json_max_bytes
        self.json_max_bytes = json_max_bytes

    def _limit_for(self, scope, headers: dict[bytes, bytes]) -> int | None:
        if scope.get("type") != "http" or scope.get("method") not in {
            "POST",
            "PUT",
            "PATCH",
        }:
            return None
        path = scope.get("path", "")
        if path.endswith("/sign"):
            return self.max_bytes
        if path == "/api/v1/validate" or (
            path.startswith("/api/v1/envelopes/") and path.endswith("/documents")
        ):
            return self.upload_max_bytes
        if path.startswith("/s/") or path.endswith("/decline"):
            return self.public_json_max_bytes
        content_type = headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower()
        if content_type == b"application/json" or content_type.endswith(b"+json"):
            return self.json_max_bytes
        return None

    async def __call__(self, scope, receive, send):
        headers = {name.lower(): value for name, value in scope.get("headers", [])}
        limit = self._limit_for(scope, headers)
        if limit is None:
            await self.app(scope, receive, send)
            return

        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                parsed_length = int(content_length)
                if parsed_length < 0 or parsed_length > limit:
                    await self._reject(scope, receive, send)
                    return
            except ValueError:
                await self._reject(scope, receive, send)
                return

        buffered = []
        size = 0
        while True:
            message = await receive()
            buffered.append(message)
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > limit:
                    await self._reject(scope, receive, send)
                    return
                if not message.get("more_body", False):
                    break
            elif message["type"] == "http.disconnect":
                break

        async def replay_receive():
            if buffered:
                return buffered.pop(0)
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _reject(scope, receive, send):
        response = JSONResponse({"detail": "request body too large"}, status_code=413)
        await response(scope, receive, send)
