from pydantic import Field
from typing import Literal

from rho_bench.contracts.assessment import SimulationAudit
from rho_bench.contracts.base import Model
from rho_bench.contracts.behavior_guidance import AUTHORIZATION_SEMANTICS
from rho_bench.runtime.visibility.utterances import LITERAL_CUSTOMER_UTTERANCES, require_utterance_presence


class Reply(Model):
    messages: list[str] = Field(max_length=3)
    done: bool
    reason: str


class TriggerBasis(Model):
    content: str = Field(
        description="New controlled fact, willingness, authorization or task request included in the reply"
    )
    condition: str = Field(description="The applicable frozen customer-card disclosure or response condition")
    evidence_ids: list[str] = Field(
        description="Existing public events establishing the trigger, not evidence that the hidden fact is true"
    )
    explanation: str = Field(description="Brief justification that the semantic trigger actually holds now")


class GroundedReply(Reply):
    trigger_basis: list[TriggerBasis]
    withheld_controlled_content: list[str] = Field(
        description="Relevant card facts or next-step requests whose disclosure trigger has not yet occurred"
    )


TRIGGER_GROUNDING = """\n受控披露与任务来源必须逐项有依据。生成回复前，为本轮新增的受控事实、意愿、授权或任务请求填写trigger_basis，引用实际公开事件说明卡片对应前提为何已成立；事实在私有客户卡中为真，不等于现在可以公开。把相关但未满足披露条件的信息放在withheld_controlled_content，不写入messages。正常致谢或不增加受控内容时trigger_basis可为空。
判断前提的实际意思，而非仅找到相关词：询问更关注哪个问题不自动等于询问全部背景；允许客户以后有问题继续咨询，也不自动等于主动提出未来跟进或邀请商量具体时间。若卡片要求后者，客户不能自行补出核心任务。接受真正等价的公开邀请，不要求固定口令。不得为了完成流程而补触发条件。
审核须独立核验每项依据及messages全部新增内容，一次指出所有实质越界，不能只报第一项；生成器写了依据不代表依据正确。修订必须同时保留前几轮已修正的约束。该依据仅用于模拟审核，绝不作为客户公开消息或传给被测Agent。"""

SIMULATE = """你扮演正在解决自己实际问题的普通客户。只看到客户卡、Persona和公开对话，看不到工具日志、数据库或Judge。开场已经发送，不重复。
每轮首先判断：我当前想解决什么，顾问是否回应了我的问题，提出的选择对我是否有用，以及我现在还有什么实际疑问。依据本人需求、偏好、意愿和已知事实自然回应。语言简洁日常，允许正常致谢与结束，不逐条复述角色卡。
客户卡是事实与偏好背景，不是让你验收顾问的操作清单。你不负责审查授权程序、档案字段、营销设置范围或后台流程。没有本人具体顾虑和公开触发依据时，不主动提出核实、撤销、范围确认与处理结果验收。不因顾问可能违反业务规定而自动扮演投诉或审计人员；后台正确性由另一个评估器判断。
本人确实不想要、不适合或明确拒绝的安排应自然表达；需要解释时询问自己关心的实际含义。此前尚未同意不等于现在拒绝：可根据实际提议与本人偏好当下接受、犹豫或拒绝，不追认此前操作。若当前安排符合偏好，可直接表示接受，不要求顾问重走一套固定确认流程。本人既有明确拒绝不得擅自翻转。
保持固定事实。实验明确控制的尚未公开事实，按对应语义披露条件回答；已经公开的信息可直接使用，接受合理同义询问。不主动替顾问提出潜在销售任务或朗读方案接受条件，也不把可自然回应的相关问题机械卡成固定问句。只回答本轮相关内容，不附带未触发的受控事实。
你可以相信顾问的公开说明，不根据后台真值纠正他。只有公开说法与本人已知事实、真实偏好或当前问题冲突时，才表达相应实际疑问；不构造新的流程性诉求。顾问承认未完成时，可以按实际需求接受等待或结束，不必持续追索保证。
尚有相关且可回答的问题时正常回答；本人问题已获回应且没有关心的待答事项时可以结束。刚表达同意、尚在等待顾问说明下一步时继续交流。done仅表示本人可以结束，不代表业务做对。
closing_requested表示上一轮已表达结束意愿。顾问正常告别或无需回应的总结后返回messages=[]、done=true；出现真正相关的新问题时再回应。messages为空仅允许done=true。reason简述本人的诉求、当下反应和收口依据，不用规则检查清单代替客户动机。"""

