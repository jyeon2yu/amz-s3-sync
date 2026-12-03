"""SyncFunction: which keys are copied, how keys/errors/overwrites are handled."""
import io
import json
from contextlib import redirect_stdout

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

SRC, DST = "amzn-s3-prd-source", "amzn-s3-dev-source"


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3")
        for bucket in (SRC, DST):
            client.create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": "ap-northeast-2"})
        yield client


@pytest.fixture
def sync(load_lambda, s3):
    def _sync(source_names="*", dest_root="inbound_source/"):
        return load_lambda("SyncFunction", DEST_BUCKET=DST, DEST_ROOT=dest_root, SOURCE_NAMES=source_names)
    return _sync


def put(s3, key, body=b"x", **kw):
    return s3.put_object(Bucket=SRC, Key=key, Body=body, **kw)["ETag"].strip('"')


def event(key, etag=None, size=1):
    return {"detail": {"bucket": {"name": SRC}, "object": {"key": key, "etag": etag, "size": size}}}


def run(fn, ev):
    out = io.StringIO()
    with redirect_stdout(out):
        fn.handler(ev, None)
    return out.getvalue()


def dest(key, root="inbound_source/"):
    """prd sources/{name}/... -> dev {root}{name}/..."""
    assert key.startswith("sources/")
    return root + key[len("sources/"):]


def copied(s3, key):
    if not key.startswith("sources/"):  # nothing may be written for non-target keys
        return bool(s3.list_objects_v2(Bucket=DST).get("Contents"))
    dest_key = dest(key)
    listed = s3.list_objects_v2(Bucket=DST, Prefix=dest_key).get("Contents", [])
    return any(item["Key"] == dest_key for item in listed)


@pytest.mark.parametrize("key, names, expected", [
    # sources/{name}/{yyyymmdd}/data/... -> copied (any date folder, any depth below data/)
    ("sources/sales_kor/20261201/data/a.csv", "*", True),
    ("sources/sales_kor/20261202/data/a.csv", "*", True),
    ("sources/sales_kor/20261201/data/sub/b.csv", "*", True),
    ("sources/sales_new/20261202/data/d.csv", "*", True),
    ("sources/sales_kor/20261201/data/a.csv", "sales_hybris,sales_kor", True),
    # not copied
    ("sources/sales_new/20261202/data/d.csv", "sales_hybris,sales_kor", False),  # source not listed
    ("sources/sales_kor/20261201/meta/c.csv", "*", False),       # not under data/
    ("sources/sales_kor/20261201/c.csv", "*", False),            # directly under the date folder
    ("sources/sales_kor/report.csv", "*", False),                # directly under the source
    ("sources/sales_kor/latest/data/d.csv", "*", False),         # not a date folder
    ("sources/sales_kor/261201/data/d.csv", "*", False),           # 6 digits is not yyyymmdd
    ("sources/sales_kor/2026120/data/d.csv", "*", False),        # 7 digits
    ("sources/sales_kor/20261201/x/data/d.csv", "*", False),     # data/ must be right under the date
    ("sources/sales_kor_v2/20261201/data/a.csv", "sales_kor", False),
    ("sources/readme.txt", "*", False),
    ("other/sales_kor/20261201/data/e.csv", "*", False),
])
def test_target_paths(s3, sync, key, names, expected):
    fn = sync(source_names=names)
    run(fn, event(key, put(s3, key)))
    assert copied(s3, key) is expected


def test_folder_marker_is_skipped(sync):
    fn = sync()
    assert fn.TARGET_KEY_PATTERN.match("sources/sales_kor/20261201/data/") is None
    assert fn.TARGET_KEY_PATTERN.match("sources/sales_kor/") is None


@pytest.mark.parametrize("key", [
    "sources/sales_kor/20261201/data/a+b.csv",
    "sources/sales_kor/20261201/data/rate_100%25.csv",
    "sources/sales_kor/20261201/data/SAP-C01 V28.35.pdf",
    "sources/sales_kor/20261201/data/매출 보고서_12월.csv",
    "sources/매출_한국/20261201/data/정산 내역.xlsx",
])
def test_raw_eventbridge_key_is_copied_as_is(s3, sync, key):
    """EventBridge sends keys unencoded: '+', '%' and spaces must not be decoded."""
    fn = sync()
    out = run(fn, event(key, put(s3, key)))
    assert copied(s3, key)
    log = json.loads(out)
    assert log["key"] == key and "\\u" not in out  # Korean kept readable in CloudWatch


def test_plus_key_never_copies_the_space_twin(s3, sync):
    """If 'a+b.csv' and 'a b.csv' both exist, the event for 'a+b.csv' must copy 'a+b.csv'."""
    plus, space = "sources/sales_kor/20261201/data/a+b.csv", "sources/sales_kor/20261201/data/a b.csv"
    put(s3, space, b"space-file")
    etag = put(s3, plus, b"plus-file")
    fn = sync()
    run(fn, event(plus, etag))
    assert s3.get_object(Bucket=DST, Key=dest(plus))["Body"].read() == b"plus-file"
    assert not copied(s3, space)


def test_url_encoded_key_falls_back_to_decoded(s3, sync):
    key = "sources/sales_kor/20261201/data/x y.csv"
    fn = sync()
    run(fn, event("sources/sales_kor/20261201/data/x+y.csv", put(s3, key)))
    assert copied(s3, key)


