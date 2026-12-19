"""Translate the user command (never tool output) into a bounded, ordered plan."""
import re
from pathlib import Path

from ..agents import gmail, report
from ..api.schemas import Task
from . import planner
from .state import Flow

ACTIONS = {
    "expense": ("expense", "지출결의 초안 작성", "expense_fields"),
    "rag": ("rag", "규정 검색", "citations"),
    "form": ("rag", "지정 양식 검색", "form_citations"),
    "search": ("gmail", "받은메일 검색", "mail_result"),
    "report": ("report", "보고서 작성", "docx"),
    "reuse": ("report", "이전 보고서 확인", "docx"),
    "draft": ("gmail", "메일 초안", "letter"),
    "send": ("gmail", "메일 발송", "receipt"),
    "chat": ("chat", "일반 답변", "answer"),
}
DOCUMENT = r"보고서|보고문|신청서|정산서|리포트|report"
POLICY = (r"사내\s*규정|규정집?|취업\s*규칙|사규|복무|연차|반차|휴가|재택|복지|경조|"
          r"근무|출장비|수당|휴직|퇴직|병가|지각|근태|유급|휴게|초과근로|야근|육아|포상|징계|급여|휴일")
PREVIOUS = r"방금|직전|앞서|이전|아까|위의|해당|작성한|만든|생성한|그\s*보고서"


def matches(command: str, templates: list[dict]) -> list[str]:
    """Prefer a literal file or full title, then the purpose of the form."""
    text = report.normalized(command)
    exact = [t["name"] for t in templates if t["name"].casefold() in command.casefold()]
    if exact:
        return exact
    titles = [(report.normalized(Path(t["name"]).stem), t["name"]) for t in templates]
    found = [(stem, name) for stem, name in titles if stem and stem in text
             and not re.fullmatch(DOCUMENT, stem)]
    if found:
        return [name for stem, name in found if not any(stem != other and stem in other for other, _ in found)]
    return report.related_forms(text, templates)


def validate(tasks: list[Task]):
    seen = set()
    for task in tasks:
        if (task.id not in ACTIONS or task.id in seen or not set(task.depends_on) <= seen
                or (task.agent, task.label, task.expected) != ACTIONS[task.id]):
            raise ValueError("invalid plan")
        seen.add(task.id)
    if not seen or {"send", "draft"} <= seen or {"report", "reuse"} <= seen:
        raise ValueError("ambiguous plan")


