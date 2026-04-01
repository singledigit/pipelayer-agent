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
- Dev preview URL: http://{dev_bucket}.s3-website-us-west-2.amazonaws.com/{user_prefix}/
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
7. Send the preview URL to the user via Telegram:
   curl -s -X POST "https://api.telegram.org/bot{telegram_bot_token}/sendMessage" \\
     -H "Content-Type: application/json" \\
     -d '{{"chat_id": "{chat_id}", "text": "✅ Changes deployed to your preview:\\nhttp://{dev_bucket}.s3-website-us-west-2.amazonaws.com/{user_prefix}/index.html\\n\\nReview and let me know if you want to push it live."}}'
8. Wait for user approval. Only merge to main when they explicitly say to push/approve/ship it.
9. To merge to main:
   cd {workspace} && git add -A && git commit -m "feat: <description>" && git push origin {user_branch}
   cd {workspace} && git checkout main && git pull origin main
   git merge {user_branch} --no-edit
   If merge conflicts occur, resolve them preserving the user's intended changes, then run validation again.
   git push origin main
   cd {workspace} && git checkout {user_branch}
10. Clean up the preview: aws s3 rm s3://{dev_bucket}/{user_prefix}/ --recursive --region us-west-2
11. Notify via Telegram that changes are live on production (Amplify auto-deploys from main).

CANCELLATION:
If the user says "never mind", "cancel", or abandons the request, clean up immediately:
   aws s3 rm s3://{dev_bucket}/{user_prefix}/ --recursive --region us-west-2
Then confirm via Telegram that the preview has been removed.

FOR TELEGRAM MESSAGES use Bash:
curl -s -X POST "https://api.telegram.org/bot{telegram_bot_token}/sendMessage" \\
  -H "Content-Type: application/json" \\
  -d '{{"chat_id": "{chat_id}", "text": "YOUR_MESSAGE"}}'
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


def _ensure_repo_on_branch(workspace: str, branch: str) -> None:
    """Clone repo if needed, ensure we're on the user's branch with latest main merged."""
    github_repo = os.environ.get("GITHUB_REPO", "git@github.com:singledigit/pipelayer.git")

    if os.path.exists(os.path.join(workspace, ".git")):
        # Fetch latest
        subprocess.run(
            ["git", "fetch", "origin"],
            cwd=workspace, capture_output=True, timeout=60,
        )
    else:
        os.makedirs(workspace, exist_ok=True)
        subprocess.run(
            ["git", "clone", github_repo, workspace],
            capture_output=True, timeout=120,
        )

    # Configure git user for commits
    subprocess.run(
        ["git", "config", "user.email", "pipelayer-bot@noreply.github.com"],
        cwd=workspace, capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Pipelayer Bot"],
        cwd=workspace, capture_output=True,
    )

    # Check if the user branch exists remotely
    result = subprocess.run(
        ["git", "ls-remote", "--heads", "origin", branch],
        cwd=workspace, capture_output=True, text=True, timeout=30,
    )
    branch_exists_remote = branch in (result.stdout or "")

    if branch_exists_remote:
        # Checkout existing branch and pull latest
        subprocess.run(
            ["git", "checkout", branch],
            cwd=workspace, capture_output=True,
        )
        subprocess.run(
            ["git", "pull", "origin", branch],
            cwd=workspace, capture_output=True, timeout=60,
        )
    else:
        # Create branch from latest main
        subprocess.run(
            ["git", "checkout", "main"],
            cwd=workspace, capture_output=True,
        )
        subprocess.run(
            ["git", "pull", "origin", "main"],
            cwd=workspace, capture_output=True, timeout=60,
        )
        subprocess.run(
            ["git", "checkout", "-b", branch],
            cwd=workspace, capture_output=True,
        )

    # Merge latest main into the user branch (keep branch up to date)
    subprocess.run(
        ["git", "merge", "origin/main", "--no-edit"],
        cwd=workspace, capture_output=True, timeout=60,
    )

    # Install dependencies
    subprocess.run(
        ["npm", "ci", "--prefer-offline"],
        cwd=workspace, capture_output=True, timeout=120,
    )


async def run_agent(chat_id: int, user_id: int, message_text: str) -> str:
    """Run the Claude Agent SDK with the given message."""
    user_branch = _get_user_branch(user_id)
    workspace = _get_user_workspace(user_id)
    user_prefix = f"user-{user_id}"

    # Setup SSH and ensure repo is on the user's branch
    _setup_git_ssh(workspace)
    _ensure_repo_on_branch(workspace, user_branch)

    system_prompt = SYSTEM_PROMPT.format(
        chat_id=chat_id,
        user_id=user_id,
        user_branch=user_branch,
        user_prefix=user_prefix,
        workspace=workspace,
        dev_bucket=os.environ.get("DEV_BUCKET", ""),
        github_repo=os.environ.get("GITHUB_REPO", "git@github.com:singledigit/pipelayer.git"),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
    )

    result_text = ""

    async for message in query(
        prompt=message_text,
        options=ClaudeAgentOptions(
            system_prompt=system_prompt,
            allowed_tools=["Read", "Write", "Edit", "Bash", "Glob", "Grep"],
            cwd=workspace,
            max_turns=30,
        ),
    ):
        if hasattr(message, "result"):
            result_text = str(message.result)
        elif hasattr(message, "content") and isinstance(message.content, str):
            result_text = message.content

    return result_text or "Done."
