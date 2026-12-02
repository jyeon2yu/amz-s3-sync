"""Shell scripts, run against a fake `aws` command (no AWS access)."""
import os
import stat
import subprocess

import pytest

from conftest import ROOT

FAKE_AWS_BACKFILL = r"""#!/bin/sh
if [ "$2" = "ls" ]; then
  case "$3" in
    */sources/) printf '                           PRE sales_kor/\n';;
    *) for d in 20230930 20231001 230930 231001 261201 20991231 batch_01 "x y"; do
         printf '                           PRE %s/\n' "$d"; done
       printf '2026-12-02 10:00:00        123 report.csv\n';;
  esac
else echo "SYNC $3 $5 $6" >&2; fi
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
    r = run(["bash", "scripts/backfill.sh"], env)
    assert r.returncode == 0, r.stderr
    synced = sorted(line.split()[1] for line in r.stderr.splitlines() if line.startswith("SYNC"))
    base = "s3://amzn-s3-prd-source/sources/sales_kor/"
    assert synced == sorted([
        base,  # files directly under the source (with --exclude */*)
        base + "20231001/", base + "231001/", base + "261201/", base + "batch_01/", base + "x",
    ]), synced  # "x y" is split by the fake's echo; real aws gets one argument
    for excluded in ("20230930", "230930", "20991231"):
        assert not any(excluded in s for s in synced)


FAKE_AWS_LIFECYCLE = r"""#!/bin/sh
case "$*" in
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
    r = run(["bash", "lifecycle/apply-dev-lifecycle.sh"], env, stdin=answer + "\n")
    assert ("PUT " in r.stdout) is expect_put
    if expect_put:
        assert '"Days": 90' in r.stdout and '"Prefix": "sources/"' in r.stdout


FAKE_AWS_POLICY = r"""#!/bin/sh
case "$*" in
  *describe-stacks*) case "$*" in *SourceBucket*) echo amzn-s3-prd-source;; *DestBucket*) echo amzn-s3-dev-source;; *DestPrefix*) echo None;; esac;;
  *describe-stack-resource*) echo "stack-SyncRole-TEST";;
  *get-role*) echo "arn:aws:iam::000000000000:role/stack-SyncRole-TEST";;
  *get-bucket-policy*) [ -n "$HAS_POLICY" ] && { echo '{}'; exit 0; } || exit 254;;
  *put-bucket-policy*) echo "PUT $4 $6";;
esac
"""


def test_policy_script_fills_placeholders_in_memory_only(tmp_path):
    env = fake_aws(tmp_path, FAKE_AWS_POLICY)
    before = set(p.name for p in (ROOT / "bucket-policies").iterdir())
    r = run(["bash", "bucket-policies/apply-bucket-policies.sh"], env, stdin="yes\nyes\n")
    assert r.returncode == 0, r.stderr
    puts = [line for line in r.stdout.splitlines() if line.startswith("PUT ")]
    assert len(puts) == 2
    assert all("<SYNC_ROLE_ARN>" not in p and "<DEST_PREFIX>" not in p for p in puts)
    assert "arn:aws:s3:::amzn-s3-dev-source/sources/*" in r.stdout
    assert set(p.name for p in (ROOT / "bucket-policies").iterdir()) == before  # nothing written to disk


def test_policy_script_refuses_to_overwrite(tmp_path):
    env = fake_aws(tmp_path, FAKE_AWS_POLICY)
    env["HAS_POLICY"] = "1"
    r = run(["bash", "bucket-policies/apply-bucket-policies.sh"], env, stdin="yes\nyes\n")
    assert r.returncode != 0 and "PUT " not in r.stdout
