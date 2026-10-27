"""Serve the platform: `python -m backend.app` (settings from DINOMALY_CONFIG)."""

from __future__ import annotations

import ipaddress
import sys

import uvicorn

from backend.app.config_loader import ConfigError, load_settings
from backend.app.main import create_app


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    server = settings.server
    if not server.tls_cert and not _loopback(server.host) and not server.trusted_proxies:
        print("A non-loopback bind needs TLS files or a trusted HTTPS proxy.", file=sys.stderr)
        return 2
    # One process only: the queue and legacy job state are not multi-process safe.
    uvicorn.run(
        create_app(settings),
        host=server.host,
        port=server.port,
        ssl_certfile=server.tls_cert or None,
        ssl_keyfile=server.tls_key or None,
        proxy_headers=True,
        forwarded_allow_ips=",".join(server.trusted_proxies),
        workers=1,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
