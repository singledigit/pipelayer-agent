"""Telegram webhook Lambda — receives POST from API Gateway, invokes AgentCore.

Returns 200 to Telegram immediately. The AgentCore Runtime uses the
async entrypoint pattern, so invoke_agent_runtime completes in under
a second. The agent does its work in a background thread and sends
results directly to Telegram via the Bot API.

A stable session ID is derived from the Telegram user ID so subsequent
messages reuse the same AgentCore container (preserving the git workspace
and conversation history).
"""

import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

AGENT_RUNTIME_ARN = os.environ.get("AGENT_RUNTIME_ARN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
REGION = os.environ.get("AWS_REGION", "us-west-2")


def handler(event, context):
    """Receive Telegram webhook POST, invoke AgentCore, return 200."""

    # Verify the request came from Telegram using the secret token.
    # Telegram sends X-Telegram-Bot-Api-Secret-Token but API Gateway
    # header casing varies, so do a case-insensitive lookup.
    headers = event.get("headers") or {}
    headers_lower = {k.lower(): v for k, v in headers.items()}
    incoming_secret = headers_lower.get("x-telegram-bot-api-secret-token", "")
    if TELEGRAM_WEBHOOK_SECRET and incoming_secret != TELEGRAM_WEBHOOK_SECRET:
        logger.warning("Webhook secret mismatch — rejecting request")
        return {"statusCode": 403, "body": json.dumps({"ok": False})}

    body = event.get("body", "{}")
    if event.get("isBase64Encoded"):
        import base64
        body = base64.b64decode(body).decode("utf-8")

    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (json.JSONDecodeError, TypeError):
        return {"statusCode": 200, "body": json.dumps({"ok": True})}

    # Derive a stable session ID from the Telegram user ID.
    # AgentCore requires session IDs to be at least 33 characters.
    user_id = str(payload.get("message", {}).get("from", {}).get("id", "unknown"))
    session_id = f"telegram-user-session-id-{user_id}"

    logger.info("Invoking AgentCore: update_id=%s session=%s",
                payload.get("update_id"), session_id)

    client = boto3.client("bedrock-agentcore", region_name=REGION)
    try:
        client.invoke_agent_runtime(
            agentRuntimeArn=AGENT_RUNTIME_ARN,
            runtimeSessionId=session_id,
            contentType="application/json",
            accept="application/json",
            payload=json.dumps(payload).encode("utf-8"),
        )
    except Exception as exc:
        logger.error("AgentCore invocation failed: %s", exc)

    return {"statusCode": 200, "body": json.dumps({"ok": True})}
