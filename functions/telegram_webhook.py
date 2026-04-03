"""Lambda functions for the Telegram webhook relay.

handler         – API Gateway entry point. Returns 200 immediately, fires worker async.
worker_handler  – Invoked async by handler. Fires AgentCore and returns.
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
    """Receive Telegram webhook POST, return 200 immediately, invoke worker async."""
    body = event.get("body", "{}")
    if event.get("isBase64Encoded"):
        import base64
        body = base64.b64decode(body).decode("utf-8")

    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (json.JSONDecodeError, TypeError):
        return {"statusCode": 200, "body": json.dumps({"ok": True})}

    logger.info("Telegram update_id=%s", payload.get("update_id"))

    if WORKER_FN_ARN:
        boto3.client("lambda", region_name=REGION).invoke(
            FunctionName=WORKER_FN_ARN,
            InvocationType="Event",
            Payload=json.dumps(payload).encode("utf-8"),
        )

    return {"statusCode": 200, "body": json.dumps({"ok": True})}


def worker_handler(event, context):
    """Worker Lambda: fires AgentCore invocation and returns immediately.

    The agent handles everything — it sends Telegram messages directly
    via the Bot API. We don't need the response.
    """
    update_id = event.get("update_id")
    user_id = str(event.get("message", {}).get("from", {}).get("id", "unknown"))
    session_id = f"telegram-user-session-id-{user_id}"
    logger.info("Worker firing AgentCore for update_id=%s session=%s", update_id, session_id)

    client = boto3.client("bedrock-agentcore", region_name=REGION)
    try:
        client.invoke_agent_runtime(
            agentRuntimeArn=AGENT_RUNTIME_ARN,
            runtimeSessionId=session_id,
            contentType="application/json",
            accept="application/json",
            payload=json.dumps(event).encode("utf-8"),
        )
        logger.info("AgentCore invocation fired for update_id=%s", update_id)
    except Exception as exc:
        logger.error("Failed to invoke agent for update_id=%s: %s", update_id, exc)
