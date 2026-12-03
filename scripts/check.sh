#!/usr/bin/env bash
# 스택 안팎의 설정 상태 점검 (읽기 전용: 아무것도 바꾸지 않음)
#   스택 밖에서 손으로 한 설정(prd EventBridge, 버킷 정책, 보관 규칙, SNS 구독, 콘솔에서 한 중지)까지 한 번에 확인한다.
#   출력에는 계정 ID·이메일을 쓰지 않는다.
#
# 사용법: ./scripts/check.sh                 (기본 스택: amzn-s3-prd-to-dev-sync)
#         STACK=<스택이름> ./scripts/check.sh
# 종료 코드: FAIL이 하나라도 있으면 1, 아니면 0
set -uo pipefail

STACK="${STACK:-amzn-s3-prd-to-dev-sync}"
fail_count=0
warn_count=0
ok()   { echo "  OK    $*"; }
warn() { echo "  WARN  $*"; warn_count=$((warn_count + 1)); }
fail() { echo "  FAIL  $*"; fail_count=$((fail_count + 1)); }

stack_param() {
  aws cloudformation describe-stacks --stack-name "$STACK" --output text \
    --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue" 2>/dev/null
}
resource_id() {
  aws cloudformation describe-stack-resource --stack-name "$STACK" --logical-resource-id "$1" \
    --query StackResourceDetail.PhysicalResourceId --output text 2>/dev/null
}

echo "== 스택: $STACK"
stack_status=$(aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].StackStatus" \
  --output text 2>/dev/null || true)
case "$stack_status" in
  CREATE_COMPLETE|UPDATE_COMPLETE) ok "스택 상태 $stack_status" ;;
  "") fail "스택을 찾을 수 없음 (스택 이름·리전 확인)"; exit 1 ;;
  *) fail "스택 상태 $stack_status (CREATE_COMPLETE 또는 UPDATE_COMPLETE 이어야 함)" ;;
esac
source_bucket=$(stack_param SourceBucket)
dest_bucket=$(stack_param DestBucket)
dest_root=$(stack_param DestRoot)
echo "        prd: $source_bucket  ->  dev: $dest_bucket/$dest_root"
case "$dest_root" in
  ""|None|sources/) fail "DestRoot('$dest_root')가 올바르지 않음 (dev의 sources/ 보호)" ;;
esac

echo "== prd 버킷 이벤트"
notification=$(aws s3api get-bucket-notification-configuration --bucket "$source_bucket" --output json 2>/dev/null || true)
if [ -z "$notification" ]; then
  fail "prd 버킷 알림 설정을 읽을 수 없음 (권한 확인)"
else
  read -r eventbridge_on lambda_notification_count <<< "$(python3 -c '
import json, sys
config = json.loads(sys.argv[1] or "{}")
print("yes" if "EventBridgeConfiguration" in config else "no", len(config.get("LambdaFunctionConfigurations", [])))
' "$notification")"
  if [ "$eventbridge_on" = "yes" ]; then ok "EventBridge 켜짐"; else fail "EventBridge 꺼짐 (복사가 전혀 동작하지 않음)"; fi
  echo "        기존 Lambda 이벤트 알림: ${lambda_notification_count}개 (이전 점검 결과와 같은지 비교)"
fi

echo "== EventBridge 규칙"
for rule in ObjectCreatedRule DailyReportRule FailureDigestRule; do
  rule_name=$(resource_id "$rule")
  rule_state=$(aws events describe-rule --name "$rule_name" --query State --output text 2>/dev/null || true)
  if [ "$rule_state" = "ENABLED" ]; then
    ok "$rule 활성화"
  elif [ "$rule" = "ObjectCreatedRule" ]; then
    fail "$rule 상태 '${rule_state:-없음}' (복사 중지 상태)"
  else
    warn "$rule 상태 '${rule_state:-없음}' (메일 중지 상태)"
  fi
done

