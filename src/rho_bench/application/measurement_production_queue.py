"""Share the concurrency limit across independent batches and prioritize ready adjudications."""

from collections import Counter, defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import lru_cache

from rho_bench.application.measurement_production import (
    OUT,
    ROLES,
    agreed_sample,
    assigned,
    freeze,
    get_protocol_hash,
    grade,
    location,
    prepare,
)
from rho_bench.common import digest, read, write
from rho_bench.evaluation.measurement import production as rules
from rho_bench.evaluation.measurement import production_boundary as boundary
from rho_bench.evaluation.measurement import production_challenge as challenge
from rho_bench.infrastructure.models.client import (
    ModelQuotaError,
    ModelTransportError,
    StructuredOutputError,
)


def run_pipeline(chunks, workers):
    """Run authorized remaining cohorts; previously valid role receipts are exact-cache reads."""
    ordered = {rows[0]["batch"]: assigned(rows) for rows in chunks}
    keyed = {(b, i): r for b, rows in ordered.items() for i, r in enumerate(rows)}
    low = deque((key, role, None, None) for key in keyed for role in ROLES)
    high = deque()
    pending = {}
    received = defaultdict(dict)
    terminal = defaultdict(list)
    repaired_mechanisms = defaultdict(set)
    total = Counter()
    pairs = Counter()
    planned_secondary = set()
    planned_challenges = set()
    decided = set()
    role_count = Counter()

    @lru_cache(maxsize=220)
    def package(key):
        return prepare(keyed[key])

    def propose(key, fields):
        a = received[key]["primary"]
        b = received[key]["reference"]
        pair = (b, a) if int(digest([rules.VERSION, keyed[key]["episode_hash"]])[:2], 16) % 2 else (a, b)
        return {f: [rules.item(x, f) for x in pair] for f in fields}

    def batch_after_blind(batch):
        rows = ordered[batch]
        refs = {(i, role): received[batch, i][role] for i in range(len(rows)) for role in ROLES}
        eligible = agreed_sample(rows, refs)
        folder = OUT / "batches" / batch
        manifest = {
            "seed": rules.SAMPLE_SEED,
            "raw_pairs": len(rows),
            "selected": [
                {"index": i, "hash": h, "fields": fs, "run": str(location(rows[i]).relative_to(OUT))}
                for h, i, fs in eligible
            ],
        }
        freeze(folder / "agreement-sample.json", manifest)
        for _, i, fields in eligible:
            high.append(((batch, i), "agreement-review", fields, None))
        scope = []
        for i, r in enumerate(rows):
            key = (batch, i)
            primary, reference = (received[key][role] for role in ROLES)
            packet = read(location(r) / "packet.json")
            active = tuple(primary["metrics"]) + rules.SOURCES
            fields = boundary.fields(primary, reference, packet, active)
            if fields:
                scope.append({"index": i, "run": str(location(r).relative_to(OUT)), "fields": fields})
                high.append((key, boundary.ROLE, fields, propose(key, fields)))
        freeze(
            folder / "boundary-supplement-plan.json",
            {
                "version": boundary.VERSION,
                "base_protocol_hash": get_protocol_hash(),
                "supplement_hash": boundary.protocol()["supplement_hash"],
                "compared": len(rows),
                "selected": scope,
            },
        )
        planned_secondary.add(batch)
        print(
            f"{batch}: {len(rows)} blinded pairs, {len(eligible)} agreement audits, {len(scope)} scope reviews",
            flush=True,
        )

    peak = 0
    outstanding = Counter({b: 2 * len(rs) for b, rs in ordered.items()})

    def update_batch(batch):
        if batch in decided or batch not in planned_secondary or outstanding[batch] != 0:
            return
        # Auxiliary roles can be staged just before returning from the last blind reading.
        if any(job[0][0] == batch for job in high):
            return
        if batch not in planned_challenges:
            folder = OUT / "batches" / batch
            sample = read(folder / "agreement-sample.json")["selected"]
            if all("agreement-review" in received[batch, s["index"]] for s in sample):
                audit_plan = []
                for unit in sample:
                    i = unit["index"]
                    key = (batch, i)
                    r = keyed[key]
                    d = received[key]
                    a = d["primary"]
                    v = d["agreement-review"]
                    fs = challenge.fields(a, v, read(location(r) / "packet.json"))
                    if fs:
                        proposals = challenge.candidates(r, fs, a, v, d.get(boundary.ROLE))
                        audit_plan.append(
                            {"index": i, "run": str(location(r).relative_to(OUT)), "fields": fs}
                        )
                        high.append((key, challenge.ROLE, fs, proposals))
                freeze(
                    folder / "agreement-challenge-plan.json",
                    {
                        "version": challenge.VERSION,
                        "supplement_hash": challenge.protocol()["supplement_hash"],
                        "sampled": len(sample),
                        "selected": audit_plan,
                    },
                )
                planned_challenges.add(batch)
                if audit_plan:
                    return
        from rho_bench.application.measurement_production_report import produce

        result = produce(ordered[batch])
        status = {
            "planned": len(ordered[batch]),
            "errors": terminal.get(batch, []),
            "fully_processed": result["completion"]["fully_processed"],
            "actual_served": dict(result["served"]),
        }
        write(OUT / "batches" / batch / "execution-status.json", status)
        decided.add(batch)
        print(f"{batch}: production ledger committed ({status['fully_processed']} final records)", flush=True)

    print(
        f"Running {len(keyed)} selected episodes, {len(ordered)} cohorts, {workers} shared request slots",
        flush=True,
    )
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while low or high or pending:
            while (low or high) and len(pending) < workers:
                supplemental = bool(high)
                job = high.popleft() if supplemental else low.popleft()
                key, role, fields, proposals = job
                packet, all_fields = package(key)
                f = pool.submit(
                    grade,
                    location(keyed[key]),
                    role,
                    packet,
                    fields if fields is not None else all_fields,
                    proposals,
                )
                pending[f] = job
                if supplemental:
                    outstanding[key[0]] += 1
            peak = max(peak, len(pending))
            if not pending:
                continue
            done = wait(pending, return_when=FIRST_COMPLETED).done
            touched = set()
            for f in done:
                job = pending.pop(f)
                key, role, fields, proposals = job
                batch, index = key
                outstanding[batch] -= 1
                touched.add(batch)
                try:
                    val = f.result()
                except ModelQuotaError:
                    print(
                        f"Provider reports quota exhaustion at {key} {role}; allowed in-flight work is retained",
                        flush=True,
                    )
                    raise
                except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
                    retry_key = (key, role)
                    mechanism = (
                        type(exc).__name__,
                        "length"
                        if str(exc) == "Model response truncated; use a larger token cap"
                        else "contract_or_transport",
                    )
                    if (
                        role == "agreement-review"
                        and mechanism in repaired_mechanisms[retry_key]
                        and str(exc) == "Model response truncated; use a larger token cap"
                    ):
                        mechanism = ("ValueError", "split_output_fields")
                    if (
                        mechanism not in repaired_mechanisms[retry_key]
                        and len(repaired_mechanisms[retry_key]) < 2
                        and (
                            isinstance(exc, (ModelTransportError, StructuredOutputError, TimeoutError))
                            or str(exc) == "Model response truncated; use a larger token cap"
                        )
                    ):
                        repaired_mechanisms[retry_key].add(mechanism)
                        high.append(job)
                        print(
                            f"{batch}/{index} {role} {type(exc).__name__}: bounded repair queued", flush=True
                        )
                        continue
                    terminal[batch].append([index, role, type(exc).__name__, str(exc)])
                    print(f"{batch}/{index} {role}: {type(exc).__name__} {str(exc)[:170]}", flush=True)
                    continue
                received[key][role] = val
                total[batch] += 1
                role_count[role] += 1
                if role in ROLES and all(s in received[key] for s in ROLES):
                    a, b = (received[key][s] for s in ROLES)
                    active = tuple(a["metrics"]) + rules.SOURCES
                    dif = rules.disputes(a, b, active)
                    if dif:
                        high.append((key, "adjudication", dif, propose(key, dif)))
                    pairs[batch] += 1
                    if pairs[batch] == len(ordered[batch]):
                        batch_after_blind(batch)
                if sum(total.values()) % 100 == 0:
                    print(
                        f"accepted={sum(total.values())} blind pairs={sum(pairs.values())} active={len(pending)} waiting blind={len(low)}",
                        flush=True,
                    )
                    write(
                        OUT / "live-progress.json",
                        {
                            "accepted": dict(role_count),
                            "pairs_by_batch": dict(pairs),
                            "active_slots": len(pending),
                            "peak_slots": peak,
                            "terminal": dict(terminal),
                            "completed_batches": sorted(decided),
                        },
                    )
            for batch in touched:
                update_batch(batch)
    for batch, rows in ordered.items():
        update_batch(batch)
        if batch not in decided:
            from rho_bench.application.measurement_production_report import produce

            produce(rows)
    package.cache_clear()
    status = {
        "accepted": dict(role_count),
        "pairs_by_batch": dict(pairs),
        "active_slots": 0,
        "peak_slots": peak,
        "terminal": dict(terminal),
        "completed_batches": sorted(decided),
    }
    write(OUT / "live-progress.json", status)
    return [x for xs in terminal.values() for x in xs]
