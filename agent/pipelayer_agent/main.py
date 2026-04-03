"""AgentCore application entry point for the Pipelayer Telegram Agent."""

from __future__ import annotations

import logging
import os
import threading

from bedrock_agentcore.runtime import BedrockAgentCoreApp

logger = logging.getLogger(__name__)

app = BedrockAgentCoreApp()

_TELEGRAM_API_BASE = "https://api.telegram.org"

# Track active tasks per user to prevent concurrent requests
_active_users: set[int] = set()
_active_users_lock = threading.Lock()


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


def _run_agent_background(chat_id: int, user_id: int, message_text: str, task_id: str) -> None:
    """Run the agent in a background thread. Sends results via Telegram directly."""
    import asyncio
    import traceback

    logger.info("Background thread started for user_id=%s", user_id)

    try:
        from pipelayer_agent.agent import run_agent
        logger.info("Successfully imported run_agent, starting execution")
        result_text = asyncio.run(run_agent(
            chat_id=chat_id,
            user_id=user_id,
            message_text=message_text,
            on_status=lambda msg: _send_telegram_message(str(chat_id), msg),
        ))
        logger.info("Agent completed for user_id=%s", user_id)
    except Exception as exc:
        logger.error("Agent invocation failed: %s\n%s", exc, traceback.format_exc())
        result_text = f"⚠️ Something went wrong: {type(exc).__name__}: {exc}"
    finally:
        with _active_users_lock:
            _active_users.discard(user_id)
        app.complete_async_task(task_id)
        logger.info("Async task completed for user_id=%s", user_id)

    _send_telegram_message(str(chat_id), result_text)


@app.entrypoint
def handle_request(payload, context=None):
    """Handle an incoming Telegram webhook payload.

    Returns immediately after validation and acknowledgment.
    The actual agent work runs in a background thread.
    """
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

    # Check if this user already has a task running
    with _active_users_lock:
        if message.user_id in _active_users:
            _send_telegram_message(
                chat_id,
                "I'm still working on your last request. "
                "I'll let you know when it's done.",
            )
            return {"status": "ok", "reason": "already_processing"}
        _active_users.add(message.user_id)

    _send_telegram_message(chat_id, "🤔 Thinking…")

    # Start async task — keeps the runtime alive while the thread works
    task_id = app.add_async_task(
        f"agent-{message.user_id}",
        {"chat_id": message.chat_id, "user_id": message.user_id},
    )

    # Fire the agent in a background thread and return immediately
    thread = threading.Thread(
        target=_run_agent_background,
        args=(message.chat_id, message.user_id, message.text, task_id),
        daemon=True,
    )
    thread.start()

    return {"status": "accepted", "task_id": task_id}
