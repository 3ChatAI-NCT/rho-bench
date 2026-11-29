# Architecture

## Module boundaries

- **contracts**: shared schemas and content identity. A `CasePackage` separates its execution hash from its
  evaluation hash, so a task can be rejudged after a judge-only change without rerunning the dialogue.
- **scenes**: one adapter per `(kind, version)`. It holds asset compilation, public documents, the business
  database, business tools and the fixture contract. See [adding-a-domain.md](../adding-a-domain.md).
- **runtime**: takes a frozen package. The harness drives the tested agent, the simulator plays the customer,
  and the session runs the turn loop. Visibility rules decide what each side may see.
- **evaluation**: state checks, rubric judges, simulation audit, the core business verdict, pass lines and
  failure attribution. A rejudge reuses only evidence produced under the same execution contract. It never
  starts tools or a customer session.
- **orchestration**: shared concurrency limits, durable queues, idempotent caches, bounded recovery and
  cohort runs.
- **planning / production**: the task production pipeline. See [production-pipeline.md](../production-pipeline.md).
- **infrastructure**: model transport, the Pi agent executor and the content-addressed artifact store.
- **application**: the `rho-bench` CLI, `run` / `report`, the HTTP viewer and report exports.

## Invariants

- Evidence is immutable. Every output directory is written once, and a resume continues it instead of
  overwriting.
- A run is bound to the hash of the package it executed. Changing a task produces a new hash, and a receipt
  from another hash is rejected.
- Model failures (quota, transport, simulator contract violations) are held for review with their evidence.
  They are never silently scored.
- The simulated customer and the judges use models distinct from the tested agent where possible. When roles
  share a model, the run records it.

Judge rubric modes (`state`, `llm`, `hybrid`) are described in [hybrid-judge.md](hybrid-judge.md) (Chinese).
