"""Signed, retryable Shopify app CSV delivery. No Shopify access tokens are used."""

import hashlib
import hmac
import logging
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

from services.shopify_delivery_routes import delivery_configuration

logger = logging.getLogger(__name__)


class DeliveryDeferred(Exception):
    def __init__(self, retry_after: float = 60):
        self.retry_after = max(1, retry_after)
        super().__init__("Shopify CSV retained for automatic retry")


def _retry_after(value):
    try:
        seconds = int(value)
        return seconds if seconds >= 0 else None
    except (TypeError, ValueError):
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError, AttributeError):
            return None


def _send(csv_path: str, subscription_id: int, buyer_domain: str,
          delivery_id: str, generated: str, content_hash: str) -> bool:
    endpoint, secret_hex, shop = delivery_configuration(buyer_domain)
    path = Path(csv_path)
    for attempt in range(3):
        timestamp = str(int(time.time()))
        message = "\n".join(
            [
                "v1",
                "POST",
                "/api/source/imports",
                shop,
                delivery_id,
                timestamp,
                generated,
                content_hash,
            ]
        )
        signature = hmac.new(
            bytes.fromhex(secret_hex), message.encode(), hashlib.sha256
        ).hexdigest()
        headers = {
            "Content-Type": "text/csv",
            "X-Source-Shop": shop,
            "X-Source-Delivery-Id": delivery_id,
            "X-Source-Timestamp": timestamp,
            "X-Source-Generated-At": generated,
            "X-Source-Content-SHA256": content_hash,
            "X-Source-Signature": signature,
        }
        try:
            with path.open("rb") as source, requests.post(
                endpoint,
                data=source,
                headers=headers,
                timeout=(10, 90),
                allow_redirects=False,
            ) as response:
                if response.status_code in {200, 202}:
                    result = response.json()
                    if (isinstance(result, dict)
                            and result.get("success") is True
                            and isinstance(result.get("jobId"), str)):
                        return True
                    raise DeliveryDeferred()
                logger.warning(
                    "Shopify delivery for subscription %s returned HTTP %s",
                    subscription_id,
                    response.status_code,
                )
                if response.status_code not in {409, 429, 500, 502, 503, 504}:
                    return False
                wait = _retry_after(response.headers.get("Retry-After"))
                if wait is not None:
                    # Persist the due time instead of holding an API request open.
                    raise DeliveryDeferred(wait)
        except (requests.RequestException, ValueError):
            # A lost response is retried with the same delivery ID and CSV hash.
            pass
        if attempt < 2:
            time.sleep(2 ** (attempt + 1))
    raise DeliveryDeferred()


def deliver_shopify_csv(csv_path: str, subscription_id: int, buyer_domain: str) -> bool:
    # Validate configuration before retaining any delivery.
    delivery_configuration(buyer_domain)
    from services.shopify_delivery_queue import submit_delivery
    return submit_delivery(csv_path, subscription_id, buyer_domain)
