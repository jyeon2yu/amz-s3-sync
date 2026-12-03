#!/usr/bin/env bash
# 일괄 복사 (최초 적재 / 실패 건 복구용)
#   prd sources/{이름}/ 하위의 모든 파일을 dev {DST_ROOT}{이름}/ 으로 복사한다 (기본 DST_ROOT=inbound_source/).
#   - 폴더 이름이 날짜면 START_DATE ~ END_DATE 기간 안의 폴더만 복사
#       yyyymmdd(8자리) 그대로, yymmdd(6자리)는 20yymmdd로 해석
#   - 날짜가 아닌 이름의 폴더, sources/{이름}/ 바로 아래 파일은 모두 복사
#   aws s3 sync는 크기/수정시각이 다른 파일만 복사하므로 반복 실행해도 안전하다.
#
# 사용법:
#   ./backfill.sh                                  # sources/ 아래 모든 소스
#   ./backfill.sh sales_hybris [sales_kor ...]     # 지정한 소스만
#   START_DATE=20240101 END_DATE=20240131 ./backfill.sh sales_hybris   # 기간 변경 (yyyymmdd)
#   DRY_RUN=1 ./backfill.sh sales_hybris                              # 복사 없이 대상만 확인
set -euo pipefail

export SRC="${SRC_BUCKET:-amzn-s3-prd-source}"
export DST="${DST_BUCKET:-amzn-s3-dev-source}"
export DST_ROOT="${DST_ROOT:-inbound_source/}"   # 스택의 DestRoot와 같게
# dev 버킷의 기존 sources/ 데이터를 덮어쓰지 않도록 막는다
case "$DST_ROOT" in
  ""|/*|sources/|*[!/]) echo "DST_ROOT('$DST_ROOT')는 사용할 수 없습니다 (비어 있음, sources/, 또는 /로 끝나지 않음). 중단합니다."; exit 1;;
esac
export DRY="${DRY_RUN:+--dryrun}"
START_DATE="${START_DATE:-20231001}"
END_DATE="${END_DATE:-$(TZ=Asia/Seoul date +%Y%m%d)}"   # 기본: 오늘(KST)
PARALLEL="${PARALLEL:-8}"                              # 동시에 복사할 폴더 수

# 소스 이름을 안 주면 sources/ 아래 폴더를 모두 대상으로 한다
if [ $# -eq 0 ]; then
  names=$(aws s3 ls "s3://$SRC/sources/" | awk '/^ *PRE / { d = $0; sub(/^ *PRE /, "", d); sub(/\/$/, "", d); print d }')
  [ -n "$names" ] || { echo "s3://$SRC/sources/ 아래에 소스 폴더가 없습니다"; exit 1; }
  echo "대상 소스: $(printf '%s' "$names" | tr '\n' ' ')"
  while IFS= read -r n; do set -- "$@" "$n"; done <<< "$names"
fi

for name in "$@"; do
  export NAME="${name%/}"
  # 폴더 목록 조회 -> 날짜 이름이면 기간 검사, 아니면 그대로 선택 (공백 포함 이름도 처리)
  folders=$(aws s3 ls "s3://$SRC/sources/$NAME/" \
    | awk -v s="$START_DATE" -v e="$END_DATE" '
        /^ *PRE / {
          d = $0; sub(/^ *PRE /, "", d); sub(/\/$/, "", d)
          n = ""
          if (d ~ /^[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]$/) n = d
          else if (d ~ /^[0-9][0-9][0-9][0-9][0-9][0-9]$/) n = "20" d
          if (n == "" || (n >= s && n <= e)) print d
        }')

  count=$(printf '%s' "$folders" | grep -c . || true)
  echo "=== $NAME: 기간 $START_DATE ~ $END_DATE (날짜 폴더), 대상 폴더 ${count}개 + 바로 아래 파일 ==="

  # sources/{이름}/ 바로 아래 파일 (하위 폴더 제외)
  p="sources/$NAME/"
  aws s3 sync "s3://$SRC/$p" "s3://$DST/$DST_ROOT$NAME/" --exclude "*/*" --only-show-errors $DRY \
    && echo "  ok   $p (files)" || { echo "  FAIL $p (files)" >&2; exit 1; }
  [ "$count" -gt 0 ] || continue

  printf '%s\n' "$folders" | tr '\n' '\0' | xargs -0 -P "$PARALLEL" -I{} sh -c '
    p="sources/$NAME/$1/"
    aws s3 sync "s3://$SRC/$p" "s3://$DST/$DST_ROOT$NAME/$1/" --only-show-errors $DRY \
      && echo "  ok   $p" || { echo "  FAIL $p" >&2; exit 1; }
  ' _ {}
done
echo "완료"
