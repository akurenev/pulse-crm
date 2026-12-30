"""Probe only this container. TrustedHostMiddleware still validates the HTTP Host."""

from __future__ import annotations

import http.client
import json
import os
import sys


def local_host() -> str:
    hosts = json.loads(os.environ.get("PULSE_ALLOWED_HOSTS", '["localhost"]'))
    if not isinstance(hosts, list) or not hosts or not isinstance(hosts[0], str):
        raise SystemExit("Invalid PULSE_ALLOWED_HOSTS")
    host = hosts[0]
    if host.startswith("*."):
        return "health." + host[2:]
    return "localhost" if host == "*" else host


def probe(ready: bool) -> None:
    # A configured external host is only a header. Never connect to it or use a proxy.
    connection = http.client.HTTPConnection("localhost", int(os.getenv("PORT", "8000")), timeout=3)
    try:
        connection.request(
            "GET", "/health/ready" if ready else "/health/live", headers={"Host": local_host()}
        )
        response = connection.getresponse()
        if response.status != 200:
            raise SystemExit(f"Health probe returned HTTP {response.status}")
        payload = json.loads(response.read(4096))
        if payload.get("status") != "ok":
            raise SystemExit("Application is unhealthy")
        if ready:
            if payload.get("database") != "ok" or payload.get("job_runner") != "ok":
                raise SystemExit("Database or background jobs are not ready")
            print("Ready: database=ok job_runner=ok")
    finally:
        connection.close()


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--ready"]):
        raise SystemExit("Usage: container_health.py [--ready]")
    probe(ready="--ready" in sys.argv)
