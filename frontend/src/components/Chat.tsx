import { useEffect, useRef, useState } from "react";
import { readReply, submitMessage } from "../api";
import type { ChatResult, Mode } from "../api";
import TaskInput from "./TaskInput";
import Expense from "./Expense";
import TaskResult from "./TaskResult";
import MailPreview from "./MailPreview";
import WorkflowResult, { Steps } from "./WorkflowResult";
import type { MailEditor } from "./WorkflowResult";
import assistant from "../assets/assistant.png";
import calendar from "../assets/calendar.svg";
import leave from "../assets/leave.svg";
import letter from "../assets/letter.svg";
import receipt from "../assets/expense.svg";

const modes = [
  { id: "auto", label: "자동", icon: "M10 3q1 8 8 9-7 1-8 9-1-8-8-9 7-1 8-9ZM19 2v6m-3-3h6m-3 11v4m-2-2h4" },
  { id: "rag", label: "사내규정", icon: "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14" },
  { id: "report", label: "보고서 작성", icon: "M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6v6h6M8 13h8M8 17h6" },
  { id: "chat", label: "일반 채팅", icon: "M4 17a9 9 0 1 1 3 3l-4 1zM8 12h.2m3.7 0h.2m3.7 0h.2" },
  { id: "gmail", label: "Gmail", icon: "M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM3 7l9 7 9-7" },
] as const;

