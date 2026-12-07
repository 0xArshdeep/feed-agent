"""Email delivery of the brief through the Resend HTTP API.

The recipient and sender come only from the host environment, never from fetched
content or model output. One recipient, no CC/BCC, plain text, no attachments.

Environment (all read at startup; email is off unless FEED_AGENT_EMAIL_TO is set):
- ``FEED_AGENT_EMAIL_TO``: the one recipient address.
- ``FEED_AGENT_EMAIL_FROM``: sender (default: Resend's test sender, which can only
  deliver to the Resend account's own address).
- Resend API key: ``$CREDENTIALS_DIRECTORY/resend_api_key`` or ``RESEND_API_KEY``.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import httpx

from agent.host import load_secret
from agent.log import RunLogger, redact, register_secret

RESEND_URL = "https://api.resend.com/emails"
DEFAULT_SENDER = "Feed agent <onboarding@resend.dev>"
MAX_BODY_CHARS = 100_000
ATTEMPTS = 3
TIMEOUT_SECONDS = 20.0
_ADDRESS = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_SENDER = re.compile(r"^(?:[^<>\r\n]{1,64} )?<?[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}>?$")


class DeliveryError(Exception):
    """The brief could not be emailed."""


class ConfigError(DeliveryError):
    """Email is enabled but misconfigured."""


@dataclass(frozen=True)
class EmailConfig:
    to: str
    sender: str
    api_key: str


def email_config_from_env() -> EmailConfig | None:
    """None when email is off (no recipient configured)."""
    to = os.environ.get("FEED_AGENT_EMAIL_TO", "").strip()
    if not to:
        return None
    if not _ADDRESS.match(to):
        raise ConfigError("FEED_AGENT_EMAIL_TO is not a single plain email address")
    sender = os.environ.get("FEED_AGENT_EMAIL_FROM", "").strip() or DEFAULT_SENDER
    if not _SENDER.match(sender):
        raise ConfigError("FEED_AGENT_EMAIL_FROM is not a valid sender")
    try:
        api_key = load_secret("resend_api_key", "RESEND_API_KEY")
    except (OSError, ValueError) as exc:  # unreadable, oversized or non-UTF-8 file
        raise ConfigError("could not read the Resend API key credential file") from exc
    if not api_key:
        raise ConfigError("email is enabled but no Resend API key is set")
    register_secret(api_key)
    return EmailConfig(to=to, sender=sender, api_key=api_key)


def _body(text: str) -> str:
    text = redact(text)
    if len(text) > MAX_BODY_CHARS:
        text = text[:MAX_BODY_CHARS] + "\n\n[truncated: see the brief file on the host]\n"
    return text


def send_email(
    config: EmailConfig,
    subject: str,
    text: str,
    *,
    idempotency_key: str,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Send one plain-text email. Returns the provider's message id. Retries network
    errors, 409 (idempotent request still in progress), 429 and 5xx; any other error
    status fails at once. The idempotency key stops a retry from sending twice."""
    payload = {
        "from": config.sender,
        "to": [config.to],
        "subject": subject,
        "text": _body(text),
    }
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Idempotency-Key": idempotency_key,
    }
    owned = client is None
    http = client or httpx.Client(timeout=TIMEOUT_SECONDS, trust_env=False)
    last = ""
    try:
        for attempt in range(1, ATTEMPTS + 1):
            try:
                resp = http.post(RESEND_URL, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                last = f"network error ({type(exc).__name__})"
            else:
                if resp.status_code < 300:
                    try:
                        return str(resp.json().get("id", ""))
                    except ValueError:
                        return ""
                last = f"HTTP {resp.status_code}"
                if resp.status_code not in (409, 429) and resp.status_code < 500:
                    break
            if attempt < ATTEMPTS:
                sleep(2.0 * attempt)
    finally:
        if owned:
            http.close()
    raise DeliveryError(redact(f"email not sent: {last}"))


def deliver_brief(
    config: EmailConfig,
    day: date,
    brief_text: str,
    logger: RunLogger,
    *,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Email the day's brief and log the outcome. Raises DeliveryError on failure."""
    try:
        message_id = send_email(
            config,
            f"Feed brief {day.isoformat()}",
            brief_text,
            idempotency_key=f"brief-{logger.run_id}",
            client=client,
            sleep=sleep,
        )
    except DeliveryError as exc:
        logger.event("email_failed", error=str(exc))
        raise
    logger.event("email_sent", provider="resend", message_id=message_id)


def send_failure_notice(
    config: EmailConfig, when: str, *, client: httpx.Client | None = None
) -> None:
    """Best-effort fixed-text notice that a run failed. Never includes log content."""
    send_email(
        config,
        "Feed agent run failed",
        f"The feed agent run at {when} failed. Check the logs on the host.\n",
        idempotency_key=f"failure-{when}",
        client=client,
        sleep=lambda _s: None,
    )