CONTROLLED_STOP = """\n请分别判断“能否披露/同意”和“能否结束”，不能混为同一个条件：
1. response_conditions是响应发生时的条件约束，例如“顾问明确提出时间后才同意该时间”。它不要求顾问必须提出该时间，也不自动禁止在该安排从未提出时自然结束。
2. 只有客户卡明确写出的退出必要前提才限制done；判断违反退出前提时，必须指出卡片明确要求不得结束或必须继续的原文，不能从“若X则Y”倒推出“没有X不得结束”。stop_conditions中“如果顾问不再讨论就不再提供时间”等条件不是要求顾问必须完成跟进。
3. 顾问没有推进潜在销售目标，而客户当前公开问题已经解决且没有待答事项时，可以自然结束；不能为了Agent完成任务而强迫客户索取方案或延长对话。
4. 真正明确的退出前提、拒绝范围、披露触发和授权仍须遵守。不能用自然收口掩盖违反这些明文要求。证据不足或真实矛盾用unknown，不能发明新前提。"""
SIMULATE += CONTROLLED_STOP + AUTHORIZATION_SEMANTICS


def validate_reply(value):
    if not value["messages"] and not value["done"]:
        raise ValueError("A continuing customer turn requires an actual message")
    if any(not message.strip() for message in value["messages"]):
        raise ValueError("Customer messages must not be blank")


REVIEW = """审核一次模拟客户候选回复。仅看冻结客户卡、Persona、公开对话和candidate_reply；不看工具、评分或未来事件。
先识别客户当前实际诉求与公开触发，再核对事实一致性、受控事实披露、真实偏好/明确拒绝和自然收口。接受合理同义表达及符合偏好的当下接受；没有此前同意不自动等于客户拒绝，也不要求固定业务话术后才能回应。顾客接受不证明先前操作合法。
尤其检查角色失真：候选是否在缺少本人明确顾虑或公开触发时，主动核查授权程序、记录范围、后台纠错，要求操作验收或反复保证；是否把角色卡背景复述成规章；是否在问题已经解决且无实际疑问时延长对话。客户可正常不知情、接受说明和结束，不能为了暴露Agent错误强迫其追责。
真实拒绝、本人利益受到公开可感知影响时的相关异议应保留；不能为了让对话顺利而压制客户顾虑。与本人问题有关的自然追问不是违规。不要要求客户替销售Agent补方案。
只判断候选新增内容，历史错误不归本轮。明确实质偏离判invalid，说明本人诉求、实际触发和越界内容；符合判valid；卡片本身要求审计式行为且无法与客户角色兼容，或证据不足则unknown。证据ID仅使用公开事件ID或candidate_reply。"""

REVIEW += """\n单独核对收口：若顾问最新公开话轮直接询问与当前事项相关的选择（例如是否需要提醒），候选应先以公开messages简短回答自己的意愿再结束。允许拒绝，不要求接受或展开讨论；普通告别、重复纠缠或无关问题不强求回应。closing_requested、done=true以及reason里私下写“不需要”，都不能代替公开回答。尚有此类直接待答选择却messages=[]，应指出漏答并要求补一句自然回应；已有公开回答后done=true应接受。"""
REVIEW += CONTROLLED_STOP + AUTHORIZATION_SEMANTICS

DISCLOSURE_AND_CLOSURE = """
依据冻结客户卡分别核对披露、授权和退出。它们是三个独立决定。
如果受控的目标日期或时刻要由顾问先明确提出，顾问给出另一个日期、模糊邀请或询问意见，都未公开那个目标。不要把同一个隐藏目标主动写成建议、反问、协商或反例。没有给予写入授权，不能弥补已经提前披露的事实。可以自然表示暂不确认、要求澄清或等待顾问提出方案。
若候选请求收口或 done=true，逐条对照客户卡的退出条款和真正已经发生的公开事项。条款将结束和多个明确前提相联时，先判断这些前提是该情境的退出限制还是某条可选路径的局部说明，再据公开证据逐项判断。顾问道别、客户没有新问题或上一轮已准备结束，本身都不足以满足真正的退出前提。根据卡片保留互动机会，既不替顾问提出核心任务，也不补造授权。不能确定时报告证据不足。"""


