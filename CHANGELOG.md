# Changelog

## 0.1.0 — unreleased

First public release.

- Three domains (`beauty`, `coding`, `saas`, scene version `v41`) with 150 families and 750 tasks, run from the
  Hugging Face dataset `3chat/rho-bench` `v0.5.0` (English) through a frozen translation layer (`rho-english-eval`
  for one task).
- `rho-bench run` verifies the dataset, selects tasks by domain, arm and family, freezes the run and resumes it.
  `rho-bench report` computes pass rate, core pass rate, business pass rate, pass@k, pass^k and paired arm
  contrasts over valid runs; runs whose simulated customer broke its script are counted apart, not scored.
- Model access: `LLM_*` for the tested agent and optional `EVALUATOR_*` for the simulated customer and judges;
  `models.json` overrides endpoint, key variable, wire API and request parameters per model.
- Access check before each run: one tool-calling request per tested model finds the first request shape its
  gateway accepts (chat or Responses API, with or without `temperature` and a forced `tool_choice`), and one JSON
  request checks the evaluator (with or without `temperature`). The shapes are frozen for the run and reported;
  a wrong key or endpoint stops the run within seconds.
- Offline apart from the model gateways: the tokenizer vocabulary ships with the package. Resume reuses the
  conversation of an unfinished attempt and asks every judge again; transient 5xx gateway errors are retried.
- Task production pipeline: planning, five-arm family generation, reference replay, review and release.