def local_intent(flow: Flow, choices: list[str]) -> planner.Proposal:
    """Fast path for clear instructions and fallback if the model is unavailable."""
    text = flow.command

    def has(pattern):
        return bool(re.search(pattern, text, re.I))

    mail = has(r"메일|gmail|e-?mail|발신자|수신자|@|편지함|답장|회신")
    doc = has(DOCUMENT + r"|신고서|서류|기안|품의서|계획서|결재서") or bool(flow.material)
    write = has(r"작성|만들|만드|써\s*줘|생성|출력|채워|준비|올려|부탁|초안|꾸려|발급|기안")
    apply = has(r"(?:신청|정산|신고|상신|결재)\s*(?:해|할래|하고\s*싶|하려|부탁|좀|$)")
    question = has(r"가능|될까|되나|되나요|할\s*수|어떻게|방법|언제|기한|절차|몇\s*(?:일|시간)|얼마|궁금|알려|찾아|[?？]")
    named = any(report.normalized(Path(name).stem) in report.normalized(text) for name in choices)
    wants_report = doc or apply or (bool(choices) and (write or named or has(r"양식|서식")))
    inbox = (mail and has(
        r"(?:메일|gmail|편지함).{0,24}(?:찾|검색|조회|보여|내역|목록|요약|확인)|수신한|받은\s*메일|보낸\s*.*메일|"
        r"(?:메일|gmail)(?:을|로|에서|들)?\s*(?:기반|바탕|참고|분석|중에서)"
    )) or (doc and has(r"최근\s*문의|발신자|고객\s*문의[를을]|메일(?:에서|들을|을)\s*.*보고서|.+메일로\s*.*보고서"))
    deliver = explicit_send(text) and (mail or wants_report or has(r"에게|한테|주소로|팀장님?께"))
    ref = (has(PREVIOUS) and wants_report) or (
        has(r"그걸|이걸|그거|이거|그\s*파일|첨부해") and bool(flow.previous and flow.previous.report_result))
    reuse = ref and deliver and not flow.material and not has(
        r"새로|다시\s*작성|작성하고|만들어|(?:작성한|생성한|만든)\s*(?:후|뒤|다음)")
    make = wants_report and (write or apply or deliver or flow.material or not (question or inbox))
    if question and not (apply or deliver or has(r"작성해|작성하고|만들어|써\s*줘|채워|신청해|준비해")):
        make = False
    if mail and not doc and not apply and has(r"메일.*(?:작성|초안|써|다듬)|안내\s*메일"):
        make = False
    policy = (has(POLICY + r"|별지|양식|서식") and
              (not (make or mail or reuse) or has(r"규정|사규|기준|근거|규칙|조항|제도|정책|확인하고|신청\s*방법")))
    if flow.previous and flow.previous.rag_result and has(r"^(그럼|그러면|그 경우|그건|그렇다면)") and not make:
        policy = True
    if inbox and not has(r"규정.*(?:반영|적용|참고|확인하고|근거|바탕)"):
        policy = False
    if has(r"규정\s*(?:검색)?\s*(?:없이|제외)"):
        policy = False
    linked = policy and not make and has(r"(?:규정|조항|제도|기준).*(?:양식|서식|지정한\s*신청서)")
    draft = mail and (not inbox or has(r"초안|답장|회신|메일\s*(?:을|로)?\s*작성"))
    return planner.Proposal(policy=policy, linked_form=linked, inbox=inbox,
                            document="reuse" if reuse else "create" if make else "none",
                            candidates=[], letter="send" if deliver else "draft" if draft else "none",
                            policy_phrase="", inbox_phrase="")


def explicit_send(text: str):
    if re.search(r"(?:발송|전송|보내|송부|전달).{0,8}(?:말|않|금지|없이|제외|취소|하지\s*마)|"
                 r"초안\s*만|작성만|미리보기만|보내지\s*마|보낼\s*(?:이?메일|편지|초안)", text):
        return False
    return bool(re.search(r"보내|발송|전송|송부|전달해|전달하|전달\s*부탁|부쳐|공유해", text))


def steps_for(plan: planner.Proposal):
    steps = []
    if plan.policy:
        steps.append("rag")
    if plan.linked_form:
        steps.append("form")
    if plan.inbox:
        steps.append("search")
    if plan.document != "none":
        steps.append("report" if plan.document == "create" else "reuse")
    if plan.letter != "none":
        steps.append(plan.letter)
    return steps


