"""AgentCore application entry point for the Pipelayer Telegram Agent."""

from __future__ import annotations

import logging
import os

from bedrock_agentcore.runtime import BedrockAgentCoreApp

logger = logging.getLogger(__name__)

app = BedrockAgentCoreApp()

_TELEGRAM_API_BASE = "https://api.telegram.org"


def _send_telegram_message(chat_id: str, text: str) -> None:
    """Send a message to a Telegram chat via the Bot API."""
    import httpx

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN not configured")
        return

    url = f"{_TELEGRAM_API_BASE}/bot{token}/sendMessage"
    chunks = [text[i:i+4096] for i in range(0, len(text), 4096)] if len(text) > 4096 else [text]

    for chunk in chunks:
        payload = {"chat_id": chat_id, "text": chunk, "parse_mode": "HTML"}
        try:
            resp = httpx.post(url, json=payload, timeout=30)
            data = resp.json()
            if not data.get("ok"):
                logger.error("Telegram API error: %s", data.get("description"))
        except Exception as exc:
            logger.error("Failed to send Telegram message: %s", exc)


@app.entrypoint
async def handle_request(payload, context=None):
    """Handle an incoming Telegram webhook payload."""
    from pipelayer_agent.auth import is_authorized, parse_telegram_message

    logger.info("handle_request called with payload keys: %s",
                list(payload.keys()) if isinstance(payload, dict) else type(payload))

    message = parse_telegram_message(payload)
    if message is None:
        logger.warning("Could not parse Telegram message from payload")
        return {"status": "ignored", "reason": "malformed_payload"}

    chat_id = str(message.chat_id)
    logger.info("Parsed message: chat_id=%s, user_id=%s, text=%s",
                chat_id, message.user_id, repr(message.text[:50]))

    if not is_authorized(message.user_id):
        logger.info("Rejected unauthorized user_id=%s", message.user_id)
        return {"status": "ignored", "reason": "unauthorized"}

    if not message.text.strip():
        _send_telegram_message(
            chat_id,
            "I received your message but there's no text to work with. "
            "Send me a description of what you'd like changed in the calculator.",
        )
        return {"status": "ok"}

    _send_telegram_message(chat_id, "⏳ Working on your request…")

    try:
        from pipelayer_agent.agent import run_agent
        result_text = await run_agent(
            chat_id=message.chat_id,
            user_id=message.user_id,
            message_text=message.text,
        )
    except Exception as exc:
        logger.exception("Agent invocation failed: %s", exc)
        result_text = f"⚠️ Something went wrong: {type(exc).__name__}: {exc}"

    _send_telegram_message(chat_id, result_text)
    return {"status": "ok"}
