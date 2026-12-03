#!/usr/bin/env bash
# 일괄 복사 (최초 적재 / 실패 건 복구용)
#   prd sources/{이름}/{yyyymmdd}/data/ 하위 파일을 dev {DST_ROOT}{이름}/{yyyymmdd}/data/ 로 복사한다.
#   - 날짜 폴더(숫자 8자리) 중 START_DATE ~ END_DATE 기간 안의 폴더만 대상 (복사 Lambda와 같은 규칙)
#   - 날짜 폴더 아래 data/ 밖의 파일, 날짜가 아닌 폴더는 복사하지 않음
#   aws s3 sync는 크기/수정시각이 다른 파일만 복사하므로 반복 실행해도 안전하다 (있으면 덮어씀).
#
# 버킷 이름과 DST_ROOT는 배포된 스택의 파라미터(SourceBucket, DestBucket, DestRoot)에서 읽는다.
# 스택 없이 쓰려면 SRC_BUCKET, DST_BUCKET, DST_ROOT 를 직접 지정한다.
#
# 사용법:
#   ./scripts/backfill.sh                                  # sources/ 아래 모든 소스
#   ./scripts/backfill.sh sales_hybris [sales_kor ...]     # 지정한 소스만
#   START_DATE=20240101 END_DATE=20240131 ./scripts/backfill.sh sales_kor   # 기간 변경 (yyyymmdd)
#   DRY_RUN=1 ./scripts/backfill.sh                        # 복사 없이 대상만 확인
#   STACK=<스택이름> ./scripts/backfill.sh                 # 기본 스택: amzn-s3-prd-to-dev-sync
set -euo pipefail

STACK="${STACK:-amzn-s3-prd-to-dev-sync}"
stack_param() {
  aws cloudformation describe-stacks --stack-name "$STACK" --output text \
    --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue"
}
export SRC="${SRC_BUCKET:-$(stack_param SourceBucket)}"
export DST="${DST_BUCKET:-$(stack_param DestBucket)}"
export DST_ROOT="${DST_ROOT:-$(stack_param DestRoot)}"
for value in "$SRC" "$DST"; do
  case "$value" in ""|None) echo "버킷 이름을 알 수 없습니다. 스택($STACK)을 확인하거나 SRC_BUCKET/DST_BUCKET을 지정하세요."; exit 1;; esac
done
# dev 버킷의 기존 sources/ 데이터를 덮어쓰지 않도록 막는다
case "$DST_ROOT" in
  ""|None|/*|sources/|*[!/]) echo "DST_ROOT('$DST_ROOT')는 사용할 수 없습니다 (비어 있음, sources/, 또는 /로 끝나지 않음). 중단합니다."; exit 1;;
esac
export DRY="${DRY_RUN:+--dryrun}"
START_DATE="${START_DATE:-20231001}"
END_DATE="${END_DATE:-$(TZ=Asia/Seoul date +%Y%m%d)}"   # 기본: 오늘(KST)
PARALLEL="${PARALLEL:-8}"                              # 동시에 복사할 날짜 폴더 수
echo "prd: s3://$SRC/sources/  ->  dev: s3://$DST/$DST_ROOT   (기간 $START_DATE ~ $END_DATE)"

# 소스 이름을 안 주면 sources/ 아래 폴더를 모두 대상으로 한다
if [ $# -eq 0 ]; then
  source_names=$(aws s3 ls "s3://$SRC/sources/" \
    | awk '/^ *PRE / { name = $0; sub(/^ *PRE /, "", name); sub(/\/$/, "", name); print name }')
  [ -n "$source_names" ] || { echo "s3://$SRC/sources/ 아래에 소스 폴더가 없습니다"; exit 1; }
  echo "대상 소스: $(printf '%s' "$source_names" | tr '\n' ' ')"
  while IFS= read -r source_name; do set -- "$@" "$source_name"; done <<< "$source_names"
fi

for source_name in "$@"; do
  export SOURCE_NAME="${source_name%/}"
  # 날짜 폴더(숫자 8자리) 중 기간 안의 것만 선택
  date_folders=$(aws s3 ls "s3://$SRC/sources/$SOURCE_NAME/" \
    | awk -v start="$START_DATE" -v end="$END_DATE" '
        /^ *PRE / {
          folder = $0; sub(/^ *PRE /, "", folder); sub(/\/$/, "", folder)
          if (folder ~ /^[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]$/ && folder >= start && folder <= end) print folder
        }')

  folder_count=$(printf '%s' "$date_folders" | grep -c . || true)
  echo "=== $SOURCE_NAME: 날짜 폴더 ${folder_count}개 ==="
  [ "$folder_count" -gt 0 ] || continue

  printf '%s\n' "$date_folders" | xargs -P "$PARALLEL" -I{} sh -c '
    source_path="sources/$SOURCE_NAME/$1/data/"
    dest_path="$DST_ROOT$SOURCE_NAME/$1/data/"
    aws s3 sync "s3://$SRC/$source_path" "s3://$DST/$dest_path" --only-show-errors $DRY \
      && echo "  ok   $source_path" || { echo "  FAIL $source_path" >&2; exit 1; }
  ' _ {}
done
echo "완료"
