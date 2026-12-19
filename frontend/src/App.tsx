import { useEffect, useState } from "react";
import Chat from "./components/Chat";

export default function App() {
  const [status, setStatus] = useState("연결 확인 중");
  const [conversation, setConversation] = useState(0);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let current: AbortController | undefined;

    async function checkConnection() {
      current?.abort();
      const controller = new AbortController();
      current = controller;
      try {
        const response = await fetch("/api/health", {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]),
          cache: "no-store",
        });
        const healthy = response.ok && (await response.json()).status === "ok";
        if (!controller.signal.aborted) setStatus(healthy ? "연결됨" : "응답 오류");
      } catch {
        if (!controller.signal.aborted) setStatus("연결 실패");
      }
    }

    void checkConnection();
    window.addEventListener("focus", checkConnection);
    window.addEventListener("office:check-api", checkConnection);
    return () => {
      current?.abort();
      window.removeEventListener("focus", checkConnection);
      window.removeEventListener("office:check-api", checkConnection);
    };
  }, [conversation]);

  return (
    <div className="workspace">
      <header>
        <div className="brand">
          <span className="brand-icon" aria-hidden="true" />
          Office Chatbot
        </div>
        <a className="health" data-online={status === "연결됨"} href="/api/health"
           title="서버 응답 보기" target="_blank" rel="noreferrer">
          <span>API 서버</span> {status}
        </a>
        <button className="new-chat" disabled={busy} onClick={() => setConversation(c => c + 1)}>
          <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
            <path d="M3 9h12M9 3v12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
          </svg>
          새 대화
        </button>
      </header>
      <Chat key={conversation} busy={busy} setBusy={setBusy} />
    </div>
  );
}
