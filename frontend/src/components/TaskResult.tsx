import { useEffect, useId, useState } from "react";
import { completeReport } from "../api";
import type { ChatResult, ReportField, ReportPreview } from "../api";
import { clearProfile, profileKey, profileValues, readProfile, saveProfile } from "../reportProfile";
import "./ReportEditor.css";

type Props = {
  result: ChatResult;
  busy: boolean;
  setBusy: (value: boolean) => void;
  onChange: (result: ChatResult) => void;
};

export default function TaskResult(props: Props) {
  const { result } = props;
  const report = result.report_result;
  if (report) {
    const expires = new Date(report.expires_at);
    return <div className="report-file">
      {expires.getTime() > Date.now()
        ? <a href={report.download_url} download>↓ Word 다운로드 · {report.template_name.replace(/\.(txt|docx|html?)$/i, "")}.docx</a>
        : <span>다운로드 기간이 만료되었습니다.</span>}
      <p>만료 예정일 · {expires.toLocaleString("ko-KR")}</p>
    </div>;
  }
  if (result.status !== "waiting_input" || !result.report_preview) return null;
  return <ReportEditor {...props} initial={result.report_preview} />;
}

function ReportEditor({ result, initial, busy, setBusy, onChange }: Props & { initial: ReportPreview }) {
  const [view, setView] = useState(initial);
  const [profile, setProfile] = useState(readProfile);
  const [prefill] = useState(() => profileValues(initial, profile));
  const [values, setValues] = useState(() =>
    Object.keys(prefill).length ? { ...prefill, ...initial.values } : initial.values);
  const [profileNotice, setProfileNotice] = useState("");
  const [compact, setCompact] = useState(false);
  const [pending, setPending] = useState(values !== initial.values);
  const [error, setError] = useState("");
  const prefix = useId();
  const id = result.request_id;

  useEffect(() => {
    if (values === initial.values) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const reply = await completeReport(id, values, "preview", controller.signal, result.workflow?.pending?.id);
        if (!controller.signal.aborted && reply.report_preview) setView(reply.report_preview);
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "자동 작성에 실패했습니다.");
      } finally {
        if (!controller.signal.aborted) setPending(false);
      }
    }, 220);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [values, id, initial.values, result.workflow?.pending?.id]);

  const fields = new Map(view.fields.map(field => [field.key, field]));
  const displayed = new Map(Object.entries({ ...view.suggestions, ...values }));
  const missing = view.required.filter(key => !displayed.get(key)?.trim());
  const empty = !Object.values(values).some(value => value.trim()) && !view.ai_fields?.some(key => displayed.get(key)?.trim());
  const personal = view.fields.filter(field => profileKey(field));
  const remembered = Object.keys(profile).length > 0;
  const automatic = (key: string) => Object.hasOwn(view.suggestions, key) && !Object.hasOwn(values, key);
  const controlId = (key: string) => prefix + "-" + view.fields.findIndex(field => field.key === key);

  function remember(remove = false) {
    try {
      if (remove) {
        clearProfile();
        setProfile({});
        setProfileNotice("저장 정보를 지웠습니다. 현재 문서의 값은 그대로 유지됩니다.");
      } else {
        const saved = saveProfile(personal, values);
        setProfile(saved);
        setProfileNotice(Object.keys(saved).length ? "저장했습니다. 다음 서식부터 빈칸에 자동으로 입력됩니다." : "저장할 기본 정보를 먼저 입력하세요.");
      }
    } catch (e) {
      setProfileNotice(e instanceof Error && e.name === "Error" ? e.message : "브라우저의 저장소 설정을 확인하세요.");
    }
  }

  function jump(key: string) {
    const input = document.getElementById(controlId(key));
    input?.focus({ preventScroll: true });
    input?.scrollIntoView({ block: "center" });
  }

  async function finish() {
    if (busy || pending) return;
    if (missing.length) return jump(missing[0]);
    if (empty) {
      setError("보고서에 넣을 내용을 한 칸 이상 입력해 주세요.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const reply = await completeReport(id, values, "finalize", undefined, result.workflow?.pending?.id);
      if (reply.report_preview && reply.status === "waiting_input") {
        if (reply.workflow) onChange(reply);
        setView(reply.report_preview);
        setError("남은 필수 항목을 확인해 주세요.");
      } else if (reply.error) setError(reply.error);
      else onChange(reply);
    } catch (e) {
      setError(e instanceof Error ? e.message : "서버 연결을 확인해 주세요.");
    } finally {
      setBusy(false);
    }
  }

  const rendered = new Set<string>();
  function control(field: ReportField, index: number, labelled = false) {
    const { key, label, options, kind } = field;
    const value = displayed.get(key) ?? "";
    if (rendered.has(key)) return <span key={index}>{value || "________"}</span>;
    rendered.add(key);
    const edit = (next: string) => {
      if (profileKey(field)) setProfileNotice("");
      setError("");
      setPending(true);
      setValues(previous => ({ ...previous, [key]: next }));
    };
    const required = view.required.includes(key);
    const props = {
      value, id: controlId(key), disabled: busy,
      step: kind === "number" ? "any" : undefined,
      "aria-label": label, "aria-required": required, "aria-invalid": missing.includes(key),
      onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => edit(e.target.value),
    };
    const placeholder = field.hint || (required ? "필수 입력" : "선택 입력");
    const checked = value.split(", ");
    return <span key={key} className="sheet-field" data-missing={missing.includes(key)} data-labelled={labelled && required}>
      <span className="sheet-label">{!labelled && label}{required && !labelled && <b> *</b>}
        {automatic(key) && <small>{view.ai_fields?.includes(key) ? "AI 초안" : "자동 작성"}</small>}
        {remembered && prefill[key] && prefill[key] === value && <small>기본 정보</small>}
      </span>
      {kind === "checkbox" && options.length ? (
        <span role="group" aria-label={label} className="sheet-checks">
          {options.map((option, i) => <label key={i}>
            <input type="checkbox" id={i === 0 ? props.id : undefined} disabled={busy}
              checked={checked.includes(option)}
              onChange={e => edit(options.filter(o => o === option ? e.target.checked : checked.includes(o)).join(", "))} />
            {option}
          </label>)}
        </span>
      ) : options.length ? (
        <select {...props}>
          <option value="">{required ? "선택해 주세요" : "선택 안 함"}</option>
          {value && !options.includes(value) && <option value={value}>{value}</option>}
          {options.map((option, i) => <option key={i}>{option}</option>)}
        </select>
      ) : kind === "textarea" ? (
        <textarea {...props} rows={3} placeholder={placeholder} maxLength={10000} />
      ) : (
        <input {...props} type={kind === "date" || kind === "number" ? kind : "text"}
          placeholder={placeholder} maxLength={10000} />
      )}
    </span>;
  }

  function content(text: string, left = "") {
    return text.split(/(\{\{[^{}\r\n]+\}\})/g).map((part, i, parts) => {
      const field = i % 2 && fields.get(part.slice(2, -2).trim());
      if (!field) return part;
      const preceding = parts[i - 1].split("\n").at(-1)?.trim() || left;
      const labelled = preceding.replace(/[:：*]\s*$/, "").trim() === field.label;
      return control(field, i, labelled && (left === preceding || !view.required.includes(field.key)));
    });
  }

  return (
    <form className="report-editor" aria-label="보고서 미리보기" onSubmit={e => { e.preventDefault(); void finish(); }}>
      <div className="sheet-bar">
        <div><strong>보고서 미리보기</strong><p>{view.name}</p></div>
        {view.required.length > 0 && <button type="button" aria-pressed={compact} onClick={() => setCompact(!compact)}>
          {compact ? "전체 서식 보기" : "간편 입력"}
        </button>}
      </div>
      {view.ai_notice && <p className="sheet-note" role="status">{view.ai_notice}</p>}
      {personal.length > 0 && <div className="sheet-profile">
        <div>
          <strong>내 기본 정보</strong>
          <p>{personal.map(field => field.label).join(" · ")} 항목을 이 브라우저에만 저장합니다.</p>
          <p role="status">{profileNotice || "예시 정보만 입력하세요. 공용 PC에서는 저장하지 마세요."}</p>
        </div>
        <button type="button" disabled={busy} onClick={() => remember()}>{remembered ? "기본 정보 수정 저장" : "기본 정보 저장"}</button>
        {remembered && <button type="button" disabled={busy} onClick={() => remember(true)}>저장 정보 삭제</button>}
      </div>}
      {missing.length > 0 && <div className="sheet-warning" role="status">
        <strong>필수 입력 {missing.length}개 남음</strong>
        {missing.map(key => <button type="button" key={key} onClick={() => jump(key)}>{fields.get(key)?.label} ↘</button>)}
      </div>}
      {compact ? (
        <div className="sheet-quick">
          {view.fields.filter(f => view.required.includes(f.key) || profileKey(f) || automatic(f.key) || Object.hasOwn(values, f.key))
            .map((field, i) => control(field, i))}
        </div>
      ) : (
        <div className="sheet-page">
          {view.blocks.map((block, i) => block.kind === "table" ? (
            <table key={i}><tbody>{block.rows.map((row, r) => (
              <tr key={r}>{row.map((cell, c) => (
                <td key={c} colSpan={cell.span} rowSpan={cell.height} className={cell.text.includes("{{") ? "" : "sheet-static"}>
                  {content(cell.text, row[c - 1]?.text)}
                </td>
              ))}</tr>
            ))}</tbody></table>
          ) : <div className={"sheet-" + block.kind} key={i}>{content(block.text)}</div>)}
          <div>{view.fields.filter(f => !rendered.has(f.key)).map((field, i) => control(field, i))}</div>
        </div>
      )}
      <div className="sheet-footer">
        {error && <div role="alert">{error}</div>}
        <span aria-live="polite">{pending ? "자동 작성 중…" : missing.length ? "필수 " + (view.required.length - missing.length) + " / " + view.required.length
          : empty ? "한 칸 이상 입력해 주세요" : "작성 완료 가능"}</span>
        <button type="submit" disabled={busy || pending}>{missing.length ? "빈 필수 칸으로 이동" : "Word 보고서 만들기"}</button>
      </div>
    </form>
  );
}