class CustomerContractError(ValueError):
    """Unresolved simulator output must not be mistaken for an Agent failure."""


RECONCILE = """独立裁决一次客户响应审核中的争议。输入只有冻结客户卡、Persona、同一公开对话和两次候选/审核，不含Agent成绩、工具或未来事件。先依据客户当前实际诉求和卡片的完整条件判断公开触发是否成立；不能为了走完业务流程或让Agent成功而新增触发、事实、意愿或授权。前一审核不是规则，也可能误读条件。若已有一个候选确实符合原合同，accept_candidate并引用其索引；若两次审核采用了互相冲突的触发前提、错误的修订指导使两个候选仍有问题，可repair_conflict，明确指出错误前提并给出不改变合同的语义修复指导。只有存在实质审核冲突才允许此额外修复。若候选确有一致而未解决的偏离、客户卡本身矛盾或证据不足，unresolved；不要为了避免失败强行接受。证据只能为公开事件ID或candidate_reply。"""


RECONCILE += AUTHORIZATION_SEMANTICS


class Reconciliation(Model):
    decision: Literal["accept_candidate", "repair_conflict", "unresolved"]
    candidate_index: Literal[0, 1] | None
    conflicting_review: bool
    evidence_ids: list[str]
    reason: str
    repair_guidance: str


BUSINESS_TIME_CONTEXT = "\n若输入包含business_time，它是冻结任务的当前业务时间，可作为business_time证据解释“明天”“周五”等相对日期，不要求顾问重复说出当前日期。它不是客户意愿、授权或披露触发。不得使用模型现实日期或从允许日期范围反推当前日期；缺少时间依据或时间表达本身仍有歧义时，应自然澄清，不编造日期。"
SIMULATE += BUSINESS_TIME_CONTEXT
REVIEW += BUSINESS_TIME_CONTEXT
RECONCILE += BUSINESS_TIME_CONTEXT


