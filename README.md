# Pipelayer Agent

A Telegram bot that lets pipelayers request changes to the [Pipelayer Calculator](https://github.com/singledigit/pipelayer) PWA using plain English. The bot uses Claude via Amazon Bedrock AgentCore to analyze code, make changes, validate them, deploy previews, and merge on approval.

## Architecture

```
Telegram → API Gateway → Webhook Lambda (returns 200)
                              ↓ async
                         Worker Lambda
                              ↓ invoke_agent_runtime (session-per-user)
                         AgentCore Runtime (Docker container)
                              ↓
                         Claude Agent SDK
                              ↓
                    git clone → edit → validate → build → S3 preview
                              ↓
                    Telegram Bot API (status updates + results)
```

Everything is defined in a single CDK stack — one `cdk deploy` creates all infrastructure including the AgentCore Runtime, Lambda functions, API Gateway, S3 bucket, CloudFront distribution, and Secrets Manager secret.

## Project Structure

```
.
├── agent/                        # AgentCore container
│   ├── Dockerfile                # Multi-stage build (~230 MB compressed)
│   ├── requirements.txt          # Agent Python dependencies
│   └── pipelayer_agent/          # Agent application code
│       ├── main.py               # AgentCore entry point (async task pattern)
│       ├── agent.py              # Claude SDK orchestration + workspace setup
│       ├── auth.py               # Telegram message parsing + authorization
│       ├── config.py             # Environment variable configuration
│       └── models.py             # Data models
├── functions/                    # Lambda functions
│   └── telegram_webhook.py      # Two-Lambda async relay pattern
├── infra/                        # CDK infrastructure
│   └── pipelayer_stack.py        # All AWS resources in one stack
├── app.py                        # CDK app entry point
├── cdk.json                      # CDK configuration
└── requirements.txt              # CDK Python dependencies
```

## Key Design Decisions

- **Async entrypoint pattern**: The AgentCore `@app.entrypoint` returns immediately after spawning a background thread. This keeps `invoke_agent_runtime` fast (~650ms) while the agent works for minutes in the background.
- **Session affinity**: Each Telegram user gets a stable `runtimeSessionId`, so subsequent messages reuse the same container. The workspace (git repo, node_modules) persists across messages.
- **Conversation history**: Prior exchanges are appended to the system prompt so Claude remembers context within a session.
- **CDK `from_asset()`**: The AgentCore Runtime container is built from the `agent/` directory by CDK — no separate ECR push or build pipeline needed.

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
cd agent
pip install -r requirements.txt
agentcore dev
```

## Tear Down

```bash
cdk destroy
```
