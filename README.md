# Pipelayer Agent

A Telegram bot that lets pipelayers request changes to the [Pipelayer Calculator](https://github.com/singledigit/pipelayer) PWA using plain English. The bot uses Claude via Amazon Bedrock AgentCore to analyze code, make changes, validate them, deploy previews, and merge on approval.

## Architecture

```mermaid
graph TD
    TG[Telegram] --> APIGW[API Gateway]
    APIGW --> LB[Lambda]
    LB --> AC[AgentCore Runtime]
    AC --> Bedrock[Amazon Bedrock]
    AC --> SM[Secrets Manager]
    AC --> GH[GitHub]
    AC --> S3[S3 + CloudFront]
    AC --> TG
```

Everything is defined in a single CDK stack — one `cdk deploy` creates all infrastructure including the AgentCore Runtime, Lambda functions, API Gateway, S3 bucket, CloudFront distribution, and Secrets Manager secret.

## Request Flow

```mermaid
sequenceDiagram
    participant U as Pipelayer
    participant T as Telegram
    participant WH as Webhook Lambda
    participant AC as AgentCore Runtime
    participant C as Claude

    U->>T: "Make the font bigger"
    T->>WH: POST /webhook
    WH->>AC: invoke_agent_runtime (session ID)
    AC-->>WH: accepted (650ms)
    WH-->>T: 200 OK
    AC->>T: 🤔 Thinking…
    AC->>T: 🔐 Setting up environment…
    AC->>T: 📦 Syncing latest code…
    AC->>T: ✅ Preview live at https://...
    AC->>C: user message + system prompt
    C->>C: edit code → validate → build → deploy
    AC->>T: "Changes deployed to preview — refresh to see updates"
    U->>T: "ship it"
    T->>WH: POST /webhook
    WH->>AC: invoke_agent_runtime (same session)
    C->>C: merge to main → clean up preview
    AC->>T: "Pushed to production — changes deploying, may take a few minutes"
```

## Project Structure

```
.
├── app/                          # Agent application code
│   └── pipelayer_agent/          # AgentCore container agent
│       ├── Dockerfile            # Multi-stage build (~230 MB compressed)
│       ├── pyproject.toml        # Agent Python dependencies
│       ├── requirements.txt      # Pip requirements (used by Dockerfile)
│       ├── main.py               # AgentCore entry point (async task pattern)
│       └── lib/                  # Supporting modules
│           ├── agent.py          # Claude SDK orchestration + workspace setup
│           ├── auth.py           # Telegram message parsing + authorization
│           ├── config.py         # Environment variable configuration
│           └── models.py         # Data models
├── functions/                    # Lambda function
│   └── telegram_webhook.py      # Webhook → AgentCore relay
├── infra/                        # CDK infrastructure
│   └── pipelayer_stack.py        # All AWS resources in one stack
├── agentcore/                    # AgentCore CLI configuration
│   └── agentcore.json            # Agent, memory, and credential specs
├── app.py                        # CDK app entry point
├── cdk.json                      # CDK configuration
└── requirements.txt              # CDK Python dependencies
```

## Key Design Decisions

- **Async entrypoint pattern**: The AgentCore `@app.entrypoint` returns immediately after spawning a background thread. This keeps `invoke_agent_runtime` fast (~650ms) so the webhook Lambda can return 200 to Telegram within its timeout window.
- **Session affinity**: Each Telegram user gets a stable `runtimeSessionId`, so subsequent messages reuse the same container. The workspace (git repo, node_modules) persists across messages.
- **Conversation history**: Prior exchanges are appended to the system prompt so Claude remembers context within a session.
- **CDK `from_asset()`**: The AgentCore Runtime container is built from the `app/pipelayer_agent/` directory by CDK — no separate ECR push or build pipeline needed.

## Prerequisites

- Python 3.11+
- [AWS CDK CLI](https://docs.aws.amazon.com/cdk/v2/guide/getting-started.html) (`npm install -g aws-cdk`)
- Docker or [Finch](https://github.com/runfinch/finch) (for building the agent container)
- AWS credentials configured

## Deploy

```bash
# Install CDK dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Bootstrap CDK (first time only)
cdk bootstrap

# Deploy
cdk deploy \
  --parameters TelegramBotToken=YOUR_BOT_TOKEN \
  --parameters AuthorizedUserIds=COMMA_SEPARATED_IDS \
  --parameters TelegramWebhookSecret=YOUR_WEBHOOK_SECRET \
  --parameters DevBucketName=pipelayer-dev-preview
```

After deploy, register the Telegram webhook:

```bash
WEBHOOK_URL=$(aws cloudformation describe-stacks \
  --stack-name pipelayer-agent-infra \
  --query "Stacks[0].Outputs[?OutputKey=='WebhookUrl'].OutputValue" \
  --output text)

curl -s "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook?url=${WEBHOOK_URL}&secret_token=${TELEGRAM_WEBHOOK_SECRET}"
```

## Operations

### Stopping a Runtime Session

After deploying code changes, existing AgentCore sessions keep running the old code until they terminate. To force a session to pick up new code immediately:

```python
import boto3

session = boto3.Session(profile_name="demo", region_name="us-west-2")
client = session.client("bedrock-agentcore")

client.stop_runtime_session(
    agentRuntimeArn="YOUR_RUNTIME_ARN",
    runtimeSessionId="telegram-user-session-id-USER_ID",
    qualifier="DEFAULT",
)
```

Get the runtime ARN from the stack outputs:

```bash
aws cloudformation describe-stacks \
  --stack-name pipelayer-agent-infra \
  --query "Stacks[0].Outputs[?OutputKey=='AgentRuntimeArn'].OutputValue" \
  --output text
```

The next message from that user will spin up a fresh microVM with the latest deployed code.

### Gotchas

- **Webhook secret must use allowed characters only.** Telegram's `secret_token` accepts `A-Za-z0-9_-` (1-256 chars). Special characters will cause `setWebhook` to fail.
- **API Gateway header casing is unpredictable.** The Lambda does a case-insensitive lookup for `X-Telegram-Bot-Api-Secret-Token`. Don't assume lowercase.
- **Queued messages flood after a fix.** If the webhook returns non-200 (e.g., 403 from a secret mismatch), Telegram retries with exponential backoff. When you fix the issue, all queued messages arrive at once. Stop the session after fixing to get a clean slate.
- **Session lifecycle.** Sessions idle-terminate after 15 minutes (configurable). Max lifetime is 8 hours. Use `stop_runtime_session` to force immediate termination.

## Post-Deploy: GitHub Deploy Key

The agent needs SSH access to push code changes:

```bash
# Generate a deploy key
ssh-keygen -t ed25519 -f ~/.ssh/pipelayer_deploy_key -N "" -C "pipelayer-agent-deploy"

# Add the public key to GitHub repo → Settings → Deploy Keys (with write access)
cat ~/.ssh/pipelayer_deploy_key.pub

# Store the private key in Secrets Manager
PRIVATE_KEY=$(cat ~/.ssh/pipelayer_deploy_key)
aws secretsmanager put-secret-value \
  --secret-id pipelayer/github-deploy-key \
  --secret-string "{\"private_key\": $(echo "$PRIVATE_KEY" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.read()))')}"
```

## Tear Down

```bash
cdk destroy
```
