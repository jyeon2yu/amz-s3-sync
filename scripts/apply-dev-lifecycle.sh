#!/usr/bin/env bash
# dev 버킷에 수명 주기 규칙 적용: sources/ 아래 파일을 복사된 날부터 90일 뒤 파기.
# 안전장치: 버킷에 기존 수명 주기 규칙이 있으면 덮어쓰지 않고 중단. 적용 전 내용 확인 후 yes 입력 필요.
# 사용법: ./scripts/apply-dev-lifecycle.sh
#         PREFIX=other_root/ ./scripts/apply-dev-lifecycle.sh   # 스택의 DestRoot를 바꾼 경우 (DestRoot와 같게)
set -euo pipefail
cd "$(dirname "$0")/../policies"

BUCKET="${DST_BUCKET:-amzn-s3-dev-source}"
PREFIX="${PREFIX:-inbound_source/}"
# dev 버킷의 기존 sources/ 데이터가 지워지지 않도록 막는다
case "$PREFIX" in
  ""|/*|sources|sources/*|*[!/]) echo "PREFIX('$PREFIX')는 사용할 수 없습니다 (비어 있음, sources/, 또는 /로 끝나지 않음). 중단합니다."; exit 1;;
esac

if aws s3api get-bucket-lifecycle-configuration --bucket "$BUCKET" >/dev/null 2>&1; then
  echo "[$BUCKET] 기존 수명 주기 규칙이 있어 중단합니다. 아래 내용과 병합해서 S3 콘솔(관리 탭)에서 추가하세요:"
  aws s3api get-bucket-lifecycle-configuration --bucket "$BUCKET"
  exit 1
fi

versioning=$(aws s3api get-bucket-versioning --bucket "$BUCKET" --query Status --output text 2>/dev/null || true)
echo "버킷: $BUCKET / 대상 경로: $PREFIX / 버전 관리: ${versioning:-None}"
[ "$versioning" = "Enabled" ] && echo "  -> 버전 관리가 켜져 있어 이전 버전도 1일 뒤 완전 삭제됩니다."

config=$(sed "s|\"Prefix\": \"inbound_source/\"|\"Prefix\": \"$PREFIX\"|g" dev-lifecycle.json)
echo "$config" | python3 -m json.tool >/dev/null   # JSON 문법 확인
echo; echo "===== 적용할 규칙 ====="; echo "$config"
echo; echo "주의: $PREFIX 아래에서 dev에 복사된 지 90일이 지난 파일은 영구 삭제됩니다 (복구 불가)."
read -r -p "적용할까요? (yes/no) " ans
[ "$ans" = "yes" ] || { echo "취소했습니다"; exit 0; }
aws s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" --lifecycle-configuration "$config"
echo "적용 완료. 확인: aws s3api get-bucket-lifecycle-configuration --bucket $BUCKET"
