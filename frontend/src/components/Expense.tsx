import { useEffect, useRef, useState } from "react";
import { readProfile } from "../reportProfile";
import "./Expense.css";

const labels = {applicant:"신청자", department:"소속", date:"지출 예정일", code:"비용 계정",
  vendor:"거래처", amount:"신청금액", purpose:"지출 목적", reason:"예산초과 사유"};
const roles = ["담당자","팀장","CFO","CEO"];
const base = "/api/expense";
const won = (value: string | number | bigint | undefined) => value == null || !/^[-]?\d+$/.test(String(value))
  ? "—" : BigInt(value).toLocaleString("ko-KR") + "원";
const size = (n: number) => (n/1048576).toLocaleString("ko-KR",{maximumFractionDigits:3})+" MiB";
const fresh = (fields = {}) => ({ id:crypto.randomUUID().replaceAll("-",""), revision:0, version:1, status:"작성 중",
  fields:{...Object.fromEntries(Object.keys(labels).map(k => [k,""])), ...fields}, files:[], errors:[], events:[], step:1 });

async function api(url: string, data?: any, method = data ? "POST" : "GET") {
  const file = data instanceof FormData;
  const response = await fetch(base+url, {method, cache:"no-store", headers:{
    "X-Office-Expense":"1", ...(file ? {} : {"Content-Type":"application/json"})},
    body: file ? data : JSON.stringify(data)});
  const body = await response.json().catch(()=>null);
  if (response.status === 404 && url.startsWith("/workspace?")) {
    throw new Error("현재 서버에 지출결의 기능이 없습니다. Office Chatbot 실행 창에서 서버를 다시 시작한 뒤 다시 불러오세요.");
  }
  if (!response.ok || !body) {
    const message = typeof body?.detail === "string" ? body.detail : Object.values(body?.detail ?? {}).join(" ");
    throw Object.assign(new Error(message || "처리 결과를 확인하지 못했습니다. 문서함을 확인하세요."), {body});
  }
  return body;
}

function Plan({book, refresh, run, busy}:any) {
  const [values, set] = useState<Record<string,string>>({});
  const [csv, setCsv] = useState("");
  const [check, review] = useState<any>();
  const [search, filter] = useState("");
  const year = book.year;
  const rows = Object.entries(values).filter(([,v]) => v !== "").map(([code,amount]) =>
    ({예산연도:String(year),계정코드:code,계정명:book.accounts[code],예산금액:amount}));
  const payload = csv ? {year,csv} : {year,rows};
  return <>
    <div className="ex-line"><h2>{year}년 사업계획</h2><strong>총액　{won(book.total)}</strong></div>
    <p>연간 계정별 · 부가세 포함 원화 정수 · 변경할 금액만 입력하세요. 빈칸은 기존 값을 유지합니다.</p>
    <div className="ex-buttons">
      <input placeholder="코드 또는 계정명 검색" value={search} onChange={e=>filter(e.target.value)}/>
      <button onClick={()=>{review(null);setCsv("");set(book.defaults)}}>기본 10개 불러오기</button>
      <label className="ex-file">CSV 등록<input type="file" accept=".csv" hidden onChange={e=>{
        const file = e.target.files?.[0]; e.target.value="";
        if (file) run(async()=>{review(null);set({});setCsv(await file.text())})
      }}/></label>
      <button onClick={()=>{review(null);setCsv("");set({})}}>입력 초기화</button>
    </div>
    {csv && <p>CSV 검토 중 · 예산연도, 계정코드, 계정명, 예산금액</p>}
    <div className="ex-scroll"><table><thead><tr>{["코드 / 계정","버전","배정예산","승인 확정액","예약액","가용예산","새 예산 (원)"].map(k=><th key={k}>{k}</th>)}</tr></thead>
    <tbody>{Object.entries<string>(book.accounts).map(([code,name])=>{
      if (!(code+name).includes(search)) return null;
      const r=book.rows[code];
      return <tr key={code}><td>{code}<br/><b>{name}</b></td><td>{r?.version ?? "미등록"}</td>
        {["amount","committed","reserved","available"].map(k=><td key={k}>{won(r?.[k])}</td>)}
        <td><input aria-label={name+" 새 예산"} inputMode="numeric" disabled={!!csv} value={values[code]??""}
          onChange={e=>{set({...values,[code]:e.target.value}); review(null)}}/></td></tr>})}</tbody></table></div>
    <div className="ex-buttons"><button className="strong" disabled={busy || !(csv || rows.length)} onClick={()=>run(async()=>{
      review(await api("/plans",payload));
    })}>등록·변경 내용 검증</button></div>
    {check && <div className="ex-note">{check.errors.length ? check.errors.map((s:string)=><p className="bad" key={s}>{s}</p>) : <>
      <h3>변경 후 총액　{won(check.total)}</h3>
      {Object.entries<string>(check.changes).map(([code,v])=><p key={code}>{book.accounts[code]}　{won(check.before[code])} → {won(v)}　
        {check.before[code]===v ? "동일" : check.before[code]==null ? "신규" : "새 버전"}</p>)}
      <p>변경되는 계정의 상신 문서는 재상신이 필요합니다.</p>
      <button className="strong" onClick={()=>run(async()=>{
        await api("/plans",{...payload,token:check.token});review(null);set({});setCsv("");await refresh();
      },"사업계획을 반영했습니다.")}>차이 확인 후 등록 확정</button>
    </>}</div>}
    <h3>변경 이력</h3>
    {book.history.map((h:any,i:number)=><details key={i}><summary>{h.at} · {h.source} · {h.role}　{won(h.before)} → {won(h.total)}</summary>
      {h.changes.map((r:any)=><p key={r.code}>{r.code} {book.accounts[r.code]} · 버전 {r.version}　{won(r.before)} → {won(r.amount)}</p>)}</details>)}
  </>;
}

