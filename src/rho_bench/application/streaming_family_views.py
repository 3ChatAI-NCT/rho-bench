"""Compile each completed arm immediately, waiting only for its declared reference view."""

from concurrent.futures import ThreadPoolExecutor
from rho_bench.production.five_condition_seed import ALL_ARMS


def compile_ready_cases(seed, produce, prepare, compile_one):
    conditions = {row["arm"]: row for row in seed["family_design"]["conditions"]}
    if len(seed["family_design"]["conditions"]) != len(ALL_ARMS) or set(conditions) != set(ALL_ARMS):
        raise ValueError("Every arm must have exactly one condition")
    futures = {}
    # At most one task per arm. All can prepare independently; reference waits
    # never occupy every worker ahead of the already submitted parent.
    with ThreadPoolExecutor(max_workers=len(ALL_ARMS)) as pool:

        def ready(arm, case):
            if arm in futures or arm not in conditions:
                raise ValueError("Duplicate or unknown ready arm: " + arm)
            condition = conditions[arm]
            reference = None if arm == "Natural-Base" else futures.get(condition["reference"])
            if arm != "Natural-Base" and reference is None:
                raise ValueError("Parent case must be emitted before descendant: " + arm)

            def build():
                package = prepare(arm, case)
                parent = reference.result() if reference is not None else None
                return compile_one(arm, package, condition, parent)

            futures[arm] = pool.submit(build)

        try:
            cases = produce(ready)
            if set(futures) != set(ALL_ARMS):
                raise ValueError("Producer omitted an arm")
            compiled = {arm: futures[arm].result() for arm in ALL_ARMS}
            return cases, compiled
        except BaseException:
            for future in futures.values():
                future.cancel()
            raise
