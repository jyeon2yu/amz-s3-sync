# amz-s3-sync

운영 버킷 `amzn-s3-prd-source`의 `sources/` 아래에 파일이 생기거나 덮어써지면, 개발 버킷 `amzn-s3-dev-source`의 `inbound_source/` 아래로 자동 복사합니다. 복사 결과는 매일 메일로, 실패는 15분 단위 요약 메일로 알립니다.

```
prd: sources/sales_kor/261201/data/a.csv
dev: inbound_source/sales_kor/261201/data/a.csv
```

**dev 버킷에는 원래부터 있던 `sources/` 폴더가 있습니다.** 이 데이터를 덮어쓰거나 지우지 않도록 복사 Lambda, IAM 권한, 버킷 정책, 수명 주기 규칙, backfill 모두 dev의 `sources/`는 쓰지 못하게 막혀 있습니다.

CloudFormation 템플릿 하나(`template.yaml`)에 Lambda 코드까지 모두 들어 있습니다. 상시 서버나 DB는 없습니다.

## 동작 구조

```
amzn-s3-prd-source ──Object Created──▶ EventBridge ──▶ 복사 Lambda ──서버 사이드 복사──▶ amzn-s3-dev-source
                                                            │ 재시도 2회 후에도 실패
                                                            ▼
             15분마다 / 매일 08:00 KST ─────────────▶ 알림 Lambda ──▶ SNS ──▶ 이메일
```

| 항목 | 동작 |
|---|---|
| 복사 대상 | `sources/{소스}/` 아래의 모든 파일 (깊이·폴더 이름 제한 없음). 기본은 모든 소스, 새 소스 폴더도 자동 포함 |
| 복사 시점 | 파일 생성 또는 덮어쓰기 이벤트 직후 (몇 초 이내) |
| 덮어쓰기 | 대상(`inbound_source/` 아래 같은 경로)도 덮어씀. 이벤트의 ETag가 현재 파일과 같을 때만 복사해, 늦게 도착한 옛 이벤트가 최신 파일을 덮지 않음 |
| 대용량·다수 파일 | S3 안에서 직접 복사(데이터가 Lambda를 거치지 않음). 1GB 초과는 분할 복사(5GB 초과 지원). 파일마다 Lambda가 병렬 실행 |
| 실패 처리 | 자동 재시도 2회 → 그래도 실패하면 기록 → 15분마다 요약 메일 |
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
.github/workflows/test.yml  push·PR마다 테스트 실행
```

## 처음 설정 순서

스크립트는 **AWS CloudShell**(AWS 콘솔 상단 `>_` 아이콘)에서 실행하는 것을 권장합니다. bash와 aws CLI가 이미 있고 무료입니다.
```bash
git clone https://github.com/jyeon2yu/amz-s3-sync.git && cd amz-s3-sync
```

### 1. 소스 버킷에서 EventBridge 알림 켜기
S3 콘솔 → `amzn-s3-prd-source` → 속성 → 이벤트 알림 → **Amazon EventBridge → 편집 → 켜기**

CLI의 `put-bucket-notification-configuration`은 기존 알림 설정을 통째로 덮어쓰므로 콘솔에서 켜세요.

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

**B. 콘솔 또는 CLI**
```bash
aws cloudformation deploy --template-file template.yaml \
  --stack-name amzn-s3-prd-to-dev-sync --capabilities CAPABILITY_IAM
