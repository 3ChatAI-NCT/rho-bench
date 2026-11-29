# Changelog

## 0.1.0 — unreleased

First public release.

- Three domains (`beauty`, `coding`, `saas`, scene version `v41`) with 150 families and 750 tasks, run from the
  Hugging Face dataset `v1.0.1`.
- `rho-bench run` verifies the dataset, selects tasks by domain, arm and family, freezes the run and resumes it.
  `rho-bench report` computes pass rate, business pass rate, pass@k, pass^k and paired arm contrasts.
- Task production pipeline: planning, five-arm family generation, reference replay, review and release.
