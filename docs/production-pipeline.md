# Production pipeline

This is how tasks are made. Running the benchmark does not need it; producing new tasks or a new domain does.
It needs the scene's source materials (see [adding-a-domain.md](adding-a-domain.md)), Node.js 22+ for the
authoring and review agents in `agents/pi/`, and model access. Those materials are not part of the published
dataset, so the tests that use them skip when they are absent.

Authors and reviewers are model agents. Programs check structure, citations, hashes and replays; they never
rewrite a semantic judgement.

```text
source materials ─► business state machine ─► Seeds (one per family) ─► selection & freeze
                                                                            │
     release ◄── acceptance ◄── reference replay ◄── compiled views ◄── five arms per family
```

## 1. Planning: from materials to Seeds

| Command | Step |
| --- | --- |
| `rho-bench plan-init --batch B --config C` | Import sources into a batch and fix the input boundary |
| `rho-bench plan-stage --batch B {map,types,annotate}` | Map business cards to the state machine, derive customer types, annotate Seeds |
| `rho-bench plan-publish --batch B --decision D` | Publish an author decision bound to the exact planning revision |
| `rho-bench plan-select --batch B --count N` | Select Seeds by preference and outcome balance |
| `rho-bench plan-seed-freeze --batch B` | Freeze verified five-arm Seeds for formal selection |

Every stage caches completed work under its input hash and refuses to reuse a stage whose inputs changed.

## 2. Families: from a Seed to five controlled arms

`python -m rho_bench.application.family_benchmark {freeze,run,report}` freezes a Seed panel, generates the
families and reports comparable production metrics. Each family follows the same steps:

1. **Blueprint and design**: one base case is built from the Seed. The four other arms are derived by
   source-bound rule patches, so each arm differs from `NB` in exactly one controlled respect.
2. **Field contracts**: every field of the case is tied to the Seed's facts. Field-level repairs invalidate only
   what depends on the repaired field.
3. **Views**: each arm is compiled into separate agent, customer and judge views as soon as it is ready.
4. **Reference replay**: the arm's reference actions are replayed against its initial database, and every
   program check has to pass.
5. **Review**: an independent overall review checks Seed fidelity and all four controlled contrasts. Disputes
   get one bounded, source-bound adjudication; original verdicts are never overwritten.
6. **Post-run QA**: `case_postrun` runs one real dialogue per case and has its quality assessed against the
   evidence.

`family_worker` and `family_review_worker` supervise each family in its own process under a deadline. Failed
families resume in fresh attempts from verified checkpoints and never reroll a semantic verdict.

## 3. Release

`python -m rho_bench.application.family_release <directory>` publishes the accepted packages. Each package
carries execution, evaluation and content hashes, so any later run can be checked against the exact released
task.

## Measurement studies

`measurement_production` and `measurement_research_release` run the frozen goal-quality measurement protocol
on saved episodes and publish derived estimates. `focal_goal_quality` judges goal selection on one saved run.
None of them are needed for the headline benchmark metrics.