```

### 3. 메일 받을 사람 등록
SNS 콘솔 → 주제 → `amzn-s3-prd-to-dev-sync-notify` → **구독 생성** → 프로토콜 `이메일`, 엔드포인트에 주소 입력.
받는 사람이 확인 메일에서 **Confirm subscription**을 눌러야 받기 시작합니다. 여러 명이면 사람마다 구독을 하나씩 만들고, 삭제도 같은 화면에서 합니다. 이메일은 저장소에 두지 않습니다.

### 4. 버킷 정책 적용 (선택, 권장)
```bash
./scripts/apply-bucket-policies.sh       # 정책을 보여 주고 버킷마다 yes 입력
```

| 버킷 | 규칙 | 내용 |
|---|---|---|
| prd | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| | `AllowSyncLambdaReadSources` | 복사 역할에 `sources/*` 읽기 허용 |
| | `AllowSyncLambdaListBucket` | 복사 역할에 목록 조회 허용 (지워진 파일을 403 대신 404로 판별해 오류 없이 건너뛰기 위함) |
| dev | `DenyInsecureTransport` | HTTP(비암호화) 접근 차단 |
| | `AllowSyncLambdaWriteSources` | 복사 역할에 `inbound_source/*`(스택의 `DestRoot`) 쓰기만 허용. dev의 `sources/`에는 쓸 수 없음 |

- 정책 파일에는 ARN·계정 ID 대신 `<SYNC_ROLE_ARN>`, `<DEST_ROOT>` 자리표시자만 있습니다. 스크립트가 실행할 때 스택에서 값을 읽어 메모리에서만 채우고, 파일로 저장하지 않습니다.
- Principal에는 **IAM 역할 ARN**이 들어갑니다. Lambda 함수 ARN을 넣으면 `Invalid principal in policy` 오류가 납니다.
- 버킷에 기존 정책이 있으면 덮어쓰지 않고 중단합니다. 이때는 S3 콘솔에서 기존 정책에 위 항목을 추가하세요.
- 운영 버킷의 기존 접근(SFTP 등)을 끊지 않도록 "이 역할 외 전부 거부" 규칙은 넣지 않았습니다.

### 5. 대상 버킷 90일 보관 규칙 적용 (선택)
```bash
./scripts/apply-dev-lifecycle.sh         # 규칙을 보여 주고 yes 입력
```
- 대상 버킷 `inbound_source/` 아래 파일을 **대상에 복사된 날부터 90일** 뒤 영구 삭제합니다. 폴더 이름의 날짜와는 관계없습니다.
- 버전 관리가 켜져 있으면 이전 버전은 1일 뒤 삭제하고, 남는 삭제 표식도 정리합니다. 미완료 분할 업로드는 7일 뒤 정리합니다.
- `inbound_source/` 밖의 데이터(dev의 기존 `sources/` 포함)는 건드리지 않습니다. `PREFIX=sources/` 등으로는 실행되지 않게 막혀 있습니다. `DestRoot`를 바꿨다면 `PREFIX=<DestRoot>`를 앞에 붙여 실행합니다.
- 기존 수명 주기 규칙이 있으면 덮어쓰지 않고 중단합니다.

### 6. 과거 데이터 일괄 복사
자동 복사는 배포 이후에 생기거나 바뀐 파일만 대상이므로, 그전에 있던 파일은 한 번 복사합니다.
```bash
DRY_RUN=1 ./scripts/backfill.sh          # 먼저 대상만 확인
./scripts/backfill.sh                     # 모든 소스, 20231001 ~ 오늘(KST)
./scripts/backfill.sh sales_kor           # 특정 소스만
START_DATE=20240101 END_DATE=20240131 ./scripts/backfill.sh sales_hybris
```
- 폴더 이름이 날짜(`yyyymmdd` 또는 `yymmdd`)면 기간 안의 폴더만, 날짜가 아닌 폴더와 소스 바로 아래 파일은 모두 복사합니다.
- 이미 같은 파일은 건너뛰므로 중간에 끊겨도 다시 실행하면 됩니다. 폴더 8개씩 병렬로 처리합니다(`PARALLEL`로 조정).
- dev 쪽 경로는 `inbound_source/{소스}/…`입니다 (`DST_ROOT`로 바꿀 수 있으며 스택의 `DestRoot`와 같아야 함). `DST_ROOT=sources/`는 거부됩니다.
- backfill 복사는 Lambda를 거치지 않으므로 일일 리포트 건수에 포함되지 않습니다.

## 스택 파라미터

| 파라미터 | 기본값 | 설명 |
|---|---|---|
| `SourceBucket` / `DestBucket` | `amzn-s3-prd-source` / `amzn-s3-dev-source` | 둘이 같으면 무한 복사가 되므로 배포 단계에서 거부 |
| `SourceNames` | `*` | `*`면 모든 소스. 일부만 복사하려면 이름만 콤마로 구분 (`sales_hybris,sales_kor`). 경로(`sources/...`)나 공백은 거부 |
| `DestRoot` | `inbound_source/` | dev 버킷의 최상위 복사 폴더. prd `sources/{소스}/…` → dev `{DestRoot}{소스}/…`. 폴더 이름 하나에 `/`로 끝나야 하고, **`sources/`는 배포 단계에서 거부** |
| `SyncMaxConcurrency` | `0` | 복사 Lambda 동시 실행 예약 수. `0`은 예약하지 않음 (아래 주의사항 참고) |

## 메일

**15분 실패 요약**: 매 15분(:00, :15, :30, :45)마다 실행하고, 직전 15분 구간에 실패가 있을 때만 보냅니다.
```
제목: [S3 Sync] FAILED 3/120

총 120건 중 3건 실패

* 전송 시간 : 09:58~10:13 KST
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
- **실패 메일 시점**: 실패 후 최대 약 17분 뒤에 옵니다. 로그 수집 지연을 고려해 구간을 2분 앞당겨 집계하기 때문입니다. 수천 건이 실패해도 시간당 최대 4통입니다.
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

## 테스트

**자동 테스트**: AWS에 접속하지 않습니다. S3는 moto로 흉내 내고, Logs Insights와 메일 발송은 가짜 객체로 대체합니다. `template.yaml`의 Lambda 코드를 그대로 꺼내 실행합니다.
```bash
pip install -r requirements-dev.txt
cfn-lint template.yaml tools/test-file-generator.yaml
pytest
```

| 파일 | 검증 내용 |
|---|---|
| `tests/test_sync.py` | 복사 대상 경로, `+`·`%`·공백·한글 파일명, 지워진 파일 건너뛰기, 권한 오류 재시도, 덮어쓰기 경쟁, 분할 복사, 원본 태그를 읽지 않음 |
| `tests/test_notify.py` | 실패 시 기록만 함, 15분 요약·일일 리포트 형식(글자 단위 비교), 메일 크기 제한 |
| `tests/test_template.py` | 리소스 목록 고정, 인라인 코드 4096바이트 한도, 템플릿 영문 전용, 입력값 검증, 최소 권한, 정책·배포 파일에 계정 ID·키·이메일 없음 |
| `tests/test_scripts.py` | backfill 날짜 필터, 정책·수명 주기 스크립트의 안전장치 |

GitHub Actions가 `main` push와 PR마다 위 검사를 실행합니다. 워크플로는 읽기 권한만 갖고 AWS 인증 정보를 쓰지 않으며, Action은 커밋 SHA로 고정되어 있습니다.

**실제 환경 테스트 (`tools/test-file-generator.yaml`)**: 별도 스택으로 배포하면, 작은 Lambda가 주기적으로 prd 버킷에 CSV 파일을 만듭니다.
```
s3://amzn-s3-prd-source/sources/sales_kor/test_<yymmdd>/data/test_<HHMMSS>.csv
```
- **파라미터**: `TestSource`(기본 `sales_kor`), `IntervalMinutes`(기본 15), `FileSizeKB`(기본 10, 10240이면 10MB).
- **쓰기 범위**: `sources/<TestSource>/test_*`에만 쓸 수 있어 실제 데이터를 덮어쓰지 않습니다. Git sync 배포에는 포함되지 않습니다.
- **정리**: 테스트가 끝나면 스택을 삭제하고 `test_` 폴더만 지웁니다. `--dryrun` 결과에 `test_`로 시작하지 않는 경로가 있으면 실행하지 마세요.
  ```bash
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "test_*" --dryrun
  aws s3 rm s3://amzn-s3-prd-source/sources/sales_kor/ --recursive --exclude "*" --include "test_*"
  aws s3 rm s3://amzn-s3-dev-source/inbound_source/sales_kor/ --recursive --exclude "*" --include "test_*"
  ```

## 보안
- **public 저장소**: 비밀번호, Access Key, 토큰, 실제 이메일, AWS 계정 ID를 커밋하지 마세요. 정책 파일은 자리표시자만 쓰고, 값이 채워진 파일(`*.rendered.json`, `*-filled.json`, `policies/*.local.json`)과 `.env`, 키 파일은 `.gitignore`로 막혀 있습니다.
- **AWS 인증**: Access Key를 파일에 저장하지 말고 CloudShell이나 IAM Identity Center(SSO) 로그인을 쓰세요.
- **최소 권한**: 복사 역할은 소스 `sources/*` 읽기와 버킷 목록 조회(404 판별용), 대상 `inbound_source/*` 쓰기만 할 수 있습니다(dev의 `sources/`는 쓰기 불가). 원본 S3 태그는 읽지 않습니다.
- **GitHub 설정**: Settings → Code security에서 **Secret scanning**과 **Push protection**을 켜세요.
- **`main` 브랜치 보호**: Git sync를 쓰면 `main`에 push하는 것이 곧 운영 계정 배포입니다. Settings → Branches에서 직접 push 금지, PR 필수, `test` 통과 필수로 설정하세요.

## 주의사항
- **동시 실행 한도**: 이 계정은 Lambda 동시 실행 한도가 작아서(10 수준) `SyncMaxConcurrency`를 0보다 크게 넣으면 배포가 실패했습니다. 지금은 `0`이라, 파일이 한꺼번에 많이 들어오면 복사 Lambda가 계정 동시 실행을 모두 써서 같은 계정의 다른 Lambda가 밀릴 수 있습니다. Service Quotas → AWS Lambda → **Concurrent executions**를 1000으로 올려 달라고 요청한 뒤 `20` 정도로 설정하세요. 현재 한도는 `aws lambda get-account-settings --query AccountLimit.ConcurrentExecutions`로 확인합니다.
- **템플릿 영문 전용**: `template.yaml`은 ASCII만 씁니다. 업로드할 때 한글이 `??`로 깨진 적이 있기 때문입니다. 메일의 한글 문구는 코드에 유니코드 이스케이프로 들어 있습니다. 템플릿에 한글을 직접 넣지 마세요.
- **인라인 코드 크기**: Lambda 코드가 템플릿 안에 있어 함수당 4096바이트 제한을 받습니다. 지금은 복사 약 2.8KB, 알림 약 3.3KB입니다. 크게 늘려야 하면 코드를 별도 파일로 분리하는 구조로 바꿔야 합니다.
- **데이터 관리**: `SourceNames=*`면 prd에 새로 생긴 소스가 검토 없이 dev로 복사됩니다. 민감한 데이터가 들어올 수 있으면 소스 이름 목록을 쓰세요.
- **KMS 암호화**: 버킷이 SSE-KMS로 암호화돼 있으면 복사 역할에 해당 KMS 키 권한(`kms:Decrypt`, `kms:GenerateDataKey`)을 추가해야 합니다.
- **다른 계정·리전**: 대상 버킷이 다른 AWS 계정이면 대상 버킷 정책의 쓰기 허용이 반드시 필요합니다. 소스 버킷과 스택은 같은 리전이어야 합니다.