function Signatures({doc,q,names}:any) {
  const route = q?.over ? roles : roles.slice(0,3);
  const held = doc.blocked || (q?.over && doc.notice?.state !== "발송 완료");
  return <ol className="ex-sign" aria-label="결재선">
    {route.map(role=>{
      const event = doc.events.findLast((item:any)=>item.role===role);
      const current = doc.status==="작성 중" ? role==="담당자" : doc.stage===role;
      let status = "대기";
      if (event) status = event.action;
      else if (current) status = role==="담당자" ? "작성 중" : held ? "보류" : "결재 중";
      else if (doc.status==="취소" || doc.status==="반려") status = "미처리";
      const tone = ["반려","상신 취소","보류"].includes(status) ? "stop"
        : event ? "done" : current ? "active" : "waiting";
      return <li key={role} data-tone={tone} aria-current={current?"step":undefined}>
        <span>{role}</span>
        <strong>{names[role]?.trim() || "—"}</strong>
        <small>{status}</small>
      </li>;
    })}
  </ol>;
}

function Budget({q,budget,estimate}:any) {
  const amounts=q??estimate;
  return <>
    <div className="ex-money">{["배정예산","승인 확정액","상신 중 예약액","현재 가용예산"].map((k,i)=>
      <div key={k}>{k}<strong>{won(budget?.[["amount","committed","reserved","available"][i]])}</strong></div>)}</div>
    {amounts && <div className={"ex-line ex-note "+(q?.over ? "over":"")}><b>신청 후 예상 잔여예산　{won(amounts.remaining)}</b>
      <b>예상 초과액　{won(amounts.excess)}</b>{q&&<b>{q.over ? "예산초과" : "일반"} · {q.final} 전결</b>}</div>}
  </>;
}

