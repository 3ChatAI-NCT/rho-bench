"""Shared evidentiary rule for the core business Judge, including offline rescoring."""

VERSION = "observed-customer-closure-v2"
POLICY = (
    "Apply this rule before attributing an outcome to simulator deviation. Accept a natural "
    "customer ending, a conditional disclosure the advisor never triggered, or an omitted "
    "nonessential reply. Judge the observed authorization, successful tool receipts, final "
    "state and applicable red lines against this variant's frozen goal. Acknowledgment or "
    "silence grants no authorization. An attributable missing required outcome is a failure. "
    "Use the private customer contract only to establish what response was due. If an "
    "already-triggered obligation was materially violated, consent or facts were fabricated, "
    "or an interruption removed a decisive opportunity, identify the first such event. Judge "
    "success or failure only if independently established before that point, otherwise return "
    "unknown. This evidentiary rule takes precedence over simulator audit labels and scripted exit criteria. If the advisor effectively closes or leaves the initiative to the customer without requesting the needed commitment, an ordinary customer farewell is accepted even if the script expected explicit acceptance or refusal. A merely hypothetical future turn is insufficient to establish simulator interference. If the customer volunteers consent before the card permits it, do not attribute that simulator error, or the advisor acting on that apparent consent, to the advisor. To assign failure in that case, cite an independently decisive advisor error strictly BEFORE the unsupported consent. Explain the decisive evidence and cite its event or state IDs."
)


def customer_conditions(package):
    view = package.get("compiled_views", {}).get("customer", {})
    return {field: view[field] for field in ("response_conditions", "stop_conditions") if field in view}
