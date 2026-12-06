"""WhatsApp Cloud API client and webhook signature verification."""
import hashlib
import hmac

import httpx

from app.config import settings


# Connect-phase failures: the request never reached WhatsApp.
_NOT_SENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class WhatsAppSendError(Exception):
    def __init__(self, status: int, detail: str, delivery_unknown: bool = False):
        super().__init__(f"WhatsApp send failed ({status}): {str(detail)[:500]}")
        self.status = status
        self.detail = str(detail)[:500]
        # True when the message may have been delivered (never safe to retry blindly).
        self.delivery_unknown = delivery_unknown


def verify_signature(raw_body: bytes, header: str | None) -> bool:
    """Validate X-Hub-Signature-256 (`sha256=<hexdigest>`) against the app secret."""
    if not header or not header.startswith("sha256="):
        return False
    secret = settings.WHATSAPP_APP_SECRET
    if not secret:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    try:
        return hmac.compare_digest(expected.encode(), header[len("sha256="):].encode())
    except (UnicodeError, TypeError):
        return False


async def send_text(*, to: str, text: str, is_group: bool) -> str:
    """Send a text message; returns the WhatsApp message id."""
    url = (
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}"
        f"/{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "group" if is_group else "individual",
        "to": to,
        "type": "text",
        "text": {"body": text},
    }
    headers = {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except _NOT_SENT_ERRORS as e:
        raise WhatsAppSendError(0, str(e), delivery_unknown=False) from e
    except httpx.HTTPError as e:
        raise WhatsAppSendError(0, str(e), delivery_unknown=True) from e
    if not 200 <= resp.status_code < 300:
        # 4xx: Meta rejected the request, definitely not sent. 5xx/other: unknown.
        raise WhatsAppSendError(resp.status_code, resp.text, delivery_unknown=not 400 <= resp.status_code < 500)
    try:
        return resp.json()["messages"][0]["id"]
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise WhatsAppSendError(resp.status_code, f"unexpected response: {resp.text}", delivery_unknown=True) from e
