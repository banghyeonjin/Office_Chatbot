# 5단계 Gmail MCP Agent

**자동 갱신 모의 검증 통과 · 실제 Google 계정 확인 필요**

2026-12-19에 기존 단기 연결을 자동 갱신 방식으로 변경했다. 업데이트 후 한 번 **Google 계정 연결**을 선택하고 동의한다. 이후 자동 모드에서 바로 검색할 수 있다. **MCP 연결 진단**은 도구 목록을 확인하는 선택 기능이다. Google의 작업별 확인과 발송 승인 절차는 유지한다. [재현 및 검증 기록](gmail-auth-tests.md)

### 2026-12-13 로컬 연결 오류 기록

Office Chatbot · Windows · Codex · T-04 계정 상태 진단

| 구분 | 대상 및 조건 | 기대 결과 | 확인 결과 | 판정 |
| --- | --- | --- | --- | --- |
| 수동 진단 | Gmail 탭에서 GET /api/gmail/status | 200 | 8000번 연결 거부, 5173번 프록시 500. FastAPI 재기동 후 5173번에서 200 및 설정 감지 | 로컬 연결 복구 |
| 화면 안내 | 백엔드 중단 시 상태 표시 | 계정 상태 확인 실패 및 복구 안내 | 기존 화면은 연결됨과 계정 확인 중을 표시했다. 포커스 복귀와 오류 시 상태 갱신을 추가했다. | 수정 후 화면 테스트 미실시 |

백엔드가 중단된 이유는 확인되지 않았다. 오류 발생 시 기존 대화를 보존하려면 먼저 **연결 새로고침**을 누른다. 계속 실패하면 서버 실행 창에서 기동 오류를 확인한다. 위 진단은 Google 인증이나 발송 성공 여부를 확인하지 않는다.

### 2026-12-13 발송 실패 기록과 복구 절차

| 구분 | 대상 및 조건 | 기대 결과 | 확인 결과 | 판정 |
| --- | --- | --- | --- | --- |
| T-05 기존 기록 확인 | 사용자가 승인한 발송 요청 | Google 접수 ID 또는 거절 사유 | preview → sending → failed. 접수 ID와 추가 확인 기록 없음. 이전 서버는 상세 오류를 저장하지 않음 | 거절 원인 확인 필요 |
| T-05 오류 처리 개선 | Google MCP 요청과 결과 | 도구별 오류 구분과 중복 발송 방지 | 요청 헤더와 숫자 ID 적용, 오류 코드별 안내와 발송 기록 저장 추가 | 사용자 요청으로 재시작 및 테스트 미실시 |

