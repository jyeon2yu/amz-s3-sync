"""Shell scripts, run against a fake `aws` command (no AWS access)."""
import os
import stat
import subprocess

import pytest

from conftest import ROOT

FAKE_AWS_BACKFILL = r"""#!/bin/sh
case "$*" in
  *describe-stacks*)
    case "$*" in
      *SourceBucket*) echo "${SOURCE_BUCKET_PARAM-amzn-s3-prd-source}";;
      *DestBucket*) echo "${DEST_BUCKET_PARAM-amzn-s3-dev-source}";;
      *DestRoot*) echo "${DEST_ROOT_PARAM-live_rawdata_to_azuredbx/}";;
    esac;;
  *" s3 ls "*|"s3 ls "*)
    case "$3" in
      */sources/) printf '                           PRE sales_kor/\n';;
      *) for folder in 20230930 20231001 20261201 20261202 20991231 231001 261201 batch_01 "x y"; do
           printf '                           PRE %s/\n' "$folder"; done
         printf '2026-12-02 10:00:00        123 report.csv\n';;
    esac;;
  *"s3 sync"*) echo "SYNC|$3|$4" >&2;;
esac
"""


def fake_aws(tmp_path, script):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aws = bin_dir / "aws"
    aws.write_text(script)
    aws.chmod(aws.stat().st_mode | stat.S_IEXEC)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


def run(cmd, env, stdin=""):
    return subprocess.run(cmd, env=env, input=stdin, capture_output=True, text=True, cwd=ROOT)


def test_backfill_date_range_and_folders(tmp_path):
    env = fake_aws(tmp_path, FAKE_AWS_BACKFILL)
    env["END_DATE"] = "20261202"
    result = run(["bash", "scripts/backfill.sh"], env)
    assert result.returncode == 0, result.stderr
    pairs = sorted(tuple(line.split("|")[1:3]) for line in result.stderr.splitlines() if line.startswith("SYNC|"))
    src, dst = "s3://amzn-s3-prd-source/sources/sales_kor/", "s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/"
    date_folders = ["20231001", "20261201", "20261202"]  # yyyymmdd within 20231001 ~ 20261202
    assert pairs == sorted((f"{src}{folder}/data/", f"{dst}{folder}/data/") for folder in date_folders), pairs
    for excluded in ("20230930", "20991231", "231001", "261201", "batch_01", "x y", "report.csv"):
        assert not any(f"/{excluded}/" in path for pair in pairs for path in pair)
    assert not any("amzn-s3-dev-source/sources/" in dest_path for _, dest_path in pairs)  # dev's own sources/ untouched


def test_backfill_reads_buckets_from_stack(tmp_path):
    env = fake_aws(tmp_path, FAKE_AWS_BACKFILL)
    env.update(SOURCE_BUCKET_PARAM="renamed-prd", DEST_BUCKET_PARAM="renamed-dev", END_DATE="20261202")
    result = run(["bash", "scripts/backfill.sh", "sales_kor"], env)
    assert result.returncode == 0, result.stderr
    expected = ("SYNC|s3://renamed-prd/sources/sales_kor/20261201/data/"
                "|s3://renamed-dev/live_rawdata_to_azuredbx/sales_kor/20261201/data/")
    assert expected in result.stderr


def test_backfill_stops_without_bucket_names(tmp_path):
    env = fake_aws(tmp_path, FAKE_AWS_BACKFILL)
    env["SOURCE_BUCKET_PARAM"] = "None"   # stack not found / parameter missing
    result = run(["bash", "scripts/backfill.sh"], env)
    assert result.returncode != 0 and "SYNC|" not in result.stderr


@pytest.mark.parametrize("root", ["sources/", "live_rawdata_to_azuredbx", "/abs/"])
def test_backfill_refuses_dangerous_dest_root(tmp_path, root):
    env = fake_aws(tmp_path, FAKE_AWS_BACKFILL)
    env["DST_ROOT"] = root
    result = run(["bash", "scripts/backfill.sh"], env)
    assert result.returncode != 0 and "SYNC|" not in result.stderr


FAKE_AWS_LIFECYCLE = r"""#!/bin/sh
case "$*" in
  *describe-stacks*)
    case "$*" in
      *SourceBucket*) echo "${SOURCE_BUCKET_PARAM-amzn-s3-prd-source}";;
      *DestBucket*) echo "${DEST_BUCKET_PARAM-amzn-s3-dev-source}";;
      *DestRoot*) echo "${DEST_ROOT_PARAM-live_rawdata_to_azuredbx/}";;
    esac;;
  *get-bucket-lifecycle-configuration*) [ -n "$HAS_LC" ] && { echo '{"Rules":[]}'; exit 0; } || exit 254;;
  *get-bucket-versioning*) echo None;;
  *put-bucket-lifecycle-configuration*) echo "PUT $6";;
esac
"""


