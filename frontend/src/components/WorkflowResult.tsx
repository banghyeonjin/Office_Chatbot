import { useImperativeHandle, useState } from "react";
import type { Ref } from "react";
import { readReply, respondWorkflow } from "../api";
import type { ChatResult, Workflow } from "../api";
import { GoogleQuestion } from "./MailPreview";
import "./WorkflowResult.css";

const labels: Record<string, string> = {
  queued: "예정", processing: "진행 중", waiting_input: "입력 대기", waiting_approval: "승인 대기",
  completed: "완료", cancelled: "취소", failed: "중단", blocked: "미실행",
};

export function Steps({ flow }: { flow: Workflow }) {
  const search = flow.search;
  return <>
    <ol className="workflow-steps" aria-label="작업 순서">
      {flow.tasks.map((task, i) => <li key={task.id} data-state={task.status}>
        {i + 1}. {task.label} · {labels[task.status]}
      </li>)}
    </ol>
    {search && <details className="workflow-search" open={flow.tasks.length === 1}>
      <summary>받은메일 {search.mail_result.items.length}건
        {(search.mail_result.more || search.mail_result.omitted.length > 0) && " · 일부 결과만 표시"}
      </summary>
      <small>{[search.conditions.sender, search.conditions.topic, search.conditions.start, search.conditions.end].filter(Boolean).join(" · ")}</small>
      {search.mail_result.items.map(item => <div key={item.id}>
        <strong>{item.subject}</strong>
        <small>{item.sender} · {new Date(item.received_ms).toLocaleString("ko-KR", { timeZone: "Asia/Seoul" })}</small>
      </div>)}
    </details>}
  </>;
}

export type MailEditor = { revise: (instruction: string) => Promise<boolean> };

type Props = {
  editor?: Ref<MailEditor>;
  result: ChatResult;
  busy: boolean;
  setBusy: (value: boolean) => void;
  onChange: (result: ChatResult) => void;
  connect: () => void;
};

export default function WorkflowResult({ result, busy, setBusy, onChange, connect, editor }: Props) {
  const { pending, letter } = result.workflow!;
  const [error, setError] = useState("");
  const [checked, setChecked] = useState(false);
  const [to, setTo] = useState(letter?.to ?? "");
  const [subject, setSubject] = useState(letter?.subject ?? "");
  const [body, setBody] = useState(letter?.body ?? "");
  useImperativeHandle(editor, () => ({
    revise: instruction => respond("revise", { to, subject, body, instruction }),
  }));
  if (!pending && !letter) return null;

  async function respond(action: string, fields: object = {}) {
    if (busy || !pending) return false;
    setBusy(true);
    setError("");
    try {
      const updated = await respondWorkflow(result.request_id, pending.id, action, {
        ...fields, example_only: action === "approve" ? checked : true,
      });
      onChange(updated);
      return true;
    } catch (e) {
      const current = await readReply(result.request_id).catch(() => null);
      if (current && current.status !== "processing" && current.workflow?.pending?.id !== pending.id) {
        onChange(current);
      } else {
        setError(e instanceof Error && e.name === "Error" ? e.message :
          "응답을 확인하지 못했습니다. 재발송 전에 Gmail 발송 기록을 확인하세요.");
      }
      return false;
    } finally {
      setBusy(false);
    }
  }

  return <fieldset className="workflow-action" disabled={busy}>
    {pending?.kind === "template" && pending.choices?.map(template =>
      <button key={template} type="button" onClick={() => respond("select", { template })}>{template}</button>)}
    {pending?.kind === "connect" && <>
      <button type="button" onClick={connect}>Gmail 열기</button>
      <button className="primary" type="button" onClick={() => respond("continue")}>연결 후 계속</button>
    </>}
    {pending?.kind === "mail" ? <>
      <label>받는 사람 {pending.draft_only && "(선택)"}
        <input type="email" value={to} maxLength={254} placeholder="name@example.com" onChange={e => setTo(e.target.value)} />
      </label>
      <label>제목<input value={subject} maxLength={180} onChange={e => setSubject(e.target.value)} /></label>
      <label>본문<textarea value={body} rows={8} maxLength={20000} onChange={e => setBody(e.target.value)} /></label>
      <button type="button" onClick={() => respond("revise", { to, subject, body })}>AI로 다시 쓰기</button>
      {result.report_result && <p>위 Word 파일을 첨부합니다.</p>}
      <button className="primary" type="button" disabled={!subject.trim() || !body.trim() || (!pending.draft_only && !to.trim())}
        onClick={() => respond(pending.draft_only ? "save" : "preview", { to, subject, body })}>
        {pending.draft_only ? "초안 완성" : "발송 미리보기"}
      </button>
    </> : letter && <div className="workflow-letter">
      {letter.sender && <p>보낸 사람 · {letter.sender} · v{letter.version}</p>}
      <p>받는 사람 · {letter.to || "미지정"}</p>
      <strong>{letter.subject}</strong>
      <p>{letter.body}</p>
      {letter.attachment && <p>첨부 · {letter.attachment.name} · v{letter.attachment.version} · {letter.attachment.size.toLocaleString()}B</p>}
    </div>}
    {pending?.kind === "approve" && <>
      <label className="verify-send"><input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)} />
        시험용 수신 주소와 내용을 확인했습니다. 승인하면 실제 발송을 요청합니다.</label>
      <button className="primary" type="button" disabled={!checked} onClick={() => respond("approve")}>승인하고 발송</button>
      <button type="button" onClick={() => respond("edit")}>수정</button>
    </>}
    {pending?.kind === "google" && pending.prompt &&
      <GoogleQuestion prompt={pending.prompt} answer={allow => respond(allow ? "allow" : "deny")} />}
    {pending && pending.kind !== "google" &&
      <button type="button" onClick={() => respond("cancel")}>남은 작업 취소</button>}
    {busy && pending && <span role="status">처리 중…</span>}
    {error && <p role="alert">{error}</p>}
  </fieldset>;
}
