"""Telegram webhook payload parsing and user authorization."""

from __future__ import annotations

import logging
from typing import Any

from pipelayer_agent import config
from pipelayer_agent.models import TelegramMessage

logger = logging.getLogger(__name__)


def parse_telegram_message(payload: dict[str, Any]) -> TelegramMessage | None:
    """Extract a TelegramMessage from a Telegram webhook Update payload."""
    try:
        message = payload["message"]
        text = message.get("text") or message.get("caption") or ""
        return TelegramMessage(
            message_id=message["message_id"],
            chat_id=message["chat"]["id"],
            user_id=message["from"]["id"],
            text=text,
            date=message["date"],
        )
    except (KeyError, TypeError) as exc:
        logger.warning("Malformed Telegram payload: %s", exc)
        return None


def is_authorized(user_id: int) -> bool:
    """Return True when user_id is in the authorized list."""
    return user_id in config.AUTHORIZED_USER_IDS