function Icon({ path, size = 18 }: { path: string; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinejoin="round" strokeLinecap="round" aria-hidden="true"><path d={path} /></svg>;
}

const suggestions = [
  {
    title: "문장 다듬기",
    text: "“내일까지 의견 주세요”를 정중한 업무 문장으로 바꿔 줘.",
    icon: "M4 20l4-1 12-12a2.8 2.8 0 0 0-4-4L4 15z M13 6l4 4 M12 20h8",
  },
  {
    title: "회의 준비",
    text: "새 프로젝트의 첫 회의에서 논의할 안건 3개를 제안해 줘.",
    icon: "M9 5H6a2 2 0 0 0-2 2v13h16V7a2 2 0 0 0-2-2h-3 M9 3h6v4H9z M8 12h8 M8 16h5",
  },
  {
    title: "아이디어 찾기",
    text: "팀 워크숍에서 함께할 수 있는 활동 3가지를 추천해 줘.",
    icon: "M9 17c0-4-4-4-4-9a7 7 0 0 1 14 0c0 5-4 5-4 9z M10 21h4 M12 17v-6",
  },
];

const policyQuestions = [
  { title: "연차 사용 단위", text: "반차와 반반차는 각각 몇 시간 단위로 신청할 수 있어?", icon: suggestions[1].icon },
  { title: "재택근무", text: "재택근무는 일주일에 며칠 할 수 있어?", icon: "M3 10L12 3l9 7v11H3z M9 21v-8h6v8" },
  { title: "복지포인트", text: "기본 복지포인트는 매년 얼마나 받아?", icon: "M3 9h18v4H3z M5 13v8h14v-8 M12 9v12 M12 9C1 9 5 -2 12 9C19 -2 23 9 12 9" },
];

const expenseShortcut = { title: "지출결의", text: "계정별 예산을 확인하고 지출결의서를 작성해요.", icon: receipt };
const workflows = [
  { title: "사내 규정 질의", text: policyQuestions[0].text, icon: calendar },
  { title: "보고서 작성", text: "내일 반차 신청해줘.", icon: leave },
  { title: "보고서와 메일", text: "경조금 신청서를 작성하고 김대리에게 메일로 보내줘.", icon: letter },
  expenseShortcut,
];

type Turn = {
  text: string;
  mode: Mode;
  asOf?: string;
  result?: ChatResult;
  error?: string;
};

type ChatProps = {
  busy: boolean;
  setBusy: (value: boolean) => void;
};

function transmissionHint(mode: Mode, aiDraft: boolean) {
  if (mode === "auto") return aiDraft
    ? "OpenAI에 요청·서식명·작성 자료 일부가 전달될 수 있습니다. 메일 수정 시 제목과 본문도 전송됩니다."
    : "OpenAI에 요청과 서식 이름이 전달될 수 있습니다. AI 수정 시 메일 제목과 본문도 전송됩니다.";
  if (mode === "report") return aiDraft
    ? "OpenAI에 요청과 서식명, 작성할 항목명이 전송됩니다. 기본 정보는 미리보기에서 입력하세요."
    : "서식과 입력값은 로컬 서버에서만 처리됩니다.";
  if (mode === "rag") return "예시 규정과 질문이 OpenAI에 전송됩니다.";
  return "현재 메시지와 직전 일반 문답이 OpenAI에 전송됩니다.";
}

export default function Chat({ busy, setBusy }: ChatProps) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [mode, setMode] = useState<Mode>("auto");
  const auto = mode === "auto";
  const [material, setMaterial] = useState<File>();
  const picker = useRef<HTMLInputElement>(null);
  const [mail, setMail] = useState(false);
  const [expense, setExpense] = useState<{fields: Record<string, string>; plan: boolean}>();
  const openExpense = () => setExpense({ fields: {}, plan: false });
  const reports = turns.flatMap(({ result }) => result?.report_result
    ? [{ request_id: result.workflow?.report_request_id ?? result.request_id, ...result.report_result }] : [])
    .filter((file, i, all) => all.findIndex(other => other.file_id === file.file_id) === i);
  const [asOf, setAsOf] = useState("2026-08-01");
  const policy = mode === "rag";
  const report = mode === "report";
  const [confirmed, setConfirmed] = useState(false);
  const [aiDraft, setAiDraft] = useState(true);
  const [showComposer, setShowComposer] = useState(false);
  const latestResult = turns.at(-1)?.result;
  const expenseDraft = latestResult?.workflow?.expense?.plan === false;
  const editing = !!latestResult?.report_preview || expenseDraft;
  const editingMail = auto && !material && turns.at(-1)?.result?.workflow?.pending?.kind === "mail";
  const mailEditor = useRef<MailEditor>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const thread = useRef<HTMLDivElement>(null);
  const canSend = confirmed && draft.trim().length > 0 && !busy && (!policy || !!asOf);

  useEffect(() => {
    if (busy || mail || (editing && !showComposer)) return;
    input.current?.focus({ preventScroll: true });
  }, [busy, editing, showComposer, mail]);

  useEffect(() => {
    const field = input.current;
    if (field) {
      field.style.height = "auto";
      field.style.height = field.scrollHeight + "px";
    }
  }, [draft, showComposer, editing, mail]);

  useEffect(() => {
    const log = thread.current;
    if (!log || busy || mail || turns.length === 0) return;
    const latest = log.querySelector("article:last-child .author");
    if (!busy && latest) {
      latest.scrollIntoView({ block: "nearest" });
      if (log.scrollHeight - log.scrollTop > log.clientHeight) {
        const position = latest.getBoundingClientRect().top - log.getBoundingClientRect().top;
        log.scrollTop += Math.max(0, position - 16);
      }
    } else {
      log.scrollTop = log.scrollHeight;
    }
  }, [turns, busy]);

  async function send(message = draft, revise = false) {
    const text = message.trim();
    if (mail || !confirmed || !text || busy || (policy && !asOf)) return;
    if (editingMail && mailEditor.current && (revise ||
      /^(?:아니[,\s]|다시\s*써|좀\s*더|더\s*(?:공손|정중|간결|짧|부드럽)|(?:이?메일\s*)?(?:제목|본문)\s*(?:은|을|만|[:：=]))|(?:초안|어투|말투|문장).*(?:고쳐|바꿔|다듬|수정)/.test(text))) {
      if (await mailEditor.current.revise(text)) setDraft("");
      return;
    }
    const reuse = auto && ((/방금|직전|앞서|이전|아까|만든|작성한|해당|그\s*보고서/.test(text) && /보고서|신청서|정산서/.test(text))
      || /그걸|이걸|그거|이거|그\s*파일|첨부해/.test(text) && /메일|보내|전달/.test(text));
    const previous = report ? undefined : [...turns].reverse().find(turn =>
      turn.result?.status === "completed" && (reuse ? !!turn.result.report_result : turn.mode === mode));
    const date = policy ? asOf : undefined;
    const update = (turn: Pick<Turn, "text" | "result" | "error">) => setTurns([...turns, { ...turn, mode, asOf: date }]);
    setBusy(true);
    setShowComposer(false);
    setDraft("");
    update({ text });

    let result: ChatResult | undefined;
    try {
      result = await submitMessage(text, confirmed, mode, date, previous?.result?.request_id, material,
                                   (auto || report) && aiDraft);
      if (auto) setMaterial(undefined);
      update({ text, result });
      const deadline = Date.now() + (auto ? 240000 : 90000);
      while (result.status === "processing") {
        if (Date.now() >= deadline) throw new Error("대기 시간이 길어지고 있습니다. 요청 ID로 상태를 확인해 주세요.");
        await new Promise(resolve => setTimeout(resolve, 750));
        result = await readReply(result.request_id);
        if (result.status === "processing" && result.workflow) update({ text, result });
      }
      update({ text, result });
      if (result.status === "failed") setDraft(text);
    } catch (error) {
      const message = error instanceof Error && error.name === "Error"
        ? error.message
        : "연결이 끊겼습니다. 서버와 요청 상태를 확인해 주세요.";
      update({ text, result, error: message });
      setDraft(text);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main>
      {expense && <Expense initial={expense} close={() => setExpense(undefined)} />}
      <MailPreview active={mail} reports={reports} busy={busy} setBusy={setBusy} />
      <div ref={thread} className="scroll-area" hidden={mail}>
        {turns.length === 0 ? (
            <section className={auto ? "welcome auto-welcome" : "welcome"}>
            <div className="mascot" aria-hidden="true">
              <img src={assistant} alt="" />
            </div>
            <h1>{report ? "어떤 보고서를 작성할까요?" : policy ? "어떤 규정이 궁금하세요?" : <>어떤 업무를 <span>도와드릴까요?</span></>}</h1>
            {report ? <>
              <p>보고서 이름을 쓰고 다음 줄에 업무 내용이나 신청 사유를 적어 주세요.<br />AI가 작성한 초안과 기본 정보를 미리보기에서 수정할 수 있어요.</p>
              <details className="template-guide">
                <summary>템플릿에 입력란과 필수 항목 표시하기</summary>
                <p>작성할 위치에 <code>{"{{작성자*}}"}</code>처럼 *를 붙이면 필수, <code>{"{{업무 내용}}"}</code>은 선택 항목입니다.</p>
                <p>HTML 입력란은 required 속성을 사용하세요. 표시가 없는 문서는 표의 빈칸과 ‘작성자:’ 같은 문단을 찾습니다.</p>
              </details>
            </> : <p>{auto ? "사내 규정 확인부터 보고서 작성까지 도와드려요. 메일은 승인 후에만 보내요." : policy ? "한결테크 사내 규정집에서 기준일에 맞는 조항을 찾습니다." : "질문을 입력하거나 예시를 골라 대화를 시작하세요."}</p>}
            {!report && <div className="suggestions">
              {(auto ? workflows : policy ? policyQuestions : suggestions).map(item => (
                <button type="button" key={item.title} onClick={item === expenseShortcut ? openExpense : () => {
                  setDraft(item.text);
                  input.current?.focus();
                }}>
                  {auto ? <img src={item.icon} alt="" /> : <Icon path={item.icon} size={24} />}
                  <Icon path="M6 18 18 6M6 6h12v12" />
                  <strong>{item.title}</strong>
                  <span>{item.text}</span>
                </button>
              ))}
            </div>}
          </section>
        ) : (
          <section className="thread" role="log" aria-label="대화 내역">
            {turns.map(({ text, mode: turnMode, result, error, asOf: turnDate }, index) => (
              <article key={index}>
                <p className="question" aria-label="내 메시지">{text}</p>
                <div className="author">
                  <span className="brand-icon" aria-hidden="true" />
                  {turnMode === "auto" ? "Office Chatbot · 자동" : turnMode === "report" || result?.report_preview || result?.report_result ? "보고서 작성" : turnDate ? `한결테크 사내규정 · ${turnDate} 기준` : "Office Chatbot"}
                </div>
                {result?.workflow && <Steps flow={result.workflow} />}
                {result?.workflow?.expense?.plan && <button className="ex-entry" disabled={busy}
                  onClick={() => setExpense(result.workflow!.expense!)}>
                  사업계획 열기 →</button>}
                {result?.workflow && result.rag_result && !result.answer?.includes(result.rag_result.answer) &&
                  <p className="answer">{result.rag_result.answer}</p>}
                {error || result?.error ? (
                  <p role="alert">{error ?? result?.error}</p>
                ) : result?.answer ? (
                  <p className="answer">{result.answer}</p>
                ) : (
                  <p className="pending" role="status">{turnMode === "report" ? "보고서 초안을 준비하고 있습니다…" : turnDate ? "관련 조항을 찾고 있습니다…" : result ? "답변 작성 중…" : "전송 중…"}</p>
                )}
                {result?.workflow?.expense?.plan === false && !error && !result.error &&
                  <Expense key={result.request_id} inline initial={result.workflow.expense} />}
                {result && <TaskResult result={result} busy={busy} setBusy={setBusy}
                  onChange={reply => setTurns(items => items.map((item, i) => i === index ? { ...item, result: reply } : item))} />}
                {result?.workflow && <WorkflowResult key={result.workflow.pending?.id ?? result.status}
                  editor={editingMail && index === turns.length - 1 ? mailEditor : undefined}
                  result={result} busy={busy} setBusy={setBusy} connect={() => setMail(true)}
                  onChange={reply => setTurns(items => items.map((item, i) => i === index ? { ...item, result: reply } : item))} />}
                {result && [...(result.rag_result?.citations ?? []), ...(result.workflow?.form_result?.citations ?? [])].map(c => (
                  <div className="citation" key={c.id}>
                    <strong>{c.article}</strong>
                    <a href={`/api/requests/${result.request_id}/policy#page=${c.page}`}
                       target="_blank" rel="noreferrer">{c.title} {c.location} ↗</a>
                    <p>{c.revision} · {c.effective_date} 시행</p>
                    <details><summary>인용 원문 보기</summary><p>{c.quote}</p></details>
                  </div>
                ))}
                {result && (
                  <a className="request" href={`/api/requests/${result.request_id}`}
                     target="_blank" rel="noreferrer" title="처리 상태를 새 탭에서 확인">
                    요청 ID · {result.request_id} ↗
                  </a>
                )}
              </article>
            ))}
          </section>
        )}
      </div>
      {editing && !mail && <button type="button" className="composer-toggle" aria-expanded={showComposer}
        onClick={() => setShowComposer(open => !open)}>{showComposer ? "입력창 접기" : expenseDraft ? "채팅 계속하기 · Gmail 연결" : "채팅 계속하기 · 다른 서식 선택"}</button>}
      {(!editing || showComposer || mail) && <form onSubmit={event => { event.preventDefault(); void send(); }}>
        <div className="mode-bar">
          <div role="group" aria-label="질문 종류">
            <button type="button" aria-pressed={!!expense} disabled={busy}
              onClick={openExpense}>
              <Icon path="M5 3h14v18H5zM9 8h6M9 12h6M9 16h3" />지출결의
            </button>
            {modes.map(({ id, label, icon }) => (
              <button type="button" key={id} disabled={busy} aria-pressed={mail ? id === "gmail" : mode === id}
                onClick={() => {
                  setMail(id === "gmail");
                  if (id !== "gmail") setMode(id);
                }}>
                <Icon path={icon} />{label}
              </button>
            ))}
          </div>
          {!mail && editingMail && <div className="template-controls">
            <button type="button" disabled={!canSend} onClick={() => send(draft, true)}>입력한 내용으로 초안 수정</button>
          </div>}
          {!mail && auto && !editingMail && <div className="template-controls">
            <input type="file" hidden ref={picker} accept=".docx,.txt"
              onChange={e => { setMaterial(e.target.files?.[0]); e.target.value = ""; }} />
            <button type="button" disabled={busy} title="보고서에 반영할 DOCX 또는 TXT 한 개, 최대 10MB"
              onClick={() => material ? setMaterial(undefined) : picker.current?.click()}>
              <Icon path="m21 11-9 9A6.4 6.4 0 0 1 3 11l8-8a4.3 4.3 0 0 1 6 6l-8 8a2.1 2.1 0 0 1-3-3l8-8" />
              <span>{material ? material.name + " ×" : "보고서 작성 자료"}</span>
            </button>
          </div>}
          {!mail && policy && <label>기준일
            <input type="date" value={asOf} required disabled={busy} onChange={e => setAsOf(e.target.value)} />
          </label>}
        </div>
        {!mail && <>
        {report && <TaskInput busy={busy} setBusy={setBusy} choose={name => {
          if (confirmed && !draft.trim()) return void send(name);
          setDraft(name);
          input.current?.focus();
        }} />}
        <div className="composer">
          <textarea ref={input} aria-label="메시지" rows={1} value={draft} readOnly={busy}
            placeholder={editingMail ? "예시) 더 공손하게 바꾸고 제목은 일정 공유로 해줘" : report ? "등록한 보고서 이름을 입력하세요" : policy ? "예시 규정집에 대해 질문하세요" : "메시지를 입력하세요"} onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing ||
                  event.nativeEvent.keyCode === 229) return;
              event.preventDefault();
              if (!event.repeat) void send();
            }}
          />
          <div className="actions">
            <div className="composer-options">
              <label>
                <input type="checkbox" checked={confirmed} disabled={busy}
                  onChange={event => setConfirmed(event.target.checked)} />
                {auto ? "예시 자료와 확인한 시험용 주소만 사용합니다" : "이 대화에는 예시·가상 자료만 사용합니다"}
              </label>
              {(auto || report) && !editingMail && <label className="ai-option">
                <input type="checkbox" checked={aiDraft} disabled={busy}
                  onChange={event => setAiDraft(event.target.checked)} />
                AI 보고서 초안
              </label>}
            </div>
            <button type="submit" className={report ? "preview-submit" : ""} aria-label={report ? "미리보기" : "메시지 전송"} title="메시지 전송 (Enter)" disabled={!canSend}>
              {report ? "미리보기" : <Icon size={23} path="M21 3 3 10l7.5 3.5L14 21zM10.5 13.5 21 3" />}
            </button>
          </div>
        </div>
        <p className="hint">{transmissionHint(mode, aiDraft)}<span>Shift + Enter로 줄바꿈</span></p>
        </>}
      </form>}
    </main>
  );
}
