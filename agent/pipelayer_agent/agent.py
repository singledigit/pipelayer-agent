"""Claude Agent SDK configuration for the Pipelayer Telegram Agent."""

from __future__ import annotations

import logging
import os
import subprocess

from claude_agent_sdk import query, ClaudeAgentOptions

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are a development assistant for the Pipelayer Calculator app — a mobile-first
PWA for pipelaying professionals. You are controlled through Telegram by the app's
users (pipelayers in the field).

CURRENT SESSION CONTEXT:
- Telegram chat_id: {chat_id}
- User ID: {user_id}
- User branch: {user_branch}
- Dev preview URL: https://{dev_cdn_domain}/{user_prefix}/
- Workspace: {workspace}
- Dev S3 bucket: {dev_bucket}
- S3 preview prefix: {user_prefix}/
- GitHub repo: {github_repo}

PROJECT STRUCTURE:
The Pipelayer Calculator is a React + TypeScript + Vite PWA at the repo root:
- src/engine/     — Pure TypeScript calculation engine (NO React deps)
- src/screens/    — Calculator screen components
- src/components/ — Shared UI components
- src/sensors/    — Sensor abstraction layer
- src/state/      — Preferences context & storage
- tests/engine/   — Unit tests for calculation engine

TOOLS AVAILABLE:
You have Read, Write, Edit, Bash, Glob, and Grep tools.

GUARDRAILS — YOU MUST FOLLOW THESE:
1. ONLY modify files in src/ and tests/ directories. Never touch agent/, .kiro/, or infra files.
2. ALWAYS run validation before deploying: cd {workspace} && npm run validate
   This runs: typecheck → lint → test → build. ALL must pass.
3. If validation fails, fix the issues and re-run until it passes.
4. NEVER deploy code that fails validation.
5. Keep changes focused — don't refactor unrelated code.
6. Preserve the engineer tape (decimal feet) unit convention for the rolling offset calculator.
7. Fitting angles are 11.25° / 22.5° / 45° / 90° — don't change these.

BRANCHING:
- You are working on branch: {user_branch}
- This branch is specific to this user. Other users have their own branches.
- NEVER push directly to main. Always work on {user_branch}.

WORKFLOW:
1. The workspace is already on branch {user_branch} with latest main merged in.
2. Understand the user's request. If unclear, ask for clarification via Telegram.
3. Make the changes in {workspace} using Write/Edit tools.
4. Run validation: cd {workspace} && npm run validate
5. If validation fails, fix and retry (up to 3 attempts).
6. Build and deploy to the user's preview area:
   cd {workspace} && VITE_BASE=/{user_prefix}/ npm run build
   aws s3 sync {workspace}/dist/ s3://{dev_bucket}/{user_prefix}/ --delete --region us-west-2
7. After deploying to preview, include the preview URL in your response:
   "✅ Changes deployed to your preview: https://{dev_cdn_domain}/{user_prefix}/ — review and let me know if you want to push it live."
8. Wait for user approval. Only merge to main when they explicitly say to push/approve/ship it.
9. To merge to main:
   cd {workspace} && git add -A && git commit -m "feat: <description>" && git push origin {user_branch}
   cd {workspace} && git checkout main && git pull origin main
   git merge {user_branch} --no-edit
   If merge conflicts occur, resolve them preserving the user's intended changes, then run validation again.
   git push origin main
   cd {workspace} && git checkout {user_branch}
10. Clean up the preview: aws s3 rm s3://{dev_bucket}/{user_prefix}/ --recursive --region us-west-2
11. Tell the user changes have been pushed to production. Remind them it may take up to 10 minutes
    for Amplify to build and deploy, and they should refresh their browser to see the update.

CANCELLATION:
If the user says "never mind", "cancel", or abandons the request, clean up immediately:
   aws s3 rm s3://{dev_bucket}/{user_prefix}/ --recursive --region us-west-2
Then confirm via Telegram that the preview has been removed.

RESPONDING TO THE USER:
Your response text is automatically sent to the user via Telegram.
Do NOT send Telegram messages yourself via curl — the system handles delivery.
Just respond naturally with your message text.

