# Adding a domain

A domain is a **scene adapter** registered under `(kind, version)`. Production, runtime and evaluation code are
shared. The adapter supplies the role's documents, the business database, the tools and the rules for building
a task's initial state. The `coding` adapter (`src/rho_bench/scenes/coding/`) is the smallest complete
example. `saas/v41.py` follows the same shape.

## 1. Source materials

Lay out the role as a frontline employee would receive it:

```text
<source>/
├── workspace/                 # documents the agent may read: handbook, processes, compliance, knowledge
└── environment/db_schema.yaml # business tables, fields, defaults and which fields a task may preset
```

`compile_assets(source)` reads this directory into one content-hashed asset bundle (documents, database
schema, tool definitions). Packages embed the bundle, so a published task never depends on the source tree.

## 2. The adapter

```python
class MyScene:
    kind = "mydomain"
    version = "v1"
    compile_assets = staticmethod(compile_assets)  # source directory -> asset bundle
    prepare_assets = staticmethod(deepcopy)

    def validate_assets(self, assets): ...  # reject unknown versions or a changed content hash
    def fixture_contract(self, assets): ...  # what a task may set in its initial database
    def validate_execution(self, execution, assets): ...  # build the task's initial database; deterministic
    def apply_authoring_policies(self, assets, binding): ...
    def create_environment(
        self, execution, assets, directory, log, clients, model
    ): ...  # an environment for one run (see below)
    def agent_view(self, entry, execution): ...  # role line, entry context, business time, entry document
```

The environment returned by `create_environment` exposes:

| Member | Contract |
| --- | --- |
| `tool_schemas` | JSON schemas of the business tools shown to the agent |
| `call(name, arguments, call_id, turn)` | Execute one tool call and return `{'status': ..., ...}`. Writes are transactional; invalid arguments return `invalid_param` and change nothing. |
| `state` | The current business database, compared with the initial state by the judges |
| `termination_reason` | Set when a tool ends the conversation (for example a hand-off to a human) |

Document reading (`read`, `grep`, …) comes from the shared `DocumentWorkspace`, so adapters implement only
business tools.

## 3. Register it

Add the adapter to `get_scene` in `src/rho_bench/scenes/registry.py`. Unknown `(kind, version)` pairs never fall
back to another scene.

## 4. Check it

- `validate_execution` must be deterministic. Reference replay builds the initial state twice and compares them.
- Every task's reference actions should replay through `scenes/v41_replay.py` with the expected tool statuses and
  pass all program checks. This check needs no model calls when no tool calls a model.
- Add outcome rules under `configs/evaluation/outcomes/<kind>.yaml` if the domain's cases carry no structured
  database expectation, and attribution notes under `configs/attribution/scenes/<kind>.yaml`.
- Add tests next to `tests/test_coding_v41.py`.

Tasks for a new domain come from the [production pipeline](production-pipeline.md).
