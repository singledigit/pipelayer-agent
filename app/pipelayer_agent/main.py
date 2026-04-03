"""AgentCore Runtime entry point for the Pipelayer Telegram Agent.

Uses the async task pattern: the @app.entrypoint returns immediately
after spawning a background thread, so invoke_agent_runtime completes
in under a second. The agent does its work (Claude SDK, git, npm, S3)
in the background and sends results directly to Telegram via the Bot API.
"""

from __future__ import annotations

import logging
import os
import threading

from bedrock_agentcore.runtime import BedrockAgentCoreApp

logger = logging.getLogger(__name__)

app = BedrockAgentCoreApp()

_TELEGRAM_API_BASE = "https://api.telegram.org"

# Prevent concurrent requests from the same user — the agent uses
# a per-user git workspace that would conflict if accessed in parallel.
_active_users: set[int] = set()
_active_users_lock = threading.Lock()


def _send_telegram_message(chat_id: str, text: str) -> None:
    """Send a message to a Telegram chat, splitting at the 4096-char limit."""
    import httpx

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN not configured")
        return

    url = f"{_TELEGRAM_API_BASE}/bot{token}/sendMessage"
    chunks = [text[i : i + 4096] for i in range(0, len(text), 4096)]

    for chunk in chunks:
        try:
            resp = httpx.post(url, json={"chat_id": chat_id, "text": chunk}, timeout=30)
            data = resp.json()
            if not data.get("ok"):
                logger.error("Telegram API error: %s", data.get("description"))
        except Exception as exc:
            logger.error("Failed to send Telegram message: %s", exc)


def _run_agent_background(
    chat_id: int, user_id: int, message_text: str, task_id: str,
) -> None:
    """Run the agent in a background thread.

    Sends status updates and the final result to Telegram directly.
    Marks the AgentCore async task as complete when done, which lets
    the runtime session go idle and eventually terminate.
    """
    import asyncio
    import traceback

    try:
        from lib.agent import run_agent

        result_text = asyncio.run(
            run_agent(
                chat_id=chat_id,
                user_id=user_id,
                message_text=message_text,
                on_status=lambda msg: _send_telegram_message(str(chat_id), msg),
            )
        )
    except Exception as exc:
        logger.error("Agent failed: %s\n%s", exc, traceback.format_exc())
        result_text = f"Something went wrong: {type(exc).__name__}: {exc}"
    finally:
        with _active_users_lock:
            _active_users.discard(user_id)
        app.complete_async_task(task_id)

    _send_telegram_message(str(chat_id), result_text)


@app.entrypoint
def handle_request(payload, context=None):
    """Handle a Telegram webhook payload.

    Validates the message, sends an acknowledgment, then spawns a
    background thread for the actual agent work. Returns immediately
    so invoke_agent_runtime completes in under a second.

    Also accepts simple {"prompt": "..."} payloads for local dev testing.
    """
    from lib.auth import is_authorized, parse_telegram_message

    # Support simple prompt payloads for local dev testing.
    # Synthesize a Telegram-shaped payload so the full agent flow runs.
    if "prompt" in payload and "message" not in payload:
        dev_user_id = int(os.environ.get("AUTHORIZED_USER_IDS", "0").split(",")[0].strip() or "0")
        payload = {
            "message": {
                "message_id": 0,
                "chat": {"id": dev_user_id},
                "from": {"id": dev_user_id},
                "text": payload["prompt"],
                "date": 0,
            }
        }

    message = parse_telegram_message(payload)
    if message is None:
        return {"status": "ignored", "reason": "malformed_payload"}

    chat_id = str(message.chat_id)

    if not is_authorized(message.user_id):
        return {"status": "ignored", "reason": "unauthorized"}

    if not message.text.strip():
        _send_telegram_message(chat_id, "Send me a description of what you'd like changed.")
        return {"status": "ok"}

    # One request at a time per user — the git workspace would conflict
    with _active_users_lock:
        if message.user_id in _active_users:
            _send_telegram_message(chat_id, "I'm still working on your last request.")
            return {"status": "ok", "reason": "already_processing"}
        _active_users.add(message.user_id)

    _is_local_dev = os.environ.get("LOCAL_DEV") == "1"

    if not _is_local_dev:
        _send_telegram_message(chat_id, "🤔 Thinking…")

    # In local dev, run synchronously so the response comes back in
    # the HTTP response. In production, spawn a background thread
    # so invoke_agent_runtime returns immediately.
    if _is_local_dev:
        import asyncio

        try:
            from lib.agent import run_agent

            result_text = asyncio.run(
                run_agent(
                    chat_id=message.chat_id,
                    user_id=message.user_id,
                    message_text=message.text,
                    on_status=lambda msg: None,
                )
            )
        except Exception as exc:
            result_text = f"Error: {type(exc).__name__}: {exc}"
        finally:
            with _active_users_lock:
                _active_users.discard(message.user_id)

        return {"status": "ok", "response": result_text}

    # Register an async task so the runtime stays alive while the
    # background thread works (reports HealthyBusy on /ping).
    task_id = app.add_async_task(
        f"agent-{message.user_id}",
        {"chat_id": message.chat_id, "user_id": message.user_id},
    )

    threading.Thread(
        target=_run_agent_background,
        args=(message.chat_id, message.user_id, message.text, task_id),
        daemon=True,
    ).start()

    return {"status": "accepted", "task_id": task_id}
