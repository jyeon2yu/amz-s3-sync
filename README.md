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
| 복사 대상 경로 | `sources/{이름}/{폴더}/data/` 하위의 모든 파일 (하위 폴더 포함, `{폴더}` 이름 제한 없음). `{이름}` 목록은 `SourceNames` 파라미터 |
| 과거 파일 덮어쓰기 | 대상에도 같은 경로로 덮어씀. 이벤트의 ETag와 일치할 때만 복사해 구버전이 최신을 덮는 문제 방지 |
| 15GB 이상 / 다수 파일 | S3 서버 사이드 복사, 1GB 초과 파일은 multipart copy. 파일마다 Lambda가 병렬 실행 |
| 실패 알림 | 재시도 후 최종 실패 시 즉시 메일: 폴더, 파일, 오류 코드, 원인, 조치 방법 |
| 일일 리포트 | 매일 08:00 KST, 지난 24시간 동안 소스/폴더별 복사 파일 수·용량 + 실패 목록 |
| 과거 데이터 | `backfill.sh` 로 2023-10-01 ~ 오늘 일괄 복사 (날짜 이름 폴더만 기간 필터, 그 외 폴더는 전부) |
| 비용 | 상시 서버·DB 없음. 리포트는 CloudWatch 로그를 집계(Logs Insights), 메일은 SNS |

## 배포

### 1. 소스 버킷에서 EventBridge 알림 켜기 (최초 1회)
S3 콘솔 → `amzn-s3-prd-source` → 속성(Properties) → 이벤트 알림(Event notifications) → **Amazon EventBridge → 편집 → 켜기**

> CLI의 `put-bucket-notification-configuration`은 기존 알림 설정을 통째로 덮어쓰므로 콘솔에서 켜는 것을 권장합니다.

### 2. 스택 배포
```bash
aws cloudformation deploy \
  --template-file template.yaml \
  --stack-name amzn-s3-prd-to-dev-sync \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
      SourceNames="sales_hybris" \
      NotifyEmail="you@example.com"
```
콘솔을 쓰려면 CloudFormation → 스택 생성 → `template.yaml` 업로드 → 파라미터 입력.

### 3. 메일 구독 확인
배포 직후 `NotifyEmail`로 "AWS Notification - Subscription Confirmation" 메일이 옵니다. **Confirm subscription** 을 눌러야 메일이 발송됩니다.
여러 명이 받으려면 SNS 콘솔 → 토픽 `amzn-s3-prd-to-dev-sync-notify` → 구독 생성(이메일)으로 추가하세요.

### 4. 과거 데이터 일괄 복사 (2023-10-01 ~ 오늘)
```bash
./scripts/backfill.sh sales_hybris                     # 기본: 20231001 ~ 오늘(KST)
DRY_RUN=1 ./scripts/backfill.sh sales_hybris           # 복사 없이 대상만 확인
START_DATE=20240101 END_DATE=20240131 ./scripts/backfill.sh sales_hybris   # 기간 지정
```
- 폴더 이름이 날짜(`yyyymmdd` 8자리 또는 `yymmdd` 6자리)면 `START_DATE`~`END_DATE` 기간 안의 폴더만, 날짜가 아닌 이름의 폴더는 모두 복사합니다. 6자리는 `20yymmdd`로 해석합니다.
- 폴더를 8개씩 병렬 복사합니다 (`PARALLEL=16` 으로 조정 가능).
- 이미 같은 파일은 건너뛰므로 중간에 끊겨도 다시 실행하면 됩니다.
- Windows라면 **AWS CloudShell**(AWS 콘솔 상단 `>_` 아이콘)에서 실행하는 것을 권장합니다. bash와 aws CLI가 이미 설치되어 있고 무료입니다.
- backfill로 복사한 파일은 Lambda를 거치지 않으므로 일일 리포트에 포함되지 않습니다.

## 메일 예시

**실패 알림** (제목: `[S3 Sync] FAILED AccessDenied: sources/sales_hybris/20261202/data/orders_0930.csv`)
```
S3 파일 복사 실패 (자동 재시도 포함 3회 시도)

- 폴더: s3://amzn-s3-prd-source/sources/sales_hybris/20261202/data/
- 파일: orders_0930.csv
- 대상: s3://amzn-s3-dev-source/sources/sales_hybris/20261202/data/orders_0930.csv
- 크기: 2.0 KB
- 오류: AccessDenied
- 원인: An error occurred (AccessDenied) when calling the CopyObject operation: Access Denied
- 조치: 권한 부족: IAM 역할/버킷 정책/KMS 권한 확인
- 발생: 2026-12-02 21:45:48 KST
```

