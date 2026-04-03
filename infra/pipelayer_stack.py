"""Pipelayer Agent — unified CDK stack.

Deploys the complete Telegram → AgentCore pipeline in a single `cdk deploy`:
  - API Gateway + Lambda relay for Telegram webhooks
  - Bedrock AgentCore Runtime (container-based, built from agent/ directory)
  - S3 + CloudFront for per-user dev preview hosting
  - Secrets Manager for the GitHub deploy key
"""

from pathlib import Path

import aws_cdk as cdk
import aws_cdk.aws_bedrock_agentcore_alpha as agentcore
from aws_cdk import (
    aws_apigateway as apigw,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_s3 as s3,
    aws_secretsmanager as secretsmanager,
)
from constructs import Construct

# Paths relative to the repo root (one level up from infra/)
_REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = str(_REPO_ROOT / "app" / "pipelayer_agent")
FUNCTIONS_DIR = str(_REPO_ROOT / "functions")


class PipelayerStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # ── Parameters ──────────────────────────────────────────

        telegram_bot_token = cdk.CfnParameter(
            self, "TelegramBotToken",
            type="String",
            no_echo=True,
            description="Telegram bot token from @BotFather",
        )

        authorized_user_ids = cdk.CfnParameter(
            self, "AuthorizedUserIds",
            type="String",
            description="Comma-separated Telegram user IDs",
        )

        dev_bucket_name = cdk.CfnParameter(
            self, "DevBucketName",
            type="String",
            default="pipelayer-dev-preview",
            description="S3 bucket for dev preview deployments",
        )

        # ── Dev Preview: S3 + CloudFront ────────────────────────
        # Private bucket — all access goes through CloudFront OAC.

        dev_preview_bucket = s3.Bucket(
            self, "DevPreviewBucket",
            bucket_name=dev_bucket_name.value_as_string,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )

        # Rewrite trailing-slash requests to index.html so SPA
        # subpaths like /user-123/ resolve correctly.
        url_rewrite_fn = cloudfront.Function(
            self, "UrlRewriteFunction",
            code=cloudfront.FunctionCode.from_inline(
                "function handler(event) {"
                "  var req = event.request;"
                "  if (req.uri.endsWith('/')) req.uri += 'index.html';"
                "  return req;"
                "}"
            ),
            runtime=cloudfront.FunctionRuntime.JS_2_0,
        )

        dev_distribution = cloudfront.Distribution(
            self, "DevPreviewDistribution",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(
                    dev_preview_bucket,
                ),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                function_associations=[
                    cloudfront.FunctionAssociation(
                        function=url_rewrite_fn,
                        event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
                    ),
                ],
            ),
            default_root_object="index.html",
            # Return the SPA shell for missing keys (client-side routing)
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=403,
                    response_page_path="/index.html",
                    response_http_status=200,
                ),
            ],
        )

        # ── Secrets Manager ─────────────────────────────────────
        # Holds the SSH deploy key for pushing to the pipelayer repo.
        # After first deploy, store the real key with:
        #   aws secretsmanager put-secret-value --secret-id pipelayer/github-deploy-key \
        #     --secret-string '{"private_key": "<key>"}'

        deploy_key_secret = secretsmanager.Secret(
            self, "DeployKeySecret",
            secret_name="pipelayer/github-deploy-key",
            description="SSH deploy key for singledigit/pipelayer",
            secret_string_value=cdk.SecretValue.unsafe_plain_text(
                '{"private_key": "PLACEHOLDER"}'
            ),
        )

        # ── AgentCore Runtime ───────────────────────────────────
        # CDK's from_asset() builds the Docker image from agent/,
        # pushes it to an auto-managed ECR repo, and passes the
        # URI to the Runtime resource. No separate build pipeline.

        agent_runtime = agentcore.Runtime(
            self, "PipelayerRuntime",
            runtime_name="pipelayer_agent",
            agent_runtime_artifact=agentcore.AgentRuntimeArtifact.from_asset(AGENT_DIR),
            protocol_configuration=agentcore.ProtocolType.HTTP,
            description="Pipelayer Telegram agent — Claude via Bedrock AgentCore",
            lifecycle_configuration=agentcore.LifecycleConfiguration(
                idle_runtime_session_timeout=cdk.Duration.minutes(15),
            ),
            environment_variables={
                "TELEGRAM_BOT_TOKEN": telegram_bot_token.value_as_string,
                "AUTHORIZED_USER_IDS": authorized_user_ids.value_as_string,
                "DEV_BUCKET": dev_bucket_name.value_as_string,
                "DEV_CDN_DOMAIN": dev_distribution.distribution_domain_name,
                "GITHUB_DEPLOY_KEY_SECRET": deploy_key_secret.secret_arn,
                "GITHUB_REPO": "git@github.com:singledigit/pipelayer.git",
                "CLAUDE_CODE_USE_BEDROCK": "1",
                "WORKSPACE": "/tmp/pipelayer",
            },
        )

        # Runtime IAM permissions
        deploy_key_secret.grant_read(agent_runtime)

        agent_runtime.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject", "s3:DeleteObject", "s3:ListBucket"],
                resources=[
                    dev_preview_bucket.bucket_arn,
                    f"{dev_preview_bucket.bucket_arn}/*",
                ],
            )
        )

        agent_runtime.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                ],
                resources=[
                    "arn:aws:bedrock:*::foundation-model/*",
                    "arn:aws:bedrock:*:*:inference-profile/*",
                ],
            )
        )

        # ── Telegram Webhook Relay ──────────────────────────────
        # Two-Lambda pattern: webhook returns 200 to Telegram
        # immediately, then fires the worker async. The worker
        # invokes AgentCore with a stable session ID per user.

        worker_fn = lambda_.Function(
            self, "WorkerFunction",
            function_name="pipelayer-telegram-worker",
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="telegram_webhook.worker_handler",
            code=lambda_.Code.from_asset(FUNCTIONS_DIR),
            timeout=cdk.Duration.seconds(30),
            memory_size=128,
            environment={
                "AGENT_RUNTIME_ARN": agent_runtime.agent_runtime_arn,
            },
        )

        agent_runtime.grant_invoke(worker_fn)

        webhook_fn = lambda_.Function(
            self, "WebhookFunction",
            function_name="pipelayer-telegram-webhook",
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="telegram_webhook.handler",
            code=lambda_.Code.from_asset(FUNCTIONS_DIR),
            timeout=cdk.Duration.seconds(10),
            memory_size=128,
            environment={
                "WORKER_FN_ARN": worker_fn.function_arn,
                "AGENT_RUNTIME_ARN": agent_runtime.agent_runtime_arn,
            },
        )

        worker_fn.grant_invoke(webhook_fn)

        # ── API Gateway ─────────────────────────────────────────

        api = apigw.RestApi(
            self, "TelegramWebhookApi",
            rest_api_name="pipelayer-telegram-webhook",
        )

        api.root.add_resource("webhook").add_method(
            "POST",
            apigw.LambdaIntegration(webhook_fn),
        )

        # ── Stack Outputs ───────────────────────────────────────

        cdk.CfnOutput(self, "WebhookUrl",
            value=f"{api.url}webhook",
            description="Register this URL as the Telegram bot webhook",
        )
        cdk.CfnOutput(self, "DevPreviewUrl",
            value=f"https://{dev_distribution.distribution_domain_name}",
            description="CloudFront URL for dev previews",
        )
        cdk.CfnOutput(self, "AgentRuntimeArn",
            value=agent_runtime.agent_runtime_arn,
            description="AgentCore Runtime ARN",
        )
        cdk.CfnOutput(self, "DeployKeySecretArn",
            value=deploy_key_secret.secret_arn,
            description="Secrets Manager ARN for the GitHub deploy key",
        )
