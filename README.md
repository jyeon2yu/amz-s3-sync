# amz-s3-sync

운영 버킷 `amzn-s3-prd-source`의 `sources/` 아래에 파일이 생기거나 덮어써지면, 개발 버킷 `amzn-s3-dev-source`의 `live_rawdata_to_azuredbx/` 아래로 자동 복사합니다. 복사 결과는 매일 메일로, 실패는 10분 단위 요약 메일로 알립니다.

```
prd: sources/sales_kor/20261201/data/a.csv
dev: live_rawdata_to_azuredbx/sales_kor/20261201/data/a.csv
```

**dev 버킷에는 원래부터 있던 `sources/` 폴더가 있습니다.** 이 데이터를 덮어쓰거나 지우지 않도록 복사 Lambda, IAM 권한, 버킷 정책, 수명 주기 규칙, backfill 모두 dev의 `sources/`는 쓰지 못하게 막혀 있습니다.

CloudFormation 템플릿 하나(`template.yaml`)에 Lambda 코드까지 모두 들어 있습니다. 상시 서버나 DB는 없습니다.

## 동작 구조

```
amzn-s3-prd-source ──Object Created──▶ EventBridge ──▶ 복사 Lambda ──서버 사이드 복사──▶ amzn-s3-dev-source
                                                            │ 재시도 2회 후에도 실패
                                                            ▼
             10분마다 / 매일 08:00 KST ─────────────▶ 알림 Lambda ──▶ SNS ──▶ 이메일
```

| 항목 | 동작 |
|---|---|
| 복사 대상 | `sources/{소스}/{yyyymmdd}/data/` 아래 파일 (data 아래 하위 폴더 포함). 날짜 폴더는 이름을 정해 두지 않고 **숫자 8자리면 어떤 날짜든** 잡음 (20261201, 20261202 …). 기본은 모든 소스, 새 소스 폴더도 자동 포함 |
| 복사하지 않음 | `data/` 밖의 파일 (`…/20261201/meta/x.csv`), 날짜 폴더 밖의 파일 (`sources/sales_kor/report.csv`), 날짜가 아닌 폴더 (`latest/`, 6자리 `261201/` 등) |
| 복사 시점 | 파일 생성 또는 덮어쓰기 이벤트 직후 (몇 초 이내) |
| 덮어쓰기 | 대상(`live_rawdata_to_azuredbx/` 아래 같은 경로)도 덮어씀. 이벤트의 ETag가 현재 파일과 같을 때만 복사해, 늦게 도착한 옛 이벤트가 최신 파일을 덮지 않음 |
| 대용량·다수 파일 | S3 안에서 직접 복사(데이터가 Lambda를 거치지 않음). 파일마다 `CopyObject` 한 번 (분할 복사는 쓰지 않음, **파일 하나당 최대 5GB**). 파일마다 Lambda가 병렬 실행 |
| 실패 처리 | 자동 재시도 2회 → 그래도 실패하면 기록 → 10분마다 요약 메일 |
| 일일 리포트 | 매일 08:00 KST, 지난 24시간 성공·실패 건수와 에러 유형 |
| 삭제 | 소스에서 지운 파일은 대상에 반영하지 않음 |
| 과거 데이터 | `scripts/backfill.sh`로 2023-10-01 ~ 오늘 일괄 복사 |

## 저장소 구성

```
template.yaml               메인 스택 (복사·알림 Lambda, 스케줄, SNS 토픽, 알람)
deployment/dev.yaml         Git sync 배포 파일 (스택 파라미터)
policies/
  prd-bucket-policy.json    소스 버킷 정책 (ARN 대신 자리표시자)
  dev-bucket-policy.json    대상 버킷 정책 (ARN 대신 자리표시자)
  dev-lifecycle.json        대상 버킷 90일 보관 규칙
scripts/
  backfill.sh               과거 데이터 일괄 복사
  apply-bucket-policies.sh  두 버킷에 정책 적용
  apply-dev-lifecycle.sh    대상 버킷에 수명 주기 규칙 적용
tools/
  test-file-generator.yaml  (테스트용) 소스 버킷에 주기적으로 파일 생성하는 별도 스택
tests/                      자동 테스트 (pytest)
pyproject.toml              코딩 규칙(ruff)·pytest 설정
.github/workflows/test.yml  push·PR마다 테스트 실행
```

## 작업 순서

