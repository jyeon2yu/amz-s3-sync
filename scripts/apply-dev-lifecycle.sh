#!/usr/bin/env bash
# dev 버킷에 수명 주기 규칙 적용: {DestRoot} 아래 파일을 dev에 복사된 날부터 90일 뒤 파기.
# 버킷 이름과 대상 경로는 스택 파라미터(DestBucket, DestRoot)에서 읽는다 (DST_BUCKET, PREFIX로 직접 지정 가능).
# 안전장치: 버킷에 기존 수명 주기 규칙이 있으면 덮어쓰지 않고 중단. 적용 전 내용 확인 후 yes 입력 필요.
# 사용법: ./scripts/apply-dev-lifecycle.sh
#         STACK=<스택이름> ./scripts/apply-dev-lifecycle.sh   # 기본 스택: amzn-s3-prd-to-dev-sync
set -euo pipefail
cd "$(dirname "$0")/../policies"

STACK="${STACK:-amzn-s3-prd-to-dev-sync}"
stack_param() {
  aws cloudformation describe-stacks --stack-name "$STACK" --output text \
    --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue"
}
BUCKET="${DST_BUCKET:-$(stack_param DestBucket)}"
PREFIX="${PREFIX:-$(stack_param DestRoot)}"
case "$BUCKET" in ""|None) echo "버킷 이름을 알 수 없습니다. 스택($STACK)을 확인하거나 DST_BUCKET을 지정하세요."; exit 1;; esac
# dev 버킷의 기존 sources/ 데이터가 지워지지 않도록 막는다
case "$PREFIX" in
  ""|None|/*|sources|sources/*|*[!/]) echo "PREFIX('$PREFIX')는 사용할 수 없습니다 (비어 있음, sources/, 또는 /로 끝나지 않음). 중단합니다."; exit 1;;
esac

if aws s3api get-bucket-lifecycle-configuration --bucket "$BUCKET" >/dev/null 2>&1; then
  echo "[$BUCKET] 기존 수명 주기 규칙이 있어 중단합니다. 아래 내용과 병합해서 S3 콘솔(관리 탭)에서 추가하세요:"
  aws s3api get-bucket-lifecycle-configuration --bucket "$BUCKET"
  exit 1
fi

versioning=$(aws s3api get-bucket-versioning --bucket "$BUCKET" --query Status --output text 2>/dev/null || true)
echo "버킷: $BUCKET / 대상 경로: $PREFIX / 버전 관리: ${versioning:-None}"
[ "$versioning" = "Enabled" ] && echo "  -> 버전 관리가 켜져 있어 이전 버전도 1일 뒤 완전 삭제됩니다."

config=$(sed "s|\"Prefix\": \"live_rawdata_to_azuredbx/\"|\"Prefix\": \"$PREFIX\"|g" dev-lifecycle.json)
echo "$config" | python3 -m json.tool >/dev/null   # JSON 문법 확인
echo; echo "===== 적용할 규칙 ====="; echo "$config"
echo; echo "주의: $PREFIX 아래에서 dev에 복사된 지 90일이 지난 파일은 영구 삭제됩니다 (복구 불가)."
read -r -p "적용할까요? (yes/no) " ans
[ "$ans" = "yes" ] || { echo "취소했습니다"; exit 0; }
aws s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" --lifecycle-configuration "$config"
echo "적용 완료. 확인: aws s3api get-bucket-lifecycle-configuration --bucket $BUCKET"