async def plan(flow: Flow, templates: list[dict]):
    text = flow.command
    if re.search(r"지출\s*결의|예산\s*초과\s*품의|사업\s*계획\s*(?:예산|등록|조회|수정)|계정별\s*예산", text) and not re.search(
            r"(?:절차|방법|규정)\s*(?:을|이|은)?\s*(?:알려|뭐|궁금|검색|조회|[?？])", text):
        steps = ["expense"]
        if re.search(r"(규정|사규).*(확인|참고|검색|따라|근거)", text):
            steps.insert(0, "rag")
        for i, key in enumerate(steps):
            agent, label, expected = ACTIONS[key]
            flow.view.tasks.append(Task(id=key, agent=agent, label=label, expected=expected, depends_on=steps[:i]))
        validate(flow.view.tasks)
        return
    choices = matches(text, templates)
    intent = local_intent(flow, choices)
    local = steps_for(intent)
    has_file = bool(flow.previous and flow.previous.report_result)
    # Resolve direct requests locally. For mixed tasks and unfamiliar wording, let
    # the model propose a plan using only the user's command and available titles.
    consult = (not local or len(local) > 1 or (local == ["report"] and not choices)
               or (local == ["rag"] and not re.search(r"규정|기준|몇|얼마|언제|가능|신청할 수|알려|방법|[?？]", text))
               or (local == ["draft"] and not re.search(r"메일|답장|회신|초안", text)))
    proposed = await planner.propose(text, templates, has_file) if consult and not flow.material else None
    if proposed:
        # Keep authority over side effects, existing files and explicit user requirements.
        if proposed.inbox and not re.search(r"메일|gmail|편지함|받은|수신|발신|문의|보낸|인박스", text, re.I):
            proposed.inbox = False
        if proposed.letter != "none" and not re.search(
                r"메일|초안|답장|회신|보내|전달|발송|송부|전송|편지|gmail|e-?mail|@", text, re.I):
            proposed.letter = "none"
        elif proposed.letter == "send" and not explicit_send(text):
            proposed.letter = "draft"
        if proposed.document == "reuse" and (not has_file or intent.document != "reuse"):
            proposed.document = intent.document
        if intent.document == "reuse":
            proposed.document = "reuse"
        elif intent.document == "create" and (choices or re.search(DOCUMENT, text)):
            proposed.document = "create"
        if intent.letter == "send":
            proposed.letter = "send"
        if intent.policy and re.search(r"규정|기준|근거|사규|조항", text):
            proposed.policy = True
        if intent.inbox and re.search(r"받은|검색|찾아|문의|발신자", text):
            proposed.inbox = True
        if steps_for(proposed):
            intent = proposed
        if intent.document == "create" and not choices and not generic_report(text):
            choices = list(dict.fromkeys(templates[i-1]["name"] for i in intent.candidates))
            if re.search(r"통계|현황|집계|소진율|사용률|추이|분석|대장", text):
                choices = [name for name in choices if "신청서" not in name]
        if intent.policy and intent.policy_phrase and not intent.linked_form:
            flow.policy_text = gmail.ADDRESS.sub("", intent.policy_phrase).strip()
        if intent.inbox and intent.inbox_phrase:
            flow.search_text = search_query(intent.inbox_phrase)

    if intent.document == "create":
        if not choices and generic_report(text):
            flow.candidates = [t["name"] for t in templates]
        elif len(choices) == 1:
            flow.template = choices[0]
        else:
            flow.candidates = choices
    elif intent.document == "reuse" and len(choices) == 1:
        flow.template = choices[0]
    steps = steps_for(intent) or ["chat"]
    for i, key in enumerate(steps):
        agent, label, expected = ACTIONS[key]
        flow.view.tasks.append(Task(id=key, agent=agent, label=label, expected=expected,
                                    depends_on=[] if key in ("rag", "search") else steps[:i]))
    validate(flow.view.tasks)


def next_task(flow: Flow):
    validate(flow.view.tasks)
    done = {t.id for t in flow.view.tasks if t.status == "completed" and t.evidence}
    return next((t for t in flow.view.tasks if t.status == "queued" and set(t.depends_on) <= done), None)


def policy_query(flow: Flow):
    if flow.policy_text:
        return flow.policy_text
    text = gmail.ADDRESS.sub("", flow.command)
    if any(task.id == "form" for task in flow.view.tasks):
        return re.split(r"(?<=규정)과|(?<=규정)을|거기서|지정한", text)[0] + " 및 해당 별지 번호를 알려줘."
    if len(flow.view.tasks) > 1:
        text = re.split(r"바탕으로|기반으로|반영한|참고해|적용해|따라|검색하고|확인하고|찾아서|알려주고|메일로|이메일로|[\w]+에게", text)[0]
        text = re.split(r"(?:보고서|신청서|정산서)", text)[0]
        text = text.rstrip(" 을를,") + "에 관한 사내규정과 적용 기준을 알려줘."
    return text


def search_query(text: str):
    text = re.split(r"(?:이?메일)(?:로|을|에서|들| 기반)|(?:를|을)\s*(?:[\w]+\s*)?보고서|찾아서|찾고|검색하고", text)[0]
    return re.sub(r"(?:이?메일|을|를)\s*$", "", text).strip()


def generic_report(text: str) -> bool:
    return bool(re.search(r"(?:^|문의[를을]|메일로|자료로|실적으로|바탕으로|기반으로)\s*(?:보고서|신청서|서류)", text))
