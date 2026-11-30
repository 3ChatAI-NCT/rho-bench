"""Per-role configuration. Changing the tested model does not change its judges."""

from typing import Literal
from pydantic import Field
from rho_bench.contracts.base import Model


class ModelRoles(Model):
    agent: str = "gpt-6-sol"
    customer: str = "gpt-6.1-sol"
    judge: str = "gpt-6.1-sol"
    audit: str = "gpt-6.1-sol"
    compiler: str = "gpt-6.1-sol"
    environment: str = "gpt-6.1-sol"

    def independence(self):
        return independence(self.agent, judge=self.judge, audit=self.audit)


EVALUATOR_ROLES = ("customer", "judge", "audit", "compiler", "environment")


def independence(agent, **evaluators):
    """Which evaluator roles share the tested agent's model; recorded, never enforced."""
    roles = {role: model for role, model in evaluators.items() if model}
    shared = sorted(role for role, model in roles.items() if agent and model == agent)
    return {"agent": agent, **roles, "shared_with_agent": shared, "independent": not shared}


class AgentConfig(Model):
    """Tested side: changes from experiment to experiment."""

    name: str
    agent: str


class EvaluatorConfig(Model):
    """Evaluation side: one fixed, versioned measuring stick for all tested agents; bump on change."""

    version: str
    customer: str
    judge: str
    audit: str
    compiler: str
    environment: str
    attribution: str | None = None
    attribution_review: str | None = None


def compose(base=None, agent=None, evaluator=None):
    """Merge a legacy run config with the two role configs into one RunConfig body; role files win."""
    body = dict(base or {})
    models = dict(body.get("models", {}))
    if agent is not None:
        models["agent"] = AgentConfig.model_validate(agent).agent
    if evaluator is not None:
        roles = EvaluatorConfig.model_validate(evaluator)
        models.update({role: getattr(roles, role) for role in EVALUATOR_ROLES})
    if models:
        body["models"] = models
    return body


class RunConfig(Model):
    state_check_language: Literal["zh", "en"] = "zh"
    models: ModelRoles = Field(default_factory=ModelRoles)
    dialogue_turns: int = Field(default=20, ge=1, le=100)
    internal_tool_steps: int = Field(default=40, ge=1, le=200)
    protocol_retries: int = Field(default=3, ge=0, le=3)
    simulation_retries: int = Field(default=1, ge=0, le=1)
    reconcile_customer_reviews: bool = False
    review_customer_disclosure_and_closure: bool = False
    purpose: Literal["production_trial", "benchmark"] = "benchmark"
