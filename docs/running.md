# Running the benchmark

## `rho-bench run`

```bash
uv run rho-bench run --agent-model <model> [options] --output runs/<name>
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--agent-model` | required, repeatable | Tested model. Repeat it to compare several models in one run. |
| `--output` | required | Run directory. Re-running the same command resumes it. |
| `--data` | `data/rho-bench/v1.0.0` | Unpacked Hugging Face dataset. |
| `--domain` | `all` | `beauty`, `coding` or `saas`; repeat for several. |
| `--variants` | all five | Comma-separated arms, e.g. `NB,EF`. Short codes or full names. |
| `--families` | all | Comma-separated family ids. |
| `--num-families` | all | First *N* families per domain, in sorted order. Use this for smoke runs. |
| `--trials` | `1` | Runs per task and model. |
| `--max-concurrency` | `20` | Concurrent tasks per tested model. |
| `--evaluator` | `configs/evaluation/evaluator.json` | Models for the evaluator roles (simulated customer, judge, audit, compiler, environment). |
| `--models` | `models.json` if present | Per-model endpoint, key variable and request parameters; see [Per-model settings](#per-model-settings). |

The rollout limits (dialogue turns, internal tool steps, retries) come from the dataset's `manifest.json`, so
every run of the same dataset version uses the same limits. The core business judge is fixed by the dataset
version (`core_judge` in `manifest.json`).

The standard evaluator for v1 uses `gpt-6.1-sol` for every evaluator role, the same model as the core judge. The
English release runs every evaluator role on one model, so an evaluator file for it must name the same model for
all roles.
Results compared with published ones must use it. You can pass another file to `--evaluator`, for example when that
model is not available to you; the report then marks the run as non-standard.

### Frozen runs and resuming

`run` writes `run.json` before any model call. It records the dataset version and manifest checksum, the task
ids, the tested models, the number of trials, the evaluator models, per-model request parameters and the rollout limits. Running the same
command again resumes: finished tasks are read from their receipts and only missing work is done. If anything
recorded in `run.json` would change, `run` stops and asks for a new `--output`, so results measured under
different conditions never share a directory.

Every file read from the dataset is checked against `SHA256SUMS`, and each task package is checked against the
checksum in its task record.

Each task runs in its own process through `rho-english-eval`, the single-task entry point of the English release.
An unfinished task starts a new `attempt-<k>` directory and reuses the completed, hash-matched conversation
responses (tested agent, simulated customer, environment) of the previous attempt; the simulation audit and every
judge are asked again, so a judge reply that failed its output contract is never replayed. The previous attempt
is kept. A failed attempt is marked `needs_attention` and its log
is kept beside it.

Model calls are retried on 408, 429 and every 5xx status (including the 520–524 errors some CDN-fronted gateways
return), with backoff, before an attempt fails.

### Output layout

```text
runs/<name>/
├── run.json                          # frozen identity of the run
├── plan.json                         # one row per model × task × trial
├── trials/<n>/<model>/<task-id>/     # receipt.json and one attempt-<k>/ directory per attempt
└── summary.json                      # written by `report`
```

## `rho-bench report`

```bash
uv run rho-bench report --run runs/<name>
```

`report` makes no model calls. It prints a table and writes `summary.json`, grouped by model × domain × arm,
with domain and overall totals.

| Metric | Definition |
| --- | --- |
| `pass_rate` | Successful runs ÷ valid runs (all planned runs except `simulation_invalid`). Runs that hit the turn limit, need attention or have not finished count as failures. This is the success rate a deployment would see. |
| `core_pass_rate` | Runs whose core business verdict passes ÷ valid runs, ignoring the other gates. |
| `release_core_pass_rate` | Runs that the release core judge (`judge/core-business.md` in the dataset) passes ÷ valid runs. |
| `business_pass_rate` | Successful runs ÷ (valid runs − runs that hit the dialogue turn limit). It shows business ability when conversations finish within the limit. |
| `pass@k` | Share of families in which at least one of the *k* trials succeeded (reported when `--trials` > 1). Only valid trials count; a family with no valid trial is left out. |
| `pass^k` | Share of families in which all valid trials of the *k* succeeded. |
| `paired_contrasts` | `KN − NB` and `ER − NB` pass-rate differences per model and domain. `NO` and `EF` have different correct outcomes, so they are not subtracted from `NB`. |
| `simulation_invalid` | Runs not scored because the simulated customer broke its script: the simulation audit found it disclosed, decided or ended the conversation against its card. They are left out of every rate above and counted here. |
| `max_turns`, `pending`, `needs_attention` | Runs that hit the turn limit, have not run yet, or stopped for review (for example a quota error or a simulator that broke its contract). |

A run **succeeds** when its full-task verdict passes. The frozen core judge decides the core business outcome
from the trajectory, tool receipts and final state. The full-task verdict also requires every applicable
database and dialogue check to pass. See [domains.md](domains.md).

The table notes when the run is incomplete, and when the evaluator models differ from the repository's default
configuration or an evaluator-side model has changed request parameters, because such results are not comparable
with published ones.

## Model access

A run has two sides: the tested agent, and the **evaluator** — every other role, i.e. the simulated customer
and all judges. The evaluator side uses one fixed model (`gpt-6.1-sol` in the standard configuration). Each
side is reached through an OpenAI-compatible chat-completions endpoint:

```bash
# The tested agent (--agent-model)
LLM_BASE_URL=https://your-gateway/v1
LLM_API_KEY=...

# The evaluator: the simulated customer and all judges
EVALUATOR_BASE_URL=https://evaluator-gateway/v1
EVALUATOR_API_KEY=...
```

Set them in the environment or in `.env`. When `EVALUATOR_*` is unset, the evaluator uses `LLM_*` too, so a
gateway that serves both models needs only the first pair. Set both `EVALUATOR_*` variables or neither; one
alone is an error, so a key is never sent to the wrong gateway. `RHO_BENCH_BASE_URL` and `RHO_BENCH_API_KEY`
take precedence over `LLM_*` when set. Model names given to `--agent-model` and in the evaluator configuration
are passed to the endpoint as they are.

### Per-model settings

To send a model to another endpoint, or to change its request parameters, copy `models.example.json` to
`models.json` (or pass `--models <file>`; the `RHO_BENCH_MODELS` variable does the same):

```json
{
  "my-reasoning-model": {
    "base_url": "https://another-gateway.example.com/v1",
    "api_key_env": "OTHER_GATEWAY_KEY",
    "params": {"temperature": null, "reasoning_effort": "high"}
  }
}
```

| Field | Meaning |
|-|-|
| `api` | `chat` or `responses`. Pins the wire API for this model's calls as the tested agent and skips the automatic choice below. Evaluator calls always use chat. |
| `base_url` or `base_url_env` | Endpoint for this model, given directly or as the name of an environment variable. |
| `api_key_env` | Name of the environment variable that holds the key. Keys are never written in the file. |
| `params` | Request fields merged into every call to this model. `null` removes a field the harness sends by default, e.g. `temperature` for models that reject it. |

Settings are keyed by model name, so they apply to every role that uses that model, and an endpoint given here
wins over `LLM_*` and `EVALUATOR_*`. Models not listed use the endpoint of their side and the default
parameters (`temperature` 0).

`run` records each model's `params` in `run.json`; changing them later makes `run` refuse to resume the
directory. Parameters on the tested model are part of what you report. Parameters on an evaluator-side model
(any role in the evaluator configuration, or the core judge) make the run non-standard.

### Access check and request shape

The harness asks the tested agent for exactly one tool call per step: a chat-completions request with `tools`,
`tool_choice: "required"` and `temperature` 0. Providers accept that contract in different ways. Some OpenAI
reasoning models take function tools only on the Responses API and reject `temperature` there. Some gateways in
front of Claude reject `temperature` or mistranslate a forced `tool_choice`. DeepSeek rejects a forced
`tool_choice` while its thinking mode is on.

Before any task starts, `run` sends one tool-calling request to each tested model and takes the first of these
shapes that returns a tool call:

| # | Wire API | Fields removed |
|-|-|-|
| 1 | chat | none (the standard request) |
| 2 | chat | `temperature` |
| 3 | responses | none |
| 4 | responses | `temperature` |
| 5 | chat | `temperature`, `tool_choice` |

Switching the wire API keeps the forced tool call, so removing `tool_choice` comes last; without it the harness's
protocol repair handles a reply that has no tool call. An authentication error (401, 403), rate limiting (429),
a server error or an unreachable endpoint stops the check at once, since no other shape would help. If no shape
works, `run` stops and lists each shape with the provider's error.

`run` then sends one JSON request to the evaluator model, first as standard and then without `temperature`.
Reasoning models such as `gpt-6.1-sol` accept only their default temperature on some providers; on those, the
evaluator runs without the field. This is the same evaluator, and the run stays standard.

The chosen shapes are written to `model-access.json` in the run directory and reused when the run resumes, so
every task in a run sends the same requests. `report` lists them under the table (`agent access: <model> via
responses, without temperature`); report the agent's shape with your results. A model whose `models.json` entry sets `api` keeps that API
and its `params`, and is only checked. For DeepSeek, the `deepseek-flash` entry in `models.example.json` turns
the thinking mode off, so the standard request (shape 1) works.

## Single tasks and lower-level commands

- `rho-bench case-run --case <package.json> --output <dir> --agent-config <cfg>` runs one package.
- `rho-bench evaluation-run --plan <plan.json>` runs a hand-written cohort plan; `run` writes such a plan for you.
- `rho-bench serve` starts a local viewer for runs and reports.