export default function Expense({initial, close, inline=false}:any) {
  const [book, setBook]=useState<any>();
  const [doc, setDoc]=useState<any>(()=>{
    if (!inline) return fresh(initial.fields);
    const profile=readProfile();
    return fresh({applicant:profile.name||"", department:profile.department||"", ...initial.fields});
  });
  const [page, setPage]=useState(initial.plan?"plan":"form");
  const [busy, loading]=useState(false);
  const [message, notify]=useState("");
  const [failure, fail]=useState("");
  const [dirty, change]=useState(false);
  const [checked, confirm]=useState(false);
  const [consent, agree]=useState(false);
  const [reason, explain]=useState("");
  const [attempt, tried]=useState(0);
  const [assessment, assess]=useState<any>(null);
  const [peek, show]=useState(false);
  const [suggestion, suggest]=useState<any>();
  const [localErrors, invalidFiles]=useState<string[]>([]);
  const popup=useRef<HTMLDialogElement>(null);
  const sheet=useRef<HTMLElement>(null);
  const fieldId=(key:string)=>inline ? "ex-"+doc.id+"-"+key : "ex-"+key;
  const requestedYear=Number(initial.fields.date?.slice(0,4));
  const year=book?.year ?? (inline && requestedYear>=2026 && requestedYear<=2030 ? requestedYear : 2027);
  const refresh=async(y=year)=>setBook(await api("/workspace?year="+y));
  const run=async(fn:()=>Promise<any>, success="")=>{
    if (busy) return;
    loading(true); notify("");fail("");
    try {await fn();notify(success)}
    catch(e:any) {
      fail(e.name==="TypeError" ? "연결이 끊겼습니다. 재시도 전 문서함에서 결과를 확인하세요." : e.message);
      if(e.body?.document) setDoc(e.body.document);
    } finally {loading(false)}
  };
  const reset=()=>{confirm(false);agree(false);explain("");tried(0);show(false);suggest(null);assess(null)};
  const display=(d:any)=>{reset();setDoc(d);change(false);setPage("form");invalidFiles([])};
  const discard=()=>!dirty || window.confirm("저장하지 않은 입력을 닫을까요?");
  const leave=()=>{if(!busy&&discard()) close()};
  useEffect(()=>{
    popup.current?.showModal();
    void run(()=>refresh());
    return ()=>popup.current?.close();
  },[]);
  const open=(id:string)=>run(async()=>{
    if(!discard())return;
    const d=await api("/documents/"+id);
    await refresh(d.year);display(d);
  });
  const f=doc.fields;
  const url="/documents/"+doc.id;
  const p=doc.preview;
  const draft=doc.status==="작성 중";
  const edit=draft&&!p&&!peek;
  const b=book?.rows[f.code];
  const valid=/^[0-9]{1,30}$/.test(f.amount)&&BigInt(f.amount)>0n;
  const remaining=valid&&b ? BigInt(b.available)-BigInt(f.amount) : null;
  const estimate=remaining==null?null:{remaining,excess:remaining<0n?-remaining:0n};
  const q=p?.quote ?? assessment;
  const errors: Record<string,string>={};
  for(const [key,label] of Object.entries(labels)) if(key!=="reason"&&key!=="vendor"&&!f[key]?.trim()) errors[key]=label+" 항목을 입력해 주세요.";
  if (!valid) errors.amount="1원 이상의 정수를 입력해 주세요.";
  if(!f.date.startsWith(year+"-") || !/^\d{4}-\d\d-\d\d$/.test(f.date) || isNaN(Date.parse(f.date))) errors.date=year+"년의 날짜를 선택하세요.";
  if(!b)errors.code=f.code?"해당 연도 계정의 예산을 먼저 등록해 주세요.":"비용 계정을 선택해 주세요.";
  if(q?.over&&!f.reason.trim())errors.reason="예산초과 사유를 입력해 주세요.";
  if(!doc.files.length||doc.errors.length||localErrors.length)errors.files=doc.errors.length||localErrors.length?"업로드 오류를 해결하세요.":"증빙을 1개 이상 첨부해 주세요.";
  const first=Object.keys(errors)[0];
  const jump=(key:string)=>document.getElementById(fieldId(key))?.focus();
  const suggestedPurpose=inline && initial.suggested_purpose && f.purpose===initial.fields.purpose;
  const update=(k:string,v:string)=>{
    if(k==="amount"||k==="code"){assess(null);tried(0)}
    const fields={...f,[k]:v};
    if(k==="code"&&suggestedPurpose)fields.purpose="";
    change(true);setDoc({...doc,fields});suggest(null);notify("");fail("");
  };
  const save=async(n:number)=>{
    const d=await api("/drafts",{id:doc.id,year,revision:doc.revision,fields:f,step:n});
    setDoc(d);change(false);return d;
  };
  async function beginSubmission(){
    tried(1);
    const focusAfterCheck=(key:string)=>requestAnimationFrame(()=>jump(key));
    if(!valid||!book.accounts[f.code]){focusAfterCheck(first);return}
    const latest=await api("/submission-check",{year,code:f.code,amount:f.amount});
    assess(latest);
    const missing=Object.keys(errors).find(key=>key!=="reason"&&key!=="files"&&key!=="code");
    if(missing){focusAfterCheck(missing);return}
    if(latest.over&&(!assessment?.over||!f.reason.trim())){
      focusAfterCheck("reason");
      return;
    }
    if(errors.files){focusAfterCheck("files");return}
    const d=await save(2);
    display(await api(url+"/preview",{revision:d.revision}));
    popup.current?.scrollTo(0,0);
    sheet.current?.scrollIntoView({block:"start"});
  }
  const mutate=(path:string,body:any)=>run(async()=>{
    const next=await api(url+path,{revision:doc.revision,...body});
    display(next);await refresh(next.year);
  });
  const decide=(action:string)=>mutate("/action",{action,stage:doc.stage,reason});
  const handleFiles=async(files:File[])=>{
    let current=doc;
    for(const file of files){
      const sum=current.files.reduce((n:number,r:any)=>n+r.size,0);
      const warning=!/\.(pdf|jpe?g|png)$/i.test(file.name) ? "PDF, JPG, JPEG, PNG만 가능합니다."
        : !file.size ? "빈 파일입니다." : file.size>5242880 ? "파일당 최대 5 MiB입니다."
        : current.files.length>=5 ? "증빙은 최대 5개입니다."
        : sum+file.size>20971520 ? "합계 20 MiB를 초과합니다." : "";
      if(warning){invalidFiles(old=>[...old,file.name+" · "+warning]);continue}
      if(!current.revision) current=await save(0);
      const data=new FormData();data.append("file",file);
      try {
        current=await api(url+"/files?revision="+current.revision,data);
      }catch(e:any){
        if(!e.body?.document) throw e;
        current=e.body.document;
      }
      setDoc({...current,fields:f});
    }
  };
  const removeFile=(id:string)=>run(async()=>{
    const changed=await api(url+"/files/"+id+"?revision="+doc.revision,undefined,"DELETE");
    setDoc({...changed,fields:f});
    if(!changed.files.length)tried(1);
  });
  const n=doc.notice;
  const mailState=n?.state ?? (q?.over?"미요청":q?"대상 아님":"미판정");
  const stage=doc.stage ? doc.stage+" 대기" : draft ? "상신 전":"종료";
  const send=(command:string)=>mutate("/notice",{command,confirmed:true});
  const handler=book?.role==="담당자";
  const canAct=doc.status==="상신" && !doc.blocked && doc.stage===book?.role && (!q?.over||mailState==="발송 완료");
  const access=(key:string)=>edit && (key!=="reason"||q?.over);
  function field(k:string){
    const label=labels[k as keyof typeof labels];
    const error=attempt&&errors[k];
    const props={id:fieldId(k),value:f[k],onChange:(e:any)=>update(k,e.target.value), "aria-invalid":!!error};
    return <div className={["purpose","reason"].includes(k)?"wide ex-field":"ex-field"} key={k}>
      <label htmlFor={props.id}>{label} {access(k)&&(k==="vendor" ? "(선택)" : <em>*</em>)}</label>
      {!access(k)?<div className="ex-read">{k==="code"&&f.code?f.code+" "+(book.accounts[f.code]??""):k==="amount"?won(f[k]):f[k]||"—"}</div>
        :k==="code"?<select {...props}><option value="">계정 선택</option>{Object.entries<string>(book.accounts).map(([code,name])=>
          <option key={code} value={code}>{code} {name}</option>)}</select>
        :k==="purpose"||k==="reason"?<><textarea rows={3} {...props}/>
          {k==="purpose"&&suggestedPurpose&&<small>비용 계정으로 제안한 문구입니다. 실제 지출 목적에 맞게 수정해 주세요.</small>}
          {f[k].trim() && <button onClick={()=>run(async()=>suggest({k,...await api("/polish",{text:f[k]})}))}>문장 정리 제안</button>}
          {suggestion?.k===k && <p>{suggestion.text} <button onClick={()=>update(k,suggestion.text)}>제안 반영</button></p>}</>
        :<input {...props} type={k==="date"?"date":"text"} inputMode={k==="amount"?"numeric":undefined}/>}
      {error?<span className="bad">{error}</span>:null}
    </div>;
  }
  function printForm(){
    const target=sheet.current;
    if(target)target.dataset.print="true";
    try { window.print() } finally { if(target)delete target.dataset.print }
  }
  const content=<>
    <div className="ex-top">
      {!inline&&<div className="ex-line"><strong>Office Chatbot　/　지출결의</strong><span>1인 역할 실습 · 실제 사용자 인증 없음</span>
      <button onClick={leave} disabled={busy}>닫기 ×</button></div>}
      {book && <div className="ex-line">{inline ? <small>1인 역할 실습 · 실제 사용자 인증 없음</small> : <div className="ex-buttons">
        {[["form","지출결의서"],["list","문서함"],["plan","사업계획"]].map(([id,title])=>
          <button key={id} disabled={busy} aria-pressed={page===id} onClick={()=>{
            setPage(id);fail("");notify("");void run(()=>refresh());
          }}>{title}</button>)}
        <button disabled={busy||!handler} onClick={()=>{if(discard()){display(fresh());fail("");notify("")}}}>＋ 새 문서</button>
      </div>}<div className="ex-buttons">
        <label>예산연도 <select value={year} disabled={busy || (inline && doc.revision>0)} onChange={e=>{
          if(inline){
            const y=Number(e.target.value);
            void run(async()=>{await refresh(y);reset();change(true)});
            return;
          }
          if(discard()){const y=Number(e.target.value);void run(async()=>{await refresh(y);setDoc(fresh());reset();change(false)})}
        }}>{[2026,2027,2028,2029,2030].map(v=><option key={v}>{v}</option>)}</select></label>
        <label>실습 역할 <select value={book.role} disabled={busy} onChange={e=>{
          const role=e.target.value;void run(async()=>{await api("/role",{role});await refresh();confirm(false);agree(false)})
        }}>{roles.map(r=><option key={r}>{r}</option>)}</select></label>
      </div></div>}
      {busy&&<p role="status">처리 중입니다. 중복 요청하지 마세요.</p>}
      {failure&&<div className="ex-error" role="alert">{failure}
        {!book&&<button disabled={busy} onClick={()=>run(()=>refresh())}>다시 불러오기</button>}
      </div>}
      {message&&<p role="status">{message}</p>}
    </div>
    <fieldset disabled={busy} className="ex-body">
    {book&&page==="plan"&&<Plan key={year} book={book} busy={busy} run={run} refresh={refresh}/>}
    {book&&page==="list"&&<>
      <div className="ex-line"><h2>문서함 · 전체 이력</h2><button onClick={()=>run(()=>refresh())}>새로고침</button></div>
      {!book.docs.length&&<div className="ex-note">저장된 문서가 없습니다. 담당자 역할로 새 문서를 작성하세요.</div>}
      {book.docs.map((d:any)=><button key={d.id} className="ex-list" onClick={()=>open(d.id)}>
        <b>{d.number} · v{d.version}</b><span>{book.accounts[d.code]}　{won(d.amount)}</span>
        <span>{d.status}　{d.stage && d.stage+" 대기"}　{d.mail}</span><span>열기 →</span></button>)}
    </>}
    {book&&page==="form"&&<>
      <div className="ex-line"><h2>지출결의서{inline&&edit?" 초안":""}</h2><b className={q?.over?"bad":"ex-accent"}>{q ? (q.over?"예산초과":"일반")+" / "+q.final+" 전결":"기본 · CFO 전결"}</b></div>
      {inline&&edit&&<div className="ex-summary">
        <strong>{f.date || "날짜 미입력"}　·　{book.accounts[f.code]||"계정 미선택"}　·　{won(f.amount)}</strong>
        {Object.keys(errors).some(k=>k!=="files")&&<small>입력 필요　{Object.keys(errors).filter(k=>k!=="files").map(k=>labels[k as keyof typeof labels]).join(", ")}</small>}
      </div>}
      <p>{doc.number ?? "최초 저장 시 번호 부여"}　·　문서 버전 {doc.version}　·　작성일 {doc.created ?? new Date().toLocaleDateString("ko-KR")}　·　{doc.status}　·　{stage}</p>
      {draft&&!inline&&<div className="ex-steps">{["작성·증빙첨부","상신·최종 확인","순차 결재"].map((s,i)=>
        <span key={s} aria-current={(p?1:0)===i?"step":undefined}>{i+1} {s}</span>)}</div>}
      {edit&&!!attempt&&first&&<div className="ex-error" role="alert"><b>다음 항목을 확인해 주세요.</b>
        {Object.entries(errors).map(([k,v])=><button key={k} onClick={()=>jump(k)}>{v}</button>)}</div>}
      {doc.blocked&&<p className="ex-error">{doc.blocked}</p>}
      <h3>01　결재선　<small>전결규정 {q?.rule??book.rule} · CFO 안내 메일 {mailState}</small></h3>
      <Signatures doc={doc} q={q} names={q?.names??{...book.names,담당자:f.applicant}}/>
      <h3>02　기본정보　<small>부가세 포함 총액 · 원 단위 정수</small></h3>
      <div className="ex-fields">{Object.keys(labels).filter(k=>k!=="reason").map(field)}</div>
      <h3>03　예산 현황　<small>{year}년 · 예산 버전 {q?.version ?? b?.version ?? "—"} {p?"· 검토 시점":""}</small></h3>
      {f.code&&!b&&!q&&<p className="ex-error">사업계획에서 이 계정의 예산을 등록하세요.</p>}
      <Budget q={q} budget={q??b} estimate={estimate}/>
      {q?.over && <>{edit&&<p className="bad" role="status">가용예산을 초과해 CEO 결재가 필요합니다. 초과 사유를 입력한 뒤 상신을 다시 눌러 주세요.</p>}{field("reason")}</>}
      {doc.latest&&<details><summary>최신 재검증 금액 · 본 건 예약 제외</summary><Budget q={doc.latest} budget={doc.latest}/></details>}
      <h3>04　증빙첨부 <em>*</em>　<small>{doc.files.length} / 5개 · {size(doc.files.reduce((v:number,r:any)=>v+r.size,0))} / 20 MiB</small></h3>
      <div id={fieldId("files")} tabIndex={-1} className={attempt&&errors.files?"ex-error":"ex-note"}>
        {localErrors.map((error,i)=><div className="ex-line bad" key={i}>{error}
          {edit&&<button onClick={()=>invalidFiles(items=>items.filter((_,index)=>i!==index))}>오류 파일 제거</button>}</div>)}
        {doc.files.map((r:any)=><div key={r.id} className="ex-line"><a href={base+url+"/files/"+r.id}>{r.name} · {size(r.size)}</a>
          {edit&&<button onClick={()=>removeFile(r.id)}>삭제</button>}</div>)}
        {doc.errors.map((r:any)=><div className="ex-line bad" key={r.id}>{r.name} · {r.message}
          {edit&&<button onClick={()=>removeFile(r.id)}>오류 파일 제거</button>}</div>)}
        {edit&&<input type="file" accept=".pdf,.jpg,.jpeg,.png" multiple onChange={e=>{
          const files=Array.from(e.target.files??[]);e.target.value="";void run(()=>handleFiles(files))
        }}/>}
        {attempt&&errors.files?<p className="bad">{errors.files}</p>:null}
        <small>PDF, JPG, JPEG, PNG · 파일당 5 MiB 이하 · 증빙 원본은 자동 삭제 없이 별도 보관합니다.</small>
      </div>
      {p&&<div className="ex-note">
        <h3>{draft?"최종 확인":"상신 당시 검토본"} · 담당자 → 팀장 → CFO{q.over?" → CEO":""}</h3>
        <a target="_blank" rel="noreferrer" href={base+url+"/pdf?preview="+p.id}>{p.pdf.name} · PDF 열기 ↗</a>
        {p.mail&&<>
          <p><b>발신</b>　{p.mail.sender||"Gmail 탭에서 계정 연결 후 다시 검토하세요."}</p>
          <p><b>CFO 수신</b>　{p.mail.to}</p><p><b>제목</b>　{p.mail.subject}</p>
          <pre>{p.mail.body}</pre>
          <p>지출결의서 PDF 한 개만 첨부합니다. 증빙은 이름만 전달됩니다.</p>
        </>}
      </div>}
      {draft&&!handler&&<p className="ex-error">담당자 역할로 전환해야 작성과 상신이 가능합니다.</p>}
      {draft&&handler&&<div className="ex-controls">
        {p&&<>
          <label><input type="checkbox" checked={checked} onChange={e=>confirm(e.target.checked)}/> 예시 자료만 사용했으며 문서와 결재 경로, 증빙을 최종 확인했습니다.</label>
          {q.over&&<label><input type="checkbox" checked={consent} onChange={e=>agree(e.target.checked)}/> 수신 주소와 메일 내용, 첨부 PDF를 확인하고 실제 Gmail 발송에 동의합니다.</label>}
        </>}
        <div className="ex-buttons">
          {peek?<button onClick={()=>show(false)}>작성으로 돌아가기</button>:<>
            {p&&<button onClick={()=>run(async()=>display(await save(0)))}>수정하기</button>}
            {edit&&<><button onClick={()=>run(()=>save(0),"초안을 저장했습니다.")}>초안 저장</button>
              <button onClick={()=>show(true)}>작성 중 미리보기</button>
              <button className="strong" onClick={()=>run(beginSubmission)}>상신</button></>}
            {p&&<button onClick={()=>mutate("/preview",{})}>검토본 새로고침</button>}
            {p&&<button className="strong" disabled={!checked||q.over&&(!consent||!p.mail.sender)}
              onClick={()=>mutate("/submit",{preview:p.id,confirmed:checked,consent})}>
              {q.over?"예산초과 품의 상신 및 CFO 메일 발송":"일반 지출결의 상신"}</button>}
          </>}
        </div>
      </div>}
      {n&&<div className="ex-note"><b>{doc.status==="상신"?"상신 완료":doc.status} / CFO 메일 {n.state}</b>
        <p>{n.message} {n.receipt&&"· 접수 ID "+n.receipt}</p>
        {doc.status==="상신"&&n.state!=="발송 완료"&&<p>메일 완료 전에는 결재가 보류됩니다.</p>}
        {doc.status==="상신"&&handler&&<>
          {n.prompt&&<><p>{n.prompt.message} {n.prompt.question}</p>
            <button onClick={()=>send("allow")}>{n.prompt.allow}</button><button onClick={()=>send("deny")}>{n.prompt.deny}</button></>}
          {["발송 실패","발송 대기"].includes(n.state)&&<button onClick={()=>{
            if(window.confirm("수신자와 첨부 내용을 다시 확인하셨나요? 메일만 실제 발송합니다."))send(n.state==="발송 대기"?"send":"retry")
          }}>{n.state==="발송 대기"?"대기 메일 발송":"메일만 다시 보내기"}</button>}
        </>}
      </div>}
      {!draft&&<div className="ex-controls">
        {doc.events.map((event:any,i:number)=><p key={i}>{event.at} · {event.role} {event.actor} · {event.action} {event.reason}</p>)}
        {doc.status==="상신"&&<p>현재 단계　{stage} · {canAct?"처리 가능":"담당 역할과 선행 조건을 확인하세요."}</p>}
        {canAct&&<><textarea placeholder="반려 시 사유 필수" value={reason} onChange={e=>explain(e.target.value)}/>
          <div className="ex-buttons"><button disabled={!reason.trim()} onClick={()=>decide("reject")}>반려</button>
            <button className="strong" onClick={()=>decide(q.final===doc.stage?"approve":"review")}>{q.final===doc.stage?"최종 승인":"검토 통과"}</button></div></>}
        <div className="ex-buttons"><button onClick={()=>open(doc.id)}>최신 상태 확인</button>
          {handler&&doc.status==="상신"&&<button onClick={()=>{if(window.confirm("상신을 취소하고 예산 예약을 해제할까요? 발송한 메일은 회수되지 않습니다."))decide("cancel")}}>상신 취소</button>}
          {handler&&["취소","반려"].includes(doc.status)&&<button onClick={()=>doc.next?open(doc.next):decide("revise")}>{doc.next?"다음 버전 열기":"새 버전으로 수정"}</button>}
        </div>
      </div>}
      {(!draft||peek||p)&&<button className="ex-print" onClick={printForm}>현재 양식 인쇄</button>}
    </>}
    </fieldset>
  </>;
  if(inline)return <section className="ex ex-inline" aria-label="지출결의서" ref={sheet}>{content}</section>;
  return <dialog ref={popup} className="ex" aria-label="지출결의 실습" onCancel={e=>{e.preventDefault();leave()}}>{content}</dialog>;
}
