# S3 자동 복사 (운영 → 개발)

운영 버킷에 데이터 파일이 새로 생기거나 바뀌면, 개발 버킷으로 **몇 초 안에 자동으로 복사**합니다.
복사 결과는 매일 아침 8시에 메일로 알려 주고, 복사에 실패하면 10분 안에 요약 메일을 보냅니다.

```
운영 버킷: amzn-s3-prd-source/sources/sales_kor/20261201/data/a.csv
     ↓ 자동 복사
개발 버킷: amzn-s3-dev-source/live_rawdata_to_azuredbx/sales_kor/20261201/data/a.csv
```

이 문서는 **AWS를 처음 쓰는 분도 AWS 콘솔(웹 화면)만으로** 설치하고 운영할 수 있게 쓰였습니다. 명령어 입력은 필요 없습니다.

## 목차

1. [한눈에 보기](#1-한눈에-보기)
2. [먼저 알아 둘 용어](#2-먼저-알아-둘-용어)
3. [처음 설치하기](#3-처음-설치하기)
4. [메일 읽는 법](#4-메일-읽는-법)
5. [정기 점검](#5-정기-점검)
6. [설정 바꾸기](#6-설정-바꾸기)
7. [잠시 멈추기 / 다시 켜기](#7-잠시-멈추기--다시-켜기)
8. [문제 해결](#8-문제-해결)
9. [이전 버전에서 업데이트](#9-이전-버전에서-업데이트)
10. [알아 둘 제약](#10-알아-둘-제약)
11. [부록: 기술 담당자용](#11-부록-기술-담당자용)

---

## 1. 한눈에 보기

### 어떤 파일을 복사하나요?

운영 버킷의 `sources/{소스 이름}/{날짜}/data/` 폴더 안에 있는 파일만 복사합니다.

| 운영 버킷의 파일 | 복사? | 이유 |
|---|:---:|---|
| `sources/sales_kor/20261201/data/a.csv` | ✅ | 날짜 폴더 안의 `data` 폴더 |
| `sources/sales_kor/20261202/data/sub/b.csv` | ✅ | `data` 안의 하위 폴더도 포함 |
| `sources/sales_hybris/20261201/data/c.csv` | ✅ | 다른 소스도 자동 포함 |
| `sources/sales_kor/20261201/meta/d.csv` | ❌ | `data` 폴더가 아님 |
| `sources/sales_kor/report.csv` | ❌ | 날짜 폴더 밖 |
| `sources/sales_kor/latest/data/e.csv` | ❌ | 날짜 폴더가 아님 (날짜는 숫자 8자리 `yyyymmdd`) |

- **날짜 폴더는 미리 정해 두지 않습니다.** `20261201`, `20261202` … 숫자 8자리면 어떤 날짜든 자동으로 복사합니다.
- **같은 이름의 파일이 이미 있으면 덮어씁니다.**
- **운영 버킷에서 지운 파일은 개발 버킷에서 지우지 않습니다.**
- **개발 버킷의 기존 `sources/` 폴더는 절대 건드리지 않습니다.** 복사본은 `live_rawdata_to_azuredbx/` 폴더에만 들어갑니다.

### 어떻게 동작하나요?

```
① 운영 버킷에 파일 생성/변경
② EventBridge가 알아채고 복사 프로그램(Lambda)을 실행
③ Lambda가 개발 버킷으로 복사 (몇 초)
④ 실패하면 2번 더 시도 → 그래도 실패하면 기록 → 10분마다 요약 메일
⑤ 매일 08:00에 하루 결과 메일
```

---

## 2. 먼저 알아 둘 용어

| 용어 | 쉽게 말하면 | 이 프로젝트에서 |
|---|---|---|
| **AWS 콘솔** | AWS를 관리하는 웹 화면 | 모든 작업을 여기서 함. 화면 위 검색창에 서비스 이름(S3, Lambda …)을 입력해 이동 |
| **리전** | AWS 데이터센터 지역 | 화면 오른쪽 위에 표시 (예: 아시아 태평양(서울)). **모든 작업을 운영 버킷과 같은 리전에서** 해야 함 |
| **S3 / 버킷** | 파일 저장소 / 저장소 하나 | 운영 버킷(복사 원본), 개발 버킷(복사 대상) |
| **CloudFormation / 스택** | 필요한 것들을 한 번에 만들어 주는 도구 / 그렇게 만든 묶음 | `template.yaml` 파일로 스택 `amzn-s3-prd-to-dev-sync`를 만듦. 지우면 한 번에 정리됨 |
| **Lambda** | 필요할 때만 실행되는 작은 프로그램 | 복사 프로그램 `amzn-s3-prd-to-dev-sync`, 메일 프로그램 `amzn-s3-prd-to-dev-sync-notify` |
| **EventBridge** | "이 일이 생기면 저걸 실행해" 규칙 | 파일 생성 시 복사 실행, 10분마다/매일 08시 메일 실행 |
| **SNS** | 메일 발송 서비스 | 주제 `amzn-s3-prd-to-dev-sync-notify`에 받는 사람 이메일을 등록 |
| **CloudWatch** | 기록(로그)과 경보를 보는 곳 | 복사 기록 확인, 실패 원인 찾기 |
| **IAM 역할** | 프로그램에 주는 출입증 | 복사 프로그램은 필요한 폴더만 읽고 쓸 수 있음 |

---

## 3. 처음 설치하기

| 순서 | 할 일 | 필수 | 걸리는 시간 |
|:---:|---|:---:|---|
| 3-1 | 준비 | ● | 5분 |
| 3-2 | 운영 버킷에서 EventBridge 켜기 | ● | 3분 |
| 3-3 | 스택 만들기 | ● | 5분 |
| 3-4 | 메일 받을 사람 등록 | ● | 3분 |
| 3-5 | 동작 확인 | ● | 5분 |
| 3-6 | 과거 데이터 복사 | 필요 시 | 데이터 양에 따라 |
| 3-7 | 버킷 정책 | 선택 | 5분 |
| 3-8 | 개발 버킷 90일 보관 규칙 | 선택 | 3분 |
| 3-9 | 비용 확인 설정 | 선택 | 2분 |

### 3-1. 준비

1. **템플릿 파일 받기**: GitHub 저장소에서 `template.yaml`을 열고 → 오른쪽 위 **Download raw file**(다운로드 아이콘)로 내 PC에 저장합니다.
2. **리전 확인**: S3 콘솔에서 운영 버킷 이름 옆 **AWS 리전** 열을 확인하고, 화면 오른쪽 위 리전을 같은 것으로 바꿉니다.
3. **권한 확인**: S3·CloudFormation·Lambda·SNS·EventBridge를 만들고 바꿀 수 있는 계정으로 로그인해야 합니다. 3-3에서 권한 오류가 나면 AWS 관리자에게 요청하세요.
4. **운영 버킷의 이벤트 알림 설정 담당자 확인**: 운영 버킷의 이벤트 알림을 Terraform 같은 코드로 관리하는 팀이 있다면, 3-2를 콘솔이 아니라 그 팀의 코드에서 해야 합니다. 콘솔에서 바꾸면 다음 코드 배포 때 원래대로 돌아갑니다. 잘 모르면 운영 버킷 담당자에게 물어보세요.

### 3-2. 운영 버킷에서 EventBridge 켜기

운영 버킷에는 다른 시스템으로 가는 이벤트 알림이 약 70개 있습니다. **EventBridge를 켜도 이 알림들은 그대로 동작합니다.**

1. S3 콘솔 → 운영 버킷(`amzn-s3-prd-source`) 클릭 → **속성** 탭
2. 아래로 내려 **이벤트 알림** 영역 제목 옆 숫자(예: `이벤트 알림 (70)`)를 **메모**해 둡니다.
3. 그 아래 **Amazon EventBridge** 영역 → **편집** → **켜기** → **변경 사항 저장**
4. 다시 **이벤트 알림** 숫자가 2번에서 메모한 것과 **같은지** 확인합니다.

되돌리려면 같은 곳에서 **끄기**를 누르면 됩니다. 기존 알림에는 영향이 없습니다.

### 3-3. 스택 만들기

1. CloudFormation 콘솔 → **스택 생성** → **새 리소스 사용(표준)**
2. **기존 템플릿 선택** → **템플릿 파일 업로드** → 3-1에서 받은 `template.yaml` 선택 → **다음**
3. 아래와 같이 입력 → **다음**

| 입력 칸 | 입력값 | 설명 |
|---|---|---|
| 스택 이름 | `amzn-s3-prd-to-dev-sync` | 이 이름으로 프로그램 이름들이 정해짐 |
| SourceBucket | 운영 버킷 이름 (예: `amzn-s3-prd-source`) | **필수**, 직접 입력 |
| DestBucket | 개발 버킷 이름 (예: `amzn-s3-dev-source`) | **필수**, 직접 입력. 운영 버킷과 같으면 거부됨 |
| DestRoot | `live_rawdata_to_azuredbx/` (기본값 그대로) | 개발 버킷에서 복사본이 들어갈 폴더. `sources/`는 거부됨 |
| SourceNames | `*` (기본값 그대로) | `*` = 모든 소스. 일부만 복사하려면 `sales_kor,sales_hybris`처럼 이름만 |
| SyncMaxConcurrency | `0` (기본값 그대로) | [6-3](#6-3-동시-실행-수) 참고 |

4. **스택 옵션 구성** 화면은 그대로 두고 **다음**
5. 맨 아래 **"AWS CloudFormation에서 IAM 리소스를 생성할 수 있음을 승인합니다"** 체크 → **제출**
6. **이벤트** 탭에서 상태가 **`CREATE_COMPLETE`**가 될 때까지 기다립니다 (2~3분).
   - `ROLLBACK`이나 `FAILED`가 보이면 [8. 문제 해결](#8-문제-해결)을 보세요.

### 3-4. 메일 받을 사람 등록

1. SNS 콘솔 → 왼쪽 **주제** → `amzn-s3-prd-to-dev-sync-notify` 클릭
2. **구독 생성** → 프로토콜 **이메일** → 엔드포인트에 이메일 주소 → **구독 생성**
3. 받는 사람에게 "AWS Notification - Subscription Confirmation" 메일이 갑니다. 메일의 **Confirm subscription**을 눌러야 받기 시작합니다.
4. 여러 명이면 2~3을 사람마다 반복합니다. 빼려면 같은 화면의 **구독** 탭에서 선택 → **삭제**

### 3-5. 동작 확인

테스트 파일 하나를 운영 버킷에 올려 개발 버킷으로 복사되는지 봅니다.

> ⚠️ **먼저 확인**: 운영 버킷에 올린 파일은 기존 다른 시스템(이벤트 알림 70개 중 일부)도 처리할 수 있습니다.
> S3 콘솔 → 운영 버킷 → 속성 → **이벤트 알림** 표에서 **접두사**와 **접미사** 열을 보고,
> 아래 테스트 경로(`sources/sales_kor/20991231/data/check.txt`)에 해당하는 알림이 없는지 확인하세요.
> - 접두사가 비어 있거나 `sources/`, `sources/sales_kor/` 등 테스트 경로의 앞부분과 같고,
> - 접미사가 비어 있거나 `.txt`이면 → **해당 알림이 실행됩니다.** 확장자나 소스 이름을 바꿔 다시 확인하세요.

1. 내 PC에 `check.txt` 파일을 만듭니다 (내용 아무거나).
2. S3 콘솔 → 운영 버킷 → `sources` → `sales_kor` 폴더로 이동
3. **폴더 만들기** → `20991231` → 그 안에 다시 **폴더 만들기** → `data`
   (먼 미래 날짜를 써서 실제 데이터와 섞이지 않게 합니다)
4. `data` 폴더에서 **업로드** → `check.txt` → **업로드**
5. 30초 뒤 개발 버킷 → `live_rawdata_to_azuredbx` → `sales_kor` → `20991231` → `data`에 **`check.txt`가 있으면 성공**입니다.
6. 확인했으면 운영·개발 버킷 양쪽의 `check.txt`를 선택 → **삭제**

**메일 확인**: Lambda 콘솔 → `amzn-s3-prd-to-dev-sync-notify` → **테스트** 탭 → 이벤트 JSON에 `{"action": "daily_report"}` 입력 → **테스트** → 몇 초 뒤 일일 리포트 메일이 옵니다.

복사가 안 되면 [8. 문제 해결](#8-문제-해결)을 보세요.

### 3-6. 과거 데이터 복사

자동 복사는 설치 **이후에** 생기거나 바뀐 파일만 복사합니다. 그전에 있던 파일은 한 번 복사해 줘야 합니다.

1. Lambda 콘솔 → 복사 프로그램 **`amzn-s3-prd-to-dev-sync`** (이름 뒤에 `-notify`가 없는 것) 클릭
2. **테스트** 탭 → **새 이벤트 생성** → 이벤트 이름 `backfill`
3. **이벤트 JSON**을 모두 지우고 아래를 붙여 넣은 뒤, 소스 이름과 날짜를 바꿉니다.
   ```json
   {"backfill": {"source": "sales_kor", "start_date": "20231001", "end_date": "20261203"}}
   ```
   | 항목 | 의미 |
   |---|---|
   | `source` | 소스 이름. 모든 소스를 한 번에 하려면 `"*"` |
   | `start_date`, `end_date` | 복사할 날짜 폴더 범위 (`yyyymmdd`, 양 끝 포함) |
4. **저장** → **테스트**
5. 결과(**실행 결과** → **세부 정보**)를 확인합니다.
   - `{"done": true, "copied": 1234, "failed": 0}` → **끝.** 1,234개를 복사했습니다.
   - `{"done": false, ..., "next_event": {...}}` → 한 번에 15분까지만 실행되어 **중간에 멈춘 것**입니다.
     `next_event` 뒤의 `{"backfill": …}` 부분을 그대로 복사해 이벤트 JSON에 붙여 넣고 다시 **테스트**합니다. `"done": true`가 나올 때까지 반복합니다.
   - `failed`가 0보다 크면 → [8. 문제 해결](#8-문제-해결)의 "과거 데이터 복사에 실패한 파일이 있어요"
- 이미 복사된 파일도 다시 복사(덮어쓰기)하므로, 여러 번 실행해도 결과는 같습니다.
- 과거 데이터 복사는 일일 리포트 건수에 포함되지 않습니다.

### 3-7. 버킷 정책 (선택)

운영·개발 버킷과 이 스택이 **같은 AWS 계정**이면 버킷 정책이 없어도 복사가 됩니다. 보안을 더 강화하고 싶을 때만 넣으세요.

**① 복사 프로그램의 역할 ARN 확인**
Lambda 콘솔 → `amzn-s3-prd-to-dev-sync` → **구성** 탭 → **권한** → **실행 역할**의 이름 클릭 → 열린 화면 위쪽의 **ARN**을 복사합니다.
`arn:aws:iam::숫자12자리:role/amzn-s3-prd-to-dev-sync-SyncRole-…` 형태입니다.
> - **함수 ARN**(`arn:aws:lambda:…:function:…`)을 넣으면 "Invalid principal in policy" 오류가 납니다.
> - `"*"`를 넣으면 **누구나 읽을 수 있는 공개 정책**이 되어 "퍼블릭 액세스 차단" 오류로 막힙니다. 절대 쓰지 마세요.

**② 운영 버킷 정책**: S3 콘솔 → 운영 버킷 → **권한** 탭 → **버킷 정책** → **편집**
- 정책이 비어 있으면 아래를 붙여 넣고, `<운영버킷>`과 `<역할ARN>`을 바꿉니다.
- 이미 정책이 있으면 `"Statement": [` 안에 아래 세 블록(`{ … }`)을 쉼표로 이어 붙입니다. 기존 내용은 지우지 마세요.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DenyInsecureTransport",
      "Effect": "Deny",
      "Principal": "*",
      "Action": "s3:*",
      "Resource": ["arn:aws:s3:::<운영버킷>", "arn:aws:s3:::<운영버킷>/*"],
      "Condition": { "Bool": { "aws:SecureTransport": "false" } }
    },
    {
      "Sid": "AllowSyncLambdaReadSources",
      "Effect": "Allow",
      "Principal": { "AWS": "<역할ARN>" },
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::<운영버킷>/sources/*"
    },
    {
      "Sid": "AllowSyncLambdaListBucket",
      "Effect": "Allow",
      "Principal": { "AWS": "<역할ARN>" },
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::<운영버킷>"
    }
  ]
}
```

**③ 개발 버킷 정책**: 같은 방법으로 개발 버킷에 넣습니다.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DenyInsecureTransport",
      "Effect": "Deny",
      "Principal": "*",
      "Action": "s3:*",
      "Resource": ["arn:aws:s3:::<개발버킷>", "arn:aws:s3:::<개발버킷>/*"],
      "Condition": { "Bool": { "aws:SecureTransport": "false" } }
    },
    {
      "Sid": "AllowSyncLambdaWriteSources",
      "Effect": "Allow",
      "Principal": { "AWS": "<역할ARN>" },
      "Action": "s3:PutObject",
      "Resource": "arn:aws:s3:::<개발버킷>/live_rawdata_to_azuredbx/*"
    }
  ]
}
```

- `DenyInsecureTransport`는 암호화되지 않은 접속(HTTP)을 막는 규칙입니다. `"Principal": "*"`이지만 **거부(Deny)** 규칙이라 공개 정책이 아닙니다.
- 스택을 지웠다가 다시 만들면 역할 ARN이 바뀌므로, 정책의 `<역할ARN>`도 새로 바꿔야 합니다.

### 3-8. 개발 버킷 90일 보관 규칙 (선택)

개발 버킷의 복사본을 **복사된 날부터 90일 뒤 자동 삭제**해 저장 비용을 줄입니다.

1. S3 콘솔 → **개발 버킷** → **관리** 탭 → **수명 주기 규칙 생성**
2. 아래와 같이 입력 → **규칙 생성**

| 항목 | 입력값 |
|---|---|
| 수명 주기 규칙 이름 | `sync-expire-90d` |
| 규칙 범위 선택 | **하나 이상의 필터를 사용하여 이 규칙의 범위 제한** |
| 접두사 | `live_rawdata_to_azuredbx/` (**반드시 이 값.** 비우거나 `sources/`를 넣으면 개발 버킷의 다른 데이터가 지워짐) |
| 수명 주기 규칙 작업 | ✅ 객체의 현재 버전 만료 → `90`일<br>✅ 객체의 이전 버전 영구 삭제 → `1`일 (버전 관리를 쓰는 버킷일 때만 보임)<br>✅ 만료된 객체 삭제 마커 또는 완료되지 않은 멀티파트 업로드 삭제 → 완료되지 않은 멀티파트 업로드 삭제 `7`일 |

- 90일은 **개발 버킷에 복사된 날** 기준입니다. 폴더 이름의 날짜와는 관계없습니다.
- 삭제된 파일은 되돌릴 수 없습니다.

### 3-9. 비용 확인 설정 (선택)

1. **결제 및 비용 관리** 콘솔 → 왼쪽 **비용 할당 태그** → `Project`, `Component` 체크 → **활성화**
2. 하루 정도 지나면 **Cost Explorer**에서 필터 **태그 → Project → `amzn-s3-prd-to-dev-sync`**로 이 프로젝트 비용만 볼 수 있습니다.
   - 버킷 저장 비용은 여기에 포함되지 않습니다(버킷은 이 스택 밖에 있음).

---

## 4. 메일 읽는 법

### 10분 실패 요약 (실패가 있을 때만)

10분마다(:00, :10, … :50) 확인해서 **실패가 있을 때만** 옵니다. 실패 후 최대 약 12분 뒤에 도착합니다.

```
제목: [S3 Sync] FAILED 3/120

총 120건 중 3건 실패

* 전송 시간 : 10:08~10:18 KST
* 에러 유형 : AccessDenied 2건, Timeout 1건
```

| 에러 유형 | 뜻 | 할 일 |
|---|---|---|
| `AccessDenied` | 권한 부족 | 버킷 정책·KMS 암호화 설정이 바뀌었는지 확인 |
| `InvalidRequest` | 대부분 5GB가 넘는 파일 | 기술 담당자에게 [부록](#11-부록-기술-담당자용) 방식으로 복사 요청 |
| `Timeout` | 15분 안에 못 끝냄 (아주 큰 파일) | 위와 같음 |
| `NoSuchBucket` | 버킷 이름이 틀리거나 버킷이 없어짐 | 스택 설정의 버킷 이름 확인 |

어떤 파일이 실패했는지는 [8. 문제 해결](#8-문제-해결)의 "어떤 파일이 실패했는지 알고 싶어요"를 보세요.

### 일일 리포트 (매일 08:00)

```
제목: [S3 Sync] Daily report

총 111건 중 110건 성공 / 1건 실패

* 기간 : 12-02 08:00 ~ 12-03 08:00 KST
* 에러 유형 : AccessDenied 1건
```

- **`총 0건`인 날이 계속되면** 복사가 멈췄을 수 있습니다. [5. 정기 점검](#5-정기-점검)을 해 보세요.
- 건수는 복사한 횟수입니다. 같은 파일이 하루에 여러 번 바뀌면 그만큼 셉니다.
- 메일 제목은 영문, 본문은 한글입니다.

### 경보 메일 (영문)

메일 프로그램 자체가 고장 나 리포트를 보내지 못하면, 제목에 `ALARM: "amzn-s3-prd-to-dev-sync-notify-errors"`가 들어간 영문 메일이 같은 사람들에게 옵니다. 기술 담당자에게 알려 주세요.

---

## 5. 정기 점검

일주일에 한 번, 또는 설정을 바꾼 뒤에 아래를 확인하세요.

| # | 확인할 곳 | 정상 상태 |
|:---:|---|---|
| 1 | CloudFormation → 스택 `amzn-s3-prd-to-dev-sync` | 상태 `CREATE_COMPLETE` 또는 `UPDATE_COMPLETE` |
| 2 | S3 → 운영 버킷 → 속성 → Amazon EventBridge | **켜짐**. 이벤트 알림 숫자가 설치 때 메모한 것과 같음 (줄었다면 다른 팀 설정이 바뀐 것이니 운영 버킷 담당자에게 알림) |
| 3 | EventBridge → 규칙 → 이름이 `amzn-s3-prd-to-dev-sync-`로 시작하는 규칙 3개 | 모두 **활성화됨** |
| 4 | Lambda → `amzn-s3-prd-to-dev-sync` → 구성 → 동시성 | "예약된 동시성"이 **0이 아님** (0이면 멈춘 상태) |
| 5 | SNS → 주제 `…-notify` → 구독 | 받는 사람마다 상태 **확인됨** ("확인 보류 중"이면 Confirm을 안 누른 것) |
| 6 | CloudWatch → 경보 → `amzn-s3-prd-to-dev-sync-notify-errors` | 상태 **정상(OK)** 또는 **데이터 부족** |
| 7 | S3 → 개발 버킷 → 관리 → 수명 주기 규칙 | 접두사가 **`sources/`인 규칙이 없음** (있으면 개발 버킷의 원래 데이터가 지워지고 있으니 즉시 삭제) |
| 8 | 최근 일일 리포트 메일 | 매일 오고 있고, 건수가 평소 수준 |

---

## 6. 설정 바꾸기

### 6-1. 스택 설정 바꾸는 방법

1. CloudFormation 콘솔 → 스택 `amzn-s3-prd-to-dev-sync` 선택 → **업데이트**
2. 설정값만 바꿀 때는 **현재 템플릿 사용**, 새 `template.yaml`로 바꿀 때는 **기존 템플릿 교체** → 파일 업로드 → **다음**
3. 바꿀 칸만 수정 → **다음** → **다음** → IAM 승인 체크 → **제출**
4. **SourceBucket, DestBucket, DestRoot 칸이 원래 값 그대로인지 꼭 확인**하세요.

| 바꾸고 싶은 것 | 칸 | 예시 |
|---|---|---|
| 운영·개발 버킷 이름 | `SourceBucket`, `DestBucket` | 버킷 이름이 바뀌었을 때 |
| 개발 버킷의 복사 폴더 | `DestRoot` | `live_rawdata_to_azuredbx/` (끝에 `/` 필수, `sources/` 불가) |
| 일부 소스만 복사 | `SourceNames` | `sales_kor,sales_hybris` (다시 전체로는 `*`) |
| 동시 실행 수 | `SyncMaxConcurrency` | 아래 6-3 |

### 6-2. 메일 받는 사람 바꾸기

SNS 콘솔 → 주제 `amzn-s3-prd-to-dev-sync-notify` → **구독 생성**(추가) 또는 구독 선택 → **삭제**(빼기). 스택 업데이트는 필요 없습니다.

### 6-3. 동시 실행 수

복사 프로그램은 파일마다 하나씩 동시에 실행됩니다. `SyncMaxConcurrency`는 **동시에 실행될 수 있는 최대 개수**입니다.

| 값 | 의미 | 언제 |
|---|---|---|
| `0` (기본) | 제한 없음. 계정의 공용 여유분을 다른 프로그램과 함께 씀 | 평소 |
| `20` | 최대 20개까지만 동시에 실행하고, 그 20개 자리는 항상 보장됨 | 파일이 한꺼번에 수천 개씩 몰려 같은 계정의 다른 Lambda가 느려질 때 |

- **20으로 설정하고 파일 100개가 한꺼번에 오면**: 20개가 먼저 처리되고, 나머지 80개는 **자동으로 대기했다가** 자리가 나는 대로 처리됩니다. 작은 파일이면 몇 초면 끝납니다. 대기는 실패로 세지 않고 최대 6시간까지 기다립니다.
- **처리 순서는 보장되지 않지만**, 같은 파일이 연달아 바뀌어도 옛날 내용이 최신 내용을 덮어쓰지 않도록 되어 있습니다.
- **0보다 큰 값을 넣기 전에** 계정 한도를 확인하세요: Service Quotas 콘솔 → AWS Lambda → **Concurrent executions**의 "적용된 계정 수준 할당량 값"이 **1000**이면 괜찮습니다. **10**이면 0보다 큰 값을 넣는 순간 스택 업데이트가 실패합니다(같은 화면에서 증가 요청 가능, 무료).

---

## 7. 잠시 멈추기 / 다시 켜기

**스택을 삭제하지 마세요.** 기록이 함께 지워지고, 다시 만들면 버킷 정책도 고쳐야 합니다. 대신 아래처럼 멈춥니다.

| | 몇 시간만 멈출 때 (권장) | 오래 멈출 때 |
|---|---|---|
| **멈추기** | Lambda → `amzn-s3-prd-to-dev-sync` → 오른쪽 위 **스로틀** | EventBridge → 규칙 → `amzn-s3-prd-to-dev-sync-ObjectCreatedRule-…` → **비활성화** |
| **다시 켜기** | 같은 함수 → **구성** → **동시성** → **편집** → **예약되지 않은 계정 동시성 사용**(또는 원래 `SyncMaxConcurrency` 값) → 저장 | 같은 규칙 → **활성화** |
| **멈춘 동안 생긴 파일** | 대기했다가 **다시 켜면 자동 복사**. 단 6시간이 넘은 것은 실패 메일로 알려 줌 → [3-6](#3-6-과거-데이터-복사)으로 복사 | **자동 복사 안 됨** → 다시 켠 뒤 [3-6](#3-6-과거-데이터-복사)으로 멈춘 기간을 복사 |

- **메일도 멈추려면**: EventBridge 규칙 `…-DailyReportRule-…`, `…-FailureDigestRule-…`도 비활성화합니다. 일일 리포트를 켜 두면 `총 0건`으로 와서 멈춘 상태를 확인할 수 있습니다.
- **운영 버킷의 EventBridge 설정(3-2)은 끄지 마세요.** 다른 시스템도 쓰고 있을 수 있습니다.
- **멈춘 동안에는 스택을 업데이트하지 마세요.** 업데이트하면 멈춘 설정이 풀릴 수 있습니다.

---

## 8. 문제 해결

<details>
<summary><b>파일이 복사되지 않아요</b></summary>

1. 파일 경로가 [복사 규칙](#어떤-파일을-복사하나요)에 맞는지 확인합니다 (날짜 8자리 폴더 안의 `data` 폴더).
2. [5. 정기 점검](#5-정기-점검)의 2~4번(EventBridge 켜짐, 규칙 활성화, 스로틀 아님)을 확인합니다.
3. EventBridge → 규칙 → `…-ObjectCreatedRule-…` → **모니터링** 탭: 파일을 올린 시각에 `TriggeredRules`가 0이면 이벤트가 오지 않은 것(2번 확인), 값이 있으면 4번으로.
4. CloudWatch → **로그 그룹** → `/aws/lambda/amzn-s3-prd-to-dev-sync` → 최근 로그 스트림을 열어 `skip`이나 오류 메시지를 확인합니다.
   - `skip (not a target path)`: 경로가 복사 규칙에 맞지 않음
   - `skip (deleted)`: 복사 전에 원본이 지워짐
</details>

<details>
<summary><b>어떤 파일이 실패했는지 알고 싶어요</b></summary>

1. CloudWatch → 왼쪽 **Logs Insights**
2. 로그 그룹에서 `/aws/lambda/amzn-s3-prd-to-dev-sync-notify` 선택
3. 쿼리 칸에 아래를 붙여 넣고 기간을 고른 뒤 **쿼리 실행**
   ```
   filter status="failed" | fields @timestamp, key, error, msg | sort @timestamp desc
   ```
4. `key`가 실패한 파일, `msg`가 자세한 원인입니다. 원인을 해결한 뒤 [3-6](#3-6-과거-데이터-복사)으로 그 날짜를 다시 복사합니다.

소스·날짜별 복사 건수가 궁금하면 로그 그룹 `/aws/lambda/amzn-s3-prd-to-dev-sync`에서:
```
filter status="copied" | stats count(*) as files by source, folder | sort source, folder
```
</details>

<details>
<summary><b>과거 데이터 복사에 실패한 파일이 있어요 (failed가 0보다 큼)</b></summary>

CloudWatch → Logs Insights → 로그 그룹 `/aws/lambda/amzn-s3-prd-to-dev-sync` →
```
filter status="backfill_failed" | fields @timestamp, key, error | sort @timestamp desc
```
`error`가 `InvalidRequest`면 대부분 5GB가 넘는 파일입니다. 기술 담당자에게 [부록](#11-부록-기술-담당자용)의 방법으로 복사를 요청하세요.
</details>

<details>
<summary><b>메일이 안 와요</b></summary>

1. SNS → 주제 `…-notify` → **구독**: 상태가 "확인 보류 중"이면 받는 사람이 확인 메일의 **Confirm subscription**을 누르지 않은 것입니다. 스팸함도 확인하세요.
2. 실패 요약 메일은 **실패가 있을 때만** 옵니다. 일일 리포트는 매일 08:00에 옵니다.
3. EventBridge 규칙 `…-DailyReportRule-…`이 **활성화됨**인지 확인합니다.
4. Lambda → `…-notify` → 테스트 탭에서 `{"action": "daily_report"}`로 **테스트** → 오류가 나면 그 메시지를 기술 담당자에게 전달하세요.
</details>

<details>
<summary><b>스택 생성/업데이트가 실패했어요 (ROLLBACK)</b></summary>

1. CloudFormation → 스택 → **이벤트** 탭에서 상태가 `CREATE_FAILED` 또는 `UPDATE_FAILED`인 줄의 **상태 사유**를 읽습니다. 롤백이 끝나면 오른쪽 위 **근본 원인 보기**도 쓸 수 있습니다.
2. 자주 나오는 원인:
   | 상태 사유에 이런 말이 있으면 | 원인 | 해결 |
   |---|---|---|
   | `ReservedConcurrentExecutions`, `UnreservedConcurrentExecution` | 동시 실행 한도 부족 | `SyncMaxConcurrency`를 `0`으로 ([6-3](#6-3-동시-실행-수)) |
   | `SourceBucket and DestBucket must be different` | 두 버킷 이름이 같음 | 버킷 이름 확인 |
   | `DestRoot must not be sources/` | 복사 폴더를 `sources/`로 입력 | `live_rawdata_to_azuredbx/`로 |
   | `not authorized`, `AccessDenied` | 로그인한 계정의 권한 부족 | AWS 관리자에게 권한 요청 |
   | `already exists` | 같은 이름의 프로그램·역할이 이미 있음 | 스택 이름을 바꾸거나 기존 것 정리 |
3. 실패한 **새 스택**(`ROLLBACK_COMPLETE`)은 업데이트할 수 없으니 삭제하고 다시 만듭니다.
</details>

<details>
<summary><b>버킷 정책 저장 오류: "Invalid principal" / "퍼블릭 액세스 차단"</b></summary>

- `Invalid principal in policy`: Principal에 **Lambda 함수 ARN**을 넣은 경우입니다. [3-7](#3-7-버킷-정책-선택)의 ①처럼 **역할 ARN**(`arn:aws:iam::…:role/…`)을 넣으세요.
- `public policies are prevented by the BlockPublicPolicy setting`: `Allow` 규칙의 Principal을 `"*"`로 넣어 **누구나 읽을 수 있는 정책**이 된 경우입니다. 역할 ARN으로 바꾸세요. **퍼블릭 액세스 차단 설정은 끄지 마세요.**
- `s3:PutBucketPolicy` 권한 오류: 로그인한 계정에 정책 수정 권한이 없습니다. AWS 관리자에게 요청하세요.
</details>

<details>
<summary><b>파라미터 설명의 한글이 ??로 보여요</b></summary>

`template.yaml`은 영어로만 작성되어 있어 이 문제가 생기지 않습니다. 직접 한글을 넣어 수정한 파일이라면 GitHub의 원본 파일을 다시 받아 쓰세요.
</details>

---

## 9. 이전 버전에서 업데이트

예전 버전을 설치해 둔 경우에만 해당합니다.

**개발 버킷의 `sources/`로 복사하던 버전** (스택 설정에 `DestPrefix` 칸이 있던 버전)
1. **가장 먼저**: S3 → 개발 버킷 → **관리** → 수명 주기 규칙에 접두사가 `sources/`인 `sync-sources-…` 규칙이 있으면 **삭제**합니다. 이 규칙은 개발 버킷의 원래 데이터를 지웁니다.
2. 그동안 개발 버킷 `sources/`에 복사된 파일이 원래 파일을 덮어썼을 수 있습니다. 기술 담당자와 확인하세요 (버전 관리가 켜져 있으면 되살릴 수 있음).
3. 아래 "복사 폴더 이름 변경" 순서를 따릅니다.

**복사 폴더 이름 변경** (`inbound_source/` 등 → `live_rawdata_to_azuredbx/`)
1. 새 `template.yaml`로 [스택 업데이트](#6-1-스택-설정-바꾸는-방법) → `DestRoot`가 `live_rawdata_to_azuredbx/`인지 확인
2. 개발 버킷 정책을 넣었다면 `AllowSyncLambdaWriteSources`의 Resource를 `…/live_rawdata_to_azuredbx/*`로 수정
3. 90일 보관 규칙을 넣었다면 이전 폴더 규칙을 지우고 [3-8](#3-8-개발-버킷-90일-보관-규칙-선택)로 다시 만들기
4. 이전 폴더의 파일은 자동으로 옮겨지지 않습니다. [3-6](#3-6-과거-데이터-복사)으로 운영 버킷에서 다시 복사합니다.
5. [3-5](#3-5-동작-확인)로 새 폴더에 복사되는지 확인

---

## 10. 알아 둘 제약

| 제약 | 설명 |
|---|---|
| 파일 하나당 최대 5GB | 넘는 파일은 실패 메일에 `InvalidRequest`로 나옵니다. 기술 담당자가 [부록](#11-부록-기술-담당자용)의 방법으로 복사해야 합니다 |
| 삭제는 반영 안 됨 | 운영 버킷에서 지운 파일이 개발 버킷에는 남습니다 (90일 보관 규칙을 쓰면 90일 뒤 정리) |
| 새 소스 자동 복사 | `SourceNames`가 `*`이면 운영 버킷에 새로 생긴 소스도 검토 없이 개발 버킷으로 복사됩니다. 민감한 데이터가 생길 수 있으면 이름을 지정하세요 |
| 같은 리전 | 스택은 운영 버킷과 같은 리전에 만들어야 합니다 |
| KMS 암호화 버킷 | 버킷이 KMS 키로 암호화되어 있으면 추가 권한이 필요합니다. 기술 담당자에게 문의하세요 |
| 메일 건수 | 같은 이벤트가 드물게 두 번 전달되면 1건이 더 세어질 수 있습니다(복사 결과는 같음) |

---

## 11. 부록: 기술 담당자용

<details>
<summary><b>저장소 구성</b></summary>

```
template.yaml                   메인 스택 (복사·알림 Lambda 코드 포함, 영문 전용)
deployment/dev.yaml             CloudFormation Git sync 배포 파일
policies/                       버킷 정책 2개, 개발 버킷 보관 규칙 (ARN 대신 자리표시자)
scripts/
  check.sh                      상태 점검 (읽기 전용, "5. 정기 점검"의 CLI 버전)
  backfill.sh                   과거 데이터 복사 CLI 버전 (5GB 초과 파일도 복사 가능)
  apply-bucket-policies.sh      두 버킷에 정책 적용 (역할 ARN 자동 입력)
  apply-dev-lifecycle.sh        개발 버킷 보관 규칙 적용
tools/test-file-generator.yaml  (테스트용) 운영 버킷에 주기적으로 test_*.csv를 만드는 별도 스택
tests/                          자동 테스트 (pytest), pyproject.toml: ruff·pytest 설정
```
</details>

<details>
<summary><b>CLI 스크립트 (CloudShell)</b></summary>

AWS 콘솔 위쪽 `>_` 아이콘(CloudShell)에서 실행합니다. 모든 스크립트는 스택 파라미터에서 버킷 이름을 읽습니다(스택 이름이 다르면 `STACK=<이름>`).

```bash
git clone https://github.com/jyeon2yu/amz-s3-sync.git && cd amz-s3-sync
./scripts/check.sh                                  # 상태 점검 (FAIL이 있으면 종료 코드 1)
DRY_RUN=1 ./scripts/backfill.sh sales_kor           # 과거 데이터 복사 대상 확인
START_DATE=20231001 ./scripts/backfill.sh sales_kor # 실제 복사 (aws s3 sync: 5GB 초과도 분할 복사)
./scripts/apply-bucket-policies.sh                  # 버킷 정책 적용 (기존 정책이 있으면 중단)
./scripts/apply-dev-lifecycle.sh                    # 보관 규칙 적용 (기존 규칙이 있으면 중단)
```
</details>

<details>
<summary><b>구조와 동작 세부</b></summary>

- **리소스(16개)**: 복사 Lambda·역할·로그 그룹·재시도 설정(2회, 실패 시 알림 Lambda로 전달)·S3 이벤트 규칙·호출 권한, 알림 Lambda·역할·로그 그룹·SNS 주제·08시 규칙·10분 규칙(+호출 권한 2개), 알림 오류 알람, 리소스 그룹.
- **두 단계 필터**: EventBridge 규칙이 `sources/*/*/data/*`만 Lambda로 보내고, Lambda가 날짜 8자리·소스 이름을 정규식으로 다시 확인합니다.
- **덮어쓰기 경쟁 방지**: 이벤트의 ETag로 `CopySourceIfMatch` 복사 → 늦게 도착한 옛 이벤트는 412로 건너뜀.
- **지워진 파일**: 복사 역할에 `s3:ListBucket`이 있어 `NoSuchKey`로 판별해 건너뜀(실패로 세지 않음).
- **메일 집계**: 복사 로그(`status="copied"`)와 실패 로그(`status="failed"`)를 Logs Insights로 집계. 10분 요약은 스케줄 시각 기준 직전 10분(2분 앞당김).
- **backfill (Lambda)**: `ListObjectsV2`(200개씩) → 16개 병렬 `CopyObject`. 남은 시간이 90초 미만이면 `next_event`(`start_after` 포함)를 반환.
- **권한(최소)**: 복사 역할 = 운영 `sources/*` 읽기, 운영 버킷 목록 조회, 개발 `{DestRoot}*` 쓰기, 로그, 알림 Lambda 호출. 알림 역할 = SNS 발행, 로그 조회·쓰기.
- **Git sync**: CloudFormation → 스택 → Git 동기화로 `deployment/dev.yaml`을 연결하면 `main` push가 곧 배포입니다. PR 댓글은 끄고, `main` 브랜치 보호(직접 push 금지, PR·`test` 통과 필수)를 설정하세요.
</details>

<details>
<summary><b>테스트·코딩 규칙</b></summary>

```bash
pip install -r requirements-dev.txt
ruff check tests && cfn-lint template.yaml tools/test-file-generator.yaml && pytest
```

- AWS에 접속하지 않습니다 (S3는 moto, Logs Insights·SNS는 가짜 객체). `template.yaml`의 Lambda 코드를 그대로 꺼내 실행합니다.
- GitHub Actions가 push·PR마다 실행합니다 (읽기 권한만, Action은 커밋 SHA 고정).
- **코딩 규칙**: PEP 8, 120자, 변수·함수 `snake_case`, 상수 `UPPER_SNAKE_CASE`, 한 글자 이름 금지. 템플릿 안 코드는 `tests/test_code_style.py`가 검사하고, 한글은 유니코드 이스케이프로 씁니다. 코드를 고치면 테스트도 함께 고칩니다.
</details>

<details>
<summary><b>보안</b></summary>

- 공개 저장소입니다. 비밀번호·Access Key·토큰·실제 이메일·AWS 계정 ID를 커밋하지 마세요. 값이 채워진 정책 파일, 알림 설정 백업, `.env`, 키 파일은 `.gitignore`로 막혀 있습니다.
- AWS 콘솔 오류 화면에는 계정 ID와 사용자 이름이 보이는 경우가 많습니다. 캡처를 공유할 때 가리세요.
- GitHub Settings → Code security에서 Secret scanning과 Push protection을 켜세요.
</details>

<details>
<summary><b>전체 리소스 목록</b></summary>

스택 이름이 `amzn-s3-prd-to-dev-sync`일 때의 이름입니다. 이름이 `…-논리ID-임의문자`인 것은 CloudFormation이 자동으로 붙인 이름입니다.
스택의 모든 리소스에는 `Project`(=스택 이름), `Component`(`sync`/`notify`) 태그가 붙습니다(Permission·EventInvokeConfig처럼 태그를 지원하지 않는 리소스 제외). 콘솔 **Resource Groups** → `amzn-s3-prd-to-dev-sync`에서 한 번에 볼 수 있습니다.

**① 스택이 만드는 리소스 (16개, 스택을 지우면 함께 삭제)**

| # | 논리 ID | 종류 | 실제 이름 | 역할·주요 설정 |
|:---:|---|---|---|---|
| 1 | `SyncFunction` | Lambda 함수 | `amzn-s3-prd-to-dev-sync` | 복사·backfill. python3.12, arm64, 256MB, 제한 시간 900초 |
| 2 | `SyncLogGroup` | CloudWatch 로그 그룹 | `/aws/lambda/amzn-s3-prd-to-dev-sync` | 복사 로그, 14일 보관 |
| 3 | `SyncRole` | IAM 역할 | `amzn-s3-prd-to-dev-sync-SyncRole-…` | 운영 `sources/*` 읽기, 운영 버킷 목록 조회, 개발 `{DestRoot}*` 쓰기, 로그 쓰기, 알림 Lambda 호출 |
| 4 | `SyncInvokeConfig` | Lambda 비동기 호출 설정 | (SyncFunction에 붙음) | 재시도 2회, 최종 실패 시 NotifyFunction으로 전달 |
| 5 | `ObjectCreatedRule` | EventBridge 규칙 | `amzn-s3-prd-to-dev-sync-ObjectCreatedRule-…` | 운영 버킷 `Object Created` + 키 `sources/*/*/data/*` → SyncFunction |
| 6 | `SyncInvokePermission` | Lambda 권한 | (SyncFunction에 붙음) | ObjectCreatedRule이 SyncFunction을 호출하도록 허용 |
| 7 | `NotifyFunction` | Lambda 함수 | `amzn-s3-prd-to-dev-sync-notify` | 실패 기록, 10분 요약·일일 리포트 메일. python3.12, arm64, 128MB, 120초 |
| 8 | `NotifyLogGroup` | CloudWatch 로그 그룹 | `/aws/lambda/amzn-s3-prd-to-dev-sync-notify` | 실패 로그(`status="failed"`), 14일 보관 |
| 9 | `NotifyRole` | IAM 역할 | `amzn-s3-prd-to-dev-sync-NotifyRole-…` | SNS 발행, 두 로그 그룹 조회(Logs Insights), 로그 쓰기 |
| 10 | `NotifyTopic` | SNS 주제 | `amzn-s3-prd-to-dev-sync-notify` | 메일 발송. 구독(받는 사람)은 콘솔에서 관리 |
| 11 | `DailyReportRule` | EventBridge 규칙(스케줄) | `amzn-s3-prd-to-dev-sync-DailyReportRule-…` | `cron(0 23 * * ? *)` = 매일 08:00 KST |
| 12 | `DailyReportPermission` | Lambda 권한 | (NotifyFunction에 붙음) | DailyReportRule → NotifyFunction 호출 허용 |
| 13 | `FailureDigestRule` | EventBridge 규칙(스케줄) | `amzn-s3-prd-to-dev-sync-FailureDigestRule-…` | `cron(0/10 * * * ? *)` = 10분마다 |
| 14 | `FailureDigestPermission` | Lambda 권한 | (NotifyFunction에 붙음) | FailureDigestRule → NotifyFunction 호출 허용 |
| 15 | `NotifyErrorsAlarm` | CloudWatch 경보 | `amzn-s3-prd-to-dev-sync-notify-errors` | NotifyFunction 오류 1건 이상(5분) → SNS 주제로 경보 메일 |
| 16 | `ProjectResourceGroup` | Resource Groups 그룹 | `amzn-s3-prd-to-dev-sync` | `Project` 태그로 모은 콘솔 보기(무료) |

**② 스택 밖에서 손으로 설정하는 것 (스택을 지워도 남음)**

| 대상 | 설정 | 필수 | README |
|---|---|:---:|---|
| 운영 버킷 | 속성 → Amazon EventBridge **켜기** | ● | [3-2](#3-2-운영-버킷에서-eventbridge-켜기) |
| SNS 주제 | 이메일 구독(받는 사람) | ● | [3-4](#3-4-메일-받을-사람-등록) |
| 운영 버킷 | 버킷 정책 `DenyInsecureTransport`, `AllowSyncLambdaReadSources`, `AllowSyncLambdaListBucket` | 선택 | [3-7](#3-7-버킷-정책-선택) |
| 개발 버킷 | 버킷 정책 `DenyInsecureTransport`, `AllowSyncLambdaWriteSources` | 선택 | [3-7](#3-7-버킷-정책-선택) |
| 개발 버킷 | 수명 주기 규칙 `sync-expire-90d` (접두사 `live_rawdata_to_azuredbx/`) | 선택 | [3-8](#3-8-개발-버킷-90일-보관-규칙-선택) |
| 결제 콘솔 | 비용 할당 태그 `Project`, `Component` 활성화 | 선택 | [3-9](#3-9-비용-확인-설정-선택) |

- 스택을 지운 뒤에는 ②의 버킷 정책(역할 ARN이 사라져 무효가 됨)과 운영 버킷 EventBridge 설정(다른 시스템이 쓰지 않을 때만)을 정리하세요.
- 운영·개발 버킷 자체는 이 프로젝트가 만들거나 지우지 않습니다.
- 테스트용 `tools/test-file-generator.yaml`은 별도 스택이며 위 목록에 포함되지 않습니다.
</details>
