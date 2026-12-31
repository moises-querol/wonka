"""The headers GitHub's webhook deliveries carry, and their signature.

Only the GitHub implementation knows these names; `Forge` reads them from the
forge it was given, so no webhook code names GitHub.
"""

from __future__ import annotations

import hashlib
import hmac

EVENT_HEADER = "X-GitHub-Event"
SIGNATURE_HEADER = "X-Hub-Signature-256"
DELIVERY_HEADER = "X-GitHub-Delivery"


def signed(secret: str, body: bytes, signature: str) -> bool:
    """Whether the signature is the body's HMAC-SHA256 under the secret."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}", signature)
