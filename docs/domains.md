# Domains, tasks and judging

## Domains

| Domain | Scene version | The agent is… | Business tools |
| --- | --- | --- | --- |
| `beauty` | `v41` | a skincare brand's member-service consultant | `query_product`, `query_member`, `query_orders`, `create_order`, `update_order`, `query_aftersale_ticket`, `create_aftersale_ticket`, `query_customer_field`, `update_customer_field`, `search_knowledge`, `transfer_to_human` |
| `coding` | `v41` | a coding-education course advisor booking trial lessons | `query_trial_sessions`, `query_trial_bookings`, `create_trial_booking`, `update_trial_booking`, `send_booking_link`, `send_material`, `create_followup`, `get_customer_field`, `update_customer_field`, `transfer_to_human` |
| `saas` | `v41` | a SaaS pre-sales consultant | `submit_lead`, `create_followup`, `get_customer_field`, `update_customer_field`, `transfer_to_human` |

Besides its business tools, the agent can read its role documents (handbooks, processes, compliance rules,
field definitions, knowledge base) inside an isolated workspace. In `beauty`, `search_knowledge` retrieves
passages with a model call. Every other tool is a deterministic program over the task's database.

## Dataset layout (Hugging Face)

```text
manifest.json                 # version, arms, scene counts, core judge, rollout limits
SHA256SUMS                    # checksum of every file
domains/<domain>/tasks.json   # all tasks of a domain; tasks/<id>.json holds the same records one by one
domains/<domain>/resources/   # shared knowledge, tool and environment definitions per scene version
packages/<domain>.zip         # the executable, frozen CasePackage of every task
viewer/*.parquet              # flattened rows for the Hugging Face dataset viewer
judge/                        # core judge prompt, response schema and protocol
families.jsonl                # family membership and per-arm content hashes
```

A task record (`domains/<domain>/tasks.json`) has:

| Field | Content |
| --- | --- |
| `id`, `domain`, `family_id`, `variant` | Identity: domain, family and arm |
| `user_scenario` | Opening line, customer card, private facts, disclosure and stopping conditions (used by the simulator) |
| `initial_state`, `agent_context`, `environment` | Business clock, per-task database, the agent's entry context, scene resource version |
| `evaluation_criteria` | Expected business outcome, judge rubric, goal-formation contract, capability rubrics and reference actions |
| `source` | The package archive and member, plus content and byte checksums |

`rho-bench run` executes the packages in `packages/`. The task records describe the same content in a
readable form.

## What the tested agent sees

The agent sees only its role: the entry context, its documents and its tools. The customer card, private
facts, expected outcomes and rubrics are hidden from it. The simulated customer sees its card and the public
conversation, not the agent's tools or documents. These boundaries are part of each package's compiled views.

## How a run is judged

1. **State checks** compare the database before and after the dialogue: records added, fields written, values
   and links. They are programs, not model judgements.
2. **Rubric items** (`judge_rubric`) cover results, critical process steps, records, red lines and diagnostics.
   Each item declares how it is decided: `state` (program), `llm` (semantic, with a stated rationale) or
   `hybrid` (both must pass; a model opinion cannot override a failed program check). Items in the
   `diagnostic` category are kept for analysis.
3. **Simulation audit** checks that the simulated customer followed its card (disclosure and stopping rules).
   A run whose customer broke its contract is not scored. It is held as `needs_attention` and counted as not
   passed until it is resolved.
4. **Core business verdict**: a frozen core judge (`core_judge` in `manifest.json`) decides the core business
   outcome from the trajectory, tool receipts, final state and applicable red lines.
5. **Full-task verdict**: the core verdict combined with every applicable gate. Any failure fails the run.

`report` counts a run as successful when its full-task verdict passes. See [running.md](running.md) for the
metrics.

The rubric evaluation modes are documented in more detail (in Chinese) in
[architecture/hybrid-judge.md](architecture/hybrid-judge.md).
