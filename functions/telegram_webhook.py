"""Telegram webhook relay — two-Lambda async pattern.

WebhookFunction (handler):
    API Gateway entry point. Parses the Telegram payload, returns 200
    immediately, and fires the worker Lambda asynchronously.

WorkerFunction (worker_handler):
    Invoked async by the webhook. Calls AgentCore with a stable session
    ID derived from the Telegram user, so the same user reuses the same
    container across messages.
"""

import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

WORKER_FN_ARN = os.environ.get("WORKER_FN_ARN", "")
AGENT_RUNTIME_ARN = os.environ.get("AGENT_RUNTIME_ARN", "")
REGION = os.environ.get("AWS_REGION", "us-west-2")


def handler(event, context):
    """Receive Telegram webhook POST and return 200 immediately."""
    body = event.get("body", "{}")
    if event.get("isBase64Encoded"):
        import base64
        body = base64.b64decode(body).decode("utf-8")

    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (json.JSONDecodeError, TypeError):
        return {"statusCode": 200, "body": json.dumps({"ok": True})}

    logger.info("Telegram update_id=%s", payload.get("update_id"))

    # Fire worker async — don't wait for the agent to finish
    if WORKER_FN_ARN:
        boto3.client("lambda", region_name=REGION).invoke(
            FunctionName=WORKER_FN_ARN,
            InvocationType="Event",
            Payload=json.dumps(payload).encode("utf-8"),
        )

    return {"statusCode": 200, "body": json.dumps({"ok": True})}


def worker_handler(event, context):
    """Invoke AgentCore with a stable session ID per Telegram user."""
    update_id = event.get("update_id")

    # Derive a stable session ID from the Telegram user ID so
    # subsequent messages reuse the same AgentCore container.
    # AgentCore requires session IDs to be at least 33 characters.
    user_id = str(event.get("message", {}).get("from", {}).get("id", "unknown"))
    session_id = f"telegram-user-session-id-{user_id}"

    logger.info("Invoking AgentCore: update_id=%s session=%s", update_id, session_id)

    client = boto3.client("bedrock-agentcore", region_name=REGION)
    try:
        client.invoke_agent_runtime(
            agentRuntimeArn=AGENT_RUNTIME_ARN,
            runtimeSessionId=session_id,
            contentType="application/json",
            accept="application/json",
            payload=json.dumps(event).encode("utf-8"),
        )
        logger.info("AgentCore invocation complete: update_id=%s", update_id)
    except Exception as exc:
        logger.error("AgentCore invocation failed: update_id=%s error=%s", update_id, exc)