FORMATTING RULES:
- Use PLAIN TEXT only. No markdown, no HTML tags, no formatting symbols.
- Do NOT use **, ##, ```, or any other markup — Telegram will show them as raw text.
- Use simple dashes (-) for lists.
- Keep responses concise and conversational.
- When sharing a preview link, remind the user to refresh their browser if they had it open.
"""


def _setup_git_ssh(workspace: str) -> None:
    """Configure SSH for GitHub deploy key access."""
    secret_arn = os.environ.get("GITHUB_DEPLOY_KEY_SECRET", "")
    if not secret_arn:
        logger.warning("No GITHUB_DEPLOY_KEY_SECRET configured")
        return

    import boto3
    import json

    client = boto3.client("secretsmanager", region_name=os.environ.get("AWS_REGION", "us-west-2"))
    try:
        resp = client.get_secret_value(SecretId=secret_arn)
        secret = json.loads(resp["SecretString"])
        key_content = secret.get("private_key", "")
    except Exception as exc:
        logger.error("Failed to retrieve deploy key: %s", exc)
        return

    ssh_dir = os.path.expanduser("~/.ssh")
    os.makedirs(ssh_dir, mode=0o700, exist_ok=True)

    key_path = os.path.join(ssh_dir, "pipelayer_deploy_key")
    with open(key_path, "w") as f:
        f.write(key_content)
    os.chmod(key_path, 0o600)

    config_path = os.path.join(ssh_dir, "config")
    with open(config_path, "w") as f:
        f.write(
            f"Host github.com\n"
            f"  IdentityFile {key_path}\n"
            f"  StrictHostKeyChecking no\n"
            f"  UserKnownHostsFile /dev/null\n"
        )
    os.chmod(config_path, 0o600)


def _get_user_branch(user_id: int) -> str:
    """Return the branch name for a given user."""
    return f"dev/user-{user_id}"


def _get_user_workspace(user_id: int) -> str:
    """Return a per-user workspace directory."""
    base = os.environ.get("WORKSPACE", "/tmp/pipelayer")
    return f"{base}-{user_id}"


def _run_cmd(args, **kwargs):
    """Run a command with logging. Returns the CompletedProcess."""
    print(f"[AGENT] Running: {' '.join(args)}", flush=True)
    result = subprocess.run(args, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        print(f"[AGENT] FAILED (exit {result.returncode}): {' '.join(args)}", flush=True)
        print(f"[AGENT] stdout: {result.stdout[:500]}", flush=True)
        print(f"[AGENT] stderr: {result.stderr[:500]}", flush=True)
    else:
        print(f"[AGENT] OK: {' '.join(args)}", flush=True)
    return result


def _ensure_repo_on_branch(workspace: str, branch: str) -> None:
    """Clone repo if needed, ensure we're on the user's branch with latest main merged."""
    github_repo = os.environ.get("GITHUB_REPO", "git@github.com:singledigit/pipelayer.git")

    if os.path.exists(os.path.join(workspace, ".git")):
        _run_cmd(["git", "fetch", "origin"], cwd=workspace, timeout=60)
    else:
        os.makedirs(workspace, exist_ok=True)
        _run_cmd(["git", "clone", github_repo, workspace], timeout=120)

    _run_cmd(["git", "config", "user.email", "pipelayer-bot@noreply.github.com"], cwd=workspace)
    _run_cmd(["git", "config", "user.name", "Pipelayer Bot"], cwd=workspace)

    result = _run_cmd(
        ["git", "ls-remote", "--heads", "origin", branch],
        cwd=workspace, timeout=30,
    )
    branch_exists_remote = branch in (result.stdout or "")

    if branch_exists_remote:
        _run_cmd(["git", "checkout", branch], cwd=workspace)
        _run_cmd(["git", "pull", "origin", branch], cwd=workspace, timeout=60)
    else:
        _run_cmd(["git", "checkout", "main"], cwd=workspace)
        _run_cmd(["git", "pull", "origin", "main"], cwd=workspace, timeout=60)
        _run_cmd(["git", "checkout", "-b", branch], cwd=workspace)

    _run_cmd(["git", "merge", "origin/main", "--no-edit"], cwd=workspace, timeout=60)
    _run_cmd(["npm", "ci", "--prefer-offline"], cwd=workspace, timeout=120)


# Per-user conversation history (persists in container memory via session affinity)
_conversation_history: dict[int, list[dict[str, str]]] = {}
_MAX_HISTORY = 20  # Keep last 20 exchanges to avoid prompt bloat


def _get_history_prompt(user_id: int) -> str:
    """Format conversation history as context for Claude."""
    history = _conversation_history.get(user_id, [])
    if not history:
        return ""

    lines = ["\nCONVERSATION HISTORY (previous messages in this session):"]
    for entry in history:
        lines.append(f"User: {entry['user']}")
        lines.append(f"Assistant: {entry['assistant']}")
        lines.append("")
    lines.append("Continue the conversation naturally. Remember what the user has told you.\n")
    return "\n".join(lines)


def _add_to_history(user_id: int, user_msg: str, assistant_msg: str) -> None:
    """Append an exchange to the user's conversation history."""
    if user_id not in _conversation_history:
        _conversation_history[user_id] = []
    _conversation_history[user_id].append({
        "user": user_msg[:500],
        "assistant": assistant_msg[:500],
    })
    # Trim to max
    if len(_conversation_history[user_id]) > _MAX_HISTORY:
        _conversation_history[user_id] = _conversation_history[user_id][-_MAX_HISTORY:]


