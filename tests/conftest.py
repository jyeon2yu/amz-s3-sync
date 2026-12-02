"""Shared helpers: load the inline Lambda code straight from template.yaml.

The tests never call AWS: S3/SNS/SSM are mocked with moto, CloudWatch Logs
Insights and SNS publish are replaced by small fakes.
"""
import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "template.yaml"

# Never let a test reach a real AWS account
os.environ.update(
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",  # pragma: allowlist secret (dummy value for moto)
    AWS_SESSION_TOKEN="testing",
    AWS_DEFAULT_REGION="ap-northeast-2",
)


class _CfnLoader(yaml.SafeLoader):
    """YAML loader that tolerates CloudFormation tags (!Ref, !Sub, ...)."""


def _cfn_tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {"Fn::" + suffix: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {"Fn::" + suffix: loader.construct_sequence(node, deep=True)}
    return {"Fn::" + suffix: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _cfn_tag)


def load_template():
    with open(TEMPLATE, encoding="utf-8") as f:
        return yaml.load(f, Loader=_CfnLoader)


def inline_code(function_logical_id):
    return load_template()["Resources"][function_logical_id]["Properties"]["Code"]["ZipFile"]


@pytest.fixture
def template():
    return load_template()


@pytest.fixture
def load_lambda(monkeypatch, tmp_path):
    """load_lambda("SyncFunction", ENV=value, ...) -> freshly imported module."""

    def _load(function_logical_id, **env):
        for k, v in env.items():
            monkeypatch.setenv(k, str(v))
        path = tmp_path / f"{function_logical_id}.py"
        path.write_text(inline_code(function_logical_id), encoding="utf-8")
        spec = importlib.util.spec_from_file_location(function_logical_id, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return _load


@pytest.fixture
def fake_cfnresponse(monkeypatch):
    """cfnresponse is only available inside Lambda for inline code: provide a fake."""
    sent = []
    mod = types.ModuleType("cfnresponse")
    mod.SUCCESS, mod.FAILED = "SUCCESS", "FAILED"
    mod.send = lambda event, context, status, data, pid, reason=None: sent.append(
        {"RequestType": event["RequestType"], "status": status, "reason": reason})
    monkeypatch.setitem(sys.modules, "cfnresponse", mod)
    return sent


class FakeSNS:
    """Records publish() calls; optionally rejects non-ASCII subjects like a strict SNS."""

    class exceptions:  # noqa: N801 - mimic boto3 client attribute
        class InvalidParameterException(Exception):
            pass

    def __init__(self, reject_non_ascii_subject=False):
        self.sent = []
        self.reject = reject_non_ascii_subject

    def publish(self, **kw):
        if self.reject and not kw.get("Subject", "").isascii():
            raise self.exceptions.InvalidParameterException("Subject")
        self.sent.append(kw)


class FakeLogs:
    """Answers the notify Lambda's Logs Insights queries.

    copied: number of copy log lines; failed: {"AccessDenied": 2, ...}
    """

    def __init__(self, copied=0, failed=None):
        self.copied, self.failed, self.queries = copied, failed or {}, []

    def start_query(self, logGroupName, startTime, endTime, queryString, limit):
        self.queries.append({"group": logGroupName, "start": startTime, "end": endTime, "q": queryString})
        return {"queryId": str(len(self.queries) - 1)}

    def get_query_results(self, queryId):
        q = self.queries[int(queryId)]
        if 'status="failed"' in q["q"]:
            rows = [[{"field": "error", "value": k}, {"field": "n", "value": str(v)}] for k, v in self.failed.items()]
        else:
            rows = [[{"field": "n", "value": str(self.copied)}]] if self.copied else []
        return {"status": "Complete", "results": rows}
