# 지출결의 API 계약

기본 경로 /api/expense. 첫 GET /workspace에서 1인 실습 쿠키 발급, 이 조회와 변경 요청에는 X-Office-Expense 헤더 값 1 필수. 철자와 필수값은 /docs의 스키마 참조. 성공은 200, 필수·입력 오류 422, 확인·역할 오류 403, 미소유 404, 상태·버전 충돌 409, 저장소 장애 503. 외부 메일의 부분 실패는 상신 결과와 함께 반환한다.

| Method | 경로 | 필수 입력 | 응답 |
|---|---|---|---|
| GET | /workspace | year 정수 기본 2027 | 계정, 현재 예산·합계·이력, 문서, 역할 |
| POST | /plans | year, csv 또는 rows, 확정 시 token | 행별 차이·오류·합계 또는 새 계획 |
| POST | /role | role 문자열 | 선택된 실습 역할 |
| POST | /polish | text 문자열 | 사실 추가 없이 정리한 문장 제안 |
| GET | /documents/{id} | 문서 버전별 ID | 해당 문서, 재검증 결과, 차단 이유 |
| POST | /drafts | fields, 새 문서 키 또는 기존 id·revision | 문서와 수정 차수 |
| POST | /submission-check | year, code, amount(원 단위 정수 문자열) | 작성 화면의 상신 버튼에서 조회한 최신 예산·잔여액·초과액·전결 판정. 문서 저장·예약·발송 없음 |
| POST | /documents/{id}/files | multipart file 1개, revision | 문서와 검증한 연결 |
| DELETE | /documents/{id}/files/{file_id} | revision | 갱신한 초안 |
| GET | /documents/{id}/files/{file_id} | 해당 버전·참조 | 파일 원본 |
| POST | /documents/{id}/preview | revision | 검토 ID, 판정, 메일과 PDF 참조 |
| GET | /documents/{id}/pdf | 검토 ID | application/pdf |
| POST | /documents/{id}/submit | 검토 ID, 확인·초과 동의 | 예약된 문서와 발송 상태 |
| POST | /documents/{id}/action | 현재 단계·수정 차수·행위, 반려 사유 | 검토·승인·반려·취소·개정 결과 |
| POST | /documents/{id}/notice | 현재 차수·확인 동작 | 발송 상태·추가 승인 요청 또는 접수 근거 |

Swagger 확인용 입력은 GET /workspace?year=2027. 최초 합계 문자열 20000000과 10개 계정이 기대값이다. POST /role은 {"role":"담당자"}를 입력하면 같은 값을 반환한다. 증빙은 PDF/JPEG/PNG만 받으며 빈 파일·해석 실패 422, 형식 오류 415, 5 MiB 또는 합계 20 MiB 초과 413. 버전별 원본 보관, 외부 전송은 확인된 지출결의 PDF만 허용한다. 실제 발송 경로는 Swagger 수동 검증에서 제외한다.
