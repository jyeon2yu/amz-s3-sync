"""SubscribersFunction: SNS email subscriptions follow the SSM parameter list."""
import io
from contextlib import redirect_stdout

import boto3
import pytest
from moto import mock_aws

PARAM = "/amzn-s3-prd-to-dev-sync/notify-email"


@pytest.fixture
def env(load_lambda, fake_cfnresponse):
    with mock_aws():
        ssm, sns = boto3.client("ssm"), boto3.client("sns")
        topic = sns.create_topic(Name="notify")["TopicArn"]
        fn = load_lambda("SubscribersFunction", TOPIC_ARN=topic, EMAIL_PARAM=PARAM)

        def set_emails(value):
            ssm.put_parameter(Name=PARAM, Value=value, Type="SecureString", Overwrite=True)

        def emails():
            return sorted(s["Endpoint"] for s in sns.list_subscriptions_by_topic(TopicArn=topic)["Subscriptions"])

        def run(event):
            out = io.StringIO()
            with redirect_stdout(out):
                fn.handler(event, None)
            return out.getvalue()

        yield fn, set_emails, emails, run, fake_cfnresponse


def test_stack_create_subscribes_everyone(env):
    _, set_emails, emails, run, cfn = env
    set_emails("alice@corp.com, BOB@corp.com")
    run({"RequestType": "Create"})
    assert emails() == ["alice@corp.com", "bob@corp.com"]
    assert cfn[-1]["status"] == "SUCCESS"


def test_ssm_change_adds_and_removes(env):
    _, set_emails, emails, run, _ = env
    set_emails("alice@corp.com,bob@corp.com")
    run({"source": "aws.ssm"})
    set_emails("bob@corp.com,carol@corp.com")
    run({"source": "aws.ssm"})
    assert emails() == ["bob@corp.com", "carol@corp.com"]


def test_case_difference_is_not_a_duplicate(env):
    _, set_emails, emails, run, _ = env
    set_emails("alice@corp.com")
    run({"source": "aws.ssm"})
    set_emails("ALICE@corp.com")
    run({"source": "aws.ssm"})
    assert emails() == ["alice@corp.com"]


def test_logs_mask_addresses(env):
    _, set_emails, _, run, _ = env
    set_emails("alice@corp.com")
    out = run({"source": "aws.ssm"})
    assert "al***@corp.com" in out and "alice@corp.com" not in out


def test_empty_list_fails_the_stack_update(env):
    _, set_emails, _, run, cfn = env
    set_emails(" , ")
    run({"RequestType": "Update"})
    assert cfn[-1]["status"] == "FAILED" and PARAM in cfn[-1]["reason"]


def test_stack_delete_always_succeeds(env):
    _, _, _, run, cfn = env
    run({"RequestType": "Delete"})  # SSM parameter does not even exist
    assert cfn[-1]["status"] == "SUCCESS"


def test_pending_subscription_is_not_unsubscribed(env):
    fn, set_emails, _, run, _ = env
    set_emails("dave@corp.com")
    unsubscribed = []

    class Pages:
        def paginate(self, **kw):
            yield {"Subscriptions": [
                {"Protocol": "email", "Endpoint": "old@corp.com", "SubscriptionArn": "PendingConfirmation"},
                {"Protocol": "email", "Endpoint": "dave@corp.com", "SubscriptionArn": "arn:aws:sns:x:dave"},
            ]}

    fn.sns.get_paginator = lambda name: Pages()
    fn.sns.unsubscribe = lambda **kw: unsubscribed.append(kw)
    run({"source": "aws.ssm"})
    assert unsubscribed == []