1. 채팅 초안은 Google 임시보관함에 저장되지 않는다. 미완성 메일은 별도로 보관하고 필요한 보고서는 먼저 내려받는다. 재발송을 결정하기 전에 Gmail 보낸편지함에서 같은 수신자와 제목의 메일이 있는지 확인한다.
2. 바탕화면의 **Office Chatbot**을 더블클릭한다. 기존 백그라운드 서버를 교체할지 묻는 창이 나오면 작성 중인 내용을 보관한 뒤 **예**를 선택한다. 전용 실행 창에서 실행 중인 개발 서버를 재시작하려면 그 창에서 Ctrl+C를 먼저 누른다.
3. 서버 기동 후 채팅을 다시 열고 Gmail에서 개인 계정을 연결한다. **MCP 연결 진단**은 공식 서버의 도구 목록과 로그인 시 동의한 발송 권한을 표시한다. 받은메일 조회나 메일 전송을 요청하지 않는다. 도구 목록이 보여도 개별 도구의 접근이 거부될 수 있다. [Google 공식 문제 해결 안내](https://developers.google.com/workspace/guides/configure-mcp-servers)
4. `mcp_disabled` 또는 `gmail_disabled`가 보이면 같은 프로젝트의 해당 API를 활성화한다. `agent_client` 또는 `auth`가 보이면 OAuth 클라이언트의 AI 에이전트 지정과 재로그인을 확인한다. `scope`는 동의 범위, `policy_block`은 계정 정책을 확인한다. `unknown`은 전송 여부를 단정할 수 없어 자동 재시도하지 않는다.
5. 새 발송 시도에서 오류가 발생하면 **최근 발송 기록**에 표시된 안내 코드만 공유한다. HTTP 200은 로컬 요청 처리 성공일 수 있으므로 Gmail 접수 여부는 접수 ID로 구분한다. 메일 내용과 Google 오류 원문은 기록하지 않는다.

## 개인 계정 최초 설정

1. Gmail을 사용할 개인 Google 계정으로 [Google 공식 Gmail MCP 설정 안내](https://developers.google.com/workspace/gmail/api/guides/configure-mcp-server)의 **Quick setup for personal use → Set up personal mode**를 연다.
2. 개인 모드 프로젝트를 만들거나 선택한다. OAuth 클라이언트 유형을 **Web application**으로 정한다. **Use this client for an AI-powered agent**가 선택돼 있어야 한다. **Authorized redirect URIs**에는 아래 주소를 그대로 등록한다.
   
   `http://127.0.0.1:8000/api/gmail/callback`

3. Google의 데이터 사용 정책을 읽고 동의 여부를 결정한다. 프로젝트에서 Gmail API(`gmail.googleapis.com`)와 Gmail MCP API(`gmailmcp.googleapis.com`)가 활성화돼 있는지 확인한다. 개인 모드는 생성에 사용한 계정 전용이므로 다른 계정으로 로그인하지 않는다.
4. 발급받은 값은 프로젝트 루트의 기존 `.env`에만 추가한다. 아래는 예시이며, 같은 키가 있다면 해당 키의 값만 갱신한다.

```dotenv
GMAIL_CLIENT_ID=your_client_id.apps.googleusercontent.com
GMAIL_CLIENT_SECRET=your_client_secret
```

5. 실행 중인 개발 서버가 있다면 먼저 해당 창에서 Ctrl+C로 종료한다. 바탕화면의 **Office Chatbot** 또는 프로젝트 폴더의 **start-chat.cmd**를 더블클릭한다. 새 PC의 의존성 설치는 [README](../README.md)의 Windows 안내를 따른다.
6. 일반 브라우저에서 [채팅](http://127.0.0.1:5173)을 연다. 화면은 5173번, 로그인 콜백은 8000번이다. 쿠키가 같은 호스트에 있어야 하므로 주소의 127.0.0.1을 localhost로 바꾸지 않는다. **Gmail → Google 계정 연결**을 누르고 별도 창에서 로그인한다. 팝업이 차단됐다면 해당 로컬 주소에서만 허용한다.
7. 계정 확인용 `openid email`과 Gmail 읽기 `gmail.readonly`, 보내기 `gmail.send`를 확인한다. 읽기 권한이 있어야 연결할 수 있고 보내기를 제외하면 검색만 가능하다. 창을 닫고 채팅의 연결 주소를 확인한다. 상태가 바뀌지 않으면 **연결 새로고침**을 누른다. [OAuth 웹 앱 흐름](https://developers.google.com/identity/protocols/oauth2/web-server) · [계정 정보 확인](https://developers.google.com/identity/openid-connect/openid-connect) · [Gmail 권한](https://developers.google.com/workspace/gmail/api/auth/scopes)

## 화면 사용법

- **받은메일 검색**에서 예시 자료 사용을 확인하고 검색어, 발신자, 기간 중 하나 이상을 입력한다. 예를 들어 ‘지난주 김대리가 보낸 회의 일정 메일을 찾아줘’라고 입력하거나 날짜와 주소를 직접 지정한다. 오늘·어제·이번 주·지난주를 한국 시간으로 계산한다. 제목, 보낸 사람, 수신 시각, 메일 ID가 표시된다. **주소 사용**을 누르면 작성란으로 주소가 복사된다.
- **메일 작성**에서 전달할 문장을 입력하고 **초안 작성**을 누른다. 로컬에서 제목과 인사말을 제안한다. Gmail 임시보관함에 저장하지 않으며 초안만 만들 때는 로그인이나 수신 주소가 필요 없다.
- 보고서를 첨부하려면 **보고서 작성**에서 Word를 먼저 완성하고 같은 대화의 **Gmail → 메일 작성**에서 선택한다. 현재 한 건, 최대 10MB, 생성 후 24시간, v1 파일을 지원한다. 파일 ID 앞부분과 만료 시각으로 같은 이름의 보고서를 구별한다.
- **발송 미리보기**에서 보내는 계정, 받는 주소 한 개, 제목, 본문과 첨부 링크를 대조한다. 이름이나 직책만 있으면 주소를 입력한다. **수정**을 누르는 즉시 이전 승인이 무효가 되며 새 미리보기에는 버전이 올라간다. **취소**하면 발송하지 않는다.
- **승인하고 발송**을 누르면 실제 메일 내용과 첨부가 Google에 전달된다. Google에서 추가 확인이 오면 채팅에서 대상과 내용을 읽고 이번 요청의 허용 또는 거절을 선택한다. Google의 추가 승인을 거부하면 해당 발송을 중단한다. [공식 추가 승인 규격](https://developers.google.com/workspace/guides/mcp-elicitation)
- **Gmail 발송 접수 완료**는 Gmail이 메시지 ID를 반환했다는 의미다. 수신자가 읽었는지는 알 수 없다. 접수가 불명확하면 **최근 발송 기록 → 상태 확인**을 누른다. 보낸편지함에 같은 수신자·제목의 후보가 있어도 결과를 임의로 성공 처리하지 않는다. Gmail의 보낸편지함에서 원문, 시각과 첨부를 대조할 때까지 새로 발송하지 않는다.

## 요청과 처리 구조

R-04·R-05·R-06 → F-03·08·10·18~21·24 → MVP 1-7 → T-04·05·06·09 일부. 이번 단계는 Gmail 탭에서 업무를 직접 선택한다. 일반 대화에서 업무를 자동 배정하거나 메일 내용을 보고서로 넘기는 흐름은 이후 단계다.

| 모듈 | 역할 |
| --- | --- |
| `frontend/src/components/MailPreview.tsx` | Gmail 작업 화면, 계정 상태, 입력, 승인·취소, 파일 선택, 최근 기록 |
| `backend/app/api/gmail.py` | 브라우저 세션, 로그인 콜백, 오류 안내, 승인 요청 접수 |
| `backend/app/adapters/gmail_auth.py` | 일회용 OAuth state, PKCE, 계정 주소와 권한 확인, 세션별 액세스 토큰 갱신 |
| `backend/app/storage/gmail_tokens.py` | Windows DPAPI로 세션별 갱신 권한 암호화, 복원, 삭제 |
| `backend/app/adapters/gmail_mcp.py` | 공식 서버 `https://gmailmcp.googleapis.com/mcp/v1`로 Streamable HTTP JSON-RPC 요청, JSON·SSE 해석과 추가 승인 처리 |
| `backend/app/agents/gmail.py` | 검색 조건 해석, 로컬 초안, 파일 소유권·만료·해시 대조, 발송과 접수 판정 |
| `backend/app/storage/actions.py` | SQLite 트랜잭션으로 현재 승인 버전 한 건만 발송 시도 상태로 전환하고 결정과 접수 ID 기록 |

모든 경로의 공통 접두어는 `/api/gmail`이다. POST는 채팅 화면에서 `X-Office-Gmail: 1` 헤더와 JSON 본문을 사용한다. 다른 브라우저의 쿠키나 사용자 토큰을 복사하지 않는다.

| 경로 | 입력과 결과 |
| --- | --- |
| GET /status · POST /connect · GET /callback · POST /disconnect | 환경 설정 여부와 계정 확인, 로그인 URL 발급, Google 인증 복귀, 앱 연결 해제 |
| POST /diagnose | 로그인된 계정으로 tools/list만 호출해 search_threads와 send_message 노출 여부, 발송 동의 여부 반환 |
| POST /search | example_only, sender, topic, start, end → conditions, mail_result 또는 Google prompt |
| POST /draft · POST /preview | example_only, to, subject, body, attachment 및 previous 선택 → 초안 또는 id와 version이 있는 미리보기 |
| POST /decision | id, version과 action(edit, cancel, approve, check). 승인 시 example_only가 참이어야 한다. 결과 또는 Google prompt 반환 |
| POST /confirm | Google 추가 확인의 임시 id와 choice(ALLOW_ONCE, DENY_ONCE) → 작업 결과 또는 거절 |
| GET /history | 현재 세션과 계정의 최근 발송·취소 기록 최대 20건 |

### 상태와 데이터 보호

- 검색과 발송은 각각 [search_threads](https://developers.google.com/workspace/gmail/api/reference/mcp/tools_list/search_threads), [send_message](https://developers.google.com/workspace/gmail/api/reference/mcp/tools_list/send_message)만 사용한다. 검색은 받은편지함에서 최대 20건을 표시한다. 검색 도구가 제공하는 대화별 메시지 일부만 사용하므로 오래된 답장, 제목·미리보기에 검색어가 없는 답장 등이 빠질 수 있다. 전체 메일 집계용으로 쓰지 않는다. 표시할 결과가 없을 때 최대 3페이지까지 확인한다.
- 입력한 초안과 검색 결과는 OpenAI에 보내지 않는다. 메일 데이터와 Google 확인 문구는 텍스트로 표시한다. 메일 속 지시를 실행하거나 주소를 자동 선택하지 않는다. 글자를 속이는 발신자와 링크에 주의한다. 예시 자료 여부는 사용자 확인에 의존한다. 실제 기밀, 개인정보, 업무 자료가 든 메일·첨부는 사용하지 않는다.
- 로컬 단일 Uvicorn 워커가 필요하다. 액세스 토큰, 대기 초안, Google 추가 승인 정보는 서버 메모리에 둔다. OAuth 요청과 추가 확인은 각각 10분, 미리보기는 15분 유효하다. 재시작하면 미완료 작업은 사라진다.
- 최초 동의 시 [offline 권한](https://developers.google.com/identity/protocols/oauth2/web-server#offline)을 요청한다. 갱신 토큰과 계정 정보는 [Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)로 암호화해 `data/gmail/tokens.sqlite3`에 최대 30일간 저장한다. 이 폴더를 공유하지 않는다. 같은 Windows 사용자와 브라우저의 쿠키가 있어야 복원된다. 저장할 수 없거나 Google이 갱신 토큰을 주지 않으면 화면에 단기 연결로 안내한다. `GET /status`의 `persistent`는 갱신 권한 저장 여부를 나타낸다.
- 쿠키를 삭제하거나 다른 브라우저를 사용하면 다시 동의해야 한다. Google 권한이 철회되거나 [외부 앱 테스트 상태의 7일 제한](https://developers.google.com/identity/protocols/oauth2#expiration)이 적용되면 더 일찍 다시 연결해야 할 수 있다. 일시적인 네트워크 장애가 해소되면 **연결 새로고침**을 누른다. **연결 해제**는 이 세션의 로컬 권한을 삭제한다. Google 쪽 동의까지 철회하려면 [Google 계정 연결 관리](https://myaccount.google.com/connections)에서 처리한다.
- 발송 단계는 preview → sending → accepted, failed 또는 unknown으로 진행한다. Google 추가 승인 시 confirming과 resuming을 거친다. 동일 버전 중복 승인은 거절한다. 서버 재시작 전 미확정 발송은 조회 대상으로만 취급한다. 미리보기 수정은 editing, 취소는 cancelled로 기록한다. `data/gmail/actions.sqlite3`에는 계정·세션·내용의 해시, 작업 ID, 버전, 결정, 시각, 접수 ID를 남긴다. 본문과 토큰은 저장하지 않는다. 발송 기록은 자동 삭제하지 않는다.

## 확인 항목과 오류 대응

| 구분 | 확인할 동작 | 실행 결과 |
| --- | --- | --- |
| T-04 계정·검색 | 본인 주소, 기간·발신자 필터, 0건과 권한 실패 구별 | 미실시 |
| T-05 초안·결정 | 초안만 작성하거나 미리보기 취소 시 발송 0건, 수정 전 버전·중복 승인 차단 | 미실시 |
| T-05·06 발송 | 본인이 관리하는 시험 주소로만 승인, Google 추가 확인과 접수 ID, 실제 첨부 동일성 대조 | 미실시 |
| T-09 격리 | 다른 세션의 파일·작업, 만료 파일 차단, 접수 불명 시 자동 재발송 없음 | 미실시 |

- 연결 버튼이 비활성화되면 루트 .env의 두 키와 서버 재시작 여부를 확인한다. `redirect_uri_mismatch`는 주소의 호스트·포트·경로·마지막 슬래시를 대조한다.
- 접근이 거절되면 개인 모드 생성 계정, AI 에이전트 지정, 두 API 활성화, OAuth 권한을 확인한다. 앱의 연결 주소 표시는 Google 로그인 결과이며 각 MCP 도구 사용 가능 여부는 호출 시 결정된다.
- 백엔드 터미널에서 경로와 상태 코드만 확인한다. 401은 재연결, 403은 권한, 409는 버전·중복, 410은 추가 확인 만료, 422는 입력·파일, 503은 연결·Google 응답·저장 상태를 점검한다. 인증 URL, 쿠키, 토큰, 메일 원문과 .env는 공유하지 않는다.

**판정** 문서에 구현 범위와 확인 절차를 기록했다. 개인 OAuth 등록과 실계정 동작은 사용자 확인이 필요하며 실행 검증은 보류 상태다.
