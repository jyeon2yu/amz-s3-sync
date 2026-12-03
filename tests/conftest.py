"""Shared helpers: load the inline Lambda code straight from template.yaml.

The tests never call AWS: S3/SNS/SSM are mocked with moto, CloudWatch Logs
Insights and SNS publish are replaced by small fakes.
"""
import importlib.util
import os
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
    with open(TEMPLATE, encoding="utf-8") as template_file:
        return yaml.load(template_file, Loader=_CfnLoader)


def inline_code(function_logical_id):
    return load_template()["Resources"][function_logical_id]["Properties"]["Code"]["ZipFile"]


@pytest.fixture
def template():
    return load_template()


@pytest.fixture
def load_lambda(monkeypatch, tmp_path):
    """load_lambda("SyncFunction", ENV=value, ...) -> freshly imported module."""

    def _load(function_logical_id, **env):
        for name, value in env.items():
            monkeypatch.setenv(name, str(value))
        path = tmp_path / f"{function_logical_id}.py"
        path.write_text(inline_code(function_logical_id), encoding="utf-8")
        spec = importlib.util.spec_from_file_location(function_logical_id, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return _load


class FakeSNS:
    """Records publish() calls; optionally rejects non-ASCII subjects like a strict SNS."""

    class exceptions:  # noqa: N801 - mimic boto3 client attribute
        class InvalidParameterException(Exception):  # noqa: N818 - same name as the boto3 exception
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

    def start_query(self, **query_args):  # boto3 keyword names (logGroupName, startTime, ...)
        self.queries.append({"group": query_args["logGroupName"], "start": query_args["startTime"],
                             "end": query_args["endTime"], "query": query_args["queryString"]})
        return {"queryId": str(len(self.queries) - 1)}

    def get_query_results(self, **query_args):
        query = self.queries[int(query_args["queryId"])]
        if 'status="failed"' in query["query"]:
            rows = [[{"field": "error", "value": code}, {"field": "total", "value": str(count)}]
                    for code, count in self.failed.items()]
        else:
            rows = [[{"field": "total", "value": str(self.copied)}]] if self.copied else []
        return {"status": "Complete", "results": rows}