@pytest.mark.parametrize("has_existing, answer, expect_put", [
    ("", "yes", True), ("", "no", False), ("1", "yes", False),
])
def test_lifecycle_script_safeguards(tmp_path, has_existing, answer, expect_put):
    env = fake_aws(tmp_path, FAKE_AWS_LIFECYCLE)
    env["HAS_LC"] = has_existing
    result = run(["bash", "scripts/apply-dev-lifecycle.sh"], env, stdin=answer + "\n")
    assert ("PUT " in result.stdout) is expect_put
    if expect_put:
        assert '"Days": 90' in result.stdout and '"Prefix": "live_rawdata_to_azuredbx/"' in result.stdout
        assert '"Prefix": "sources/"' not in result.stdout


@pytest.mark.parametrize("prefix", ["sources/", "sources/sales_kor/", "live_rawdata_to_azuredbx", "/abs/"])
def test_lifecycle_refuses_dev_sources_prefix(tmp_path, prefix):
    env = fake_aws(tmp_path, FAKE_AWS_LIFECYCLE)
    env["PREFIX"] = prefix
    result = run(["bash", "scripts/apply-dev-lifecycle.sh"], env, stdin="yes\n")
    assert result.returncode != 0 and "PUT " not in result.stdout


FAKE_AWS_POLICY = r"""#!/bin/sh
case "$*" in
  *describe-stacks*)
    case "$*" in
      *SourceBucket*) echo amzn-s3-prd-source;;
      *DestBucket*) echo amzn-s3-dev-source;;
      *DestRoot*) echo "${DEST_ROOT_PARAM-live_rawdata_to_azuredbx/}";;
    esac;;
  *describe-stack-resource*) echo "stack-SyncRole-TEST";;
  *get-role*) echo "arn:aws:iam::000000000000:role/stack-SyncRole-TEST";;
  *get-bucket-policy*) [ -n "$HAS_POLICY" ] && { echo '{}'; exit 0; } || exit 254;;
  *put-bucket-policy*) echo "PUT $4 $6";;
esac
"""


def test_policy_script_fills_placeholders_in_memory_only(tmp_path):
    env = fake_aws(tmp_path, FAKE_AWS_POLICY)
    before = set(path.name for path in (ROOT / "policies").iterdir())
    result = run(["bash", "scripts/apply-bucket-policies.sh"], env, stdin="yes\nyes\n")
    assert result.returncode == 0, result.stderr
    puts = [line for line in result.stdout.splitlines() if line.startswith("PUT ")]
    assert len(puts) == 2
    assert all("<SYNC_ROLE_ARN>" not in line and "<DEST_ROOT>" not in line for line in puts)
    assert "arn:aws:s3:::amzn-s3-dev-source/live_rawdata_to_azuredbx/*" in result.stdout
    assert "amzn-s3-dev-source/sources/" not in result.stdout
    assert set(path.name for path in (ROOT / "policies").iterdir()) == before  # nothing written to disk


def test_policy_script_refuses_to_overwrite(tmp_path):
    env = fake_aws(tmp_path, FAKE_AWS_POLICY)
    env["HAS_POLICY"] = "1"
    result = run(["bash", "scripts/apply-bucket-policies.sh"], env, stdin="yes\nyes\n")
    assert result.returncode != 0 and "PUT " not in result.stdout


@pytest.mark.parametrize("root", ["sources/", "None", ""])
def test_policy_script_refuses_bad_dest_root(tmp_path, root):
    env = fake_aws(tmp_path, FAKE_AWS_POLICY)
    env["DEST_ROOT_PARAM"] = root
    result = run(["bash", "scripts/apply-bucket-policies.sh"], env, stdin="yes\nyes\n")
    assert result.returncode != 0 and "PUT " not in result.stdout


