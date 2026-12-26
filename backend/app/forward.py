"""What the old address runs now: a signpost.

K-OS moved off Render in December 2026, but the old link is printed in reports
and saved on phones. With MOVED_TO set, Dockerfile.web starts this instead of
the app: no database, no scheduler, nothing to keep awake — a second full copy
would send every reminder twice and use up the database's connections.

307, not 301: browsers remember a 301 forever, which would make moving back
impossible, and a 307 keeps a webhook's POST a POST.
"""
import json
import os

TARGET = (os.environ.get("MOVED_TO") or "").strip().rstrip("/")


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            event = await receive()
            await send({"type": f"{event['type']}.complete"})
            if event["type"] == "lifespan.shutdown":
                return
    if scope["type"] == "websocket":
        await receive()
        await send({"type": "websocket.close", "code": 1012})
        return
    if scope["path"] == "/api/health":       # the host's own health check
        body = json.dumps({"status": "moved", "to": TARGET}).encode()
        status, headers = 200, [(b"content-type", b"application/json")]
    else:
        path = scope.get("raw_path", scope["path"].encode()).split(b"?")[0]
        query = scope.get("query_string", b"")
        where = TARGET.encode() + b"/" + path.lstrip(b"/") + (b"?" + query if query else b"")
        status, headers, body = 307, [(b"location", where), (b"cache-control", b"no-store")], b""
    headers.append((b"content-length", str(len(body)).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
