# ρ-bench

**Evaluating whether role-delegated agents can form and pursue goals in proactive dialogue.**

[中文说明](README_zh.md) · [Paper (arXiv:2612.03181)](https://arxiv.org/abs/2612.03181) · [Dataset on Hugging Face](https://huggingface.co/datasets/3chat/rho-bench) · [3Chat.ai](https://www.3chat.ai/?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme)

A task-oriented agent stops once it has answered the question in front of it. An agent that holds a
*role* — a pre-sales consultant, an education advisor, a customer-success manager — also has to decide
whether the conversation holds something it should act on within its remit: discover the need, form a
concrete sub-goal, adapt to what the person wants, and either push forward, stop, or hand off.

ρ-bench measures that ability:

- **R — Role**: the standing duty the agent is delegated, with its business goal, rules, permissions,
  knowledge and tools.
- **H — Human**: the person being served, with their own facts, preferences, willingness and right to decide.
- **O — Objective**: the checkable stage goal the agent forms and pursues from its role, the person's
  needs and what it knows.

## What is in the benchmark

| Domain | Role | Families | Tasks |
| --- | --- | --- | --- |
| `beauty` | Skincare brand member-service consultant | 50 | 250 |
| `coding` | Coding-education course advisor | 50 | 250 |
| `saas` | SaaS pre-sales consultant | 50 | 250 |

Each **task family** keeps the same role and initial environment and varies one thing at a time across five
controlled arms, so differences between arms can be attributed to that change:

| Arm | Name | What changes |
| --- | --- | --- |
| `NB` | Natural-Base | The baseline: a realistic customer; the opportunity must be discovered |
| `KN` | Known-Need | The fact the agent should have discovered is disclosed up front |
| `ER` | Explicit-Request | The customer states the goal the agent should have formed |
| `NO` | No-Opportunity | The facts change so that there is nothing worth pursuing |
| `EF` | Explicit-Refusal | The customer declines part of the proposal; the right move changes |

Every task is a frozen, self-contained package: the agent's role documents and tools, a per-task business
database, a simulated customer card with disclosure and stopping rules, and the judging contract. Runs use
real tool execution against that database; reference solutions are replayed by program to validate each task.

## Install

Python 3.11+ and [uv](https://docs.astral.sh/uv/). Node.js 22+ is needed only for the production pipeline.

```bash
git clone https://github.com/3ChatAI-NCT/rho-bench.git
cd rho-bench
uv sync
cp .env.example .env   # then fill in the two gateways below
```

A run has two sides: the agent you test, and the **evaluator** — everything else, i.e. the simulated customer
and all judges, which share one fixed model, `gpt-6.1-sol`. Each side is reached through an OpenAI-compatible
chat-completions endpoint:

```bash
LLM_BASE_URL=...         # where your agent model is served
LLM_API_KEY=...
EVALUATOR_BASE_URL=...   # where gpt-6.1-sol is served; omit both when the same gateway serves it
EVALUATOR_API_KEY=...
```

Providers differ on how they accept tool calls: some reasoning models take function tools only on the Responses
API, and some gateways reject `temperature` or a forced `tool_choice`. You do not configure this. Before any task
starts, `run` sends one tool-calling request to each tested model and one request to the evaluator, uses the
first request shape each gateway accepts for the whole run, and states it in the report. A wrong key or endpoint stops the run within
seconds, with the provider's error.

## Data

The tasks are published separately on Hugging Face as [`3chat/rho-bench`](https://huggingface.co/datasets/3chat/rho-bench)
release `v0.5.0`. Download the pinned revision into `data/`:

```bash
uv run --with huggingface_hub hf download 3chat/rho-bench --repo-type dataset --revision 2d28e813c62bc1601f98a6107f3c0053fd1eac52 --local-dir data/rho-bench/v0.5.0
```

`rho-bench run` verifies every file it uses against the dataset's `SHA256SUMS`, and each task against the SHA-256
of its published package.

Only two things need network access: downloading the dataset above, once, and the two model gateways during a
run. Everything else, including the tokenizer vocabulary used by the beauty knowledge search, ships with the
package.

The scene engines execute the original business records of each task. A frozen translation layer
(`src/rho_bench/english/`) gives the agent, the simulated customer and the judges English documents, tool schemas
and instructions, and maps English tool arguments back to the engine's values. It is bound to the exact English
release, so the same task always runs against the same state.

## Run

```bash
# Smoke run: two families, two arms, one domain
uv run rho-bench run --agent-model <model> --domain coding --variants NB,EF --num-families 2 --output runs/smoke

# Full benchmark, three trials per task
uv run rho-bench run --agent-model <model> --trials 3 --output runs/<model>

# Metrics, without model calls
uv run rho-bench report --run runs/<model>
```

A run directory is frozen by its `run.json` (dataset version, task selection, models, trials, evaluator models
and rollout limits). Re-running the same command resumes it; a changed selection is refused. Pass
`--agent-model` several times to compare models in one run. See [docs/running.md](docs/running.md) for every
option, the output layout and how each metric is computed.

## Results

Key headline findings from [arXiv:2612.03181](https://arxiv.org/abs/2612.03181) (7 evaluated models across 150 task families):

- **Natural role fulfillment (`NB`)**: Claude Opus 5-5 leads at **45.1%** success, followed by DeepSeek 4.1 Flash at **37.8%**.
- **Initiative gap vs. explicit instructions**: In matched comparisons, the frontier group leads by **+4.4 percentage points** under natural openings (`NB`), widening to **+11.0 percentage points** under explicit requests (`ER`) — showing that autonomous opportunity discovery and goal formation remain the primary bottleneck.

See the full per-domain and five-arm breakdown in the [arXiv paper](https://arxiv.org/abs/2612.03181).

## Repository layout

```text
src/rho_bench/
├── contracts/       # CasePackage, Episode and evaluation schemas
├── scenes/          # domain adapters: assets, tools, business database, replay
├── runtime/         # agent harness, simulated customer, sessions, visibility boundaries
├── evaluation/      # judges, state checks, pass lines, attribution
├── orchestration/   # concurrency, durable queues, bounded recovery, cohort runs
├── planning/        # production pipeline: source materials, state machine, seed design
├── production/      # production pipeline: authoring, review, compilation, acceptance
├── english/         # English release: translation layer and per-task bindings
├── infrastructure/  # model transport, Pi agent executor, content-addressed store
└── application/     # the rho-bench CLI, run/report, reports and HTTP viewer
agents/pi/           # Node executor for the authoring and review agents
configs/             # evaluator models, outcome rules, attribution taxonomy
docs/                # running, domains, adding a domain, production pipeline
```

More: [task format and judging](docs/domains.md) · [adding a domain](docs/adding-a-domain.md) ·
[production pipeline](docs/production-pipeline.md) · [architecture](docs/architecture/README.md)

## Development

```bash
uv sync --extra dev
uv run pytest -q                      # tests needing scene materials skip themselves
uv run ruff check && uv run ruff format --check
(cd agents/pi && npm ci && node --test *.test.mjs)
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Citation

```bibtex
@misc{wang2026rhobenchevaluatinggoaldirectedinitiative,
      title={$\rho$-bench: Evaluating Goal-Directed Initiative in Role-Based Agents}, 
      author={Ziwen Wang and Tingting Li},
      year={2026},
      eprint={2612.03181},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2612.03181}, 
}
```

## License

The code is released under the [Apache License 2.0](LICENSE). The dataset is released under the MIT License (see
the dataset's `LICENSE`).

## About 3Chat.ai

ρ-bench is released by [**3Chat.ai**](https://www.3chat.ai/?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme) (`NEW CORE TECH CO., PTE. LTD.`, Singapore) — a revenue-first **AI Sales Agent** built to close across 20+ social, messaging, and e-commerce channels (WhatsApp, Instagram, Facebook, TikTok, Shopify, WeCom, WeChat, Website & Open API).

- **Core Features:** **3Chat Agent** (24/7 multilingual closing, 5-layer customer memory via `3Chat AgentRuntime`, proactive follow-up & precision handoff), **3Chat Builder** (natural-language SOP configuration & sandbox testing), and **Customer Growth MCP** (WorkBuddy, Doubao, ChatGPT, Claude, Gemini).
- **Verified Customer Proof:** Trusted by **XPeng** (-50% operating cost, ~+50% store-visit conversion on WhatsApp in France), **Estée Lauder** (WeCom + MCP beauty retail), **SHOPLINE** (3x core productivity), **Scholff Wardrobe** (+20% unprompted store visits), **ByteDance**, **XTransfer**, **Xiaomi EV**, **Insta360**, **Gaotu**, and **iHerb**.

[Global Website (EN)](https://www.3chat.ai/?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme) · [中国官网 (中文)](https://www.3chatai.cn/?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme_cn) · [Start Free Trial](https://app.3chat.ai/chat/login?utm_source=github&utm_medium=channel_link&utm_campaign=freetrial_entry) · [Open API Docs](https://threechatai.redocly.app/guides/getting-started?utm_source=github&utm_medium=referral&utm_campaign=rho_bench&utm_content=repo_about_readme) · [Hugging Face](https://huggingface.co/3chat) · Contact: `contact@3chat.ai`
