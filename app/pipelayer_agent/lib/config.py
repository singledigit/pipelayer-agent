"""Configuration loaded from environment variables."""

from __future__ import annotations

import os

# --- Telegram ---
AUTHORIZED_USER_IDS: list[int] = [
    int(uid.strip())
    for uid in os.environ.get("AUTHORIZED_USER_IDS", "0").split(",")
    if uid.strip()
]
TELEGRAM_BOT_TOKEN: str = os.environ.get("TELEGRAM_BOT_TOKEN", "")

# --- S3 ---
DEV_BUCKET: str = os.environ.get("DEV_BUCKET", "")

# --- GitHub ---
GITHUB_REPO: str = os.environ.get("GITHUB_REPO", "git@github.com:singledigit/pipelayer.git")
GITHUB_DEPLOY_KEY_SECRET: str = os.environ.get("GITHUB_DEPLOY_KEY_SECRET", "")

# --- Paths ---
WORKSPACE: str = os.environ.get("WORKSPACE", "/tmp/pipelayer")
