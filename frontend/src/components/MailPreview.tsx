import { useEffect, useRef, useState } from "react";
import { GmailRequestError, gmailRequest } from "../api";
import type { MailReport } from "../api";
import "./MailPreview.css";

type Props = { active: boolean; reports: MailReport[]; busy: boolean; setBusy: (value: boolean) => void };
type Account = { configured: boolean; email: string | null; can_send: boolean; persistent: boolean };
type Ref = { id: string; version: number };
type Preview = Ref & {
  sender: string; to: string; subject: string; body: string;
  attachment: { name: string; size: number; version: number; file_id: string; request_id: string } | null;
};
type Message = { id: string; sender: string; address: string; subject: string; received_ms: number };
type Results = {
  mail_result: { items: Message[]; more: boolean; omitted: { reason: string; omittedCount: number }[] };
  conditions: { sender: string; topic: string; start: string; end: string };
};
type Prompt = { id: string; tool: string; question: string; message: string; allow: string; deny: string };
type Outcome = Ref & { state: string; receipt?: string; reason?: string | null; updated?: number };
type Diagnostics = { tools: { search: boolean; send: boolean }; send_scope: boolean };
type Response = Results | Outcome | { prompt: Prompt } | { denied: true };
const states: Record<string, string> = {
  accepted: "Gmail 발송 접수 완료", cancelled: "발송 취소", failed: "발송 실패", unknown: "접수 여부 불명",
  sending: "발송 처리 중", resuming: "승인 처리 중", editing: "수정 중", preview: "승인 대기", confirming: "Google 승인 대기",
};
const stamp = (ms: number) => new Date(ms).toLocaleString("ko-KR", { timeZone: "Asia/Seoul" });
const reference = ({ id, version }: Ref) => ({ id, version });
const emptyLetter = { to: "", subject: "", body: "", file: "" };

export function GoogleQuestion({ prompt, answer }: { prompt: Prompt; answer: (allow: boolean) => void }) {
  return <section className="gmail-question" aria-label="Google 추가 확인">
    <strong>Google Gmail · {prompt.tool}</strong>
    <small>gmailmcp.googleapis.com</small>
    <div className="gmail-content">{prompt.message.split(/(\*\*[^*]+\*\*)/g).map((part, i) =>
      i % 2 ? <strong key={i}>{part.slice(2, -2)}</strong> : part)}</div>
    <p>{prompt.question}</p>
    <div className="gmail-buttons">
      <button type="button" onClick={() => answer(false)}>{prompt.deny}</button>
      <button type="button" className="primary" onClick={() => answer(true)}>{prompt.allow}</button>
    </div>
  </section>;
}

