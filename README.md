# amz-s3-sync

운영(prd) 버킷의 데이터 파일이 생기거나 바뀌면, 개발(dev) 버킷으로 **몇 초 안에 자동 복사**합니다.
복사 결과는 매일 08:00 메일로, 실패는 10분 단위 요약 메일로 알립니다.

```
prd: s3://amzn-s3-prd-source/sources/sales_kor/20261201/data/a.csv
dev: s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/20261201/data/a.csv
```

> **dev 버킷에는 원래부터 있던 `sources/` 폴더가 있습니다.** 복사본은 `live_rawdata_to_azuredbx/` 아래로만 쓰며,
> 복사 Lambda·IAM 권한·버킷 정책·보관 규칙·backfill 모두 dev의 `sources/`는 쓰거나 지우지 못하게 막혀 있습니다.

## 목차

1. [개요](#1-개요)
2. [저장소 구성](#2-저장소-구성)
3. [설치 (처음 한 번)](#3-설치-처음-한-번)
4. [스택 파라미터](#4-스택-파라미터)
5. [동시 실행 설정](#5-동시-실행-설정)
6. [메일](#6-메일)
7. [운영](#7-운영)
8. [중지 / 재개](#8-중지--재개)
9. [이전 버전에서 업데이트](#9-이전-버전에서-업데이트)
10. [테스트](#10-테스트)
11. [코딩 규칙](#11-코딩-규칙)
12. [보안](#12-보안)
13. [제약 사항](#13-제약-사항)

---

## 1. 개요

### 동작 구조

```
prd 버킷 ──Object Created──▶ EventBridge ──▶ 복사 Lambda ──S3 서버 사이드 복사──▶ dev 버킷
                                                  │ 재시도 2회 후에도 실패하면 기록
                                                  ▼
          10분마다 / 매일 08:00 KST ───────▶ 알림 Lambda ──▶ SNS ──▶ 이메일
```

`template.yaml` 하나에 Lambda 코드까지 모두 들어 있습니다. 상시 서버나 DB는 없습니다.

### 복사 규칙

| | 경로 예시 | 설명 |
|---|---|---|
| ✅ 복사 | `sources/sales_kor/20261201/data/a.csv` | `sources/{소스}/{yyyymmdd}/data/` 아래 파일 |
| ✅ 복사 | `sources/sales_kor/20261202/data/sub/b.csv` | 다른 날짜 폴더, `data/` 아래 하위 폴더도 포함 |
| ❌ 제외 | `sources/sales_kor/20261201/meta/c.csv` | `data/` 폴더가 아님 |
| ❌ 제외 | `sources/sales_kor/report.csv` | 날짜 폴더 밖 |
| ❌ 제외 | `sources/sales_kor/latest/data/d.csv`, `…/261201/data/…` | 날짜 폴더가 아님 (숫자 8자리만 인정) |

- **날짜 폴더**는 이름을 미리 정해 두지 않고, **숫자 8자리면 어떤 날짜든** 자동으로 잡습니다.
- **두 단계로 거릅니다**: EventBridge 규칙이 먼저 `sources/*/*/data/*` 형태의 파일만 Lambda로 보내고(대상이 아닌 파일은 Lambda가 실행되지 않음), Lambda가 날짜 8자리·소스 이름을 정확히 확인합니다.
- **소스**(`sales_kor`, `sales_hybris` …)는 기본적으로 `sources/` 아래 전부이며, 새 소스도 자동 포함됩니다.

### 주요 특징

| 항목 | 동작 |
|---|---|
| 복사 시점 | 파일 생성·덮어쓰기 직후 (몇 초 이내) |
| 덮어쓰기 | dev에 같은 파일이 있으면 덮어씀. 늦게 도착한 옛 이벤트가 최신 파일을 덮지 않도록 ETag로 확인 |
| 대용량 | S3 안에서 직접 복사 (데이터가 Lambda를 거치지 않음). 파일 하나당 최대 5GB |
| 많은 파일 | 파일마다 Lambda가 병렬 실행 ([동시 실행 설정](#5-동시-실행-설정) 참고) |
| 실패 | 자동 재시도 2회 → 실패 기록 → 10분 요약 메일 |
| 삭제 | prd에서 지운 파일은 dev에 반영하지 않음 |
| 과거 데이터 | `scripts/backfill.sh`로 일괄 복사 (기본 2023-10-01 ~ 오늘) |

---

## 2. 저장소 구성

```
template.yaml                 메인 스택 (복사·알림 Lambda, 스케줄, SNS, 알람)
deployment/dev.yaml           Git sync 배포 파일 (스택 파라미터 값)
policies/                     버킷 정책 2개, dev 90일 보관 규칙 (ARN 대신 자리표시자)
scripts/
  check.sh                    설정 상태 점검 (읽기 전용)
  backfill.sh                 과거 데이터 일괄 복사
  apply-bucket-policies.sh    두 버킷에 정책 적용
  apply-dev-lifecycle.sh      dev 버킷에 보관 규칙 적용
tools/test-file-generator.yaml  (테스트용) prd에 주기적으로 파일을 만드는 별도 스택
tests/                        자동 테스트 (pytest)
pyproject.toml                코딩 규칙(ruff)·pytest 설정
.github/workflows/test.yml    push·PR마다 테스트 실행
```

---

## 3. 설치 (처음 한 번)

| 단계 | 작업 | 필수 | 어디서 |
|:---:|---|:---:|---|
| 0 | 사전 확인 | ● | CloudShell |
| 1 | prd 버킷 EventBridge 켜기 | ● | S3 콘솔 |
| 2 | 스택 배포 | ● | CloudFormation |
| 3 | 메일 받을 사람 등록 | ● | SNS 콘솔 |
| 4 | 동작 확인 + 상태 점검 | ● | CloudShell |
| 5 | 버킷 정책 적용 | 권장 | CloudShell |
| 6 | dev 90일 보관 규칙 | 선택 | CloudShell |
| 7 | 과거 데이터 복사 | 필요 시 | CloudShell |
| 8 | 비용 할당 태그 활성화 | 선택 | Billing 콘솔 |

스크립트는 **AWS CloudShell**(AWS 콘솔 상단 `>_` 아이콘)에서 실행합니다. bash와 aws CLI가 이미 있고 무료입니다.

```bash
git clone https://github.com/jyeon2yu/amz-s3-sync.git && cd amz-s3-sync
```

### 3-0. 사전 확인

| 확인 | 방법 | 판단 |
|---|---|---|
| prd 이벤트 알림을 IaC가 관리하는지 | 사내 Terraform·CloudFormation 저장소에서 버킷 이름 검색 | IaC가 관리하면 1단계를 **그 코드에서** 해야 함 (Terraform `eventbridge = true`, CloudFormation `EventBridgeConfiguration`). 콘솔에서 켜면 다음 IaC 배포 때 꺼짐 |
| Lambda 동시 실행 한도 | [5. 동시 실행 설정](#5-동시-실행-설정) 참고 | `SyncMaxConcurrency` 값 결정 |
| 리전 | prd 버킷 리전 확인 | 스택을 **같은 리전**에 배포해야 이벤트가 전달됨 |

### 3-1. prd 버킷 EventBridge 켜기

prd 버킷에는 Lambda로 가는 S3 이벤트 알림이 약 70개 있습니다. **EventBridge를 켜도 이 알림들은 그대로 동작합니다.** S3가 기존 알림과 별도로 EventBridge에도 이벤트를 보낼 뿐입니다.

1. **현재 설정 백업** (Lambda ARN·계정 ID가 들어 있으니 GitHub에 올리지 마세요. `.gitignore`로 막혀 있습니다)
   ```bash
   aws s3api get-bucket-notification-configuration --bucket amzn-s3-prd-source > prd-notification-backup.json
   python3 -c "import json; c=json.load(open('prd-notification-backup.json')); print('Lambda 알림 수:', len(c.get('LambdaFunctionConfigurations', [])), '| EventBridge:', 'EventBridgeConfiguration' in c)"
   ```
2. **켜기**: S3 콘솔 → prd 버킷 → 속성 → 이벤트 알림 → 하단 **Amazon EventBridge → 편집 → 켜기** → 저장
   > CLI의 `put-bucket-notification-configuration`은 쓰지 마세요. 설정 전체를 덮어써서 기존 알림이 사라질 수 있습니다.
3. **확인**: 1번과 같은 명령을 다시 실행해 **Lambda 알림 수가 그대로이고** `EventBridge: True`인지 봅니다.
4. **되돌리기**: 같은 화면에서 EventBridge만 끄면 됩니다. 기존 알림에는 영향이 없습니다.

### 3-2. 스택 배포

**A. Git sync (권장)** — `main`에 push하면 자동 배포됩니다.

1. GitHub → Settings → Applications → **AWS Connector for GitHub** → Configure → Repository access에 `amz-s3-sync` 추가
2. CloudFormation → 스택 생성(또는 기존 스택 업데이트) → 템플릿 소스 **Git에서 동기화**

| 항목 | 값 |
|---|---|
| 연결 | GitHub 연결 (개발자 도구 → 연결에서 "사용 가능" 상태인지 확인) |
| 리포지토리 / 브랜치 | `jyeon2yu/amz-s3-sync` / `main` |
| 배포 파일 경로 | `deployment/dev.yaml` |
| IAM 역할 | 기본 역할 사용 |
| 풀 리퀘스트에서 댓글 활성화 | **끄기** (public 저장소라 변경 내역이 공개됨) |

연결한 뒤에는 파라미터를 `deployment/dev.yaml`에서만 바꾸세요. 콘솔에서 바꾼 값은 다음 push 때 덮어써집니다.

**B. 콘솔 또는 CLI**

스택 이름 `amzn-s3-prd-to-dev-sync`, 템플릿 `template.yaml`. **`SourceBucket`, `DestBucket`은 기본값이 없으니 직접 입력**하고, 나머지는 기본값을 씁니다.

```bash
aws cloudformation deploy --template-file template.yaml \
  --stack-name amzn-s3-prd-to-dev-sync --capabilities CAPABILITY_IAM \
  --parameter-overrides SourceBucket=amzn-s3-prd-source DestBucket=amzn-s3-dev-source
```

스택 상태가 `CREATE_COMPLETE` / `UPDATE_COMPLETE`면 성공입니다. 실패하면 이벤트 탭에서 상태가 `*_FAILED`인 줄의 **상태 사유**를 확인하세요.

### 3-3. 메일 받을 사람 등록

SNS 콘솔 → 주제 → `amzn-s3-prd-to-dev-sync-notify` → **구독 생성** → 프로토콜 `이메일`, 엔드포인트에 주소 입력

- 받는 사람이 확인 메일의 **Confirm subscription**을 눌러야 메일을 받기 시작합니다.
- 여러 명이면 사람마다 구독을 하나씩 만듭니다. 삭제도 같은 화면에서 합니다.
- 이메일 주소는 저장소에 두지 않습니다.

### 3-4. 동작 확인

> **주의**: prd `sources/` 아래에 올린 테스트 파일은 경로 조건이 맞는 **기존 운영 Lambda 알림도 실행**시킬 수 있습니다.
> 먼저 3-1의 백업 파일로 테스트할 경로에 걸리는 알림이 없는지 확인하세요.

```bash
python3 - <<'EOF'
import json
key = "sources/sales_kor/20991231/data/check.txt"   # 테스트할 경로
c = json.load(open("prd-notification-backup.json"))
for kind in ("LambdaFunctionConfigurations", "QueueConfigurations", "TopicConfigurations"):
    for n in c.get(kind, []):
        if not any(e.startswith("s3:ObjectCreated") for e in n.get("Events", [])):
            continue  # upload only fires ObjectCreated notifications
        rules = {r["Name"].lower(): r["Value"] for r in n.get("Filter", {}).get("Key", {}).get("FilterRules", [])}
        if key.startswith(rules.get("prefix", "")) and key.endswith(rules.get("suffix", "")):
            print("이 경로에 걸리는 알림:", kind, n.get("Id"), rules)
EOF
```

아무것도 출력되지 않으면 그 경로로 테스트합니다. 날짜 폴더는 실제 데이터와 섞이지 않도록 먼 미래 날짜 `20991231`을 씁니다.

```bash
echo "sync check" > check.txt
aws s3 cp check.txt s3://amzn-s3-prd-source/sources/sales_kor/20991231/data/check.txt
sleep 30
aws s3 ls s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/20991231/data/   # check.txt가 보이면 정상
aws s3 ls s3://amzn-s3-dev-source/sources/sales_kor/20991231/                          # 아무것도 없어야 정상

# 정리
aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/20991231/data/check.txt
aws s3 rm s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/20991231/data/check.txt
```

- **복사되지 않으면**: CloudWatch 로그 `/aws/lambda/amzn-s3-prd-to-dev-sync`와 EventBridge 규칙의 모니터링 탭(`TriggeredRules`, `Invocations`)을 확인합니다.
- **메일 확인**: Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-notify` → 테스트 이벤트 `{"action": "daily_report"}`로 바로 받아 볼 수 있습니다.
- **상태 점검**: 마지막으로 `./scripts/check.sh`를 실행해 `FAIL 0개`인지 확인합니다 ([7. 운영](#7-운영) 참고).

### 3-5. 버킷 정책 적용 (권장)

```bash
./scripts/apply-bucket-policies.sh       # 정책을 보여 주고 버킷마다 yes 입력
```

| 버킷 | 규칙 | 내용 |
|---|---|---|
| prd | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| prd | `AllowSyncLambdaReadSources` | 복사 역할에 `sources/*` 읽기 허용 |
| prd | `AllowSyncLambdaListBucket` | 복사 역할에 목록 조회 허용 (지워진 파일을 403 대신 404로 판별해 오류 없이 건너뜀) |
| dev | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| dev | `AllowSyncLambdaWriteSources` | 복사 역할에 `live_rawdata_to_azuredbx/*` 쓰기만 허용 |

- 정책 파일에는 ARN·계정 ID 대신 자리표시자(`<SYNC_ROLE_ARN>`, `<DEST_ROOT>`)만 있습니다. 스크립트가 실행할 때 스택에서 값을 읽어 메모리에서만 채웁니다.
- **Principal에는 IAM 역할 ARN**(`arn:aws:iam::…:role/…SyncRole…`)이 들어갑니다.
  - Lambda 함수 ARN을 넣으면 `Invalid principal in policy` 오류가 납니다.
  - `"*"`를 넣으면 공개 정책이 되어 퍼블릭 액세스 차단에 막힙니다.
- 버킷에 기존 정책이 있으면 덮어쓰지 않고 중단합니다. 이때는 S3 콘솔에서 기존 정책에 위 항목을 추가하세요.
- 같은 AWS 계정이면 `Allow` 규칙 없이도 IAM 역할 권한만으로 복사가 동작합니다 (`Allow` 규칙은 의도 명시용).

### 3-6. dev 90일 보관 규칙 (선택)

```bash
./scripts/apply-dev-lifecycle.sh         # 규칙을 보여 주고 yes 입력
```

- dev `live_rawdata_to_azuredbx/` 아래 파일을 **dev에 복사된 날부터 90일** 뒤 영구 삭제합니다 (폴더 이름의 날짜와는 무관).
- 그 밖의 데이터(dev의 기존 `sources/` 포함)는 건드리지 않습니다. `PREFIX=sources/`로는 실행되지 않게 막혀 있습니다.
- 버전 관리가 켜져 있으면 이전 버전은 1일 뒤 삭제합니다. 미완료 분할 업로드(backfill이 큰 파일에 사용)는 7일 뒤 정리합니다.
- 기존 수명 주기 규칙이 있으면 덮어쓰지 않고 중단합니다.

### 3-7. 과거 데이터 복사

자동 복사는 배포 이후에 생기거나 바뀐 파일만 대상이므로, 그전 파일은 한 번 복사합니다.

```bash
DRY_RUN=1 ./scripts/backfill.sh          # 먼저 대상만 확인
./scripts/backfill.sh                     # 모든 소스, 20231001 ~ 오늘(KST)
./scripts/backfill.sh sales_kor           # 특정 소스만
START_DATE=20240101 END_DATE=20240131 ./scripts/backfill.sh sales_kor
```

- **복사 범위**: 복사 Lambda와 같은 규칙입니다. 기간 안의 날짜 폴더(8자리)에서 `data/` 아래만 복사합니다.
- **설정값 출처**: 버킷 이름과 dev 경로는 스택 파라미터에서 읽습니다. 스택 이름이 다르면 `STACK=<이름>`을 앞에 붙입니다.
- **다시 실행해도 안전**: 이미 같은 파일은 건너뛰므로 중간에 끊겨도 다시 실행하면 됩니다.
- **기존 알림에 영향 없음**: S3끼리 직접 복사하므로 prd의 기존 Lambda 알림은 실행되지 않습니다. 일일 리포트 건수에도 포함되지 않습니다.

### 3-8. 비용 할당 태그 활성화 (선택)

Billing 콘솔 → 비용 할당 태그 → `Project`, `Component` 선택 → **활성화** (최대 24시간 뒤부터 집계)

---

## 4. 스택 파라미터

| 파라미터 | 기본값 | 설명 |
|---|---|---|
| `SourceBucket` | (없음, 필수) | prd 버킷 이름. 예: `amzn-s3-prd-source` |
| `DestBucket` | (없음, 필수) | dev 버킷 이름. 예: `amzn-s3-dev-source`. `SourceBucket`과 같으면 무한 복사가 되므로 거부 |
| `DestRoot` | `live_rawdata_to_azuredbx/` | dev의 복사 폴더. prd `sources/{소스}/…` → dev `{DestRoot}{소스}/…`. **`sources/`는 거부** |
| `SourceNames` | `*` | `*`면 모든 소스. 일부만 복사하려면 이름만 콤마로 구분 (`sales_hybris,sales_kor`) |
| `SyncMaxConcurrency` | `0` | 복사 Lambda 동시 실행 예약 수. `0`은 예약 안 함 → [5. 동시 실행 설정](#5-동시-실행-설정) |

버킷 이름은 바뀔 수 있어 기본값을 두지 않았습니다. 스크립트도 버킷 이름을 스택 파라미터에서 읽으므로, 버킷 이름이 바뀌면 스택 파라미터만 고치면 됩니다.

---

## 5. 동시 실행 설정

### 권장값

| 계정 한도 | 권장 `SyncMaxConcurrency` | 이유 |
|---|---|---|
| **1000** | **20** | 다른 Lambda가 쓸 980이 남음. 평소 계정 사용량이 수 개 수준이면 영향 없음 |
| 10 | `0` (예약 안 함) | 0보다 큰 값을 넣으면 배포 실패. Service Quotas에서 1000으로 상향 요청 권장 |

- **설정 방법**: Git sync는 `deployment/dev.yaml`의 `SyncMaxConcurrency`를, 콘솔은 스택 업데이트에서 파라미터를 바꿉니다.
- **값의 의미**: 예약 동시성은 **상한이면서 보장**입니다. 복사 Lambda는 최대 20개까지만 동시에 실행되고, 다른 Lambda가 바빠도 20개 자리는 항상 확보됩니다.
- **처리량**: 작은 파일 하나 복사에 약 1초라 20개 동시면 초당 약 20개(시간당 약 7만 개)입니다. 하루 수천 개 수준이면 충분합니다.
- **조정 범위**: 처리량이 적으면 10도 충분합니다. 50 이상은 S3 요청만 몰리고 얻는 것이 없습니다.
- **AWS 제약**: AWS는 예약되지 않은 동시성을 최소 100 남기도록 요구합니다.

### 한도와 사용량 확인

| 확인 | 방법 |
|---|---|
| 계정 한도 | Service Quotas → AWS Lambda → **Concurrent executions** (적용된 값), 또는 `aws lambda get-account-settings --query AccountLimit` |
| 실제 사용량 | CloudWatch → 지표 → Lambda → 전체 함수 → `ConcurrentExecutions` (통계: 최대) |
| 대기 발생 여부 | CloudWatch → Lambda → 복사 함수의 `Throttles` 지표 |

한도는 **리전별**입니다. 스택을 배포한 리전에서 확인하세요.

### 파일이 한꺼번에 많이 들어오면? (예: 100개, 상한 20)

```
파일 100개 → 이벤트 100개 → Lambda 비동기 대기열
  ├─ 20개 즉시 실행
  └─ 80개는 제한에 걸림(스로틀) → 대기열에서 잠시 뒤 자동 재시도 → 자리가 나면 실행
```

- **처리 방식**: 나머지는 대기했다가 자리가 나는 대로 처리됩니다. 작은 파일 100개는 몇 초 안에 끝납니다.
- **순서**: 보장되지 않습니다. 다만 ETag 확인 덕분에, 같은 파일이 연달아 바뀌어도 **옛 버전이 최신 파일을 덮어쓰지 않습니다.**
- **실패 처리**: 대기는 실패로 세지 않습니다. 재시도 2회 횟수에 들어가지 않고 **최대 6시간**까지 다시 시도하므로, 그 안에 처리되면 실패 메일도 오지 않습니다.
- **상한 조정**: `Throttles`가 가끔 생기는 것은 정상입니다. 계속 높게 나오면 상한을 조금 올립니다.

---

## 6. 메일

### 10분 실패 요약

매 10분(:00, :10, … :50)마다 직전 10분 구간을 확인하고, **실패가 있을 때만** 보냅니다.

```
제목: [S3 Sync] FAILED 3/120

총 120건 중 3건 실패

* 전송 시간 : 10:08~10:18 KST
* 에러 유형 : AccessDenied 2건, Timeout 1건
```

### 일일 리포트

매일 08:00 KST에 지난 24시간을 보냅니다. 처리 건이 0이어도 보내므로, 복사가 멈춘 것을 알아차릴 수 있습니다.

```
제목: [S3 Sync] Daily report

총 111건 중 110건 성공 / 1건 실패

* 기간 : 12-02 08:00 ~ 12-03 08:00 KST
* 에러 유형 : AccessDenied 1건
```

### 참고

- **파일명**: 메일에는 파일명이 없습니다. 실패한 파일은 [7. 운영](#7-운영)의 조회 쿼리로 확인합니다.
- **도착 시점**: 실패 메일은 실패 후 최대 약 12분 뒤에 옵니다(로그 수집 지연 때문에 집계 구간을 2분 앞당김). 수천 건이 실패해도 시간당 최대 6통입니다.
- **건수 기준**: 건수는 복사 횟수입니다. 같은 파일이 여러 번 덮어써지면 그만큼 셉니다.
- **알람**: 알림 Lambda가 메일을 만들거나 보내지 못하면, CloudWatch 알람 `<스택>-notify-errors`가 같은 수신자에게 영문 메일을 보냅니다.

---

## 7. 운영

### 상태 점검 (`scripts/check.sh`)

스택 밖에서 손으로 한 설정까지 포함해 현재 상태를 한 번에 확인합니다. **읽기만 하고 아무것도 바꾸지 않으며**, 계정 ID·이메일은 출력하지 않습니다.

```bash
./scripts/check.sh                     # 기본 스택: amzn-s3-prd-to-dev-sync (다르면 STACK=<이름>)
```

```
== prd 버킷 이벤트
  OK    EventBridge 켜짐
        기존 Lambda 이벤트 알림: 70개 (이전 점검 결과와 같은지 비교)
== 복사 Lambda
  FAIL  스로틀됨 (예약 동시성 0, 복사 중지 상태)
...
결과: FAIL 1개, WARN 0개
```

| 점검 | FAIL (즉시 조치) | WARN (확인 권장) |
|---|---|---|
| 스택 | 상태가 `*_COMPLETE`가 아님 | |
| prd 버킷 | EventBridge 꺼짐 (복사가 전혀 안 됨) | |
| EventBridge 규칙 | 복사 규칙 비활성화 | 메일 규칙 비활성화 |
| 복사 Lambda | 스로틀됨 (예약 동시성 0) | 예약 동시성이 스택 값과 다름 (콘솔에서 바뀜) |
| 메일 | 확인된 구독 0개, 알림 오류 알람 `ALARM` | 확인 대기 구독 있음 |
| 버킷 정책 | | 우리 규칙이 없거나 SyncRole이 바뀜 (스택 재생성 후) |
| dev 보관 규칙 | **dev `sources/` 대상 규칙이 켜짐** (원본 데이터 삭제 위험) | `live_rawdata_to_azuredbx/` 규칙 없음 |

- **언제 실행하나**: 설치 직후, 설정을 바꾼 뒤, 담당자가 바뀔 때, 그리고 주기적으로(예: 주 1회) 실행하세요. FAIL이 있으면 종료 코드 1을 돌려줍니다.
- **필요한 읽기 권한**: `cloudformation:Describe*`, `s3:GetBucketNotification`, `s3:GetBucketPolicy`, `s3:GetLifecycleConfiguration`, `events:DescribeRule`, `lambda:GetFunctionConcurrency`, `sns:ListSubscriptionsByTopic`, `cloudwatch:DescribeAlarms`.
- **기존 알림 수 추적**: "기존 Lambda 이벤트 알림" 수는 prd의 다른 팀 설정입니다. 갑자기 줄었다면 누군가 알림 설정을 덮어쓴 것이니 확인하세요.

### 자주 하는 작업

| 할 일 | 방법 |
|---|---|
| 실패한 파일 확인 | Logs Insights → `/aws/lambda/amzn-s3-prd-to-dev-sync-notify`<br>`filter status="failed" \| fields @timestamp, key, error, msg \| sort @timestamp desc` |
| 소스·날짜별 복사 건수 | Logs Insights → `/aws/lambda/amzn-s3-prd-to-dev-sync`<br>`filter status="copied" \| stats count(*) as files by source, folder \| sort source, folder` |
| 실패 파일 다시 복사 | 원인 해결 후 `START_DATE=<yyyymmdd> END_DATE=<yyyymmdd> ./scripts/backfill.sh <소스>` |
| 리포트 즉시 보내기 | Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-notify` → 테스트 이벤트 `{"action": "daily_report"}` |
| 소스 추가·삭제 | `SourceNames=*`면 할 일 없음. 목록을 쓰면 `SourceNames` 변경 후 새 소스는 `backfill.sh <소스>` |
| 받는 사람 추가·삭제 | SNS 콘솔 → 주제 `amzn-s3-prd-to-dev-sync-notify` → 구독 생성·삭제 |
| 리소스 한눈에 보기 | Resource Groups & Tag Editor → 저장된 리소스 그룹 `amzn-s3-prd-to-dev-sync` |
| 비용 보기 | Cost Explorer → 필터 `Tag: Project = amzn-s3-prd-to-dev-sync`, 그룹 `Tag: Component` (`sync`/`notify`) |
| 스택 삭제 | `aws cloudformation delete-stack --stack-name amzn-s3-prd-to-dev-sync` (버킷·데이터는 유지, 로그는 삭제) |

S3 저장·요청 비용은 버킷 비용이라 위 태그 집계에 들어가지 않습니다. 필요하면 S3 콘솔에서 버킷에 직접 태그를 붙이세요. CLI `put-bucket-tagging`은 기존 태그를 모두 덮어쓰니 쓰지 마세요.

---

## 8. 중지 / 재개

CloudFormation 스택에는 일시 중지 기능이 없으므로, 복사 Lambda가 실행되지 않게 합니다.

| 중지 기간 | 중지 | 재개 | 중지 중 생긴 파일 |
|---|---|---|---|
| **몇 시간 이내** (권장) | Lambda 콘솔 → `amzn-s3-prd-to-dev-sync` → **스로틀** | 구성 → 동시성 → 편집 → 원래 값으로 (`SyncMaxConcurrency` 값 또는 "예약되지 않은 계정 동시성 사용") | 대기열에 쌓였다가 **재개 후 자동 복사**. 6시간을 넘긴 것은 실패로 기록됨 → backfill |
| **오래** | EventBridge 콘솔 → 규칙 `…-ObjectCreatedRule-…` → **비활성화** | 같은 규칙 → **활성화** | 쌓이지 않고 사라짐 → 재개 후 **반드시** `START_DATE=<중지 시작일> ./scripts/backfill.sh` |

- **상태 확인**: 중지·재개 후 `./scripts/check.sh`를 실행하면 중지 상태(스로틀, 규칙 비활성화)가 FAIL/WARN으로 보입니다. 재개 후에는 `FAIL 0개`인지 확인하세요.
- **메일도 멈추려면**: 규칙 `…-DailyReportRule-…`과 `…-FailureDigestRule-…`도 비활성화합니다. 리포트를 켜 두면 중지 기간에 `총 0건`으로 와서 멈춘 상태를 확인할 수 있습니다.
- **하지 말 것**
  - **스택 삭제**: 로그가 지워지고, 다시 만들면 역할 ARN이 바뀌어 버킷 정책도 다시 고쳐야 합니다.
  - **prd 버킷의 EventBridge 끄기**: 같은 버킷 이벤트를 쓰는 다른 규칙까지 멈출 수 있습니다.
- **중지 중 스택 업데이트 금지**: 콘솔에서 바꾼 설정은 스택 밖의 변경이라, 업데이트하면 템플릿 값으로 돌아가 다시 켜질 수 있습니다. Git sync를 쓰면 중지 기간에 `main`에 push하지 마세요.

---

## 9. 이전 버전에서 업데이트

### dev `sources/`로 복사하던 버전 (`DestPrefix` 파라미터가 있던 버전)

1. **이전 보관 규칙부터 삭제**: 이전 규칙 `sync-sources-expire-90d`는 dev의 `sources/`를 대상으로 해서 원래 데이터를 지웁니다.
   ```bash
   aws s3api get-bucket-lifecycle-configuration --bucket amzn-s3-dev-source --query "Rules[].[ID,Status,Filter.Prefix]" --output table
   ```
   `sources/`로 된 `sync-sources-*` 규칙이 있으면 S3 콘솔 → dev 버킷 → 관리 탭에서 삭제합니다. 다른 규칙은 건드리지 마세요.
2. **덮어쓴 파일 확인**: Logs Insights → `/aws/lambda/amzn-s3-prd-to-dev-sync` → `filter status="copied" | fields @timestamp, key`로, 그동안 dev `sources/`에 복사된 경로를 확인합니다. 버전 관리가 켜져 있으면 이전 버전을 되살릴 수 있습니다.
3. 아래 "dev 폴더 이름 변경"의 2~4단계를 진행합니다.

### dev 폴더 이름 변경 (`inbound_source/` 등 → `live_rawdata_to_azuredbx/`)

1. **스택 업데이트**: `DestRoot`가 `live_rawdata_to_azuredbx/`인지 확인합니다. 콘솔은 이전 값을 그대로 두는 경우가 있습니다.
2. **dev 버킷 정책** (적용했다면): `AllowSyncLambdaWriteSources`의 Resource를 `arn:aws:s3:::<dev버킷>/live_rawdata_to_azuredbx/*`로 바꿉니다.
3. **보관 규칙** (적용했다면): 이전 폴더 대상 규칙을 지우고 `./scripts/apply-dev-lifecycle.sh`로 다시 적용합니다.
4. **이전 폴더 데이터**: 자동으로 옮겨지지 않습니다. `aws s3 sync s3://<dev버킷>/<이전폴더>/ s3://<dev버킷>/live_rawdata_to_azuredbx/`로 옮기거나, backfill로 prd에서 다시 복사합니다.
5. **확인**: [3-4. 동작 확인](#3-4-동작-확인)으로 새 경로를 확인합니다.

---

## 10. 테스트

### 자동 테스트

AWS에 접속하지 않습니다. S3는 moto로, Logs Insights와 메일 발송은 가짜 객체로 대체하며, `template.yaml`의 Lambda 코드를 그대로 꺼내 실행합니다.

```bash
pip install -r requirements-dev.txt
ruff check tests
cfn-lint template.yaml tools/test-file-generator.yaml
pytest
```

| 파일 | 검증 내용 |
|---|---|
| `tests/test_sync.py` | 복사 대상 경로, `+`·`%`·공백·한글 파일명, 지워진 파일 건너뛰기, 권한 오류 재시도, 덮어쓰기 경쟁, `CopyObject` 한 번만 호출, 원본 태그 미조회 |
| `tests/test_notify.py` | 실패 시 기록만 함, 메일 형식(글자 단위), 10분 스케줄과 집계 구간 일치, 메일 제목 영문 |
| `tests/test_template.py` | 리소스 목록 고정, EventBridge 경로 필터(Lambda 규칙보다 넓고 `data/` 밖은 차단), 템플릿 영문 전용, 입력값 검증, 최소 권한, 정책·배포 파일에 계정 ID·키·이메일 없음 |
| `tests/test_scripts.py` | backfill 날짜 필터, 정책·보관 규칙 스크립트의 안전장치, 상태 점검의 FAIL/WARN 판정과 민감 정보 미출력 |
| `tests/test_code_style.py` | 템플릿 안 Lambda 코드의 코딩 규칙 (`ruff`, snake_case, 한 글자 이름 금지, 분할 복사 미사용) |

GitHub Actions가 `main` push와 PR마다 위 검사를 실행합니다. 워크플로는 읽기 권한만 갖고 AWS 인증 정보를 쓰지 않으며, Action은 커밋 SHA로 고정되어 있습니다.

### 실제 환경 테스트 (`tools/test-file-generator.yaml`)

별도 스택으로 배포하면, 작은 Lambda가 주기적으로 prd에 CSV 파일을 만듭니다.

```
s3://<SourceBucket>/sources/sales_kor/<오늘 yyyymmdd>/data/test_<HHMMSS>.csv
```

- **파라미터**: `TestSource`(기본 `sales_kor`), `IntervalMinutes`(기본 15), `FileSizeKB`(기본 10, `10240`이면 10MB)
- **쓰기 범위**: `test_`로 시작하는 파일만 쓸 수 있어 실제 데이터를 덮어쓰지 않습니다. Git sync 배포에는 포함되지 않습니다.
- **주의**: 기존 운영 Lambda 알림도 실행될 수 있습니다. 배포 전에 [3-4](#3-4-동작-확인)의 경로 검사로 `sources/sales_kor/20261201/data/test_000000.csv`를 확인하고, 걸리면 `TestSource`를 `sales_test` 같은 다른 이름으로 바꾸세요.
- **정리**: 테스트가 끝나면 스택을 삭제하고 `test_` 파일만 지웁니다. `--dryrun` 결과에 `test_`로 시작하지 않는 파일이 있으면 실행하지 마세요.
  ```bash
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "*/data/test_*" --dryrun
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "*/data/test_*"
  aws s3 rm s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/ --recursive --exclude "*" --include "*/data/test_*"
  ```

---

## 11. 코딩 규칙

- **스타일**: PEP 8, 한 줄 120자까지. `ruff`가 `pyproject.toml` 설정으로 검사합니다.
- **이름**: 변수·함수는 `snake_case`, 모듈 상수는 `UPPER_SNAKE_CASE`. 한 글자 이름(`m`, `d`, `e` 등)은 쓰지 않습니다(`_` 제외).
- **템플릿 안 Lambda 코드**: 같은 규칙을 따르며 `tests/test_code_style.py`가 검사합니다. 템플릿은 영문 전용이라 한글 문구는 유니코드 이스케이프로 씁니다.
- **변경 절차**: 코드를 고치면 테스트도 함께 고치거나 추가하고, GitHub Actions(`test`)가 통과한 뒤 `main`에 반영합니다.

---

## 12. 보안

- **public 저장소**: 비밀번호, Access Key, 토큰, 실제 이메일, AWS 계정 ID를 커밋하지 마세요. 값이 채워진 정책 파일, 알림 설정 백업, `.env`, 키 파일은 `.gitignore`로 막혀 있습니다.
- **AWS 인증**: Access Key를 파일에 저장하지 말고 CloudShell이나 IAM Identity Center(SSO)를 쓰세요.
- **최소 권한**: 복사 역할은 prd `sources/*` 읽기와 목록 조회, dev `live_rawdata_to_azuredbx/*` 쓰기만 할 수 있습니다.
- **GitHub 설정**: Settings → Code security에서 **Secret scanning**, **Push protection**을 켜세요.
- **`main` 브랜치 보호**: Git sync에서는 `main` push가 곧 운영 계정 배포입니다. Settings → Branches에서 직접 push 금지, PR 필수, `test` 통과 필수로 설정하세요.
- **스크린샷 공유**: AWS 콘솔 오류 화면에는 계정 ID와 사용자 이름이 보이는 경우가 많습니다. 외부에 공유할 때 가리세요.

---

## 13. 제약 사항

| 항목 | 내용 | 대응 |
|---|---|---|
| 파일 크기 | 복사 Lambda는 분할 복사 없이 `CopyObject` 한 번만 호출 → **파일당 최대 5GB** | 넘는 파일은 실패 메일에 잡힘 → `backfill.sh`로 복사 (aws CLI가 분할 복사) |
| 삭제 | prd에서 지운 파일은 dev에 반영되지 않음 | 필요하면 dev에서 직접 삭제하거나 90일 보관 규칙 사용 |
| 데이터 관리 | `SourceNames=*`면 prd의 새 소스가 검토 없이 dev로 복사됨 | 민감한 소스가 생길 수 있으면 이름 목록 사용 |
| KMS 암호화 | 버킷이 SSE-KMS면 복사 역할에 KMS 권한 필요 | 해당 키에 `kms:Decrypt`(prd), `kms:GenerateDataKey`(dev) 추가 |
| 계정·리전 | prd 버킷과 스택은 같은 리전이어야 함 | dev 버킷이 다른 계정이면 dev 버킷 정책의 쓰기 허용이 필수 |
| 템플릿 문자 | `template.yaml`은 영문(ASCII)만 사용 (업로드 시 한글이 `??`로 깨진 적 있음) | 한글은 유니코드 이스케이프로 작성 |
