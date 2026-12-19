# 4단계 보고서 작성 Agent

## API 계약

| 메서드와 경로 | 입력 | 성공 응답 |
| --- | --- | --- |
| POST /api/report-templates | multipart/form-data의 files에 DOCX, UTF-8 TXT, HTML(.html 또는 .htm, UTF-8) 여러 개 | 200, templates와 파일별 errors |
| GET /api/report-templates | 현재 브라우저 쿠키 | 200, 등록한 서식의 이름·ID·입력 항목 |
| POST /api/requests | text, example_only=true, mode=report, preview=true, 선택값 ai_draft | 202, request_id와 processing |
| GET /api/requests/{request_id} | 같은 세션의 요청 ID | 200, waiting_input과 report_preview·missing_fields 또는 completed와 report_result 또는 failed와 error |
| POST /api/requests/{request_id}/responses | action과 values 객체에 서식 항목별 문자열 | 200, 미리보기 갱신 또는 같은 요청 ID로 작성 완료 |
| GET /api/requests/{request_id}/artifacts/{file_id} | 요청 ID, 파일 ID, 같은 세션 | 200, 편집 가능한 DOCX |

[Swagger](http://127.0.0.1:8000/docs)에서 사용자가 등록한 파일의 확장자를 뺀 이름으로 요청한다. 아래 이름은 입력 예시이며 기본 제공하는 서식은 없다.

```json
{"text":"주간업무 보고서 초안 써줘\n가상 프로젝트 일정 검토 완료. 다음 주 시연 예정","mode":"report","example_only":true,"preview":true,"ai_draft":true}
```

미등록 응답의 주요 필드

```json
{"status":"completed","answer":"아직 관련 보고서가 준비되지 않았습니다","report_result":null}
```

대기 중인 요청에 보낼 입력 예시

```json
{"action":"preview","values":{"작성자":"예시 직원","이번 주 업무":"가상 프로젝트 일정 검토"}}
```

## 역할과 처리 순서

R-03·R-06 → F-01·02·05·07·09·16·17 → MVP 1-6 → T-03·T-09 일부. 직원이 등록한 서식에 사용자 입력과 서식에서 근거를 확인한 자동 작성값을 반영한다.

### 초안과 기본 정보

- `ai_draft`는 기존 API에서 생략하면 false다. **자동**과 **보고서 작성** 화면은 기본으로 true를 보낸다. 서식이 확정되면 `backend/app/agents/report_writer.py`가 최초 한 번만 서술형 빈칸을 골라 OpenAI에 요청한다. 입력은 서식명, 항목 번호와 이름, 요청문 앞 6,000자, 선택한 작성 자료 앞 12,000자다. 이메일 주소와 일부 인적사항 표기를 제거한다. 검색된 Gmail·규정 원문, 브라우저 프로필, 원본 서식 파일은 이 호출에 넣지 않는다. 가상 자료만 사용한다.
- 구조화된 응답에서 허용한 번호와 문장만 검증해 반영한다. `report_preview.suggestions` 중 `ai_fields`에 든 키가 AI 제안이다. 설정 누락, 응답 형식 오류, 45초 시간 초과 등은 `ai_notice`에 표시하고 로컬 입력을 유지한다. 사용자가 직접 지정하거나 지운 값이 우선한다. 모델은 결재·동의·계좌·금액을 입력하거나 발송하지 않는다.
- `frontend/src/reportProfile.ts`에서 사용자가 저장한 6종 기본 정보를 같은 출처의 localStorage에 보관한다. 다음 미리보기에서 항목명과 선택지를 대조해 빈칸에 넣고 로컬 서버에 재계산을 요청한다. 공용 기기에는 저장하지 않는다. 저장 정보 삭제는 이후 자동 입력을 중단한다.
- HG 서식은 예시 문서번호와 입사일·작성일 기준 근속 기간을 제안한다. HG-HR-01은 시작일과 종료일이 같고 사용 단위가 확실할 때 연차 1일, 반차 0.5일, 반반차 0.25일을 적용한다. 잔여 연차는 추정하지 않는다.

### 채팅 편집

- `preview=true`이면 입력이 모두 있어도 서식을 먼저 표시한다. `report_preview`는 본문과 표 순서(blocks), 항목명·종류·선택지(fields), 사용자 입력(values), 자동 제안(suggestions), 현재 필수 키(required)를 담는다. DOCX 머리글 등 본문에서 찾지 못한 항목은 아래에 표시한다. Word의 실제 인쇄 배치와 글꼴은 다를 수 있다.
- `action=preview`는 입력 전체를 기준으로 다시 계산한다. 편집 중인 값을 저장하거나 Word를 만들지 않는다. `action=finalize`는 같은 values를 보내며 서버가 필수 칸과 입력값 또는 AI 제안이 한 건 이상 있는지 확인한다. 빠진 필수 칸은 waiting_input으로 반환한다. 미지정 선택 항목은 공란으로 출력한다. AI 초안을 요청하면 항상 미리보기를 거친다. ai_draft와 preview를 모두 생략하면 기존 순차 입력, action을 생략하면 update가 적용된다.
- `backend/app/agents/report_preview.py`가 HTML 필수 속성, 이름 앞뒤 별표와 HG-BN-01의 기본 4개 항목 및 출산 순위를 확인한다. 한국 시간의 작성일, 제목, 성명에서 가져온 신청인, 입력한 업무 항목의 첫 줄을 모은 요약과 번호를 붙인 본문을 제안한다. HG-BN-01은 요청 ID 기반 예시 번호, 서식의 60일 조건과 구분별 명시 금액을 적용한다. 직접 지운 값도 사용자 수정으로 유지한다. 자동 계산 기준은 [사용 절차](../README.md#4단계-보고서-작성)를 참고한다.

| 단계 | 입력 | 처리 | 출력 |
| --- | --- | --- | --- |
| 등록 | 파일 1~20개 | FastAPI가 파일별로 검증한다. python-docx로 표시 또는 빈칸을 읽는다. | 원본과 항목명, 등록 실패 이유 |
| 선택 | 보고서 이름과 현재 브라우저 범위 | 파일명 → 확장자 제외 이름 → 공백·하이픈·밑줄·서식 접미어를 정리한 이름 순으로 비교한다. | 유일한 서식 또는 미등록 안내 |
| 대조 | 서식과 사용자가 쓴 항목 | 필수 항목 중 누락된 항목만 묻는다. | 대기 중인 동일 요청 또는 작성 진행 |
| 작성 | 원본 사본과 확인된 값 | 문단·표·머리글·바닥글의 표시를 채운다. TXT는 줄 단위로, HTML은 제목·문단·목록·표 단위로 Word에 옮긴다. | SQLite에 저장한 DOCX와 report_result |
| 제공 | 세션·요청·파일 ID | 소유 범위와 시각을 검사하고 파일명에 [예시]를 붙인다. | 다운로드 또는 404 |

```text
서식 등록 → 이름 대조 → 필수값 확인 → 사본 작성 → 저장 → 다운로드
             ├ 미등록·모호 → 지정 문구로 종료
             └ 누락 → 입력 대기 → 동일 요청의 필수값 재확인
```

## 검증·예외와 종료

- `backend/app/agents/html_template.py`는 lxml로 HTML을 로컬에서 읽고 본문만 Word 요소로 변환한다. HTML의 `{{항목명}}`과 input·textarea·select의 이름을 입력값으로 연결한다. 입력은 일반 텍스트로 넣는다. CSS·이미지·스크립트·외부 리소스는 적용하지 않는다. 중첩 표와 잘못된 셀 병합은 파일별 오류로 안내한다.

- 파일당 10MB, DOCX 압축 해제 합계 50MB, 입력 항목 최대 100개다. 확장자와 실제 문서를 확인한다. 암호화·외부 연결·매크로·지원하지 않는 삽입 개체가 있는 서식, 항목을 인식하지 못하는 서식은 거절한다. 같은 이름의 다른 내용은 덮어쓰지 않는다.
- 업로드 파일 누락은 422, 20개 초과는 413이다. 파일별 문제는 200 응답의 errors에 담아 나머지 파일을 등록한다. 예시 확인 누락은 400, 요청하지 않은 항목은 422, 이미 완료한 요청의 추가 입력은 409다.
- 응답의 report_result에는 template_id, template_name, file_id, version, download_url, created_at, expires_at이 있다. 단독 신규 결과의 버전은 1이다. 미등록·작성 실패 시 다운로드 링크가 없다. 보고서 탭에서 파일을 선택하는 방식이 가장 정확하다.
- 상태는 ChatTurn의 draft, ChatResult의 status·missing_fields·report_result에 기록한다. 입력 대기는 서버 메모리에만 유지된다. 작성은 한 번 시도하며 실패 시 failed와 안내로 종료한다. 요청 ID당 저장 결과는 최대 한 건이다. 24시간 이후 조회를 차단하고 실행 중 1분 간격으로 만료 파일을 정리한다. 서버가 꺼져 있었다면 재시작 시 정리한다.
- LangGraph 연결 시 서식 선택·입력 대기·작성 노드에 이 상태를 전달한다. 자동 배정, 이전 RAG·메일 결과 연결, 발송과 재시도는 이후 단계다. 이 단계에는 외부 발송이 없어 별도 completed_actions를 사용하지 않는다.

## 관련 코드와 판정

라우터는 `backend/app/api/reports.py`와 `chat.py`, 데이터 계약은 `schemas.py`, 서식 처리는 `backend/app/agents/report.py`, 저장은 `backend/app/storage/artifacts.py`가 맡는다. React의 Chat, TaskInput, TaskResult가 사용자 입력과 결과를 표시한다.

**문서 검토 통과.** 등록, 미등록, 미리보기, 입력 대기, 완료와 실패 경로를 정의했다. [실행 검증](report-tests.md)은 따로 기록했다. 서식별 필수 항목은 서식 담당자가 확인한다.
