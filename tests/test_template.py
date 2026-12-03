"""Static checks on template.yaml, the Git sync deployment file and the bucket policies."""
import json
import re

import pytest
import yaml

from conftest import ROOT, TEMPLATE

FUNCTIONS = ["SyncFunction", "NotifyFunction"]


@pytest.mark.parametrize("fn", FUNCTIONS)
def test_inline_code_compiles_and_stays_small(template, fn):
    """CloudFormation zips inline code (limit: 4 MB zipped); keep it small enough to read in one sitting."""
    code = template["Resources"][fn]["Properties"]["Code"]["ZipFile"]
    assert len(code.encode()) <= 20000
    compile(code, fn, "exec")


def test_template_is_ascii_only():
    """Korean in the template turned into ?? after upload once; keep it ASCII."""
    assert TEMPLATE.read_bytes().isascii()


def _pattern(template, name):
    return template["Parameters"][name]["AllowedPattern"]


@pytest.mark.parametrize("value, ok", [
    ("*", True), ("sales_kor", True), ("sales_hybris,sales_kor", True),
    ("sources/sales_kor/", False), ("sales_kor/", False), ("sales_kor, sales_pos", False),
    ("sales_*", False), ("*,sales_kor", False), ("", False),
])
def test_source_names_validation(template, value, ok):
    assert bool(re.fullmatch(_pattern(template, "SourceNames"), value)) is ok


@pytest.mark.parametrize("value, ok", [
    ("live_rawdata_to_azuredbx/", True), ("other_root/", True),
    ("", False), ("live_rawdata_to_azuredbx", False), ("/x/", False), ("a/b/", False),
])
def test_dest_root_validation(template, value, ok):
    assert bool(re.fullmatch(_pattern(template, "DestRoot"), value)) is ok


def test_dest_root_default_and_sources_rejected(template):
    assert template["Parameters"]["DestRoot"]["Default"] == "live_rawdata_to_azuredbx/"
    assert template["Rules"]["ProtectDevSources"]["Assertions"][0]["Assert"] == {
        "Fn::Not": [{"Fn::Equals": [{"Fn::Ref": "DestRoot"}, "sources/"]}]}


def test_same_bucket_is_rejected(template):
    assert "DifferentBuckets" in template["Rules"]


def test_sync_role_least_privilege(template):
    stmts = template["Resources"]["SyncRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    by_action = {json.dumps(statement["Action"]): statement["Resource"] for statement in stmts}
    assert by_action['"s3:GetObject"'] == {"Fn::Sub": "arn:aws:s3:::${SourceBucket}/sources/*"}
    assert by_action['"s3:PutObject"'] == {
        "Fn::Sub": "arn:aws:s3:::${DestBucket}/${DestRoot}*"}


def test_sync_concurrency_default_does_not_reserve(template):
    """Reserving concurrency fails the deploy on accounts limited to 10 (it happened); default must be 0."""
    assert template["Parameters"]["SyncMaxConcurrency"]["Default"] == 0
    assert template["Conditions"]["LimitSyncConcurrency"] == {
        "Fn::Not": [{"Fn::Equals": [{"Fn::Ref": "SyncMaxConcurrency"}, 0]}]}
    assert "ReservedConcurrentExecutions" in template["Resources"]["SyncFunction"]["Properties"]  # still available


EXPECTED_RESOURCES = {
    "SyncFunction", "SyncLogGroup", "SyncRole", "SyncInvokeConfig", "ObjectCreatedRule", "SyncInvokePermission",
    "NotifyFunction", "NotifyLogGroup", "NotifyRole", "NotifyTopic", "DailyReportRule", "DailyReportPermission",
    "FailureDigestRule", "FailureDigestPermission", "NotifyErrorsAlarm", "ProjectResourceGroup",
}


def test_only_the_needed_resources(template):
    """Guard against resources creeping back in; update this list on purpose."""
    assert set(template["Resources"]) == EXPECTED_RESOURCES


def test_topic_has_no_subscriptions_in_template(template):
    """Recipients live in the SNS console, never in this public repository."""
    assert "Subscription" not in template["Resources"]["NotifyTopic"]["Properties"]


def test_deployment_file_matches_template(template):
    dep = yaml.safe_load((ROOT / "deployment" / "dev.yaml").read_text(encoding="utf-8"))
    assert set(dep["parameters"]) <= set(template["Parameters"])
    missing = {name for name, spec in template["Parameters"].items() if "Default" not in spec} - set(dep["parameters"])
    assert not missing


SENSITIVE = [
    r"arn:aws:[a-z0-9-]+:[a-z0-9-]*:\d{12}",   # ARN with an account id
    r"(?<!\d)\d{12}(?!\d)",                     # bare account id
    r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}",       # access keys
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
]


@pytest.mark.parametrize("path", sorted((ROOT / "policies").glob("*.json")) + [ROOT / "deployment" / "dev.yaml"],
                         ids=lambda path: path.name)
def test_committed_config_has_no_account_ids_or_keys(path):
    text = path.read_text(encoding="utf-8")
    for pat in SENSITIVE:
        assert not re.search(pat, text), f"{path.name} matches {pat}"
    assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}", text), "email address committed"


@pytest.mark.parametrize("name", ["prd-bucket-policy.json", "dev-bucket-policy.json"])
def test_bucket_policies_use_role_placeholder(name):
    policy = json.loads((ROOT / "policies" / name).read_text())
    principals = [statement["Principal"] for statement in policy["Statement"] if statement["Effect"] == "Allow"]
    assert principals and all(principal == {"AWS": "<SYNC_ROLE_ARN>"} for principal in principals)
    assert any(statement["Sid"] == "DenyInsecureTransport" for statement in policy["Statement"])


def eventbridge_wildcard_matches(pattern, value):
    """EventBridge wildcard filter: "*" matches any characters (including "/"), everything else is literal."""
    return re.fullmatch(".*".join(map(re.escape, pattern.split("*"))), value) is not None


@pytest.mark.parametrize("key, reaches_lambda", [
    ("sources/sales_kor/20261201/data/a.csv", True),
    ("sources/sales_kor/20261201/data/sub/b.csv", True),
    ("sources/sales_kor/latest/data/c.csv", True),       # passes the filter; the Lambda's regex skips it
    ("sources/sales_kor/20261201/meta/d.csv", False),
    ("sources/sales_kor/report.csv", False),
    ("other/sales_kor/20261201/data/e.csv", False),
])
def test_eventbridge_filter_only_sends_data_paths(template, key, reaches_lambda):
    key_filter = template["Resources"]["ObjectCreatedRule"]["Properties"]["EventPattern"]["detail"]["object"]["key"]
    assert key_filter == [{"wildcard": "sources/*/*/data/*"}]
    assert eventbridge_wildcard_matches(key_filter[0]["wildcard"], key) is reaches_lambda


def test_eventbridge_filter_is_wider_than_lambda_rule(template, load_lambda):
    """Every key the Lambda copies must pass the EventBridge filter (otherwise it would never arrive)."""
    sync_lambda = load_lambda("SyncFunction", SOURCE_BUCKET="prd", DEST_BUCKET="dev", DEST_ROOT="root/",
                              SOURCE_NAMES="*")
    for key in ("sources/a/20261201/data/x.csv", "sources/a/20261201/data/b/c/y.csv", "sources/a-b/20991231/data/z"):
        assert sync_lambda.TARGET_KEY_PATTERN.match(key)
        assert eventbridge_wildcard_matches("sources/*/*/data/*", key)
