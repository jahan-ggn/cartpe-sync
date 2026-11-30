"""Operator-managed Shopify delivery destinations, shared by API processes."""

import fcntl
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


def shop_hostname(buyer_domain: str) -> str:
    domain = urlsplit(buyer_domain)
    shop = domain.hostname or ""
    if (
        domain.scheme != "https"
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", shop)
        or domain.netloc.lower() != shop
        or domain.path not in {"", "/"}
        or domain.query
        or domain.fragment
    ):
        raise ValueError(
            "Shopify buyer_domain must be its canonical HTTPS myshopify.com URL"
        )
    return shop


def _validate_route(endpoint: str, secret: str, *, allow_local_http: bool = False):
    target = urlsplit(endpoint)
    if (
        not target.hostname
        or target.path != "/api/source/imports"
        or target.query
        or target.fragment
        or target.username is not None
        or target.password is not None
        or (
            target.scheme != "https"
            and not (
                allow_local_http
                and target.scheme == "http"
                and target.hostname in {"localhost", "127.0.0.1", "::1"}
            )
        )
    ):
        raise ValueError(
            "Shopify delivery requires an HTTPS /api/source/imports endpoint"
        )
    if not re.fullmatch(r"[a-f0-9]{64}", secret):
        raise ValueError(
            "Shopify delivery secret must contain 64 lowercase hexadecimal characters"
        )
    return endpoint, secret


def _routes(path: Path) -> dict:
    try:
        routes = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(routes, dict):
        raise ValueError("Invalid Shopify delivery routes file")
    return routes


def delivery_configuration(buyer_domain: str):
    shop = shop_hostname(buyer_domain)
    registry = os.getenv("SHOPIFY_DELIVERY_ROUTES_FILE", "").strip()
    if registry:
        route = _routes(Path(registry)).get(shop)
        if not isinstance(route, dict):
            raise ValueError("No Shopify delivery destination configured for this shop")
        endpoint, secret = _validate_route(
            route.get("endpoint", ""), route.get("secret", "")
        )
    else:
        endpoint, secret = _validate_route(
            os.getenv("SHOPIFY_SYNC_URL", "").strip(),
            os.getenv("SOURCE_WEBHOOK_SECRET", "").strip(),
            allow_local_http=True,
        )
    return endpoint, secret, shop


def save_delivery_route(buyer_domain: str, endpoint: str, secret: str) -> None:
    shop = shop_hostname(buyer_domain)
    _validate_route(endpoint, secret)
    registry = os.getenv("SHOPIFY_DELIVERY_ROUTES_FILE", "").strip()
    if not registry:
        raise RuntimeError("Shopify delivery routes file is not configured")
    path = Path(registry)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        routes = _routes(path)
        routes[shop] = {"endpoint": endpoint, "secret": secret}
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".shopify-routes-")
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(routes, file, indent=2, sort_keys=True)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
