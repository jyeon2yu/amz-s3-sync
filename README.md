# amzn-s3-prd-source → amzn-s3-dev-source S3 동기화 (CloudFormation)

## 구조
```
S3 (amzn-s3-prd-source) ──Object Created──▶ EventBridge ──▶ SyncFunction ──서버 사이드 복사──▶ S3 (amzn-s3-dev-source)
                                                             │ 재시도 2회 후에도 실패
                                                             ▼
                          매일 08:00 KST ──────────────▶ NotifyFunction ──▶ SNS ──▶ 이메일
                                                         (실패 즉시 상세 메일 / 일일 리포트)
```
`template.yaml` 파일 하나에 Lambda 코드까지 모두 들어 있습니다.

| 요구사항 | 처리 방식 |
|---|---|
| 변경 시 복사 | S3 `Object Created` 이벤트 → 신규 생성과 덮어쓰기 모두 감지 |
| 복사 대상 경로 | `sources/{이름}/` 하위의 모든 파일 (깊이·폴더 이름 제한 없음). `{이름}`은 기본값 `*`로 `sources/` 아래 모든 소스 (새 소스 자동 포함). 일부만 복사하려면 `SourceNames`에 이름 지정 |
| 과거 파일 덮어쓰기 | 대상에도 같은 경로로 덮어씀. 이벤트의 ETag와 일치할 때만 복사해 구버전이 최신을 덮는 문제 방지 |
| 15GB 이상 / 다수 파일 | S3 서버 사이드 복사, 1GB 초과 파일은 multipart copy. 파일마다 Lambda가 병렬 실행 |
| 실패 알림 | 15분마다 그 사이 실패가 있으면 메일 1통: `총 N건 중 M건 실패` + 전송 시간 + 에러 유형별 건수 (파일명 없음). 실패가 없으면 메일 없음 |
| 감시 알람 | 알림 Lambda 오류, 받는 사람 동기화 오류, 실패 이벤트 전달 실패 시 CloudWatch 알람 메일 |
| 일일 리포트 | 매일 08:00 KST, 지난 24시간 `총 N건 중 X건 성공 / M건 실패` + 기간 + 에러 유형별 건수 |
| 과거 데이터 | `backfill.sh` 로 2023-10-01 ~ 오늘 일괄 복사 (날짜 이름 폴더만 기간 필터, 그 외 폴더는 전부) |
| 비용 | 상시 서버·DB 없음. 리포트는 CloudWatch 로그를 집계(Logs Insights), 메일은 SNS |

## 배포

### 1. 소스 버킷에서 EventBridge 알림 켜기 (최초 1회)
S3 콘솔 → `amzn-s3-prd-source` → 속성(Properties) → 이벤트 알림(Event notifications) → **Amazon EventBridge → 편집 → 켜기**

> CLI의 `put-bucket-notification-configuration`은 기존 알림 설정을 통째로 덮어쓰므로 콘솔에서 켜는 것을 권장합니다.

### 2. 메일 받을 사람을 Parameter Store에 등록 (최초 1회)
이메일 주소는 public 저장소에 두지 않고 AWS 계정의 SSM Parameter Store에만 저장합니다. 템플릿과 `deployment/dev.yaml`에는 파라미터 이름만 있습니다.

Systems Manager 콘솔 → **Parameter Store** → 파라미터 생성
- 이름: `/amzn-s3-prd-to-dev-sync/notify-email`
- 유형: **SecureString** (권장, 암호화 저장) 또는 String
- 값: 받을 사람 이메일을 **콤마로 구분** (예: `a@company.com,b@company.com`)

또는 CloudShell에서:
```bash
aws ssm put-parameter --name /amzn-s3-prd-to-dev-sync/notify-email --type SecureString \
  --value "a@company.com,b@company.com"
```

### 3. 스택 배포 (둘 중 하나)

**A. GitHub 연동 (Git sync, 권장)** — `main` 브랜치에 push하면 자동 배포
CloudFormation → 스택 생성 → **Git에서 동기화** 에서 다음 값을 입력합니다.

