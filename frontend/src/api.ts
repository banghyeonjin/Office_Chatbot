export type Mode = "auto" | "chat" | "rag" | "report";

export type Workflow = {
  expense?: { fields: Record<string, string>; plan: boolean; missing: string[]; suggested_purpose?: boolean } | null;
  form_result: ChatResult["rag_result"];
  tasks: { id: string; label: string; status: string; evidence: string | null }[];
  pending: {
    id: string; kind: "report" | "mail" | "connect" | "template" | "approve" | "google";
    draft_only?: boolean; choices?: string[];
    prompt?: { id: string; tool: string; question: string; message: string; allow: string; deny: string };
  } | null;
  search: {
    mail_result: {
      items: { id: string; subject: string; sender: string; received_ms: number }[];
      more: boolean; omitted: unknown[];
    };
    conditions: { sender: string; topic: string; start?: string; end?: string };
  } | null;
  letter: {
    to: string; subject: string; body: string; sender?: string; version?: number;
    attachment?: { name: string; size: number; version: number };
  } | null;
  report_request_id: string | null;
  outcome: { state: string; receipt: string | null } | null;
};

export type ReportField = {
  key: string;
  label: string;
  kind: string;
  options: string[];
  hint: string;
};

export type ReportPreview = {
  name: string;
  fields: ReportField[];
  blocks: ({ kind: "title" | "heading" | "text"; text: string }
    | { kind: "table"; rows: { text: string; span: number; height: number }[][] })[];
  values: Record<string, string>;
  suggestions: Record<string, string>;
  required: string[];
  ai_fields: string[];
  ai_notice: string;
};

export type ChatResult = {
  request_id: string;
  status: "processing" | "waiting_input" | "waiting_approval" | "completed" | "failed" | "partial" | "cancelled";
  workflow: Workflow | null;
  answer: string | null;
  error: string | null;
  missing_fields: string[];
  report_preview: ReportPreview | null;
  report_result: {
    template_name: string;
    file_id: string;
    version: number;
    download_url: string;
    expires_at: string;
  } | null;
  rag_result: {
    status: "supported" | "insufficient" | "conflict";
    as_of: string;
    answer: string;
    citations: {
      id: string;
      title: string;
      page: number;
      article: string;
      location: string;
      effective_date: string;
      revision: string;
      quote: string;
    }[];
  } | null;
};

async function request(path: string, options: RequestInit): Promise<ChatResult> {
  const response = await fetch(path, { ...options, cache: "no-store" });
  const body = await response.json().catch(() => null);
  if (!response.ok || !body?.request_id) {
    const detail = typeof body?.detail === "string" ? body.detail : null;
    if (response.status === 422 && !detail) throw new Error(path.endsWith("/responses")
      ? "입력값을 확인해 주세요. 한 칸에 최대 10,000자까지 작성할 수 있습니다."
      : "입력값을 확인해 주세요. 규정 질문의 날짜는 기준일과 같아야 합니다.");
    throw new Error(detail ?? "채팅 API에 연결할 수 없습니다. 백엔드를 확인해 주세요.");
  }
  return body;
}

export function submitMessage(text: string, confirmed: boolean, mode: Mode, asOf?: string, previousId?: string,
                              material?: File, aiDraft = false) {
  if (mode === "auto" && material) {
    const form = new FormData();
    form.append("text", text);
    form.append("example_only", String(confirmed));
    form.append("ai_draft", String(aiDraft));
    form.append("files", material);
    return request("/api/requests/with-material", { method: "POST", body: form, signal: AbortSignal.timeout(30000) });
  }
  return request("/api/requests", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, example_only: confirmed, mode, as_of: asOf, previous_request_id: previousId,
                           preview: true, ai_draft: aiDraft }),
    signal: AbortSignal.timeout(15000),
  });
}

export function readReply(id: string) {
  return request(`/api/requests/${id}`, { signal: AbortSignal.timeout(10000) });
}

export type ReportTemplate = { id: string; name: string; fields: string[] };

export type MailReport = NonNullable<ChatResult["report_result"]> & { request_id: string };

export class GmailRequestError extends Error {
  constructor(message: string, public status: number) { super(message); }
}

export async function gmailRequest<T>(operation: string, payload?: object): Promise<T> {
  const response = await fetch("/api/gmail/" + operation, {
    method: payload ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Office-Gmail": "1" },
    body: payload ? JSON.stringify(payload) : undefined,
    cache: "no-store",
    signal: AbortSignal.timeout(operation === "status" ? 16000 : 130000),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new GmailRequestError(typeof data?.detail === "string" ? data.detail : "Gmail 서버의 응답을 확인하지 못했습니다.", response.status);
  }
  return data;
}

export async function reportTemplates(files?: File[]) {
  const form = new FormData();
  files?.forEach(file => form.append("files", file));
  const response = await fetch("/api/report-templates", {
    method: files ? "POST" : "GET",
    body: files ? form : undefined,
    cache: "no-store",
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data?.templates) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "서식 목록을 불러올 수 없습니다. API 서버를 확인해 주세요.");
  }
  return data as { templates: ReportTemplate[]; errors: string[] };
}

export function completeReport(id: string, values: Record<string, string>, action: "preview" | "finalize", signal?: AbortSignal, pending_id?: string) {
  return request(`/api/requests/${id}/responses`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ values, action, pending_id }),
    signal: signal ?? AbortSignal.timeout(pending_id ? 90000 : 30000),
  });
}

export function respondWorkflow(id: string, pending_id: string, action: string, data: object) {
  return request(`/api/requests/${id}/workflow`, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Office-Gmail": "1" },
    body: JSON.stringify({ pending_id, action, ...data }),
    signal: AbortSignal.timeout(140000),
  });
}
