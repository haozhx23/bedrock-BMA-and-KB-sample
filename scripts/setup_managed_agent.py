"""Create a deployment-owned session role for Bedrock Managed Agents."""

import json
import os

import boto3

from bedrock_sample.config import DATA, Settings
from bedrock_sample.deployment import assert_owned, load_state, resource_tags


def main():
    settings = Settings.load()
    account = boto3.client("sts", region_name=settings.region).get_caller_identity()["Account"]
    if os.getenv("DEMO_BMA_ROLE_ARN"):
        arn = os.environ["DEMO_BMA_ROLE_ARN"]
        if arn.split(":")[4] != account:
            raise ValueError("The configured BMA session role must belong to the current account.")
        print("Using DEMO_BMA_ROLE_ARN. This command does not manage that role.")
        return
    deployment = load_state(account, settings.region)
    iam = boto3.client("iam")
    name = f"{deployment['resource_prefix']}-{deployment['deployment_id']}-agent"
    tags = resource_tags(deployment)
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "bedrock-mantle.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-mantle:*:{account}:*"},
                },
            }
        ],
    }
    try:
        role = iam.get_role(RoleName=name)["Role"]
        assert_owned(iam.list_role_tags(RoleName=name)["Tags"], deployment, "BMA session role")
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=json.dumps(trust))
    except iam.exceptions.NoSuchEntityException:
        role = iam.create_role(
            RoleName=name,
            AssumeRolePolicyDocument=json.dumps(trust),
            Description="Bedrock Managed Agents inference for the Agentic RAG demo",
            Tags=[{"Key": key, "Value": value} for key, value in tags.items()],
        )["Role"]
    iam.put_role_policy(
        RoleName=name,
        PolicyName="demo-model-inference",
        PolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": "bedrock-mantle:CreateInference",
                        "Resource": "*",
                        "Condition": {
                            "StringEquals": {
                                "bedrock-mantle:Model": [
                                    os.getenv("DEMO_LUNA_MODEL_ID") or "openai.gpt-5.6-luna",
                                    os.getenv("DEMO_TERRA_MODEL_ID") or "openai.gpt-5.6-terra",
                                ]
                            }
                        },
                    }
                ],
            }
        ),
    )
    state = {
        "role_name": name,
        "role_arn": role["Arn"],
        "region": settings.region,
        "project": deployment["project"],
        "deployment_id": deployment["deployment_id"],
    }
    (DATA / "managed-agent.json").write_text(json.dumps(state, indent=2))
    print(f"BMA inference role ready: {role['Arn']}")


if __name__ == "__main__":
    main()