echo "== 복사 Lambda"
expected_concurrency=$(stack_param SyncMaxConcurrency)
reserved_concurrency=$(aws lambda get-function-concurrency --function-name "$(resource_id SyncFunction)" \
  --query ReservedConcurrentExecutions --output text 2>/dev/null || true)
case "$reserved_concurrency" in
  0) fail "스로틀됨 (예약 동시성 0, 복사 중지 상태)" ;;
  ""|None) [ "$expected_concurrency" = "0" ] && ok "동시 실행 예약 없음 (SyncMaxConcurrency=0)" \
             || warn "동시 실행 예약 없음, 스택 값은 $expected_concurrency" ;;
  *) [ "$reserved_concurrency" = "$expected_concurrency" ] && ok "예약 동시성 $reserved_concurrency" \
       || warn "예약 동시성 $reserved_concurrency, 스택 값은 $expected_concurrency (콘솔에서 바뀜)" ;;
esac

echo "== 메일 (SNS 구독)"
subscriptions=$(aws sns list-subscriptions-by-topic --topic-arn "$(resource_id NotifyTopic)" \
  --query "Subscriptions[].SubscriptionArn" --output text 2>/dev/null || true)
confirmed_count=$(printf '%s\n' $subscriptions | grep -c '^arn:' || true)
pending_count=$(printf '%s\n' $subscriptions | grep -c '^PendingConfirmation' || true)
if [ "$confirmed_count" -gt 0 ]; then ok "확인된 구독 ${confirmed_count}개"; else fail "확인된 구독 없음 (메일을 받는 사람이 없음)"; fi
[ "$pending_count" -eq 0 ] || warn "확인 대기 구독 ${pending_count}개 (받는 사람이 Confirm subscription을 눌러야 함)"
alarm_state=$(aws cloudwatch describe-alarms --alarm-names "${STACK}-notify-errors" \
  --query "MetricAlarms[0].StateValue" --output text 2>/dev/null || true)
case "$alarm_state" in
  OK|INSUFFICIENT_DATA) ok "알림 오류 알람 $alarm_state" ;;
  ALARM) fail "알림 오류 알람 ALARM (리포트/실패 요약 메일이 실패 중)" ;;
  *) warn "알림 오류 알람을 찾을 수 없음" ;;
esac

echo "== 버킷 정책 (선택)"
sync_role_name=$(resource_id SyncRole)
for bucket_info in "prd:$source_bucket:AllowSyncLambdaReadSources" "dev:$dest_bucket:AllowSyncLambdaWriteSources"; do
  IFS=: read -r label bucket sid <<< "$bucket_info"
  policy=$(aws s3api get-bucket-policy --bucket "$bucket" --query Policy --output text 2>/dev/null || true)
  if [ -z "$policy" ]; then
    warn "$label 버킷 정책 없음 (같은 계정이면 없어도 동작)"
  elif printf '%s' "$policy" | grep -q "$sid" && printf '%s' "$policy" | grep -q "$sync_role_name"; then
    ok "$label 버킷 정책에 $sid (현재 SyncRole)"
  else
    warn "$label 버킷 정책에 $sid 또는 현재 SyncRole이 없음 (스택을 다시 만들었다면 역할 ARN 갱신 필요)"
  fi
done

echo "== dev 보관 규칙 (선택)"
lifecycle_prefixes=$(aws s3api get-bucket-lifecycle-configuration --bucket "$dest_bucket" \
  --query "Rules[?Status=='Enabled'].Filter.Prefix" --output text 2>/dev/null || true)
if printf '%s\n' $lifecycle_prefixes | grep -q '^sources/'; then
  fail "dev 'sources/' 대상 보관 규칙이 켜져 있음 (dev 원본 데이터가 지워짐, 즉시 확인)"
fi
if printf '%s\n' $lifecycle_prefixes | grep -qx "$dest_root"; then
  ok "'$dest_root' 보관 규칙 있음"
else
  warn "'$dest_root' 보관 규칙 없음 (선택 사항)"
fi

echo
echo "결과: FAIL ${fail_count}개, WARN ${warn_count}개"
[ "$fail_count" -eq 0 ]
