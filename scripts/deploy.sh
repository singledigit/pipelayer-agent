#!/bin/bash
set -euo pipefail

# Pipelayer Agent deployment script
# Usage: ./scripts/deploy.sh

PROFILE="demo"
REGION="us-west-2"
STACK_NAME="pipelayer-agent-infra"
TELEGRAM_BOT_TOKEN="${TELEGRAM_BOT_TOKEN:-}"
AUTHORIZED_USER_IDS="${AUTHORIZED_USER_IDS:-}"

if [ -z "$TELEGRAM_BOT_TOKEN" ] || [ -z "$AUTHORIZED_USER_IDS" ]; then
    echo "Error: Set TELEGRAM_BOT_TOKEN and AUTHORIZED_USER_IDS environment variables"
    echo "Example:"
    echo "  export TELEGRAM_BOT_TOKEN=your-token"
    echo "  export AUTHORIZED_USER_IDS=123456789"
    exit 1
fi

echo "=== Deploying SAM infrastructure ==="
cd infra
sam build --profile "$PROFILE"
sam deploy \
    --profile "$PROFILE" \
    --parameter-overrides \
        "TelegramBotToken=$TELEGRAM_BOT_TOKEN" \
        "AuthorizedUserIds=$AUTHORIZED_USER_IDS" \
        "DevBucketName=pipelayer-dev-preview"

echo ""
echo "=== Getting stack outputs ==="
WEBHOOK_URL=$(aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --profile "$PROFILE" \
    --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='WebhookUrl'].OutputValue" \
    --output text)

DEV_PREVIEW_URL=$(aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --profile "$PROFILE" \
    --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='DevPreviewUrl'].OutputValue" \
    --output text)

DEPLOY_KEY_SECRET_ARN=$(aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --profile "$PROFILE" \
    --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='DeployKeySecretArn'].OutputValue" \
    --output text)

echo "Webhook URL: $WEBHOOK_URL"
echo "Dev Preview URL: $DEV_PREVIEW_URL"
echo "Deploy Key Secret ARN: $DEPLOY_KEY_SECRET_ARN"

echo ""
echo "=== Registering Telegram webhook ==="
curl -s "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook?url=${WEBHOOK_URL}"

echo ""
echo ""
echo "=== Done ==="
echo "Next steps:"
echo "1. Store the deploy key in Secrets Manager:"
echo "   aws secretsmanager put-secret-value --secret-id pipelayer/github-deploy-key \\"
echo "     --secret-string '{\"private_key\": \"<contents of deploy key>\"}' \\"
echo "     --profile $PROFILE --region $REGION"
echo ""
echo "2. Deploy the AgentCore agent (from agent/ directory):"
echo "   bedrock-agentcore deploy"
echo ""
echo "3. Update the SAM stack with the AgentCore ARN:"
echo "   sam deploy --parameter-overrides AgentRuntimeArn=<arn>"