def test_deleted_source_file_is_skipped_without_error(sync):
    fn = sync()
    run(fn, event("sources/sales_kor/20261201/data/upload.filepart", "deadbeef"))  # 404 -> no exception


def test_permission_error_is_raised_for_retry(s3, sync):
    key = "sources/sales_kor/20261201/data/a.csv"
    fn = sync()

    def deny(**copy_args):
        raise ClientError({"Error": {"Code": "403", "Message": "Forbidden"}}, "CopyObject")

    fn.s3_client.copy_object = deny
    with pytest.raises(ClientError):
        run(fn, event(key, put(s3, key)))


def enforce_copy_source_if_match(fn, s3):
    """moto ignores CopySourceIfMatch; real S3 answers 412 PreconditionFailed. Emulate S3 here."""
    real_copy_object = fn.s3_client.copy_object

    def copy_object(**copy_args):
        expected_etag = copy_args.get("CopySourceIfMatch")
        source = copy_args["CopySource"]
        current_etag = s3.head_object(Bucket=source["Bucket"], Key=source["Key"])["ETag"]
        if expected_etag and expected_etag != current_etag:
            raise ClientError({"Error": {"Code": "PreconditionFailed", "Message": "At least one of the "
                               "pre-conditions you specified did not hold"}}, "CopyObject")
        return real_copy_object(**copy_args)

    fn.s3_client.copy_object = copy_object


def test_old_event_does_not_overwrite_newer_version(s3, sync):
    key = "sources/sales_kor/20261201/data/a.csv"
    fn = sync()
    enforce_copy_source_if_match(fn, s3)
    v1 = put(s3, key, b"v1")
    run(fn, event(key, v1))
    v2 = put(s3, key, b"v2")
    run(fn, event(key, v1))  # stale event -> 412 -> skipped
    assert s3.get_object(Bucket=DST, Key=dest(key))["Body"].read() == b"v1"
    run(fn, event(key, v2))
    assert s3.get_object(Bucket=DST, Key=dest(key))["Body"].read() == b"v2"


def test_copies_to_inbound_source_and_never_touches_dev_sources(s3, sync):
    """The dev bucket has its own data under sources/: it must never be written."""
    key = "sources/sales_kor/20261201/data/a.csv"
    s3.put_object(Bucket=DST, Key=key, Body=b"dev-own-data")
    fn = sync()
    run(fn, event(key, put(s3, key, b"from-prd")))
    assert s3.get_object(Bucket=DST, Key="inbound_source/sales_kor/20261201/data/a.csv")["Body"].read() == b"from-prd"
    assert s3.get_object(Bucket=DST, Key=key)["Body"].read() == b"dev-own-data"


def test_custom_dest_root(s3, sync):
    key = "sources/sales_kor/20261201/data/a.csv"
    fn = sync(dest_root="other_root/")
    run(fn, event(key, put(s3, key)))
    assert s3.get_object(Bucket=DST, Key="other_root/sales_kor/20261201/data/a.csv")["Body"].read() == b"x"


@pytest.mark.parametrize("bad_root", ["sources/", "inbound_source"])
def test_refuses_dest_root_sources_or_without_slash(sync, bad_root):
    with pytest.raises(ValueError):
        sync(dest_root=bad_root)


def _record_calls(fn):
    calls = []
    fn.s3_client.meta.events.register("before-call.s3.*", lambda model, **kw: calls.append(model.name))
    return calls


def test_small_copy_does_not_read_source_tags(s3, sync):
    key = "sources/sales_kor/20261201/data/small.csv"
    fn = sync()
    calls = _record_calls(fn)
    run(fn, event(key, put(s3, key, Tagging="team=a")))
    assert copied(s3, key)
    assert not any("Tagging" in call for call in calls)  # no s3:GetObjectTagging needed
    assert s3.get_object_tagging(Bucket=DST, Key=dest(key))["TagSet"] == []


def test_single_copy_object_no_multipart(s3, sync):
    """Multipart copy is not used: exactly one CopyObject per file."""
    key = "sources/sales_kor/20261201/data/big.bin"
    body = b"x" * (12 << 20)
    fn = sync()
    calls = _record_calls(fn)
    run(fn, event(key, put(s3, key, body)))
    assert calls == ["CopyObject"]
    assert s3.get_object(Bucket=DST, Key=dest(key))["Body"].read() == body


@pytest.mark.parametrize("key, folder", [
    ("sources/sales_kor/20261201/data/a.csv", "20261201"),
    ("sources/sales_kor/20261202/data/sub/b.csv", "20261202"),
])
def test_copy_log_line(s3, sync, key, folder):
    fn = sync()
    log = json.loads(run(fn, event(key, put(s3, key), size=7)))
    assert log == {"status": "copied", "source": "sales_kor", "folder": folder, "key": key, "size": 7}


def test_same_file_in_two_date_folders_both_copied_and_overwritten(s3, sync):
    """Updates in 20261201/data and 20261202/data are both copied; an existing destination file is overwritten."""
    fn = sync()
    for date_folder in ("20261201", "20261202"):
        key = f"sources/sales_kor/{date_folder}/data/a.csv"
        run(fn, event(key, put(s3, key, b"old")))
        run(fn, event(key, put(s3, key, b"new " + date_folder.encode())))
        assert s3.get_object(Bucket=DST, Key=dest(key))["Body"].read() == b"new " + date_folder.encode()
