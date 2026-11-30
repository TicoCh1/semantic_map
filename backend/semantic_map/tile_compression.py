"""Negotiate gzip for immutable GeoJSON point tiles on both serving apps."""

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware


def accepts_gzip(header):
    accepted = {}
    for item in header.lower().split(","):
        encoding, *params = item.strip().split(";")
        quality = 1.0
        for param in params:
            name, _, value = param.strip().partition("=")
            if name == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        accepted[encoding] = quality
    return 0 < accepted.get("gzip", accepted.get("*", 0)) <= 1


class TileCompression:
    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=512, compresslevel=1)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].endswith(".geojson"):
            return await self.app(scope, receive, send)
        request = Headers(scope=scope)
        compress = "range" not in request and accepts_gzip(
            request.get("accept-encoding", "")
        )

        async def vary(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if "accept-encoding" not in headers.get("vary", "").lower():
                    headers.add_vary_header("Accept-Encoding")
                if (
                    headers.get("content-encoding") == "gzip"
                    and "etag" in headers
                    and not headers["etag"].startswith("W/")
                ):
                    headers["etag"] = "W/" + headers["etag"]
            await send(message)

        if compress:
            scope = dict(
                scope,
                headers=[
                    (k, v)
                    for k, v in scope["headers"]
                    if k.lower() != b"accept-encoding"
                ]
                + [(b"accept-encoding", b"gzip")],
            )
        await (self.gzip if compress else self.app)(scope, receive, vary)