| 단계 | 작업 | 필수 | 어디서 |
|---|---|---|---|
| 0 | 사전 확인 | 필수 | CloudShell |
| 1 | prd 버킷 EventBridge 켜기 (기존 알림 백업·확인 포함) | 필수 | S3 콘솔 + CloudShell |
| 2 | 스택 배포 | 필수 | CloudFormation |
| 3 | 메일 받을 사람 등록 | 필수 | SNS 콘솔 |
| 4 | 동작 확인 | 필수 | CloudShell |
| 5 | 버킷 정책 적용 | 권장 | CloudShell |
| 6 | dev 90일 보관 규칙 적용 | 선택 | CloudShell |
| 7 | 과거 데이터 일괄 복사 | 필요 시 | CloudShell |
| 8 | 비용 할당 태그 활성화 | 선택 | Billing 콘솔 |

이미 이전 버전 스택을 배포했다면 맨 아래 [이전 버전에서 업데이트](#이전-버전에서-업데이트)를 먼저 보세요.

스크립트는 **AWS CloudShell**(AWS 콘솔 상단 `>_` 아이콘)에서 실행합니다. bash와 aws CLI가 이미 있고 무료입니다.
```bash
git clone https://github.com/jyeon2yu/amz-s3-sync.git && cd amz-s3-sync
```

### 0. 사전 확인
| 확인 | 명령 / 방법 | 판단 |
|---|---|---|
| prd 이벤트 알림을 IaC가 관리하는지 | 사내 Terraform·CloudFormation 저장소에서 `amzn-s3-prd-source` 검색 | IaC가 관리하면 1단계를 콘솔이 아니라 **그 코드**에서 해야 함 (Terraform `eventbridge = true`, CloudFormation `EventBridgeConfiguration`). 콘솔에서 켜면 다음 IaC 배포 때 꺼짐 |
| Lambda 동시 실행 한도 | `aws lambda get-account-settings --query AccountLimit.ConcurrentExecutions` | 10이면 `SyncMaxConcurrency`는 `0` 유지 (0보다 크면 배포 실패). 1000이면 `20` 권장 |
| 리전 | prd 버킷과 스택을 같은 리전에 배포 | 다르면 이벤트가 전달되지 않음 |
| dev 버킷의 기존 `sources/` | 이 데이터는 건드리지 않음 | 복사본은 `live_rawdata_to_azuredbx/` 아래로만 감 |

### 1. prd 버킷 EventBridge 켜기
prd에는 Lambda로 가는 S3 이벤트 알림이 약 70개 있습니다. **EventBridge를 켜도 이 알림들은 그대로 동작합니다.** S3가 기존 알림과 별도로 EventBridge에도 이벤트를 보낼 뿐입니다.

1. 현재 설정 백업 (Lambda ARN과 계정 ID가 들어 있으니 **GitHub에 올리지 마세요**)
   ```bash
   aws s3api get-bucket-notification-configuration --bucket amzn-s3-prd-source > prd-notification-backup.json
   python3 -c "import json; c=json.load(open('prd-notification-backup.json')); print('Lambda 알림 수:', len(c.get('LambdaFunctionConfigurations', [])), '| EventBridge:', 'EventBridgeConfiguration' in c)"
   ```
2. S3 콘솔 → `amzn-s3-prd-source` → 속성 → 이벤트 알림 → 하단 **Amazon EventBridge → 편집 → 켜기** → 저장
   CLI `put-bucket-notification-configuration`은 쓰지 마세요. 설정 전체를 덮어써서 기존 알림 70개가 사라질 수 있습니다.
3. 다시 확인: **Lambda 알림 수가 1번과 같고**, `EventBridge: True`여야 합니다.
   ```bash
   aws s3api get-bucket-notification-configuration --bucket amzn-s3-prd-source \
     | python3 -c "import json,sys; c=json.load(sys.stdin); print('Lambda 알림 수:', len(c.get('LambdaFunctionConfigurations', [])), '| EventBridge:', 'EventBridgeConfiguration' in c)"
   ```
4. 되돌리려면 같은 화면에서 EventBridge만 **끄기**합니다. 기존 알림에는 영향이 없습니다.

### 2. 스택 배포
**A. Git sync (권장)**: `main`에 push하면 자동 배포됩니다.

1. GitHub → Settings → Applications → **AWS Connector for GitHub** → Configure → Repository access에 `amz-s3-sync` 추가
2. CloudFormation → 스택 생성(또는 기존 스택 업데이트) → 템플릿 소스 **Git에서 동기화**

| 항목 | 값 |
|---|---|
| 연결 | GitHub 연결 (개발자 도구 → 연결에서 상태가 "사용 가능"인지 확인) |
| 리포지토리 / 브랜치 | `jyeon2yu/amz-s3-sync` / `main` |
| 배포 파일 경로 | `deployment/dev.yaml` |
| IAM 역할 | 기본 역할 사용 |
| 풀 리퀘스트에서 댓글 활성화 | **끄기** (public 저장소라 변경 내역이 공개됨) |

연결한 뒤에는 파라미터를 `deployment/dev.yaml`에서만 바꾸세요. 콘솔에서 바꾼 값은 다음 push 때 덮어써집니다. 기존 스택에 연결하기 전에는 `deployment/dev.yaml` 값이 현재 스택 값과 같은지 먼저 확인하세요.

**B. 콘솔 또는 CLI**: 스택 이름 `amzn-s3-prd-to-dev-sync`, 템플릿 `template.yaml`. **`SourceBucket`, `DestBucket`은 기본값이 없으니 직접 입력**하고, 나머지는 기본값 그대로 두면 됩니다 (`DestRoot=live_rawdata_to_azuredbx/`, `SourceNames=*`, `SyncMaxConcurrency=0`).
```bash
aws cloudformation deploy --template-file template.yaml \
  --stack-name amzn-s3-prd-to-dev-sync --capabilities CAPABILITY_IAM \
  --parameter-overrides SourceBucket=amzn-s3-prd-source DestBucket=amzn-s3-dev-source
```
배포 결과는 스택 상태가 `CREATE_COMPLETE` 또는 `UPDATE_COMPLETE`인지로 확인합니다. 실패하면 이벤트 탭에서 상태가 `*_FAILED`인 줄의 **상태 사유**를 확인하세요.

### 3. 메일 받을 사람 등록
SNS 콘솔 → 주제 → `amzn-s3-prd-to-dev-sync-notify` → **구독 생성** → 프로토콜 `이메일`, 엔드포인트에 주소 입력.
받는 사람이 확인 메일에서 **Confirm subscription**을 눌러야 받기 시작합니다. 여러 명이면 사람마다 구독을 하나씩 만들고, 삭제도 같은 화면에서 합니다. 이메일은 저장소에 두지 않습니다.

### 4. 동작 확인
**주의: prd `sources/` 아래에 올린 테스트 파일은 경로 조건이 맞는 기존 운영 Lambda(70개 중 일부)도 실행시킬 수 있습니다.** 먼저 1단계 백업 파일에서 테스트할 경로에 걸리는 알림이 없는지 확인하고, 걸리지 않는 경로나 확장자를 고르세요.
```bash
python3 - <<'EOF'
import json, fnmatch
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
아무것도 출력되지 않으면 그 경로로 테스트합니다. 날짜 폴더는 실제 데이터와 섞이지 않도록 먼 미래 날짜 `20991231`을 씁니다 (backfill 기간에도 들어가지 않음).
```bash
echo "sync check" > check.txt
aws s3 cp check.txt s3://amzn-s3-prd-source/sources/sales_kor/20991231/data/check.txt
sleep 30
aws s3 ls s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/20991231/data/   # check.txt가 보이면 정상
aws s3 ls s3://amzn-s3-dev-source/sources/sales_kor/20991231/               # 아무것도 없어야 정상
# 확인 후 정리
aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/20991231/data/check.txt
aws s3 rm s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/20991231/data/check.txt
```
복사되지 않으면 CloudWatch 로그 `/aws/lambda/amzn-s3-prd-to-dev-sync`와 EventBridge 규칙의 모니터링 탭(`TriggeredRules`, `Invocations`)을 확인합니다. 메일은 Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-notify` → 테스트 이벤트 `{"action": "daily_report"}`로 바로 받아 볼 수 있습니다.

### 5. 버킷 정책 적용 (권장)
```bash
./scripts/apply-bucket-policies.sh       # 정책을 보여 주고 버킷마다 yes 입력
```

| 버킷 | 규칙 | 내용 |
|---|---|---|
| prd | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| | `AllowSyncLambdaReadSources` | 복사 역할에 `sources/*` 읽기 허용 |
| | `AllowSyncLambdaListBucket` | 복사 역할에 목록 조회 허용 (지워진 파일을 403 대신 404로 판별해 오류 없이 건너뛰기 위함) |
| dev | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| | `AllowSyncLambdaWriteSources` | 복사 역할에 `live_rawdata_to_azuredbx/*`(스택의 `DestRoot`) 쓰기만 허용. dev의 `sources/`에는 쓸 수 없음 |

- 정책 파일에는 ARN·계정 ID 대신 `<SYNC_ROLE_ARN>`, `<DEST_ROOT>` 자리표시자만 있습니다. 스크립트가 실행할 때 스택에서 값을 읽어 메모리에서만 채우고, 파일로 저장하지 않습니다.
- Principal에는 **IAM 역할 ARN**이 들어갑니다. Lambda 함수 ARN을 넣으면 `Invalid principal in policy` 오류가 납니다.
- 버킷에 기존 정책이 있으면 덮어쓰지 않고 중단합니다. 이때는 S3 콘솔에서 기존 정책에 위 항목을 추가하세요.
- 운영 버킷의 기존 접근(SFTP 등)을 끊지 않도록 "이 역할 외 전부 거부" 규칙은 넣지 않았습니다.

### 6. dev 90일 보관 규칙 적용 (선택)
```bash
./scripts/apply-dev-lifecycle.sh         # 규칙을 보여 주고 yes 입력
```
- dev 버킷 `live_rawdata_to_azuredbx/` 아래 파일을 **dev에 복사된 날부터 90일** 뒤 영구 삭제합니다. 폴더 이름의 날짜와는 관계없습니다.
- 버전 관리가 켜져 있으면 이전 버전은 1일 뒤 삭제하고, 남는 삭제 표식도 정리합니다. 미완료 분할 업로드는 7일 뒤 정리합니다 (복사 Lambda는 분할 복사를 쓰지 않지만, backfill의 `aws s3 sync`는 큰 파일에 분할 복사를 씁니다).
- 버킷 이름과 대상 경로는 스택 파라미터(`DestBucket`, `DestRoot`)에서 읽습니다.
- `live_rawdata_to_azuredbx/` 밖의 데이터(dev의 기존 `sources/` 포함)는 건드리지 않습니다. `PREFIX=sources/` 등으로는 실행되지 않게 막혀 있습니다. `DestRoot`를 바꿨다면 `PREFIX=<DestRoot>`를 앞에 붙여 실행합니다.
- 기존 수명 주기 규칙이 있으면 덮어쓰지 않고 중단합니다.

### 7. 과거 데이터 일괄 복사
자동 복사는 배포 이후에 생기거나 바뀐 파일만 대상이므로, 그전에 있던 파일은 한 번 복사합니다.
```bash
DRY_RUN=1 ./scripts/backfill.sh          # 먼저 대상만 확인 (dev 쪽 경로가 live_rawdata_to_azuredbx/ 인지 확인)
./scripts/backfill.sh                     # 모든 소스, 20231001 ~ 오늘(KST)
./scripts/backfill.sh sales_kor           # 특정 소스만
START_DATE=20240101 END_DATE=20240131 ./scripts/backfill.sh sales_hybris
```
- 복사 Lambda와 같은 규칙입니다: **날짜 폴더(`yyyymmdd`, 숫자 8자리) 중 기간 안의 폴더의 `data/` 아래만** 복사합니다. 날짜가 아닌 폴더, 소스 바로 아래 파일, `data/` 밖의 파일은 복사하지 않습니다.
- 버킷 이름과 dev 경로는 스택 파라미터(`SourceBucket`, `DestBucket`, `DestRoot`)에서 읽습니다. 스택 이름이 다르면 `STACK=<스택이름>`, 스택 없이 쓰려면 `SRC_BUCKET`, `DST_BUCKET`, `DST_ROOT`를 지정합니다.
- 이미 같은 파일은 건너뛰므로 중간에 끊겨도 다시 실행하면 됩니다. 폴더 8개씩 병렬로 처리합니다(`PARALLEL`로 조정).
- dev 쪽 경로는 `live_rawdata_to_azuredbx/{소스}/…`입니다 (`DST_ROOT`로 바꿀 수 있으며 스택의 `DestRoot`와 같아야 함). `DST_ROOT=sources/`는 거부됩니다.
- backfill은 S3끼리 직접 복사하므로 **prd의 기존 Lambda 알림은 실행되지 않습니다**(prd에 쓰지 않음). 일일 리포트 건수에도 포함되지 않습니다.
- 6단계 보관 규칙을 적용했다면, backfill로 복사한 과거 데이터도 **복사한 날부터 90일** 뒤 삭제됩니다.

### 8. 비용 할당 태그 활성화 (선택)
Billing 콘솔 → 비용 할당 태그 → `Project`, `Component` 선택 → **활성화** (최대 24시간 뒤부터 집계). 이후 Cost Explorer에서 `Tag: Project = amzn-s3-prd-to-dev-sync`로 봅니다.

### 이전 버전에서 업데이트
dev의 `sources/`로 복사하던 이전 버전(`DestPrefix` 파라미터가 있던 버전)을 배포해 둔 경우, 아래 순서로 업데이트합니다.
1. **이전 보관 규칙부터 삭제**: 이전 규칙 `sync-sources-expire-90d`는 dev의 **`sources/`**를 대상으로 해서, dev의 원래 데이터를 지웁니다.
   ```bash
   aws s3api get-bucket-lifecycle-configuration --bucket amzn-s3-dev-source --query "Rules[].[ID,Status,Filter.Prefix]" --output table
   ```
   `sources/`로 된 `sync-sources-*` 규칙이 보이면 S3 콘솔 → `amzn-s3-dev-source` → 관리 탭에서 삭제합니다. 다른 규칙은 건드리지 마세요.
2. **스택 업데이트**: 최신 `template.yaml`로 업데이트합니다(2단계). 새 파라미터 `DestRoot`가 `live_rawdata_to_azuredbx/`인지 확인하세요.
3. **dev 버킷 정책 수정** (5단계를 적용했던 경우): `AllowSyncLambdaWriteSources`의 Resource를 `arn:aws:s3:::amzn-s3-dev-source/live_rawdata_to_azuredbx/*`로 바꿉니다.
4. **보관 규칙 다시 적용** (원하는 경우): `./scripts/apply-dev-lifecycle.sh` (6단계)
5. **이미 dev `sources/`에 복사된 파일 확인**: Logs Insights → `/aws/lambda/amzn-s3-prd-to-dev-sync` → `filter status="copied" | fields @timestamp, key | sort @timestamp desc`. 이 경로들이 dev의 원래 파일을 덮어썼을 수 있으니 확인하세요. dev 버킷에 버전 관리가 켜져 있으면 이전 버전을 되살릴 수 있습니다.
6. 4단계(동작 확인)로 새 경로를 확인합니다.

**dev 폴더 이름을 바꾼 경우** (`inbound_source/` 등 → `live_rawdata_to_azuredbx/`)
1. 스택 업데이트 때 `DestRoot`가 `live_rawdata_to_azuredbx/`인지 확인합니다. 콘솔에서 업데이트하면 이전 값이 그대로 남아 있을 수 있습니다.
2. dev 버킷 정책을 적용했다면 `AllowSyncLambdaWriteSources`의 Resource를 `arn:aws:s3:::<dev버킷>/live_rawdata_to_azuredbx/*`로 바꿉니다.
3. 90일 보관 규칙을 적용했다면 S3 콘솔 → dev 버킷 → 관리 탭에서 이전 폴더 대상 규칙(`sync-sources-*`)을 지우고 `./scripts/apply-dev-lifecycle.sh`로 다시 적용합니다.
4. 이전 폴더에 이미 복사된 파일은 자동으로 옮겨지지 않습니다. 필요하면 `aws s3 sync s3://<dev버킷>/<이전폴더>/ s3://<dev버킷>/live_rawdata_to_azuredbx/`로 옮긴 뒤 이전 폴더를 정리하거나, `./scripts/backfill.sh`로 prd에서 다시 복사합니다.

## 스택 파라미터

| 파라미터 | 기본값 | 설명 |
|---|---|---|
| `SourceBucket` / `DestBucket` | (없음, **필수 입력**) | 예: `amzn-s3-prd-source` / `amzn-s3-dev-source`. 버킷 이름이 바뀔 수 있어 기본값을 두지 않음. 둘이 같으면 무한 복사가 되므로 배포 단계에서 거부 |
| `SourceNames` | `*` | `*`면 모든 소스. 일부만 복사하려면 이름만 콤마로 구분 (`sales_hybris,sales_kor`). 경로(`sources/...`)나 공백은 거부 |
| `DestRoot` | `live_rawdata_to_azuredbx/` | dev 버킷의 최상위 복사 폴더. prd `sources/{소스}/{yyyymmdd}/data/…` → dev `{DestRoot}{소스}/{yyyymmdd}/data/…`. 폴더 이름 하나에 `/`로 끝나야 하고, **`sources/`는 배포 단계에서 거부** |
| `SyncMaxConcurrency` | `0` | 복사 Lambda 동시 실행 예약 수. `0`은 예약하지 않음 (아래 주의사항 참고) |

## 메일

**10분 실패 요약**: 매 10분(:00, :10, :20, :30, :40, :50)마다 실행하고, 직전 10분 구간에 실패가 있을 때만 보냅니다.
```
제목: [S3 Sync] FAILED 3/120

총 120건 중 3건 실패

* 전송 시간 : 10:08~10:18 KST
* 에러 유형 : AccessDenied 2건, Timeout 1건
```

**일일 리포트**: 매일 08:00 KST에 보냅니다. 처리 건이 0이어도 보내므로, 복사가 멈춘 것을 알아차릴 수 있습니다.
```
제목: [S3 Sync] Daily report

총 111건 중 110건 성공 / 1건 실패

* 기간 : 12-02 08:00 ~ 12-03 08:00 KST
* 에러 유형 : AccessDenied 1건
```
- **파일명**: 메일에는 파일명이 없습니다. 실패 파일은 아래 "운영"의 조회 쿼리로 확인합니다.
- **실패 메일 시점**: 실패 후 최대 약 12분 뒤에 옵니다. 로그 수집 지연을 고려해 구간을 2분 앞당겨 집계하기 때문입니다. 수천 건이 실패해도 시간당 최대 6통입니다.
- **집계 기준**: 건수는 복사 횟수입니다. 같은 파일이 여러 번 덮어써지면 그만큼 셉니다. 에러 유형은 건수가 많은 순서로 표시합니다.
- **알람 메일**: 알림 Lambda가 리포트나 요약을 만들거나 보내지 못하면, CloudWatch 알람 `<스택>-notify-errors`가 같은 수신자에게 메일을 보냅니다(영문).

## 운영

| 할 일 | 방법 |
|---|---|
| 실패한 파일 확인 | Logs Insights → `/aws/lambda/amzn-s3-prd-to-dev-sync-notify`<br>`filter status="failed" \| fields @timestamp, key, error, msg \| sort @timestamp desc` |
| 소스·폴더별 복사 건수 | Logs Insights → `/aws/lambda/amzn-s3-prd-to-dev-sync`<br>`filter status="copied" \| stats count(*) as files by source, folder \| sort source, folder` |
| 실패 파일 다시 복사 | 원인 해결 후 `START_DATE=<yyyymmdd> END_DATE=<yyyymmdd> ./scripts/backfill.sh <소스>` |
| 리포트 즉시 보내기 | Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-notify` → 테스트 이벤트 `{"action": "daily_report"}` |
| 소스 추가·삭제 | `SourceNames=*`면 할 일 없음 (새 소스 자동 포함). 목록을 쓰면 `SourceNames`를 바꾸고, 새 소스의 기존 파일은 `backfill.sh <소스>` |
| 받는 사람 추가·삭제 | SNS 콘솔 → 주제 `amzn-s3-prd-to-dev-sync-notify` → 구독 생성·삭제 |
| 리소스 한눈에 보기 | Resource Groups & Tag Editor → 저장된 리소스 그룹 `amzn-s3-prd-to-dev-sync` |
| 비용 보기 | Billing → 비용 할당 태그에서 `Project`, `Component` 활성화(최초 1회, 최대 24시간 뒤 반영) → Cost Explorer 필터 `Tag: Project = amzn-s3-prd-to-dev-sync`, 그룹 `Tag: Component`(`sync`/`notify`) |
| 스택 삭제 | `aws cloudformation delete-stack --stack-name amzn-s3-prd-to-dev-sync` (버킷과 데이터는 유지) |

S3 저장·요청 비용은 버킷 비용으로 청구되어 위 태그 집계에 들어가지 않습니다. 필요하면 S3 콘솔 → 버킷 → 속성 → 태그에서 버킷에 직접 태그를 붙이세요. CLI의 `put-bucket-tagging`은 기존 태그를 모두 덮어쓰니 쓰지 마세요.

## 중지 / 재개
CloudFormation 스택에는 일시 중지 기능이 없으므로, 복사 Lambda가 실행되지 않게 합니다. **스택을 삭제하지 마세요** (로그가 함께 지워지고, 다시 만들면 역할 ARN이 바뀌어 버킷 정책도 다시 고쳐야 합니다).

| 중지 기간 | 중지 | 재개 | 중지 중 생긴 파일 |
|---|---|---|---|
| **몇 시간 이내 (권장)** | Lambda 콘솔 → `amzn-s3-prd-to-dev-sync` → **스로틀** | 같은 함수 → 구성 → 동시성 → 편집 → **예약되지 않은 계정 동시성 사용** → 저장 | 대기열에 쌓였다가 재개하면 **자동으로 복사**. 단, 최대 6시간까지만 보관되고 넘으면 실패로 기록됨(10분 실패 요약에 표시) → `backfill.sh`로 복사 |
| **오래** | EventBridge 콘솔 → 규칙 → `amzn-s3-prd-to-dev-sync-ObjectCreatedRule-…` → **비활성화** | 같은 규칙 → **활성화** | 이벤트가 쌓이지 않고 사라짐 → 재개 후 **반드시** `START_DATE=<중지 시작일> ./scripts/backfill.sh` |

- **메일도 멈추려면**: EventBridge 규칙 `…-DailyReportRule-…`(일일 리포트)와 `…-FailureDigestRule-…`(10분 실패 요약)을 함께 비활성화합니다. 리포트는 켜 두면 중지 기간에 `총 0건`으로 와서 멈춘 상태를 확인하는 용도로 쓸 수 있습니다.
- **prd 버킷의 EventBridge 설정은 끄지 마세요**: 같은 버킷 이벤트를 쓰는 다른 규칙까지 멈출 수 있습니다. 우리 규칙만 끄면 됩니다.
- **중지 중에는 스택을 업데이트하지 마세요**: 콘솔에서 바꾼 설정(스로틀, 규칙 비활성화)은 스택 밖의 변경이라, 스택을 업데이트하면 템플릿 값으로 돌아가 자동으로 다시 켜질 수 있습니다. Git sync를 쓰면 중지 기간에 `main`에 push하지 마세요. 재개한 뒤에 업데이트합니다.

## 테스트

**자동 테스트**: AWS에 접속하지 않습니다. S3는 moto로 흉내 내고, Logs Insights와 메일 발송은 가짜 객체로 대체합니다. `template.yaml`의 Lambda 코드를 그대로 꺼내 실행합니다.
```bash
pip install -r requirements-dev.txt
ruff check tests
cfn-lint template.yaml tools/test-file-generator.yaml
pytest
```

| 파일 | 검증 내용 |
|---|---|
| `tests/test_sync.py` | 복사 대상 경로, `+`·`%`·공백·한글 파일명, 지워진 파일 건너뛰기, 권한 오류 재시도, 덮어쓰기 경쟁, `CopyObject` 한 번만 호출, 원본 태그를 읽지 않음 |
| `tests/test_notify.py` | 실패 시 기록만 함, 10분 요약·일일 리포트 형식(글자 단위 비교), 10분 스케줄과 집계 구간 일치, 메일 제목 영문 |
| `tests/test_template.py` | 리소스 목록 고정, 인라인 코드 컴파일, 템플릿 영문 전용, 입력값 검증, 최소 권한, 정책·배포 파일에 계정 ID·키·이메일 없음 |
| `tests/test_scripts.py` | backfill 날짜 필터, 정책·수명 주기 스크립트의 안전장치 |
| `tests/test_code_style.py` | 템플릿 안 Lambda 코드의 코딩 규칙 (`ruff`, snake_case, 한 글자 이름 금지, 분할 복사 미사용) |

GitHub Actions가 `main` push와 PR마다 위 검사를 실행합니다. 워크플로는 읽기 권한만 갖고 AWS 인증 정보를 쓰지 않으며, Action은 커밋 SHA로 고정되어 있습니다.

**실제 환경 테스트 (`tools/test-file-generator.yaml`)**: 별도 스택으로 배포하면, 작은 Lambda가 주기적으로 prd 버킷에 CSV 파일을 만듭니다.
```
s3://<SourceBucket>/sources/sales_kor/<오늘 yyyymmdd>/data/test_<HHMMSS>.csv
```
- **파라미터**: `TestSource`(기본 `sales_kor`), `IntervalMinutes`(기본 15), `FileSizeKB`(기본 10, 10240이면 10MB).
- **쓰기 범위**: `sources/<TestSource>/*/data/test_*` 이름의 파일만 쓸 수 있어 실제 데이터를 덮어쓰지 않습니다. 실제 날짜 폴더 안에 `test_`로 시작하는 파일로 만들어집니다. Git sync 배포에는 포함되지 않습니다.
- **주의**: 이 스택은 prd `sources/<TestSource>/<yyyymmdd>/data/test_*.csv`를 계속 만들므로, 경로 조건이 맞는 **기존 운영 Lambda 알림도 함께 실행**됩니다. 배포 전에 4단계의 경로 검사로 `sources/sales_kor/20261201/data/test_000000.csv`가 어떤 알림에도 걸리지 않는지 확인하세요. 걸린다면 `TestSource`를 걸리지 않는 소스 이름으로 바꾸세요. 예: `sales_test` (`SourceNames=*`이면 새 소스도 자동으로 복사됩니다).
- **정리**: 테스트가 끝나면 스택을 삭제하고 `data/` 아래 `test_`로 시작하는 파일만 지웁니다. `--dryrun` 결과에 파일 이름이 `test_`로 시작하지 않는 경로가 있으면 실행하지 마세요.
  ```bash
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "*/data/test_*" --dryrun
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "*/data/test_*"
  aws s3 rm s3://amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/ --recursive --exclude "*" --include "*/data/test_*"
  ```

## 코딩 규칙
- **스타일**: Python 코드는 PEP 8을 따르고, 한 줄은 120자까지입니다. `ruff`가 `pyproject.toml` 설정으로 검사합니다.
- **이름**: 변수와 함수는 `snake_case`, 모듈 상수는 `UPPER_SNAKE_CASE`를 씁니다. **한 글자 이름(`m`, `d`, `e` 등)은 쓰지 않습니다** (`_` 제외).
- **템플릿 안 Lambda 코드**: `template.yaml`과 `tools/test-file-generator.yaml`의 `ZipFile` 코드도 같은 규칙을 따릅니다. `tests/test_code_style.py`가 코드를 꺼내 검사합니다. 한글 문구는 유니코드 이스케이프로 씁니다(템플릿은 영문 전용).
- **변경 절차**: 코드를 고치면 테스트도 함께 고치거나 추가합니다. `main`에 반영하기 전에 GitHub Actions(`test`)가 통과해야 합니다.
- **보안**: 키, 계정 ID, 이메일을 커밋하지 않습니다 (아래 "보안" 참고).

## 보안
- **public 저장소**: 비밀번호, Access Key, 토큰, 실제 이메일, AWS 계정 ID를 커밋하지 마세요. 정책 파일은 자리표시자만 쓰고, 값이 채워진 파일(`*.rendered.json`, `*-filled.json`, `policies/*.local.json`)과 `.env`, 키 파일은 `.gitignore`로 막혀 있습니다.
- **AWS 인증**: Access Key를 파일에 저장하지 말고 CloudShell이나 IAM Identity Center(SSO) 로그인을 쓰세요.
- **최소 권한**: 복사 역할은 소스 `sources/*` 읽기와 버킷 목록 조회(404 판별용), 대상 `live_rawdata_to_azuredbx/*` 쓰기만 할 수 있습니다(dev의 `sources/`는 쓰기 불가). 원본 S3 태그는 읽지 않습니다.
- **GitHub 설정**: Settings → Code security에서 **Secret scanning**과 **Push protection**을 켜세요.
- **`main` 브랜치 보호**: Git sync를 쓰면 `main`에 push하는 것이 곧 운영 계정 배포입니다. Settings → Branches에서 직접 push 금지, PR 필수, `test` 통과 필수로 설정하세요.

## 주의사항
- **동시 실행 한도**: 이 계정은 Lambda 동시 실행 한도가 작아서(10 수준) `SyncMaxConcurrency`를 0보다 크게 넣으면 배포가 실패했습니다. 지금은 `0`이라, 파일이 한꺼번에 많이 들어오면 복사 Lambda가 계정 동시 실행을 모두 써서 같은 계정의 다른 Lambda가 밀릴 수 있습니다. Service Quotas → AWS Lambda → **Concurrent executions**를 1000으로 올려 달라고 요청한 뒤 `20` 정도로 설정하세요. 현재 한도는 `aws lambda get-account-settings --query AccountLimit.ConcurrentExecutions`로 확인합니다.
- **템플릿 영문 전용**: `template.yaml`은 ASCII만 씁니다. 업로드할 때 한글이 `??`로 깨진 적이 있기 때문입니다. 메일의 한글 문구는 코드에 유니코드 이스케이프로 들어 있습니다. 템플릿에 한글을 직접 넣지 마세요.
- **파일 크기 5GB 제한**: 복사 Lambda는 분할 복사를 쓰지 않고 `CopyObject`를 한 번만 호출하므로, **5GB를 넘는 파일은 복사에 실패**하고 10분 실패 요약 메일에 잡힙니다. 그런 파일은 `backfill.sh`(aws CLI가 분할 복사)로 복사하세요.
- **인라인 코드**: Lambda 코드는 템플릿 안(`ZipFile`)에 있습니다. CloudFormation 한도는 압축 후 4MB라 여유가 충분하며, 테스트는 읽기 쉬운 크기(20KB 이하)를 유지하는지만 확인합니다.
- **데이터 관리**: `SourceNames=*`면 prd에 새로 생긴 소스가 검토 없이 dev로 복사됩니다. 민감한 데이터가 들어올 수 있으면 소스 이름 목록을 쓰세요.
- **KMS 암호화**: 버킷이 SSE-KMS로 암호화돼 있으면 복사 역할에 해당 KMS 키 권한(`kms:Decrypt`, `kms:GenerateDataKey`)을 추가해야 합니다.
- **다른 계정·리전**: 대상 버킷이 다른 AWS 계정이면 대상 버킷 정책의 쓰기 허용이 반드시 필요합니다. 소스 버킷과 스택은 같은 리전이어야 합니다.
