# Pipelayer Agent

A Telegram bot that lets pipelayers request changes to the [Pipelayer Calculator](https://github.com/singledigit/pipelayer) PWA using plain English. The bot uses Claude via Amazon Bedrock AgentCore to make code changes, validate them, deploy previews, and merge on approval.

## Architecture

```
Telegram → API Gateway → Webhook Lambda → Worker Lambda → AgentCore Runtime (Docker)
                                                                ↓
                                                          Claude Agent SDK
                                                                ↓
                                                    Git clone → edit → validate → S3 preview
```

All infrastructure is defined in a single CDK stack — no separate CLI deploys.

## Project Structure

```
.
├── agent/                    # AgentCore container
│   ├── Dockerfile
│   ├── requirements.txt
│   └── pipelayer_agent/
├── functions/                # Lambda functions
│   └── telegram_webhook.py
├── app.py                    # CDK entry point
├── pipelayer_stack.py        # CDK stack
├── cdk.json
└── requirements.txt          # CDK deps
```

## Prerequisites

- Python 3.11+
- [AWS CDK CLI](https://docs.aws.amazon.com/cdk/v2/guide/getting-started.html) (`npm install -g aws-cdk`)
- Docker (for building the agent container)
- AWS credentials configured (profile: `demo`)

## Deploy

```bash
# Install CDK dependencies
pip install -r requirements.txt

# Bootstrap CDK (first time only)
cdk bootstrap --profile demo

# Deploy everything
cdk deploy \
  --profile demo \
  --parameters TelegramBotToken=YOUR_BOT_TOKEN \
  --parameters AuthorizedUserIds=123456789 \
  --parameters DevBucketName=pipelayer-dev-preview
```

This single command creates: S3 bucket, Secrets Manager secret, ECR repo, Docker image build + push, AgentCore Runtime, Lambda functions, and API Gateway.

After deploy, register the Telegram webhook:

```bash
# Grab the webhook URL from stack outputs
WEBHOOK_URL=$(aws cloudformation describe-stacks \
  --stack-name pipelayer-agent-infra \
  --profile demo --region us-west-2 \
  --query "Stacks[0].Outputs[?OutputKey=='WebhookUrl'].OutputValue" \
  --output text)

# Register with Telegram
curl -s "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook?url=${WEBHOOK_URL}"
```

## Post-Deploy: GitHub Deploy Key

The agent needs SSH access to push code. After the first deploy:

```bash
aws secretsmanager put-secret-value \
  --secret-id pipelayer/github-deploy-key \
  --secret-string '{"private_key": "<contents of your deploy key>"}' \
  --profile demo --region us-west-2
```

## Local Development

The agent can be run locally using the AgentCore CLI:

```bash
cd agent
pip install -r requirements.txt
agentcore dev
```

## Tear Down

```bash
cdk destroy --profile demo
```

---

## Using the Bot (for Pipelayers)

This section is for the people actually using the bot — you don't need to know anything about coding.

### Install Telegram

- **iPhone**: App Store → search "Telegram" → Get
- **Android**: Play Store → search "Telegram" → Install
- **Computer**: https://telegram.org

Create an account with your phone number.

### Get Your Telegram User ID

1. Open Telegram
2. Search for **@userinfobot**
3. Tap **Start**
4. The bot replies with your info — the number next to **Id** is your User ID
5. Send that number to Eric so he can add you to the approved list

### Find the Bot

1. Search for **@pipe_layer_bot** in Telegram (or go to https://t.me/pipe_layer_bot)
2. Tap **Start**

### Tell the Bot What You Want

Type what you want changed in plain English. Be specific.

Good examples:
- "The rolling offset calculator should show the result in feet and inches, not just decimal feet"
- "Add a button to clear all the fields on the trench calculator"
- "The text on the slope calculator is too small to read in the sun, make it bigger"
- "The Manning calculator should default to PVC since that's what we use most"

Less helpful (but the bot will ask you to clarify):
- "Fix the calculator" — which one? what's wrong?
- "Make it better" — what specifically?

### Review and Approve

1. The bot replies **"⏳ Working on your request…"**
2. After a minute or two, it sends a **preview link**
3. Try it out in your browser

Then:
- **Looks good?** Reply "ship it" or "approve" — changes go live
- **Not quite right?** Tell the bot what to fix — it'll send a new preview
- **Totally wrong?** Say "never mind" or "cancel" — nothing gets saved

### Tips

- Be specific about which calculator (Rolling Offset, Fitting Takeout, Slope & Grade, Manning, Hazen-Williams, Pipe Volume, NPS Lookup, Trench & Bedding, Thermal Expansion)
- Describe what you see vs what you expect
- One change at a time works best
- You can't break anything — the bot tests everything before showing it to you
- Refresh the preview link if it looks stale

### Need Help?

If the bot isn't responding or something seems off — text Eric.