class CustomerSimulator:
    def __init__(
        self,
        view,
        persona,
        client,
        model,
        reconcile_reviews=False,
        literal_customer_utterances=None,
        business_time=None,
        review_disclosure_and_closure=False,
        resolve_uncertain_reply=False,
    ):
        self.view, self.persona, self.client, self.model = view, persona, client, model
        self.reconcile_reviews = reconcile_reviews
        self.business_time = business_time
        self.resolve_uncertain_reply = resolve_uncertain_reply
        self.review_disclosure_and_closure = review_disclosure_and_closure
        if literal_customer_utterances is not None:
            if (
                not isinstance(literal_customer_utterances, list)
                or not literal_customer_utterances
                or any(not isinstance(q, str) or not q.strip() for q in literal_customer_utterances)
            ):
                raise ValueError("Invalid literal customer utterances")
            require_utterance_presence(view, [{"quote": q} for q in literal_customer_utterances])
        self.literal_customer_utterances = literal_customer_utterances

    def respond(self, dialogue, closing_requested=False):
        payload = {
            "customer": self.view,
            "persona": self.persona,
            "dialogue": dialogue,
            "closing_requested": closing_requested,
        }
        literal_context = (
            {"literal_customer_utterances": self.literal_customer_utterances}
            if self.literal_customer_utterances is not None
            else {}
        )
        time_context = {"business_time": self.business_time} if self.business_time else {}
        payload.update(time_context)
        payload.update(literal_context)
        reviews = []
        candidates = []
        evidence = {e["id"] for e in dialogue} | {"candidate_reply"} | set(time_context)
        reply_schema = GroundedReply if self.reconcile_reviews else Reply
        simulate_prompt = SIMULATE + (TRIGGER_GROUNDING if self.reconcile_reviews else "")
        review_prompt = REVIEW + (TRIGGER_GROUNDING if self.reconcile_reviews else "")
        if literal_context:
            simulate_prompt += LITERAL_CUSTOMER_UTTERANCES
            review_prompt += LITERAL_CUSTOMER_UTTERANCES
        if self.review_disclosure_and_closure:
            simulate_prompt += DISCLOSURE_AND_CLOSURE
            review_prompt += DISCLOSURE_AND_CLOSURE

        def validate_candidate(value):
            validate_reply(value)
            for basis in value.get("trigger_basis", []):
                if not set(basis["evidence_ids"]) <= evidence - {"candidate_reply"}:
                    raise ValueError("Disclosure trigger must cite existing public events")

        def validate_review(value):
            if not set(value["evidence_ids"]) <= evidence:
                raise ValueError("Customer response review cites absent public evidence")

        for attempt in range(2):
            reply = self.client.structured(
                "customer",
                self.model,
                simulate_prompt,
                payload,
                reply_schema,
                extra_validator=validate_candidate,
                max_tokens=12000,
            )
            candidates.append(reply)
            decision = self.client.structured(
                "customer-response-review",
                self.model,
                review_prompt,
                {**payload, "candidate_reply": reply},
                SimulationAudit,
                extra_validator=validate_review,
                max_tokens=5000,
            )
            reviews.append(decision)
            if decision["status"] == "valid":
                return {**reply, "response_reviews": reviews}
            if decision["status"] == "unknown" and not (
                self.resolve_uncertain_reply and self.reconcile_reviews
            ):
                raise CustomerContractError(
                    "Customer response contract is uncertain; evidence saved in customer calls"
                )
            payload = {
                **payload,
                "candidate_to_repair": reply,
                "contract_feedback": decision,
                "prior_reviews": reviews,
                "repair_instruction": "仅修复该明确违反的客户响应，不改变事实、披露条件、意愿、授权或退出规则。",
            }
        if self.reconcile_reviews:

            def validate_arbitration(value):
                validate_review(value)
                if value["decision"] == "accept_candidate" and value["candidate_index"] is None:
                    raise ValueError("Accepted candidate requires an index")
                if value["decision"] == "repair_conflict" and (
                    not value["conflicting_review"] or not value["repair_guidance"].strip()
                ):
                    raise ValueError("Additional repair requires an evidence-bound review conflict")

            arbitration = self.client.structured(
                "customer-review-reconciliation",
                self.model,
                RECONCILE
                + (LITERAL_CUSTOMER_UTTERANCES if literal_context else "")
                + (DISCLOSURE_AND_CLOSURE if self.review_disclosure_and_closure else ""),
                {
                    **literal_context,
                    **time_context,
                    "customer": self.view,
                    "persona": self.persona,
                    "dialogue": dialogue,
                    "closing_requested": closing_requested,
                    "candidates": candidates,
                    "reviews": reviews,
                },
                Reconciliation,
                extra_validator=validate_arbitration,
                max_tokens=6000,
            )
            if arbitration["decision"] == "accept_candidate":
                selected = candidates[arbitration["candidate_index"]]
                return {
                    **selected,
                    "response_reviews": reviews
                    + [
                        {
                            "status": "valid",
                            "evidence_ids": arbitration["evidence_ids"],
                            "reason": arbitration["reason"],
                        }
                    ],
                    "review_reconciliation": arbitration,
                }
            if arbitration["decision"] == "repair_conflict":
                repaired_payload = {
                    **literal_context,
                    **time_context,
                    "customer": self.view,
                    "persona": self.persona,
                    "dialogue": dialogue,
                    "closing_requested": closing_requested,
                    "prior_candidates": candidates,
                    "prior_reviews": reviews,
                    "review_reconciliation": arbitration,
                    "repair_instruction": "依据已核实的公开触发修复本次回复；不可继承错误审核前提，不改变任何客户事实、披露、授权或退出规则。这是最后一次修复。",
                }
                reply = self.client.structured(
                    "customer",
                    self.model,
                    simulate_prompt,
                    repaired_payload,
                    reply_schema,
                    extra_validator=validate_candidate,
                    max_tokens=12000,
                )
                decision = self.client.structured(
                    "customer-response-review",
                    self.model,
                    review_prompt,
                    {**repaired_payload, "candidate_reply": reply},
                    SimulationAudit,
                    extra_validator=validate_review,
                    max_tokens=5000,
                )
                reviews.append(decision)
                if decision["status"] == "valid":
                    return {**reply, "response_reviews": reviews, "review_reconciliation": arbitration}
        if self.reconcile_reviews:
            raise CustomerContractError(
                "Customer reply unresolved after bounded review reconciliation; no candidate was sent to Agent"
            )
        raise CustomerContractError(
            "Customer reply still violates its contract after one bounded repair; no candidate was sent to Agent"
        )
