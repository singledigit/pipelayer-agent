"""Pipelayer Agent — single CDK stack for all infrastructure.

Replaces both the SAM template and `agentcore launch` with one `cdk deploy`.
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

AGENT_DIR = str(Path(__file__).resolve().parent / "agent")
FUNCTIONS_DIR = str(Path(__file__).resolve().parent / "functions")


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
            description="Comma-separated Telegram user IDs authorized to use the bot",
        )

        dev_bucket_name = cdk.CfnParameter(
            self, "DevBucketName",
            type="String",
            default="pipelayer-dev-preview",
            description="S3 bucket name for dev preview deployments",
        )

        # ── S3 Dev Preview Bucket (private, served via CloudFront) ─
        dev_preview_bucket = s3.Bucket(
            self, "DevPreviewBucket",
            bucket_name=dev_bucket_name.value_as_string,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )

        # ── CloudFront Function (directory → index.html) ───────────
        url_rewrite_fn = cloudfront.Function(
            self, "UrlRewriteFunction",
            code=cloudfront.FunctionCode.from_inline("""
function handler(event) {
    var request = event.request;
    var uri = request.uri;
    if (uri.endsWith('/')) {
        request.uri += 'index.html';
    }
    return request;
}
"""),
            runtime=cloudfront.FunctionRuntime.JS_2_0,
        )

        # ── CloudFront Distribution ─────────────────────────────
        dev_distribution = cloudfront.Distribution(
            self, "DevPreviewDistribution",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(dev_preview_bucket),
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
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=403,
                    response_page_path="/index.html",
                    response_http_status=200,
                ),
            ],
        )

        # ── Secrets Manager for GitHub deploy key ───────────────
        deploy_key_secret = secretsmanager.Secret(
            self, "DeployKeySecret",
            secret_name="pipelayer/github-deploy-key",
            description="SSH deploy key for pushing to singledigit/pipelayer",
            secret_string_value=cdk.SecretValue.unsafe_plain_text(
                '{"private_key": "PLACEHOLDER"}'
            ),
        )

        # ── AgentCore Runtime (replaces `agentcore launch`) ─────
        # CDK builds the Docker image, pushes to ECR, and wires
        # the URI into the Runtime resource — all in one deploy.
        agent_runtime = agentcore.Runtime(
            self, "PipelayerRuntime",
            runtime_name="pipelayer_agent",
            agent_runtime_artifact=agentcore.AgentRuntimeArtifact.from_asset(AGENT_DIR),
            protocol_configuration=agentcore.ProtocolType.HTTP,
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
            description="Pipelayer Telegram agent — Claude via Bedrock AgentCore",
            lifecycle_configuration=agentcore.LifecycleConfiguration(
                idle_runtime_session_timeout=cdk.Duration.minutes(15),
            ),
        )

        # Grant the runtime access to the deploy key secret
        deploy_key_secret.grant_read(agent_runtime)

        # Grant the runtime access to the dev preview bucket
        agent_runtime.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject", "s3:DeleteObject", "s3:ListBucket"],
                resources=[
                    dev_preview_bucket.bucket_arn,
                    f"{dev_preview_bucket.bucket_arn}/*",
                ],
            )
        )

        # Grant the runtime access to invoke Bedrock models and inference profiles
        agent_runtime.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                resources=[
                    "arn:aws:bedrock:*::foundation-model/*",
                    "arn:aws:bedrock:*:*:inference-profile/*",
                ],
            )
        )

        # ── Lambda: Worker (calls AgentCore) ────────────────────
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

        # Grant the worker permission to invoke the AgentCore runtime
        agent_runtime.grant_invoke(worker_fn)

        # ── Lambda: Webhook (fast 200, fires worker async) ──────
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

        webhook_resource = api.root.add_resource("webhook")
        webhook_resource.add_method(
            "POST",
            apigw.LambdaIntegration(webhook_fn),
        )

        # ── Outputs ─────────────────────────────────────────────
        cdk.CfnOutput(self, "WebhookUrl",
            description="URL to register as Telegram bot webhook",
            value=f"{api.url}webhook",
        )
        cdk.CfnOutput(self, "DevPreviewUrl",
            description="Dev preview URL (CloudFront)",
            value=f"https://{dev_distribution.distribution_domain_name}",
        )
        cdk.CfnOutput(self, "DevBucketNameOutput",
            description="Dev preview S3 bucket name",
            value=dev_preview_bucket.bucket_name,
        )
        cdk.CfnOutput(self, "DeployKeySecretArn",
            description="ARN of the deploy key secret",
            value=deploy_key_secret.secret_arn,
        )
        cdk.CfnOutput(self, "AgentRuntimeArn",
            description="ARN of the AgentCore runtime",
            value=agent_runtime.agent_runtime_arn,
        )
