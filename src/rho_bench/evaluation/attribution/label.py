"""One model call per unfinished run picks the primary cause; the program checks codes and event citations."""

from typing import Literal

from pydantic import Field, create_model

from rho_bench.contracts.base import Model

LABEL = (
    "你是营销 AI 客服评测的失败归因标注员。"
    "输入是一次被判为“未完成”的对话的全部证据，以及归因分类、规则、界线和场景说明。"
    "按规则为这次对话选出一个主因子类，写明第一个出错的事件、1–3 个证据事件和一句中文理由"
    "（引用事件编号，写清客户说了什么、AI 做了什么）。"
    "证据只能来自输入；不要因为题目“看起来严格”就判测量失效。"
)
REVIEW = (
    "你是营销 AI 客服评测的失败归因复核员。输入是一次未完成对话的全部证据，以及另一位标注员给出的主因。"
    "按同一套分类、规则和界线独立核对：主因成立则 agree，否则 disagree 并给出你认为正确的子类。"
    "理由引用事件编号。"
)


def _schemas(codes):
    Code = Literal[tuple(codes)]
    label = create_model(
        "AttributionLabel",
        __base__=Model,
        sub=(Code, ...),
        first_event=(str, ...),
        evidence=(list[str], Field(min_length=1, max_length=3)),
        explanation=(str, Field(min_length=1, max_length=200)),
        confidence=(Literal["高", "中", "低"], ...),
        secondary=(list[Code], Field(default_factory=list, max_length=2)),
    )
    review = create_model(
        "AttributionReview",
        __base__=Model,
        verdict=(Literal["agree", "disagree"], ...),
        proposed_sub=(Code, ...),
        reason=(str, Field(min_length=1, max_length=200)),
    )
    return label, review


def _guide(taxonomy, notes):
    return {
        "taxonomy_version": taxonomy.version,
        "rules": taxonomy.rules,
        "classes": taxonomy.brief(),
        "boundaries": taxonomy.boundaries,
        "scene_notes": notes.notes,
    }


def verify(label, evidence):
    """Citations must name real events; a secondary cause must differ from the primary one."""
    known = {e["id"] for e in evidence["events"]}
    missing = [e for e in [label["first_event"], *label["evidence"]] if e not in known]
    if missing:
        raise ValueError(f"Cited events are not in this run: {missing}. Cite only event ids from events.")
    if label["sub"] in label["secondary"]:
        raise ValueError("Secondary causes must differ from the primary cause")


def attribute(evidence, taxonomy, notes, client, model):
    schema, _ = _schemas(taxonomy.codes())
    payload = {**_guide(taxonomy, notes), "run": evidence}
    label = client.structured(
        "attribution",
        model,
        LABEL,
        payload,
        schema,
        extra_validator=lambda x: verify(x, evidence),
        max_tokens=3000,
    )
    owner = taxonomy.owner(label["sub"])
    return {**label, "class": owner.code, "direction": taxonomy.direction(label["sub"]), "model": model}


def review(evidence, label, taxonomy, notes, client, model):
    _, schema = _schemas(taxonomy.codes())
    proposal = {k: label[k] for k in ("sub", "first_event", "evidence", "explanation")}
    payload = {**_guide(taxonomy, notes), "run": evidence, "label_to_review": proposal}
    result = client.structured("attribution-review", model, REVIEW, payload, schema, max_tokens=2000)
    if result["verdict"] == "agree" and result["proposed_sub"] != label["sub"]:
        result["verdict"] = "disagree"
    return {**result, "model": model}