| 항목 | 값 |
|---|---|
| 연결 | GitHub 연결 (저장소가 목록에 안 보이면 GitHub → Settings → Applications → **AWS Connector for GitHub** → Configure → Repository access에 `amz-s3-sync` 추가 후 새로고침) |
| 리포지토리 | `jyeon2yu/amz-s3-sync` |
| 브랜치 | `main` |
| 배포 파일 경로 | `deployment/dev.yaml` (저장소에 이미 있음) |
| IAM 역할 | 기본 역할 사용 (역할 이름은 비워도 됨) |
| 풀 리퀘스트에서 댓글 활성화 | **끄기** (public 저장소라 변경 내역이 PR 댓글로 공개됨) |
| 배포 파일 파라미터 / 태그 | **비워 둠** (`deployment/dev.yaml`에 이미 있음) |

파라미터(`SourceNames`, `DestPrefix` 등)를 바꾸려면 `deployment/dev.yaml`을 수정해 push합니다. 이 파일에는 이메일·키·계정 ID를 넣지 마세요.

**B. CLI로 직접 배포**
```bash
aws cloudformation deploy \
  --template-file template.yaml \
  --stack-name amzn-s3-prd-to-dev-sync \
  --capabilities CAPABILITY_IAM
```
콘솔을 쓰려면 CloudFormation → 스택 생성 → `template.yaml` 업로드 → 파라미터 확인.

### 3-1. 메일 구독 확인
스택 배포 직후 등록된 모든 주소로 "AWS Notification - Subscription Confirmation" 메일이 옵니다. 각자 **Confirm subscription** 을 눌러야 메일을 받습니다.

### 받는 사람 추가/삭제
Parameter Store의 `/amzn-s3-prd-to-dev-sync/notify-email` 값만 수정하면 됩니다 (스택 업데이트 불필요).
```bash
aws ssm put-parameter --name /amzn-s3-prd-to-dev-sync/notify-email --type SecureString --overwrite \
  --value "a@company.com,b@company.com,c@company.com"
```
- 값이 바뀌면 1분 안에 `amzn-s3-prd-to-dev-sync-subscribers` Lambda가 SNS 구독을 맞춥니다. 추가된 사람에게는 확인 메일이 가고, 빠진 사람은 구독이 해지됩니다.
- 아직 Confirm하지 않은 주소는 AWS 제약으로 해지할 수 없으며, 확인하지 않으면 며칠 뒤 자동으로 사라집니다.
- SNS 콘솔에서 직접 추가한 이메일 구독도 목록에 없으면 다음 동기화 때 해지됩니다. 받는 사람은 Parameter Store에서만 관리하세요.
- 수동으로 다시 맞추려면 Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-subscribers` → 테스트 이벤트 `{}` 실행.
- 로그에는 이메일이 `ab***@company.com` 형태로 가려져 기록됩니다.

### 4. 과거 데이터 일괄 복사 (2023-10-01 ~ 오늘)
```bash
./scripts/backfill.sh                                  # sources/ 아래 모든 소스, 20231001 ~ 오늘(KST)
./scripts/backfill.sh sales_kor                        # 특정 소스만
DRY_RUN=1 ./scripts/backfill.sh                        # 복사 없이 대상만 확인
START_DATE=20240101 END_DATE=20240131 ./scripts/backfill.sh sales_hybris   # 기간 지정
```
- 폴더 이름이 날짜(`yyyymmdd` 8자리 또는 `yymmdd` 6자리)면 `START_DATE`~`END_DATE` 기간 안의 폴더만, 날짜가 아닌 이름의 폴더는 모두 복사합니다. 6자리는 `20yymmdd`로 해석합니다.
- 폴더를 8개씩 병렬 복사합니다 (`PARALLEL=16` 으로 조정 가능).
- 이미 같은 파일은 건너뛰므로 중간에 끊겨도 다시 실행하면 됩니다.
- Windows라면 **AWS CloudShell**(AWS 콘솔 상단 `>_` 아이콘)에서 실행하는 것을 권장합니다. bash와 aws CLI가 이미 설치되어 있고 무료입니다.
- backfill로 복사한 파일은 Lambda를 거치지 않으므로 일일 리포트에 포함되지 않습니다.

## 메일 예시

**실패 알림** (15분 요약)
```
제목: [S3 Sync] FAILED 3/120

총 120건 중 3건 실패

