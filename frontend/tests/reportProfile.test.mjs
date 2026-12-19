import { test } from "node:test";
import assert from "node:assert/strict";
import { clearProfile, profileValues, readProfile, saveProfile } from "../src/reportProfile.ts";

const data = new Map();
Object.defineProperty(globalThis, "localStorage", { value: {
  getItem: key => data.get(key) ?? null,
  setItem: (key, value) => data.set(key, value),
  removeItem: key => data.delete(key),
} });
const field = (key, label, options = []) => ({ key, label, options, kind: "text" });
const fields = [field("name", "성명"), field("dept", "소속"), field("emp_no", "사번"),
  field("grade", "직급"), field("target_name", "대상자 성명"), field("account", "계좌번호"),
  field("signer", "신청인"), field("body", "본문")];

test("서식 간 기본 정보 재사용, 이번 요청 우선, 대상자·계좌·서명 제외", () => {
  saveProfile(fields, { name: "예시직원", dept: "자료팀", emp_no: "0007", grade: "G2",
    target_name: "다른사람", account: "private", signer: "서명", body: "본문" });
  const saved = readProfile();
  assert.deepEqual(saved, { name: "예시직원", department: "자료팀", employee: "0007", grade: "G2" });
  const view = { fields: [field("작성자*", "작성자"), field("부서", "부서"), field("사원번호", "사원번호"),
    field("등급", "직급", ["G1", "G3"])], values: { 부서: "별도팀" }, suggestions: {} };
  assert.deepEqual(profileValues(view, saved), { "작성자*": "예시직원", 사원번호: "0007" });
  assert.deepEqual(profileValues({ fields, values: { name: "" }, suggestions: {} }, saved),
    { dept: "자료팀", emp_no: "0007", grade: "G2" });
  saveProfile(fields, { grade: "G3", dept: "" });
  assert.deepEqual(readProfile(), { name: "예시직원", employee: "0007", grade: "G3" });
  clearProfile();
  assert.deepEqual(readProfile(), {});
});
