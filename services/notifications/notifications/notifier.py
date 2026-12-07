"""Notifications: tells the merchant what happened to each payment.

A consumer like any other: it may receive an event twice, and the
idempotent consumer in front of it makes sure the merchant is told once
(failure 6). Delivery failures go to the retry topic, then to dead letters.
"""

from typing import Protocol

import httpx

NOTIFIED = {
    "payment.authorized": "Pagamento {payment_id} autorizado: {amount_cents} centavos reservados.",
    "payment.captured": "Pagamento {payment_id} capturado: {captured_cents} centavos.",
    "payment.declined": "Pagamento {payment_id} recusado.",
    "payment.released": "Pagamento {payment_id} cancelado: reserva liberada.",
    "payment.expired": "Pagamento {payment_id} expirado: a reserva venceu.",
    "payment.refunded": "Pagamento {payment_id} reembolsado: {refunded_cents} centavos.",
}


class MailboxPort(Protocol):
    """Where messages are delivered (e-mail, SMS, the merchant's webhook)."""

    async def deliver(self, recipient: str, event_id: str, payment_id: str, text: str) -> None:
        """Deliver one message; raise if the channel refuses it."""
        ...


class HttpMailbox:
    """The simulator's mailbox, standing for SES and SNS."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Keep the client that reaches the mailbox."""
        self._client = client

    async def deliver(self, recipient: str, event_id: str, payment_id: str, text: str) -> None:
        """POST the message; a refusal raises and sends the event to retry."""
        response = await self._client.post(
            "/mailbox",
            json={
                "recipient": recipient,
                "event_id": event_id,
                "payment_id": payment_id,
                "text": text,
            },
        )
        response.raise_for_status()


class Notifier:
    """Turns payment events into messages to the merchant."""

    def __init__(self, mailbox: MailboxPort) -> None:
        """Keep the channel."""
        self._mailbox = mailbox

    async def handle(self, event: dict) -> None:
        """Deliver the message of ``event``, if its type is one the merchant is told about."""
        template = NOTIFIED.get(event["type"])
        if template is None:
            return
        await self._mailbox.deliver(
            recipient=f"merchant:{event['merchant_id']}",
            event_id=event["event_id"],
            payment_id=event["payment_id"],
            text=template.format(**event),
        )