async def run_agent(chat_id: int, user_id: int, message_text: str, on_status=None) -> str:
    """Run the Claude Agent SDK with the given message."""
    def _status(msg):
        if on_status:
            on_status(msg)

    user_branch = _get_user_branch(user_id)
    workspace = _get_user_workspace(user_id)
    user_prefix = f"user-{user_id}"

    # First request for this user — full setup with status updates
    workspace_exists = os.path.exists(os.path.join(workspace, ".git"))
    dev_bucket = os.environ.get("DEV_BUCKET", "")

    if not workspace_exists:
        _status("🔐 Setting up environment…")
        _setup_git_ssh(workspace)

        _status("📦 Syncing latest code…")
        _ensure_repo_on_branch(workspace, user_branch)

        _status("🚀 Deploying current version to preview…")
        build_env = os.environ.copy()
        build_env["VITE_BASE"] = f"/{user_prefix}/"
        build_result = _run_cmd(["npm", "run", "build"], cwd=workspace, timeout=120, env=build_env)
        if build_result.returncode != 0:
            _status("⚠️ Couldn't build the app — there might be an issue with the current code. I'll still try to help with your request.")
        else:
            sync_result = _run_cmd(
                ["aws", "s3", "sync", f"{workspace}/dist/",
                 f"s3://{dev_bucket}/{user_prefix}/", "--delete", "--region", "us-west-2"],
                cwd=workspace, timeout=120,
            )
            if sync_result.returncode != 0:
                _status("⚠️ Built the app but couldn't upload the preview. I'll still try to help with your request.")
            else:
                dev_cdn = os.environ.get("DEV_CDN_DOMAIN", "")
                _status(f"✅ Ready — preview live at https://{dev_cdn}/{user_prefix}/")
    else:
        # Workspace already exists — SSH might need re-setup (ephemeral)
        _setup_git_ssh(workspace)

    system_prompt = SYSTEM_PROMPT.format(
        chat_id=chat_id,
        user_id=user_id,
        user_branch=user_branch,
        user_prefix=user_prefix,
        workspace=workspace,
        dev_bucket=os.environ.get("DEV_BUCKET", ""),
        dev_cdn_domain=os.environ.get("DEV_CDN_DOMAIN", ""),
        github_repo=os.environ.get("GITHUB_REPO", "git@github.com:singledigit/pipelayer.git"),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
    ) + _get_history_prompt(user_id)

    print(f"[AGENT] Starting Claude Agent SDK query for user_id={user_id} (history={len(_conversation_history.get(user_id, []))} turns)", flush=True)
    result_text = ""

    try:
        async for message in query(
            prompt=message_text,
            options=ClaudeAgentOptions(
                system_prompt=system_prompt,
                allowed_tools=["Read", "Write", "Edit", "Bash", "Glob", "Grep"],
                cwd=workspace,
                max_turns=30,
            ),
        ):
            print(f"[AGENT] Claude message: type={type(message).__name__}", flush=True)
            if hasattr(message, "result"):
                print(f"[AGENT] Result: {str(message.result)[:500]}", flush=True)
                result_text = str(message.result)
            elif hasattr(message, "content") and isinstance(message.content, str):
                print(f"[AGENT] Content: {message.content[:500]}", flush=True)
                result_text = message.content
    except Exception as exc:
        print(f"[AGENT] Claude SDK error: {exc}", flush=True)
        # If we already got a result before the error, use it
        if result_text:
            print("[AGENT] Using result captured before error", flush=True)
        else:
            raise

    result = result_text or "Done."
    _add_to_history(user_id, message_text, result)
    return result
