import { useEffect, useRef, useState } from "react";
import { reportTemplates } from "../api";
import type { ReportTemplate } from "../api";

type Props = {
  busy: boolean;
  setBusy: (value: boolean) => void;
  choose: (name: string) => void;
};

export default function TaskInput({ busy, setBusy, choose }: Props) {
  const picker = useRef<HTMLInputElement>(null);
  const [templates, setTemplates] = useState<ReportTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<string[]>([]);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let active = true;
    reportTemplates().then(data => {
      if (active) setTemplates(data.templates);
    }).catch(error => {
      if (active) setErrors([error.message]);
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  async function upload(files: File[]) {
    if (!files.length || busy) return;
    setErrors([]);
    setNotice("");
    if (files.length > 20) {
      setErrors(["한 번에 20개까지 등록할 수 있습니다."]);
      return;
    }
    setBusy(true);
    setLoading(true);
    try {
      const data = await reportTemplates(files);
      setTemplates(data.templates);
      setErrors(data.errors);
      setNotice(`${files.length}개 선택 · ${files.length - data.errors.length}개 등록 확인`);
    } catch (error) {
      setErrors([error instanceof Error ? error.message : "등록에 실패했습니다."]);
    } finally {
      setBusy(false);
      setLoading(false);
    }
  }

  return (
    <section className="template-box" aria-label="보고서 템플릿">
      <div className="template-controls">
        <input type="file" ref={picker} multiple hidden accept=".docx,.txt,.html,.htm" aria-label="템플릿 파일 선택"
          onChange={event => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            void upload(files);
          }} />
        <button type="button" disabled={busy || loading} onClick={() => picker.current?.click()}>
          ＋ 템플릿 등록
        </button>
        <select aria-label="등록한 템플릿" value="" disabled={busy || !templates.length}
          onChange={event => choose(event.target.value)}>
          <option value="" disabled>{loading ? "확인 중…" : `등록한 템플릿 (${templates.length})`}</option>
          {templates.map(t => <option key={t.id} value={t.name}>{t.name} · {t.fields.length}개 항목</option>)}
        </select>
      </div>
      <p>DOCX · UTF-8 TXT · HTML(.html, .htm) · 파일당 10MB · 최대 20개 동시 선택</p>
      {notice && <p role="status">{notice}</p>}
      {errors.length > 0 && <div role="alert">{errors.map((e, i) => <p key={i}>{e}</p>)}</div>}
    </section>
  );
}
