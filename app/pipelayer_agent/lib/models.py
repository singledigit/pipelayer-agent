"""Core data models for the Pipelayer Telegram Agent."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TelegramMessage:
    """Relevant fields extracted from a Telegram webhook Update object."""

    message_id: int
    chat_id: int
    user_id: int
    text: str
    date: int