* 전송 시간 : 09:58~10:13 KST
* 에러 유형 : AccessDenied 2건, Timeout 1건
```
- 에러 유형은 건수가 많은 순서로 표시됩니다.
- 매 15분(:00, :15, :30, :45)에 직전 15분 구간(로그 수집 지연을 고려해 2분 앞당김)에 실패가 있으면 보냅니다. 실패 후 메일까지 최대 약 17분.
- 수천 건이 실패해도 시간당 최대 4통입니다.
- 메일에는 파일명이 없습니다. 어떤 파일이 왜 실패했는지는 CloudWatch Logs Insights에서 `/aws/lambda/<스택>-notify` 로그 그룹에 다음 쿼리로 확인합니다:
  ```
  filter status="failed" | fields @timestamp, key, error, msg | sort @timestamp desc
  ```

**일일 리포트** (매일 08:00 KST)
```
제목: [S3 Sync] Daily report

총 111건 중 110건 성공 / 1건 실패

* 기간 : 12-02 08:00 ~ 12-03 08:00 KST
* 에러 유형 : AccessDenied 1건
```
- 실패가 없는 날은 `* 에러 유형 : 없음`으로 표시됩니다.
- 소스/폴더별 건수는 메일에 넣지 않습니다. 필요하면 Logs Insights에서 `/aws/lambda/<스택>` 로그 그룹에 다음 쿼리로 확인합니다:
  ```
  filter status="copied" | stats count(*) as files by source, folder | sort source, folder
  ```
- 같은 파일이 하루에 여러 번 덮어써지면 복사 횟수만큼 집계됩니다.
- 처리 건이 0개여도 메일이 발송됩니다 (`성공 0 / 실패 0`, 파이프라인이 멈춘 것을 알아차릴 수 있도록).

**감시 알람** (CloudWatch 알람, 같은 수신자에게 영문 메일)

| 알람 | 의미 | 조치 |
|---|---|---|
| `<스택>-notify-errors` | 일일 리포트 또는 실패 요약을 만들거나 보내지 못함 | `/aws/lambda/<스택>-notify` 로그 확인 |
| `<스택>-subscribers-errors` | 받는 사람 동기화 실패 (SSM 파라미터 없음/비어 있음 등) | Parameter Store 값과 `/aws/lambda/<스택>-subscribers` 로그 확인 |
| `<스택>-sync-destination-failures` | 복사 실패를 알림 Lambda로 넘기지 못함 (실패 내역이 누락될 수 있음) | 원인 해결 후 `backfill.sh` 실행 |
- SNS 제약으로 메일 제목은 영문, 본문은 한글입니다.

## 소스 추가/삭제
- **기본(`SourceNames=*`)**: `sources/` 아래에 새 소스 폴더(예: `sources/sales_pos/`)가 생기면 **설정 변경 없이 자동으로 복사**됩니다. 소스 폴더가 없어지면 복사할 파일도 없으므로 할 일이 없습니다.
- **일부 소스만 복사해야 할 때**: 스택 업데이트 → 현재 템플릿 사용 → `SourceNames`에 이름 지정 (예: `sales_hybris,sales_kor`). 다시 전체로 돌리려면 `*`.
- 자동 복사는 이벤트가 생긴 파일(신규/덮어쓰기)만 대상입니다. 배포 전부터 있던 파일이나, 목록에 나중에 추가한 소스의 기존 파일은 `backfill.sh` (또는 `backfill.sh <이름>`)으로 복사하세요.

## 버킷 정책 (prd / dev)
`bucket-policies/`에 두 버킷의 정책이 있습니다. 스택 배포 후 한 번 적용합니다.

```bash
./bucket-policies/apply-bucket-policies.sh      # 정책 확인 후 버킷마다 yes 입력
```

| 버킷 | 규칙 | 내용 |
|---|---|---|
| prd (`amzn-s3-prd-source`) | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| | `AllowSyncLambdaReadSources` | SyncRole에 `sources/*` 읽기(`s3:GetObject`)만 허용 |
| | `AllowSyncLambdaListBucket` | SyncRole에 목록 조회(`s3:ListBucket`) 허용. 지워진 파일에 S3가 403 대신 404를 돌려주도록 하여, 임시 파일 등이 실패 알림 없이 건너뛰어지게 함 |
| dev (`amzn-s3-dev-source`) | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| | `AllowSyncLambdaWriteSources` | SyncRole에 `<DestPrefix>sources/*` 쓰기(`s3:PutObject`, `s3:AbortMultipartUpload`)만 허용 |

- **저장소의 정책 파일에는 ARN·계정 ID가 없습니다.** `<SYNC_ROLE_ARN>`, `<DEST_PREFIX>` 자리표시자만 있고, 스크립트가 실행 시점에 스택에서 SyncRole ARN과 `DestPrefix`를 읽어 메모리에서만 채웁니다. 채워진 정책을 파일로 저장하지 않으며, 혹시 만들더라도 `*.rendered.json`, `*-filled.json`, `bucket-policies/*.local.json`은 `.gitignore`로 커밋이 차단됩니다.
- Principal에는 **IAM 역할 ARN**(`arn:aws:iam::...:role/...SyncRole...`)이 들어갑니다. Lambda 함수 ARN을 넣으면 `Invalid principal in policy` 오류가 납니다.
- 운영 버킷의 기존 접근(SFTP 등)을 끊지 않도록 "이 역할 외 전부 거부" 규칙은 넣지 않았습니다.
- 버킷에 기존 정책이 있으면 덮어쓰지 않고 중단합니다. 이때는 S3 콘솔에서 기존 정책에 위 문(Statement)을 추가하세요.
- 같은 AWS 계정이면 허용 규칙 없이도 IAM 역할 권한으로 동작합니다(허용 규칙은 의도 명시용). 다른 계정이면 허용 규칙이 반드시 필요합니다.

## dev 버킷 보관 기간 (90일 후 파기)
`amzn-s3-dev-source`의 `sources/` 아래 파일은 **dev에 복사된 날부터 90일**이 지나면 영구 삭제됩니다. 버킷이 이 스택 밖에 있어 템플릿 대신 스크립트로 한 번 적용합니다.

```bash
./lifecycle/apply-dev-lifecycle.sh      # 규칙 확인 후 yes 입력
```

| 규칙 | 내용 |
|---|---|
| `sync-sources-expire-90d` | `sources/` 아래 파일 90일 후 삭제, 버전 관리 시 이전 버전 1일 후 삭제, 미완료 multipart 업로드 7일 후 정리 |
| `sync-sources-remove-delete-markers` | 버전 관리 시 남는 삭제 표식 정리 |

- 기준일은 **dev에 복사된 날(LastModified)**입니다. 데이터의 날짜 폴더 이름과 무관합니다. backfill로 과거 데이터를 복사하면 그날부터 90일간 보관되고, 원본이 덮어써져 다시 복사되면 90일이 새로 시작됩니다.
- `sources/` 밖의 dev 버킷 데이터는 영향을 받지 않습니다. 스택의 `DestPrefix`를 쓰면 `PREFIX=<DestPrefix>sources/ ./lifecycle/apply-dev-lifecycle.sh`로 실행합니다.
- 버킷에 기존 수명 주기 규칙이 있으면 스크립트는 덮어쓰지 않고 중단합니다. 이때는 S3 콘솔 → 버킷 → **관리** 탭 → 수명 주기 규칙 생성으로 같은 내용을 추가하세요.
- S3는 하루 한 번(UTC 자정 무렵) 만료 대상을 처리하므로 실제 삭제는 90일째 날에서 하루 정도 늦을 수 있습니다. 만료된 파일에는 저장 요금이 청구되지 않습니다.

## 비용 확인 및 모니터링 (태그)
스택의 모든 리소스(Lambda, IAM 역할, 로그 그룹, SNS 토픽, EventBridge 규칙)에 아래 태그가 자동으로 붙습니다.

| 태그 | 값 | 용도 |
|---|---|---|
| `Project` | 스택 이름 (`amzn-s3-prd-to-dev-sync`) | 프로젝트 전체 비용 |
| `Environment` | `Environment` 파라미터 (기본 `dev`) | 환경별 비용 |
| `Component` | `sync` (복사) / `notify` (알림·리포트) | 기능별 비용 |
| `ManagedBy` | `cloudformation` | 콘솔에서 직접 수정 금지 표시 |

**비용 확인**
1. (최초 1회) Billing 콘솔 → **Cost allocation tags(비용 할당 태그)** → `Project`, `Environment`, `Component` 선택 → **Activate(활성화)**.
   활성화 후 최대 24시간 뒤부터 집계되며, 활성화 이전 비용은 소급되지 않습니다.
2. Cost Explorer → 필터 `Tag: Project = amzn-s3-prd-to-dev-sync` → 그룹 기준 `Tag: Component`.

**모니터링 (한 화면에서 보기)**
Resource Groups & Tag Editor 콘솔 → 저장된 리소스 그룹 → `amzn-s3-prd-to-dev-sync`. 이 프로젝트의 리소스가 한 목록에 모입니다.

**태그에 포함되지 않는 비용**
- 복사로 발생하는 S3 요청·저장 비용은 **버킷** 비용으로 청구됩니다. 버킷은 이 스택 밖에 있으므로 필요하면 버킷에 직접 태그를 붙이세요.
- 버킷 태그는 **S3 콘솔 → 버킷 → 속성 → 태그 → 편집**에서 추가하세요. CLI의 `put-bucket-tagging`은 기존 태그를 전부 덮어쓰므로 운영 버킷에는 쓰지 마세요.

## 테스트: 소스 버킷에 파일 자동 생성 (`test/test-file-generator.yaml`)
동기화를 시험할 때만 쓰는 별도 스택입니다. 작은 Lambda가 N분마다 prd 버킷에 CSV 파일을 만듭니다.

```
s3://amzn-s3-prd-source/sources/sales_kor/test_<yymmdd>/data/test_<HHMMSS>.csv
```

| 파라미터 | 기본값 | 설명 |
|---|---|---|
| `TestSource` | `sales_kor` | `sources/` 아래 소스 폴더 |
| `IntervalMinutes` | `15` | 생성 주기(분) |
| `FileSizeKB` | `10` | 파일 크기 (10240 = 10MB, 최대 50MB) |

- 실행: CloudFormation → 스택 생성 → `test/test-file-generator.yaml` 업로드 → 스택 이름 `s3-sync-test-generator` → IAM 리소스 생성 확인.
- 이 스택의 Lambda는 `sources/<TestSource>/test_*` 에만 쓸 수 있어 실제 데이터를 덮어쓰지 않습니다.
- 운영 버킷에 파일이 계속 쌓이므로 **테스트가 끝나면 스택을 삭제**하고 테스트 파일을 지우세요 (`test_`로 시작하는 폴더만):
  ```bash
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "test_*" --dryrun
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "test_*"
  aws s3 rm s3://amzn-s3-dev-source/sources/sales_kor/ --recursive --exclude "*" --include "test_*"
  ```
  `--dryrun` 결과에 `test_`로 시작하지 않는 경로가 있으면 실행하지 마세요.
- `deployment/dev.yaml`(Git sync)에는 포함되지 않으므로 push해도 자동 배포되지 않습니다.

## 테스트
AWS에 접속하지 않는 테스트입니다 (S3/SNS/SSM은 moto로 흉내, Logs Insights와 메일 발송은 가짜 객체). `template.yaml`의 인라인 Lambda 코드를 그대로 꺼내 실행합니다.

```bash
pip install -r requirements-dev.txt
cfn-lint template.yaml test/test-file-generator.yaml
pytest
```

| 파일 | 검증 내용 |
|---|---|
| `tests/test_sync.py` | 복사 대상 경로, `+`·`%`·공백·한글 키, 지워진 파일(404) 건너뛰기, 권한 오류(403) 재시도, 덮어쓰기 경쟁, 대용량 multipart, 원본 태그 미조회, `(root)` 묶음 |
| `tests/test_notify.py` | 실패 시 로그만 기록, 15분 요약·일일 리포트 메일 형식(글자 단위), 메일 크기 제한, 제목 ASCII 대체 |
| `tests/test_subscribers.py` | 받는 사람 추가·삭제, 대소문자, 확인 대기 구독, 빈 목록 오류, 스택 생성/삭제, 로그 마스킹 |
| `tests/test_template.py` | 인라인 코드 4096바이트 한도, 템플릿 ASCII 전용, 파라미터 검증, 최소 권한, 배포 파일 일치, 정책·배포 파일에 계정 ID·키·이메일 없음 |
| `tests/test_scripts.py` | backfill 날짜 필터, 수명 주기·버킷 정책 스크립트의 안전장치 (가짜 `aws` 명령) |

GitHub Actions(`.github/workflows/test.yml`)가 `main` push와 PR마다 위 검사를 실행합니다. 워크플로는 읽기 권한만 갖고 AWS 인증 정보를 쓰지 않으며, 사용하는 Action은 커밋 SHA로 고정되어 있습니다.

## 운영
- 복사 로그: CloudWatch `/aws/lambda/amzn-s3-prd-to-dev-sync`
- 알림 로그: CloudWatch `/aws/lambda/amzn-s3-prd-to-dev-sync-notify`
- 리포트 수동 실행: Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-notify` → 테스트 이벤트 `{"action": "daily_report"}`
- 실패 건 복구: 원인 해결 후 `START_DATE=<날짜> END_DATE=<날짜> ./scripts/backfill.sh <이름>`
- 삭제: `aws cloudformation delete-stack --stack-name amzn-s3-prd-to-dev-sync` (버킷과 데이터는 유지)

## 주의사항
0. **파라미터 입력 형식**: `SourceNames`는 `*`(전체, 기본값) 또는 이름만 넣습니다 (`sales_kor`, 여러 개면 `sales_hybris,sales_kor`). `sources/sales_kor/`처럼 경로를 넣으면 배포 단계에서 거부됩니다. `DestPrefix`는 비우거나 `raw/`처럼 `/`로 끝나야 합니다.
0. **`template.yaml`은 영문(ASCII)만 사용합니다.** 업로드 과정에서 한글이 `??`로 깨지는 것을 막기 위해서입니다. 메일 문구(폴더/파일/원인/성공/실패/개)는 코드에 유니코드 이스케이프(`\ud3f4\ub354` = 폴더)로 들어 있고, 메일과 로그에는 한글로 표시됩니다. 템플릿을 고칠 때 한글을 직접 넣지 마세요.
1. 소스 파일 **삭제**는 대상에 반영하지 않습니다 (요구사항: 생성/덮어쓰기만).
2. 대상 파일에는 원본의 S3 태그가 복사되지 않습니다 (`s3:GetObjectTagging` 권한 불필요).
3. 버킷이 SSE-KMS 암호화라면 SyncFunction 역할에 KMS 키 권한(`kms:Decrypt`, `kms:GenerateDataKey`)을 추가하세요.
4. 대상 버킷이 다른 AWS 계정이면 대상 버킷 정책에서 SyncFunction 역할의 `s3:PutObject`를 허용해야 합니다.
5. 소스 버킷과 스택은 같은 리전에 배포해야 합니다.
6. Lambda 코드는 템플릿에 인라인으로 들어 있어 CloudFormation 제한(4KB)을 받습니다. 현재 SyncFunction 약 2.5KB, NotifyFunction 약 2.7KB입니다. 크게 늘릴 때는 코드를 별도 파일로 분리하고 `aws cloudformation package`로 배포하는 방식으로 바꿔야 합니다.

## 보안
- 이 저장소는 **public** 입니다. 비밀번호, Access Key, 토큰, 실제 이메일 주소, AWS 계정 ID를 커밋하지 마세요.
- AWS 인증은 Access Key를 파일에 저장하지 말고 **AWS CloudShell** 또는 **IAM Identity Center(SSO)** 로그인을 사용하세요.
- 메일 받을 사람은 SSM Parameter Store(`/amzn-s3-prd-to-dev-sync/notify-email`, SecureString 권장)에만 저장하고, 템플릿과 `deployment/dev.yaml`에는 파라미터 이름만 둡니다. 파라미터 파일(`parameters*.json`)과 `.env`, 키 파일은 `.gitignore`로 커밋이 차단되어 있습니다.
- 템플릿의 IAM 권한은 최소 권한입니다: 소스는 `sources/*` 읽기(`s3:GetObject`)와 목록 조회(`s3:ListBucket`, 404 판별용), 대상은 `<DestPrefix>sources/*` 쓰기(`s3:PutObject`)만 허용합니다.
- `SourceBucket`과 `DestBucket`을 같게 지정하면 무한 복사가 되므로 배포 단계에서 거부됩니다.
- 복사 Lambda의 동시 실행은 `SyncMaxConcurrency`(기본 20)로 제한됩니다. 같은 계정의 다른 Lambda가 대량 업로드 때문에 실행되지 못하는 것을 막기 위해서입니다. 초과분은 버려지지 않고 최대 6시간 대기 후 처리됩니다. 계정의 동시 실행 한도가 작으면(예: 10) 배포가 실패하므로 값을 낮추거나 한도 상향을 요청하세요.
- GitHub 저장소 설정 → *Code security* 에서 **Secret scanning** 과 **Push protection** 이 켜져 있는지 확인하세요. 키가 포함된 커밋의 push를 GitHub이 차단합니다.
- Git sync를 쓰면 `main`에 push하는 사람이 곧 AWS에 배포하는 사람입니다. GitHub 저장소 Settings → Branches에서 `main` 브랜치 보호 규칙(직접 push 제한, PR 리뷰 필수)을 설정하세요.
