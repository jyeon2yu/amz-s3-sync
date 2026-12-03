"""NotifyFunction: failure logging, 15-min failure digest, daily report (exact mail formats)."""
import io
import json
from contextlib import redirect_stdout
from datetime import datetime, timezone

import pytest

from conftest import FakeLogs, FakeSNS

ENV = dict(TOPIC_ARN="arn:aws:sns:ap-northeast-2:000000000000:t", SYNC_LOG_GROUP="/sync", NOTIFY_LOG_GROUP="/notify")


@pytest.fixture
def notify(load_lambda):
    fn = load_lambda("NotifyFunction", **ENV)
    fn.sns_client = FakeSNS()
    return fn


def failure_event(key, message=None, condition="RetriesExhausted"):
    failure_event = {"requestContext": {"condition": condition, "approximateInvokeCount": 3},
         "requestPayload": {"detail": {"bucket": {"name": "amzn-s3-prd-source"}, "object": {"key": key}}}}
    if message is not None:
        failure_event["responsePayload"] = {"errorMessage": message, "errorType": "ClientError"}
    return failure_event


ACCESS_DENIED = "An error occurred (AccessDenied) when calling the CopyObject operation: Access Denied"


@pytest.mark.parametrize("message, condition, code", [
    (ACCESS_DENIED, "RetriesExhausted", "AccessDenied"),
    ("2026-12-02T01:00:00Z r Task timed out after 900.00 seconds", "RetriesExhausted", "Timeout"),
    ("KeyError: 'x'", "RetriesExhausted", "Error"),
    (None, "EventAgeExceeded", "Error"),
])
def test_failure_only_logs(notify, message, condition, code):
    key = "sources/sales_kor/20261201/data/a+b 매출.csv"
    out = io.StringIO()
    with redirect_stdout(out):
        notify.handler(failure_event(key, message, condition), None)
    log = json.loads(out.getvalue())
    assert log["status"] == "failed" and log["key"] == key and log["error"] == code
    assert notify.sns_client.sent == []  # no mail per file


def digest(notify, copied, failed, time="2026-12-03T01:15:00Z"):
    notify.logs_client = FakeLogs(copied, failed)
    notify.handler({"action": "failure_digest", "time": time}, None)


def test_digest_no_mail_when_nothing_failed(notify):
    digest(notify, 117, {})
    assert notify.sns_client.sent == []


def test_digest_window_is_previous_15_minutes_minus_2(notify):
    digest(notify, 117, {})
    query = notify.logs_client.queries[0]
    def to_utc_hhmm(epoch_seconds):
        return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime("%H:%M")

    assert (to_utc_hhmm(query["start"]), to_utc_hhmm(query["end"])) == ("00:58", "01:13")


def test_digest_mail_format(notify):
    digest(notify, 117, {"Timeout": 1, "AccessDenied": 2})
    assert len(notify.sns_client.sent) == 1
    mail = notify.sns_client.sent[0]
    assert mail["Subject"] == "[S3 Sync] FAILED 3/120"
    assert mail["Message"] == (
        "총 120건 중 3건 실패\n"
        "\n"
        "* 전송 시간 : 09:58~10:13 KST\n"
        "* 에러 유형 : AccessDenied 2건, Timeout 1건"
    )


def test_digest_mass_failure_is_one_mail(notify):
    digest(notify, 0, {"AccessDenied": 1200})
    assert len(notify.sns_client.sent) == 1
    assert notify.sns_client.sent[0]["Subject"] == "[S3 Sync] FAILED 1200/1200"


def report(notify, copied, failed, monkeypatch):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 3, 8, 0, tzinfo=tz)

    monkeypatch.setattr(notify, "datetime", Fixed)
    notify.logs_client = FakeLogs(copied, failed)
    notify.handler({"action": "daily_report"}, None)
    return notify.sns_client.sent[-1]


def test_report_mail_format(notify, monkeypatch):
    mail = report(notify, 110, {"AccessDenied": 1}, monkeypatch)
    assert mail["Subject"] == "[S3 Sync] Daily report"
    assert mail["Message"] == (
        "총 111건 중 110건 성공 / 1건 실패\n"
        "\n"
        "* 기간 : 12-02 08:00 ~ 12-03 08:00 KST\n"
        "* 에러 유형 : AccessDenied 1건"
    )


def test_report_error_types_sorted_by_count(notify, monkeypatch):
    mail = report(notify, 117, {"Timeout": 1, "AccessDenied": 2}, monkeypatch)
    assert mail["Message"].endswith("* 에러 유형 : AccessDenied 2건, Timeout 1건")


def test_report_quiet_day(notify, monkeypatch):
    mail = report(notify, 0, {}, monkeypatch)
    assert mail["Message"].startswith("총 0건 중 0건 성공 / 0건 실패")
    assert mail["Message"].endswith("* 에러 유형 : 없음")


def test_no_file_names_in_any_mail(notify, monkeypatch):
    digest(notify, 1, {"AccessDenied": 1})
    report(notify, 1, {"AccessDenied": 1}, monkeypatch)
    assert all("sources/" not in mail["Message"] and ".csv" not in mail["Message"] for mail in notify.sns_client.sent)


def test_publish_caps_body_and_subject(notify):
    notify.publish("x" * 300 + "\nnext line", "본" * 200000)
    mail = notify.sns_client.sent[0]
    assert len(mail["Subject"]) <= 99 and "\n" not in mail["Subject"]
    assert len(mail["Message"].encode()) <= 200000


def test_publish_falls_back_to_ascii_subject(notify):
    notify.sns_client = FakeSNS(reject_non_ascii_subject=True)
    notify.publish("[S3 Sync] 매출", "본문 한글")
    assert notify.sns_client.sent[0]["Subject"].isascii()
    assert notify.sns_client.sent[0]["Message"] == "본문 한글"


def test_unknown_event_is_ignored(notify):
    notify.handler({"something": 1}, None)
    assert notify.sns_client.sent == []
