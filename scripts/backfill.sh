#!/usr/bin/env bash
# 기간 지정 일괄 복사 (최초 적재 / 실패 건 복구용)
#   sources/{이름}/{yyyymmdd}/data/ 중 START_DATE ~ END_DATE 날짜 폴더만 복사한다.
#   aws s3 sync는 크기/수정시각이 다른 파일만 복사하므로 반복 실행해도 안전하다.
#
# 사용법:
#   ./backfill.sh sales_hybris [sales_pos ...]
#   START_DATE=20240101 END_DATE=20240131 ./backfill.sh sales_hybris   # 기간 변경
#   DRY_RUN=1 ./backfill.sh sales_hybris                              # 복사 없이 대상만 확인
set -euo pipefail

export SRC="${SRC_BUCKET:-amzn-s3-prd-source}"
export DST="${DST_BUCKET:-amzn-s3-dev-source}"
export DST_PREFIX="${DST_PREFIX:-}"
export DRY="${DRY_RUN:+--dryrun}"
START_DATE="${START_DATE:-20231001}"
END_DATE="${END_DATE:-$(TZ=Asia/Seoul date +%Y%m%d)}"   # 기본: 오늘(KST)
PARALLEL="${PARALLEL:-8}"                              # 동시에 복사할 날짜 폴더 수

[ $# -gt 0 ] || { echo "usage: $0 <source_name> [source_name...]"; exit 1; }

for name in "$@"; do
  export NAME="${name%/}"
  # 날짜 폴더 목록 조회 -> 8자리 숫자 + 기간 내만 선택
  dates=$(aws s3 ls "s3://$SRC/sources/$NAME/" \
    | awk -v s="$START_DATE" -v e="$END_DATE" \
        '$1=="PRE" { d=$2; sub("/$","",d); if (d ~ /^[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]$/ && d>=s && d<=e) print d }')

  count=$(printf '%s' "$dates" | grep -c . || true)
  echo "=== $NAME: $START_DATE ~ $END_DATE, 날짜 폴더 ${count}개 ==="
  [ "$count" -gt 0 ] || continue

  printf '%s\n' "$dates" | xargs -P "$PARALLEL" -I{} sh -c '
    p="sources/$NAME/$1/data/"
    aws s3 sync "s3://$SRC/$p" "s3://$DST/$DST_PREFIX$p" --only-show-errors $DRY \
      && echo "  ok   $p" || { echo "  FAIL $p" >&2; exit 1; }
  ' _ {}
done
echo "완료"