FAKE_AWS_CHECK = r"""#!/bin/sh
case "$*" in
  *describe-stacks*StackStatus*) echo "${STACK_STATUS-UPDATE_COMPLETE}";;
  *describe-stacks*)
    case "$*" in
      *SourceBucket*) echo amzn-s3-prd-source;;
      *DestBucket*) echo amzn-s3-dev-source;;
      *DestRoot*) echo live_rawdata_to_azuredbx/;;
      *SyncMaxConcurrency*) echo "${SYNC_MAX-0}";;
    esac;;
  *describe-stack-resource*)
    case "$*" in
      *ObjectCreatedRule*) echo stack-ObjectCreatedRule-A;;
      *DailyReportRule*) echo stack-DailyReportRule-B;;
      *FailureDigestRule*) echo stack-FailureDigestRule-C;;
      *SyncFunction*) echo amzn-s3-prd-to-dev-sync;;
      *SyncRole*) echo stack-SyncRole-TEST;;
      *NotifyTopic*) echo arn:aws:sns:ap-northeast-2:000000000000:stack-notify;;
    esac;;
  *get-bucket-notification-configuration*)
    if [ -n "$EVENTBRIDGE_OFF" ]; then echo '{"LambdaFunctionConfigurations": [{}, {}]}'
    else echo '{"LambdaFunctionConfigurations": [{}, {}], "EventBridgeConfiguration": {}}'; fi;;
  *"events describe-rule"*) case "$*" in *"$DISABLED_RULE"-*) echo DISABLED;; *) echo ENABLED;; esac;;
  *get-function-concurrency*) echo "${RESERVED-None}";;
  *list-subscriptions-by-topic*) echo "${SUBSCRIPTIONS-arn:aws:sns:ap-northeast-2:000000000000:stack-notify:1}";;
  *describe-alarms*) echo "${ALARM_STATE-OK}";;
  *get-bucket-policy*)
    echo '{"Statement": [{"Sid": "AllowSyncLambdaReadSources"}, {"Sid": "AllowSyncLambdaWriteSources"}],'
    echo ' "Principal": "arn:aws:iam::000000000000:role/stack-SyncRole-TEST"}';;
  *get-bucket-lifecycle-configuration*) echo "${LIFECYCLE_PREFIXES-live_rawdata_to_azuredbx/}";;
esac
"""


def run_check(tmp_path, **settings):
    env = fake_aws(tmp_path, FAKE_AWS_CHECK)
    env.update({"DISABLED_RULE": "none", **settings})
    return run(["bash", "scripts/check.sh"], env)


def test_check_all_good(tmp_path):
    result = run_check(tmp_path)
    assert result.returncode == 0, result.stdout
    assert "FAIL 0개, WARN 0개" in result.stdout
    assert "000000000000" not in result.stdout and "@" not in result.stdout  # no account id or email printed


@pytest.mark.parametrize("settings, expected", [
    ({"EVENTBRIDGE_OFF": "1"}, "EventBridge 꺼짐"),
    ({"DISABLED_RULE": "ObjectCreatedRule"}, "ObjectCreatedRule 상태 'DISABLED'"),
    ({"RESERVED": "0"}, "스로틀됨"),
    ({"SUBSCRIPTIONS": "PendingConfirmation"}, "확인된 구독 없음"),
    ({"ALARM_STATE": "ALARM"}, "알림 오류 알람 ALARM"),
    ({"LIFECYCLE_PREFIXES": "sources/ live_rawdata_to_azuredbx/"}, "'sources/' 대상 보관 규칙"),
    ({"STACK_STATUS": "UPDATE_ROLLBACK_COMPLETE"}, "스택 상태 UPDATE_ROLLBACK_COMPLETE"),
])
def test_check_reports_failures(tmp_path, settings, expected):
    result = run_check(tmp_path, **settings)
    assert result.returncode == 1
    assert any(line.strip().startswith("FAIL") and expected in line for line in result.stdout.splitlines()), \
        result.stdout


@pytest.mark.parametrize("settings, expected", [
    ({"DISABLED_RULE": "DailyReportRule"}, "DailyReportRule 상태 'DISABLED'"),
    ({"SUBSCRIPTIONS": "arn:aws:sns:x:1 PendingConfirmation"}, "확인 대기 구독 1개"),
    ({"LIFECYCLE_PREFIXES": ""}, "보관 규칙 없음"),
    ({"RESERVED": "5", "SYNC_MAX": "20"}, "예약 동시성 5, 스택 값은 20"),
])
def test_check_reports_warnings_only(tmp_path, settings, expected):
    result = run_check(tmp_path, **settings)
    assert result.returncode == 0, result.stdout
    assert any(line.strip().startswith("WARN") and expected in line for line in result.stdout.splitlines()), \
        result.stdout
