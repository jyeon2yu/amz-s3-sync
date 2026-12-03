#!/usr/bin/env bash
# prd(소스) / dev(대상) 버킷에 정책 적용. 스택 배포 후 실행 (정책에 넣을 SyncRole이 먼저 있어야 함).
#
# 보안: 저장소의 정책 파일에는 ARN/계정 ID가 없다 (<SYNC_ROLE_ARN>, <DEST_ROOT> 자리표시자).
#       실제 값은 실행 시점에 AWS에서 읽어 메모리에서만 채우며, 파일로 저장하지 않는다.
# 안전장치: 버킷에 기존 정책이 있으면 덮어쓰지 않고 중단. 적용 전 내용을 보여 주고 yes를 받는다.
#
# 사용법: ./scripts/apply-bucket-policies.sh                    (기본 스택: amzn-s3-prd-to-dev-sync)
#         STACK=<스택이름> ./scripts/apply-bucket-policies.sh
set -euo pipefail
cd "$(dirname "$0")/../policies"

STACK="${STACK:-amzn-s3-prd-to-dev-sync}"

stack_param() {
  aws cloudformation describe-stacks --stack-name "$STACK" --output text \
    --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue"
}
SRC=$(stack_param SourceBucket)
DST=$(stack_param DestBucket)
DEST_ROOT=$(stack_param DestRoot)
case "$DEST_ROOT" in
  ""|None|sources/|*[!/]) echo "스택의 DestRoot('$DEST_ROOT')가 올바르지 않습니다 (비어 있거나 sources/ 이거나 /로 끝나지 않음). 중단합니다."; exit 1;;
esac
ROLE_NAME=$(aws cloudformation describe-stack-resource --stack-name "$STACK" \
  --logical-resource-id SyncRole --query StackResourceDetail.PhysicalResourceId --output text)
ROLE_ARN=$(aws iam get-role --role-name "$ROLE_NAME" --query Role.Arn --output text)
echo "스택: $STACK / prd: $SRC / dev: $DST / DestRoot: '${DEST_ROOT}'"
echo "SyncRole: $ROLE_NAME"

apply() {
  local bucket=$1 file=$2 policy
  if aws s3api get-bucket-policy --bucket "$bucket" >/dev/null 2>&1; then
    echo "[$bucket] 기존 정책이 있어 중단합니다. 기존 정책과 병합해서 S3 콘솔에서 적용하세요:"
    echo "  aws s3api get-bucket-policy --bucket $bucket --query Policy --output text"
    return 1
  fi
  policy=$(sed -e "s|<SYNC_ROLE_ARN>|$ROLE_ARN|g" -e "s|<DEST_ROOT>|$DEST_ROOT|g" \
               -e "s|amzn-s3-prd-source|$SRC|g" -e "s|amzn-s3-dev-source|$DST|g" "$file")
  echo "$policy" | python3 -m json.tool >/dev/null   # JSON 문법 확인
  echo; echo "===== $bucket 에 적용할 정책 ====="; echo "$policy"
  read -r -p "[$bucket] 적용할까요? (yes/no) " ans
  [ "$ans" = "yes" ] || { echo "[$bucket] 건너뜀"; return 0; }
  aws s3api put-bucket-policy --bucket "$bucket" --policy "$policy"
  echo "[$bucket] 적용 완료"
}

apply "$SRC" prd-bucket-policy.json
apply "$DST" dev-bucket-policy.json
