"""Bound request bytes before multipart parsing can spool arbitrary uploads."""
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse


class BodyLimitMiddleware:
    def __init__(self, app, max_bytes):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        length = headers.get(b"content-length")
        if length is not None:
            try:
                too_large = int(length) > self.max_bytes
            except ValueError:
                too_large = True
            if too_large:
                return await JSONResponse({"error": {"code": "UPLOAD_TOO_LARGE", "message": "Request body exceeds configured size limit"}}, 413)(scope, receive, send)
        total = 0

        async def limited_receive():
            nonlocal total
            message = await receive()
            total += len(message.get("body", b""))
            if total > self.max_bytes:
                raise HTTPException(413, detail={"code": "UPLOAD_TOO_LARGE", "message": "Request body exceeds configured size limit"})
            return message

        await self.app(scope, limited_receive, send)