**일일 리포트** (제목: `[S3 Sync] Daily report 2026-12-02 - OK 139, FAILED 1`)
```
기간: 2026-12-01 08:00 ~ 2026-12-02 08:00 (KST)
결과: 성공 139개 (1.5 GB) / 실패 1개

[처리 내역] 소스 / 폴더 / 파일 수 / 용량
  sales_hybris / 20261128 / 3개 / 4.0 KB
  sales_hybris / 20261202 / 96개 / 1.5 GB
  sales_pos / 20261202 / 40개 / 50.0 MB

[실패 내역] 오류 / 파일 (상세 원인은 실패 알림 메일)
  AccessDenied / sources/sales_hybris/20261202/data/orders_0930.csv
```
- 같은 파일이 하루에 여러 번 덮어써지면 복사 횟수만큼 집계됩니다.
- 처리 건이 0개여도 메일이 발송됩니다 (파이프라인이 멈춘 것을 알아차릴 수 있도록).
- SNS 제약으로 메일 제목은 영문, 본문은 한글입니다.

## 소스 추가/삭제
같은 `deploy` 명령을 `SourceNames`만 바꿔서 다시 실행 (예: `SourceNames="sales_hybris,sales_pos"`). 콘솔이면 스택 업데이트 → 파라미터 변경.
새로 추가한 소스의 과거 파일은 `backfill.sh <이름>`으로 복사.

## 운영
- 복사 로그: CloudWatch `/aws/lambda/amzn-s3-prd-to-dev-sync`
- 알림 로그: CloudWatch `/aws/lambda/amzn-s3-prd-to-dev-sync-notify`
- 리포트 수동 실행: Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-notify` → 테스트 이벤트 `{"action": "daily_report"}`
- 실패 건 복구: 원인 해결 후 `START_DATE=<날짜> END_DATE=<날짜> ./scripts/backfill.sh <이름>`
- 삭제: `aws cloudformation delete-stack --stack-name amzn-s3-prd-to-dev-sync` (버킷과 데이터는 유지)

## 주의사항
1. 소스 파일 **삭제**는 대상에 반영하지 않습니다 (요구사항: 생성/덮어쓰기만).
2. 대상 파일에는 원본의 S3 태그가 복사되지 않습니다 (`s3:GetObjectTagging` 권한 불필요).
3. 버킷이 SSE-KMS 암호화라면 SyncFunction 역할에 KMS 키 권한(`kms:Decrypt`, `kms:GenerateDataKey`)을 추가하세요.
4. 대상 버킷이 다른 AWS 계정이면 대상 버킷 정책에서 SyncFunction 역할의 `s3:PutObject`를 허용해야 합니다.
5. 소스 버킷과 스택은 같은 리전에 배포해야 합니다.
6. Lambda 코드는 템플릿에 인라인으로 들어 있어 CloudFormation 제한(4KB)을 받습니다. NotifyFunction은 거의 한도에 닿아 있으므로, 기능을 더 늘릴 때는 코드를 별도 파일로 분리하고 `aws cloudformation package`로 배포하는 방식으로 바꿔야 합니다.

## 보안
- 이 저장소는 **public** 입니다. 비밀번호, Access Key, 토큰, 실제 이메일 주소, AWS 계정 ID를 커밋하지 마세요.
- AWS 인증은 Access Key를 파일에 저장하지 말고 **AWS CloudShell** 또는 **IAM Identity Center(SSO)** 로그인을 사용하세요.
- `NotifyEmail` 같은 환경별 값은 배포 명령의 `--parameter-overrides`로만 전달합니다. 파라미터 파일(`parameters*.json`)과 `.env`, 키 파일은 `.gitignore`로 커밋이 차단되어 있습니다.
- 템플릿의 IAM 권한은 최소 권한입니다: 소스는 `sources/*` 읽기(`s3:GetObject`)만, 대상은 쓰기(`s3:PutObject`)만 허용합니다.
- GitHub 저장소 설정 → *Code security* 에서 **Secret scanning** 과 **Push protection** 이 켜져 있는지 확인하세요. 키가 포함된 커밋의 push를 GitHub이 차단합니다.
