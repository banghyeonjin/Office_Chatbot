import type { ReportField, ReportPreview } from "./api";

const STORAGE_KEY = "office.report.profile.v1";
const labels = {
  name: ["성명", "이름", "신청자", "작성자", "신청인", "작성자성명", "신청인성명", "신청자성명", "name", "writer"],
  employee: ["사번", "사원번호", "직원번호", "empno", "employeeid"],
  department: ["부서", "부서명", "소속", "소속부서", "소속팀", "팀명", "dept", "department"],
  grade: ["직급", "직위", "grade", "rank"],
  hired: ["입사일", "입사일자", "hiredate"],
  phone: ["연락처", "비상연락처", "전화번호", "휴대전화", "휴대폰", "contact", "phone"],
};
type ProfileKey = keyof typeof labels;
type Profile = Partial<Record<ProfileKey, string>>;
const keys = Object.keys(labels) as ProfileKey[];

export function profileKey(field: ReportField) {
  if (field.key === "signer" || field.kind === "checkbox") return;
  const label = field.label.toLowerCase().replace(/[\s*_-]/g, "");
  return keys.find(key => labels[key].includes(label));
}

export function readProfile(): Profile {
  try {
    const data = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
    const profile: Profile = {};
    for (const key of keys) {
      if (typeof data?.[key] === "string" && data[key].length <= 100) profile[key] = data[key];
    }
    return profile;
  } catch {
    return {};
  }
}

export function profileValues(view: ReportPreview, profile: Profile) {
  const filled: Record<string, string> = {};
  for (const field of view.fields) {
    const key = profileKey(field);
    const value = key && profile[key];
    if (!value || Object.hasOwn(view.values, field.key) || Object.hasOwn(view.suggestions, field.key)) continue;
    if (field.options.length && !field.options.includes(value)) continue;
    if (field.kind === "date" && !/^\d{4}-\d\d-\d\d$/.test(value)) continue;
    filled[field.key] = value;
  }
  return filled;
}

export function saveProfile(fields: ReportField[], values: Record<string, string>) {
  const profile = readProfile();
  for (const field of fields) {
    const key = profileKey(field);
    if (!key || !Object.hasOwn(values, field.key)) continue;
    const value = values[field.key].trim();
    if (value.length > 100) throw new Error("기본 정보는 항목당 100자까지 저장할 수 있습니다.");
    if (value) profile[key] = value;
    else delete profile[key];
  }
  if (Object.keys(profile).length) localStorage.setItem(STORAGE_KEY, JSON.stringify(profile));
  else clearProfile();
  return profile;
}

export function clearProfile() {
  localStorage.removeItem(STORAGE_KEY);
}
