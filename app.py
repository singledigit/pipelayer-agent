#!/usr/bin/env python3
"""CDK app entry point for the Pipelayer Agent infrastructure."""

import aws_cdk as cdk

from infra.pipelayer_stack import PipelayerStack

app = cdk.App()

PipelayerStack(
    app,
    "PipelayerAgentStack",
    stack_name="pipelayer-agent-infra",
    env=cdk.Environment(region="us-west-2"),
)

app.synth()
