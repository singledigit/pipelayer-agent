# Pipelayer Agent

A Telegram bot that lets pipelayers request changes to the [Pipelayer Calculator](https://github.com/singledigit/pipelayer) PWA using plain English. The bot uses Claude via Amazon Bedrock AgentCore to analyze code, make changes, validate them, deploy previews, and merge on approval.

## Architecture

```mermaid
graph LR
    TG[Telegram] -->|POST /webhook| APIGW[API Gateway]
    APIGW --> WH[Webhook Lambda]
    WH -->|async invoke| WK[Worker Lambda]
    WK -->|invoke_agent_runtime<br/>session-per-user| AC[AgentCore Runtime]
    AC --> Claude[Claude Agent SDK]
    Claude -->|git, npm, aws| Tools[Read / Write / Edit / Bash]
    AC -->|status updates + results| TG
    Tools -->|s3 sync| S3[S3 + CloudFront<br/>Dev Preview]
```

Everything is defined in a single CDK stack — one `cdk deploy` creates all infrastructure including the AgentCore Runtime, Lambda functions, API Gateway, S3 bucket, CloudFront distribution, and Secrets Manager secret.

## Request Flow

```mermaid
sequenceDiagram
    participant U as Pipelayer
    participant T as Telegram
    participant WH as Webhook Lambda
    participant WK as Worker Lambda
    participant AC as AgentCore Runtime
    participant C as Claude

    U->>T: "Make the font bigger"
    T->>WH: POST /webhook
    WH-->>T: 200 OK
    WH--)WK: async invoke
    WK->>AC: invoke_agent_runtime (session ID)
    AC-->>WK: accepted (650ms)
    AC->>T: 🤔 Thinking…
    AC->>T: 🔐 Setting up environment…
    AC->>T: 📦 Syncing latest code…
    AC->>T: ✅ Preview live at https://...
    AC->>C: user message + system prompt
    C->>C: edit code → validate → build → deploy
    AC->>T: "Changes deployed to preview — refresh to see updates"
    U->>T: "ship it"
    T->>WH: POST /webhook
    WH--)WK: async invoke
    WK->>AC: invoke_agent_runtime (same session)
    C->>C: merge to main → clean up preview
    AC->>T: "Pushed to production — may take 10 min for Amplify"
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
├── functions/                    # Lambda functions
│   └── telegram_webhook.py      # Two-Lambda async relay pattern
├── infra/                        # CDK infrastructure
│   └── pipelayer_stack.py        # All AWS resources in one stack
├── agentcore/                    # AgentCore CLI configuration
│   └── agentcore.json            # Agent, memory, and credential specs
├── app.py                        # CDK app entry point
├── cdk.json                      # CDK configuration
└── requirements.txt              # CDK Python dependencies
```

## Key Design Decisions

- **Async entrypoint pattern**: The AgentCore `@app.entrypoint` returns immediately after spawning a background thread. This keeps `invoke_agent_runtime` fast (~650ms) while the agent works for minutes in the background.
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
  --parameters DevBucketName=pipelayer-dev-preview
```

After deploy, register the Telegram webhook:

```bash
WEBHOOK_URL=$(aws cloudformation describe-stacks \
  --stack-name pipelayer-agent-infra \
  --query "Stacks[0].Outputs[?OutputKey=='WebhookUrl'].OutputValue" \
  --output text)

curl -s "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook?url=${WEBHOOK_URL}"
```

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

## Local Development

```bash
# Install the AgentCore CLI
npm install -g @aws/agentcore

# Start the local dev server (builds and runs the container)
agentcore dev

# In another terminal, test with a sample payload
agentcore dev "hello"
```

The agent expects Telegram webhook payloads in production. For local dev, simple `{"prompt": "..."}` payloads (what `agentcore dev "hello"` sends) return a health check response. To test the full Telegram flow locally, send a properly structured payload:

```bash
curl -X POST http://localhost:8080/invocations \
  -H "Content-Type: application/json" \
  -d '{"message": {"message_id": 1, "chat": {"id": 123}, "from": {"id": YOUR_USER_ID}, "text": "hello", "date": 0}}'
```

## Tear Down

```bash
cdk destroy
```
