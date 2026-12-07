"""Locked exchange-rate quotes (D17).

A quote states its rate and how long it is valid. It is signed, so the
payment service keeps no state for it (D2): the client brings it back with
the payment. Past its validity it is refused and a new quote is needed; the
old rate is never used.
"""

import base64
import hashlib
import hmac
import json

from pydantic import BaseModel


class QuoteExpiredError(Exception):
    """The quote's validity ended: ask for a new one."""


class QuoteInvalidError(Exception):
    """The quote was not issued here, or does not match the payment."""


class Quote(BaseModel):
    """What a quote promises."""

    pair: str
    rate_micros: int
    amount_cents: int
    converted_cents: int
    expires_at: float


def issue(quote: Quote, secret: str) -> str:
    """The quote as a signed token."""
    body = base64.urlsafe_b64encode(quote.model_dump_json().encode()).decode()
    signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def verify(token: str, secret: str, now: float) -> Quote:
    """The quote inside ``token``, if it is genuine and still valid."""
    body, _, signature = token.rpartition(".")
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise QuoteInvalidError("quote not issued here")
    quote = Quote.model_validate(json.loads(base64.urlsafe_b64decode(body)))
    if now > quote.expires_at:
        raise QuoteExpiredError(f"quote expired at {quote.expires_at}")
    return quote