export default function MailPreview({ active, reports, busy, setBusy }: Props) {
  const [account, setAccount] = useState<Account | null>(null);
  const [connectionError, setConnectionError] = useState("");
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [mode, setMode] = useState<"search" | "write">("search");
  const [example, setExample] = useState(false);
  const [query, setQuery] = useState({ sender: "", topic: "", start: "", end: "" });
  const [results, setResults] = useState<Results | null>(null);
  const [letter, setLetter] = useState(emptyLetter);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previous, setPrevious] = useState<Ref | null>(null);
  const [prompt, setPrompt] = useState<Prompt | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [history, setHistory] = useState<Outcome[]>([]);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const area = useRef<HTMLDivElement>(null);
  const accountId = useRef<string | null>(null);
  const sequence = useRef(0);
  const selected = reports.find(r => r.file_id === letter.file);

  function clearMail() {
    setDiagnostics(null);
    setResults(null); setLetter(emptyLetter); setPreview(null); setPrevious(null);
    setHistory([]); setOutcome(null); setPrompt(null); setExample(false);
    setQuery({ sender: "", topic: "", start: "", end: "" });
  }

  async function refresh() {
    const seq = ++sequence.current;
    let next: Account;
    try {
      next = await gmailRequest<Account>("status");
    } catch (e) {
      if (seq !== sequence.current) return;
      setAccount(null);
      setConnectionError(e instanceof GmailRequestError && e.status === 503
        ? e.message
        : e instanceof GmailRequestError && e.status === 404
        ? "현재 서버에 Gmail 기능이 없습니다. 프로젝트의 최신 백엔드를 다시 실행하세요."
        : "로컬 API 서버에 연결할 수 없습니다. 프로젝트 폴더에서 start-chat.cmd를 실행한 뒤 연결 새로고침을 누르세요.");
      window.dispatchEvent(new Event("office:check-api"));
      return;
    }
    if (seq !== sequence.current) return;
    if (connectionError) window.dispatchEvent(new Event("office:check-api"));
    setConnectionError("");
    if (accountId.current && accountId.current !== next.email) {
      clearMail();
      setNotice("계정 연결이 바뀌어 이전 계정의 화면을 비웠습니다.");
    }
    setAccount(next);
    accountId.current = next.email;
    if (next.email) {
      const log = await gmailRequest<{ items: Outcome[] }>("history");
      if (seq === sequence.current) setHistory(log.items);
    }
  }

  useEffect(() => {
    if (!active) return;
    const sync = () => { void refresh().catch(() => setError("Gmail 발송 기록을 불러오지 못했습니다.")); };
    sync();
    window.addEventListener("focus", sync);
    return () => { sequence.current++; window.removeEventListener("focus", sync); };
  }, [active]);

  if (!active) return null;

  async function run(task: () => Promise<void>, sending = false) {
    if (busy || working) return;
    setBusy(true); setWorking(true); setError(""); setNotice("");
    try {
      await task();
    } catch (e) {
      if (e instanceof GmailRequestError && (e.status === 401 || e.status === 410)) {
        setPrompt(null);
        setPreview(null);
        setPrevious(null);
        await refresh().catch(() => undefined);
      }
      const info = e instanceof Error && e.name === "Error" ? e.message : "서버 응답을 확인할 수 없습니다.";
      setError(info + (sending ? " 다시 승인하기 전에 발송 기록과 Gmail 보낸편지함을 확인하세요." : ""));
      area.current?.scrollTo({ top: 0 });
    } finally {
      setWorking(false); setBusy(false);
    }
  }

  function connect() {
    const win = window.open("about:blank", "_blank");
    if (!win) { setError("Google 로그인 창을 열 수 있도록 팝업을 허용하세요."); return; }
    win.opener = null;
    void run(async () => {
      try {
        const { url } = await gmailRequest<{ url: string }>("connect", {});
        win.location.replace(url);
        setNotice("Google 계정을 선택하고 권한을 허용한 뒤 이 화면으로 돌아오세요. 필요하면 연결 새로고침을 누르세요.");
      } catch (e) { win.close(); throw e; }
    });
  }

  async function receive(data: Response) {
    setPrompt(null);
    if ("prompt" in data) {
      setPrompt(data.prompt);
    } else if ("denied" in data) {
      setNotice("Google 요청을 거절했습니다.");
    } else if ("mail_result" in data) {
      setResults(data);
    } else {
      if (data.state === "editing") {
        setPrevious(reference(data)); setPreview(null);
        setNotice("이전 승인은 무효입니다. 내용을 고친 뒤 새 미리보기를 확인하세요.");
      } else {
        setOutcome(data);
        if (preview?.id === data.id && !["preview", "confirming"].includes(data.state)) {
          setPreview(null); setPrevious(null);
          if (["accepted", "unknown"].includes(data.state)) setLetter(emptyLetter);
        }
      }
      await refresh();
    }
    area.current?.scrollTo({ top: 0 });
  }

  function decide(ref: Ref, action: string) {
    void run(async () => {
      await receive(await gmailRequest<Response>("decision", { ...reference(ref), action, example_only: example }));
    }, action === "approve");
  }

  function compose(show: boolean) {
    void run(async () => {
      if (letter.file && !selected) throw new Error("첨부를 다시 선택하세요.");
      const payload = {
        example_only: example, to: letter.to, subject: letter.subject, body: letter.body, previous,
        attachment: selected ? { request_id: selected.request_id, file_id: selected.file_id, version: selected.version } : null,
      };
      setOutcome(null);
      if (show) {
        const data = await gmailRequest<Preview>("preview", payload);
        setPreview(data);
      } else {
        const data = await gmailRequest<{ subject: string; body: string }>("draft", payload);
        setLetter({ ...letter, ...data });
        setNotice("초안을 작성했습니다. 제목과 본문을 직접 수정할 수 있어요. 발송된 메일은 없습니다.");
      }
      area.current?.scrollTo({ top: 0 });
    });
  }

  const disconnected = !account?.email;
  const locked = !!preview || !!prompt;
  const canUse = example && !disconnected;
  return <div ref={area} className="scroll-area gmail-area">
    <section className="gmail-panel" aria-label="Gmail 업무">
      <div className="gmail-head">
        <div><h1>Gmail</h1><p>{connectionError ? "계정 상태 확인 실패" : account?.email ?? (account ? "개인 Google 계정을 연결하세요" : "계정 확인 중…")}</p></div>
        <div className="gmail-buttons">
          <button type="button" disabled={busy} onClick={() => void run(refresh)}>연결 새로고침</button>
          {!disconnected && <button type="button" disabled={busy} onClick={() => void run(async () => {
            setDiagnostics(null);
            setDiagnostics(await gmailRequest<Diagnostics>("diagnose", {}));
          })}>MCP 연결 진단 (선택)</button>}
          {disconnected && !connectionError
            ? <button type="button" className="primary" disabled={busy || !account?.configured} onClick={connect}>Google 계정 연결</button>
            : <button type="button" disabled={busy} onClick={() => void run(async () => {
              await gmailRequest("disconnect", {}); clearMail(); await refresh();
              setNotice("이 브라우저의 Gmail 연결을 해제했습니다.");
            })}>연결 해제</button>}
        </div>
      </div>
      {account?.email && (account.persistent
        ? <p className="gmail-note">이 브라우저에서 연결을 자동 갱신합니다. MCP 진단 없이 바로 사용할 수 있어요.</p>
        : <p className="gmail-note">이번 연결만 유효합니다. Google 갱신 권한과 Windows 보안 저장소를 확인해 주세요.</p>)}
      {account?.configured && disconnected && <p className="gmail-note">이 브라우저에서 연결을 최대 30일간 유지합니다. 공용 PC에서는 사용 후 연결을 해제하세요.</p>}
      {account && !account.configured && <p className="gmail-note">연결 준비가 필요합니다. 프로젝트의 .env에 GMAIL_CLIENT_ID와 GMAIL_CLIENT_SECRET을 설정하고 서버를 재시작하세요.</p>}
      {account?.email && !account.can_send && <p className="gmail-note">검색만 가능합니다. 발송하려면 연결을 해제하고 Google에서 메일 보내기 권한을 허용하세요.</p>}
      {working && <p role="status">처리 중입니다. 잠시 기다려 주세요.</p>}
      {connectionError && <p role="alert">{connectionError}</p>}
      {!disconnected && diagnostics && <div className="gmail-note" role="status">
        <strong>Google 공식 Gmail MCP 도구 목록</strong>
        <p>검색 도구 {diagnostics.tools.search ? "있음" : "없음"} · 발송 도구 {diagnostics.tools.send ? "있음" : "없음"} ·
          보내기 권한 {diagnostics.send_scope ? "동의함" : "미동의"}</p>
        <p>메일을 읽거나 보내지 않았습니다. 실제 발송은 Google의 추가 권한 확인을 거칠 수 있습니다.</p>
      </div>}
      {notice && <p role="status" className="gmail-note">{notice}</p>}
      {error && <p role="alert">{error}</p>}
      <fieldset disabled={busy}>
        <div className="gmail-tabs">
          <button type="button" disabled={locked} aria-pressed={mode === "search"} onClick={() => { setMode("search"); setError(""); setNotice(""); }}>받은메일 검색</button>
          <button type="button" disabled={locked} aria-pressed={mode === "write"} onClick={() => { setMode("write"); setError(""); setNotice(""); }}>메일 작성</button>
        </div>
        <label className="gmail-confirm"><input type="checkbox" disabled={locked} checked={example}
          onChange={e => setExample(e.target.checked)} />예시·가상 자료와 확인한 시험용 수신 주소만 사용합니다.</label>
        {prompt && <GoogleQuestion prompt={prompt} answer={allow => void run(async () => {
          const response = await gmailRequest<Response>("confirm", { id: prompt.id, choice: allow ? "ALLOW_ONCE" : "DENY_ONCE" });
          await receive(response);
        }, allow && prompt.tool === "send_message")} />}
        {outcome && !prompt && <div className="gmail-note" role="status">
          <strong>{states[outcome.state]}</strong> · v{outcome.version} · {outcome.id.slice(0, 8)}
          {outcome.receipt && <p>Gmail 접수 ID · {outcome.receipt}</p>}
          {outcome.reason && <p>{outcome.reason}</p>}
          {["sending", "resuming", "unknown"].includes(outcome.state) &&
            <button type="button" onClick={() => decide(outcome, "check")}>접수 기록 조회</button>}
        </div>}
        {preview ? <div className="gmail-card">
          <h2>발송 전 확인 · v{preview.version}</h2>
          <dl>
            <dt>보내는 사람</dt><dd>{preview.sender}</dd><dt>받는 사람</dt><dd>{preview.to}</dd>
            <dt>제목</dt><dd>{preview.subject}</dd>
            <dt>첨부</dt><dd>{preview.attachment
              ? <a download href={"/api/requests/" + preview.attachment.request_id + "/artifacts/" + preview.attachment.file_id}>
                {preview.attachment.name} · v{preview.attachment.version} · {Math.ceil(preview.attachment.size / 1024)} KB ↓</a>
              : "없음"}</dd>
          </dl>
          <div className="gmail-content">{preview.body}</div>
          {!prompt && <>
            <p>승인하면 위 내용이 실제로 발송됩니다. Google이 추가 확인을 요청할 수 있습니다.</p>
            <div className="gmail-buttons">
              <button type="button" onClick={() => decide(preview, "edit")}>수정</button>
              <button type="button" onClick={() => decide(preview, "cancel")}>취소</button>
              <button type="button" className="primary" disabled={!canUse || preview.sender !== account?.email}
                onClick={() => decide(preview, "approve")}>승인하고 발송</button>
            </div>
          </>}
        </div> : mode === "search" ? <form className="gmail-card" onSubmit={e => {
          e.preventDefault();
          if (!canUse || locked) return;
          void run(async () => {
            setResults(null); setOutcome(null);
            await receive(await gmailRequest<Response>("search", {
              ...query, start: query.start || null, end: query.end || null, example_only: example,
            }));
          });
        }}>
          <label>검색어 또는 요청<input value={query.topic} maxLength={300} placeholder="지난주 김대리가 보낸 회의 일정 메일을 찾아줘"
            onChange={e => setQuery({ ...query, topic: e.target.value })} /></label>
          <div className="gmail-grid">
            <label>보낸 사람<input value={query.sender} maxLength={250} placeholder="이름 또는 이메일"
              onChange={e => setQuery({ ...query, sender: e.target.value })} /></label>
            <label>시작일<input type="date" value={query.start} onChange={e => setQuery({ ...query, start: e.target.value })} /></label>
            <label>종료일<input type="date" value={query.end} onChange={e => setQuery({ ...query, end: e.target.value })} /></label>
          </div>
          <div className="gmail-buttons"><button className="primary" disabled={!canUse || locked}>받은메일 검색</button></div>
          {results && <>
            <p>{Object.values(results.conditions).filter(Boolean).join(" · ")} · 한국 시간</p>
            <h2>{results.mail_result.items.length ? "검색 결과 " + results.mail_result.items.length + "건" : "표시할 메일이 없습니다."}</h2>
            {results.mail_result.more && <p>일부 대화만 표시했습니다. 검색 조건을 좁혀 보세요.</p>}
            {results.mail_result.omitted.map(o => <p key={o.reason}>Google 정책으로 제외된 대화 {o.omittedCount}건 · {o.reason}</p>)}
            {results.mail_result.items.map(m => <div className="gmail-row" key={m.id}>
              <div><strong>{m.subject}</strong><p>{m.sender} · {stamp(m.received_ms)}</p><small>메일 ID · {m.id}</small></div>
              <button type="button" disabled={!m.address || locked} onClick={() => {
                setLetter({ ...letter, to: m.address }); setMode("write"); area.current?.scrollTo({ top: 0 });
              }}>주소 사용</button>
            </div>)}
          </>}
        </form> : <div className="gmail-card">
          <label>받는 사람<input type="email" maxLength={254} value={letter.to} placeholder="이메일 주소 한 개 · 초안은 생략 가능"
            onChange={e => setLetter({ ...letter, to: e.target.value })} /></label>
          <label>제목<input maxLength={180} value={letter.subject} placeholder="초안 작성 시 자동으로 제안합니다"
            onChange={e => setLetter({ ...letter, subject: e.target.value })} /></label>
          <label>전달할 내용<textarea rows={6} maxLength={20000} value={letter.body} placeholder="내일 오후 3시에 기획 회의가 있습니다."
            onChange={e => setLetter({ ...letter, body: e.target.value })} /></label>
          <label>이 대화에서 만든 보고서 첨부<select value={letter.file} onChange={e => setLetter({ ...letter, file: e.target.value })}>
            <option value="">첨부 없음</option>
            {reports.map(r => <option key={r.file_id} value={r.file_id} disabled={Date.parse(r.expires_at) <= Date.now()}>
              {r.template_name} · v{r.version} · {r.file_id.slice(0, 8)} · {stamp(Date.parse(r.expires_at))} 만료</option>)}
          </select></label>
          <div className="gmail-buttons">
            <button type="button" disabled={locked || !example || !letter.body.trim()} onClick={() => compose(false)}>초안 작성</button>
            <button type="button" className="primary" disabled={locked || !canUse || !account?.can_send || !letter.body.trim()} onClick={() => compose(true)}>발송 미리보기</button>
          </div>
          <small>초안은 채팅에서만 작성됩니다. 미리보기 후 승인해야 발송됩니다.</small>
        </div>}
        {history.length > 0 && <details className="gmail-card">
          <summary>최근 발송 기록 · {history.length}건</summary>
          {history.map(item => <div className="gmail-row" key={item.id}>
            <div><strong>{states[item.state]}</strong> · {stamp(item.updated! * 1000)} · {item.id.slice(0, 8)} · v{item.version}
              {item.receipt && <p>접수 ID · {item.receipt}</p>}
              {item.reason && <p>{item.reason}</p>}
              {item.state === "failed" && !item.reason && <p>이전 버전에서 실패 원인을 기록하지 않았습니다.</p>}</div>
            {["sending", "resuming", "unknown"].includes(item.state) &&
              <button type="button" disabled={locked} onClick={() => decide(item, "check")}>상태 확인</button>}
          </div>)}
        </details>}
      </fieldset>
    </section>
  </div>;
}
