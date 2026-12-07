"""Public commands for the modular planning → production → runtime → assessment path."""

import argparse
import json
import os
import sys
from pathlib import Path
from rho_bench.common import ROOT, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.contracts.episode import RunConfig
from rho_bench.infrastructure.artifact_store.local import ArtifactStore
from rho_bench.orchestration.scheduler import Scheduler


def config_args(cmd):
    cmd.add_argument("--config", type=Path, help="Run config: turn limits and, for older runs, all models")
    cmd.add_argument(
        "--agent-config", type=Path, help="Tested side: the agent model (configs/evaluation/agent.json)"
    )
    cmd.add_argument(
        "--evaluator-config",
        type=Path,
        help="Evaluation side: customer, judge, audit and attribution models (configs/evaluation/evaluator.json)",
    )


def run_config(args):
    """One run config from the legacy file plus the two role files; the role files win."""
    from rho_bench.contracts.episode import compose

    load = lambda path: read(path) if path else None
    return compose(load(args.config), load(args.agent_config), load(args.evaluator_config))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--store", type=Path, default=ROOT / "artifacts/store")
    sub = p.add_subparsers(dest="command", required=True)
    repair = sub.add_parser(
        "case-repair-variant",
        help="Repair one variant against its original family and independently review the revision",
    )
    for field in ("family", "template", "ticket", "output"):
        repair.add_argument("--" + field, required=True, type=Path)
    repair.add_argument("--arm", required=True)
    cohort = sub.add_parser(
        "evaluation-run", help="Evaluate a fixed plan with per-agent pools and shared service concurrency"
    )
    cohort.add_argument("--plan", type=Path, required=True)
    cohort.add_argument("--per-agent", type=int, default=200)
    cohort.add_argument("--per-service-model", type=int, default=400)
    summary = sub.add_parser(
        "evaluation-summary", help="Summarize a fixed five-variant cohort without running cases"
    )
    summary.add_argument("--plan", type=Path, required=True)
    bench = sub.add_parser(
        "run", help="Run published tasks against tested models; rerun the same command to resume"
    )
    bench.add_argument(
        "--agent-model",
        action="append",
        required=True,
        dest="agent_models",
        help="Tested model; repeat to compare",
    )
    bench.add_argument("--output", type=Path, required=True, help="Run directory, frozen by its run.json")
    bench.add_argument(
        "--data", type=Path, help="Unpacked dataset directory (default: data/rho-bench/v1.0.0)"
    )
    bench.add_argument(
        "--domain",
        action="append",
        choices=["all", "beauty", "coding", "saas"],
        help="Repeat for several; default all",
    )
    bench.add_argument("--variants", help="Comma-separated arms, e.g. NB,EF; default all five")
    bench.add_argument("--families", help="Comma-separated family ids")
    bench.add_argument("--num-families", type=int, help="First N families per domain, for smoke runs")
    bench.add_argument(
        "--trials", type=int, default=1, help="Runs per task and model (published results use 3)"
    )
    bench.add_argument("--max-concurrency", type=int, default=20, help="Concurrent tasks per tested model")
    bench.add_argument(
        "--evaluator", type=Path, help="Evaluator model roles (default: configs/evaluation/evaluator.json)"
    )
    bench.add_argument(
        "--models",
        type=Path,
        help="Per-model endpoint, key variable and request parameters (default: ./models.json if present)",
    )
    bench_report = sub.add_parser("report", help="Summarize a run directory without model calls")
    bench_report.add_argument("--run", type=Path, required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8771)
    export = sub.add_parser(
        "case-export", help="Export a delivery + explicit scene assets as a portable package"
    )
    export.add_argument("--delivery", type=Path, required=True)
    export.add_argument("--assets", type=Path, required=True)
    export.add_argument("--persona", type=Path, required=True)
    export.add_argument(
        "--job", type=Path, help="Materialize the current production job and explicit business policies"
    )
    export.add_argument("--scene", default="beauty")
    export.add_argument("--scene-version", default="v25")
    export.add_argument("--output", type=Path, required=True)
    for command in ["case-compile", "case-run", "case-rejudge", "case-evaluate"]:
        cmd = sub.add_parser(command)
        cmd.add_argument("--case", type=Path, required=True)
        cmd.add_argument("--output", type=Path, required=True)
        config_args(cmd)
        if command == "case-evaluate":
            cmd.add_argument(
                "--run",
                type=Path,
                help="Import an existing run read-only; only missing scoring may be performed",
            )
            cmd.add_argument(
                "--selected-receipt",
                type=Path,
                help="Committed supplemental score for a previously unresolved batch slot",
            )
        if command == "case-rejudge":
            cmd.add_argument("--run", type=Path, required=True)
    init = sub.add_parser("plan-init")
    init.add_argument("--batch", type=Path, required=True)
    init.add_argument("--config", type=Path, required=True)
    stage = sub.add_parser("plan-stage")
    stage.add_argument("--batch", type=Path, required=True)
    stage.add_argument("stage", choices=["map", "types", "annotate"])
    select = sub.add_parser("plan-select")
    select.add_argument("--batch", type=Path, required=True)
    select.add_argument("--count", type=int, required=True)
    select.add_argument("--preferences")
    select.add_argument("--tolerance-pp", type=float, help="V4.1 scene outcome tolerance")
    freeze = sub.add_parser(
        "plan-seed-freeze", help="Freeze verified V4.1 five-arm Seeds for formal selection"
    )
    freeze.add_argument("--batch", type=Path, required=True)
    freeze.add_argument("--inventory", type=Path, nargs="+", required=True)
    freeze.add_argument("--model", default="gpt-6.1-sol")
    freeze.add_argument("--workers", type=int, default=30)
    publish = sub.add_parser("plan-publish")
    publish.add_argument("--batch", type=Path, required=True)
    publish.add_argument("--decision", type=Path, required=True)
    prepare = sub.add_parser("production-prepare")
    prepare.add_argument("--batch", type=Path, required=True)
    prepare.add_argument("--config", type=Path)
    produce = sub.add_parser("produce")
    produce.add_argument("--jobs", type=Path, required=True)
    produce.add_argument("--output", type=Path, required=True)
    produce.add_argument("--workers", type=int, default=30)
    report = sub.add_parser("report-export")
    report.add_argument("--batch", required=True)
    report.add_argument("--output", type=Path, required=True)
    report.add_argument(
        "--start",
        default="runtime",
        choices=["materials", "world", "blueprint", "production", "collection", "runtime"],
    )
    family = sub.add_parser(
        "family-build", help="Derive and review A/B/C/D from a Golden Case and disclosure design"
    )
    family.add_argument("--case", type=Path, required=True)
    family.add_argument("--design", type=Path, required=True)
    family.add_argument("--output", type=Path, required=True)
    family.add_argument("--model", default="gpt-6-sol")
    family_run = sub.add_parser("family-run", help="Run all four frozen variants with paired repetitions")
    family_run.add_argument("--family", type=Path, required=True)
    family_run.add_argument("--run-id", required=True)
    config_args(family_run)
    family_run.add_argument("--repeats", type=int, default=1)
    family_run.add_argument("--workers", type=int, default=4)
    family_run.add_argument(
        "--resume-from", help="Recover a settled compatible run, preserving completed outcomes"
    )
    research_build = sub.add_parser(
        "research-build", help="Compile E0/E1/E2/E3 experiments from a source-grounded case"
    )
    research_build.add_argument("--case", type=Path, required=True)
    research_build.add_argument("--design", type=Path, required=True)
    research_build.add_argument("--output", type=Path, required=True)
    research_build.add_argument("--model", default="gpt-6-sol")
    for command in ("research-run", "research-review"):
        cmd = sub.add_parser(command)
        cmd.add_argument("--suite", type=Path, required=True)
        cmd.add_argument("--run-id", required=True)
        config_args(cmd)
        cmd.add_argument("--workers", type=int, default=30)
        if command == "research-review":
            cmd.add_argument("--review-id", default="review-1")
    research_plan = sub.add_parser("research-plan", help="Select ten research Seeds after pilot acceptance")
    research_plan.add_argument("--planning", type=Path, required=True)
    research_plan.add_argument("--pilot", type=Path, required=True)
    research_plan.add_argument("--output", type=Path, required=True)
    research_plan.add_argument("--feedback", type=Path, help="Prior review and concrete revision findings")
    research_produce = sub.add_parser(
        "research-produce", help="Author and review the remaining nine research suites"
    )
    research_produce.add_argument("--selection", type=Path, required=True)
    research_produce.add_argument("--planning", type=Path, required=True)
    research_produce.add_argument("--output", type=Path, required=True)
    research_batch = sub.add_parser(
        "research-batch-run", help="Run ten suites with a shared pool of 30 and preserve pilot evidence"
    )
    research_batch.add_argument("--batch", type=Path, required=True)
    research_batch.add_argument("--run-id", default="smoke-1")
    config_args(research_batch)
    research_report = sub.add_parser(
        "research-report", help="Export research, business and full-task results separately"
    )
    research_report.add_argument("--batch", type=Path, required=True)
    research_report.add_argument("--run-id", default="smoke-1")
    research_report.add_argument("--output", type=Path, required=True)
    recompute = sub.add_parser(
        "pass-line-recompute", help="Score an existing judgment under the gated pass line; no model call"
    )
    recompute.add_argument("--case", type=Path, required=True)
    recompute.add_argument("--run", type=Path, required=True)
    recompute.add_argument(
        "--assessment", type=Path, help="Directory with judge.json (default: RUN/assessment)"
    )
    recompute.add_argument("--output", type=Path, required=True)
    attribution = sub.add_parser(
        "attribution-run", help="Attribute one assessed run that missed the pass line"
    )
    attribution.add_argument("--case", type=Path, required=True)
    attribution.add_argument("--run", type=Path, required=True)
    attribution.add_argument(
        "--assessment", type=Path, help="Directory with judge.json and result.json (default: RUN/assessment)"
    )
    attribution.add_argument("--output", type=Path, required=True)
    attribution.add_argument(
        "--evaluator-config", type=Path, help="Evaluation side config; supplies attribution models"
    )
    attribution.add_argument("--model", help="Attribution model; overrides the evaluator config")
    attribution.add_argument(
        "--review-model", help="Optional second model that independently reviews each label"
    )
    attribution_report = sub.add_parser("attribution-report", help="Render a drill-down attribution report")
    attribution_report.add_argument("--inputs", type=Path, nargs="+", required=True)
    attribution_report.add_argument("--output", type=Path, required=True)
    attribution_report.add_argument("--title")
    attribution_report.add_argument(
        "--conclusions",
        type=Path,
        help="YAML with findings (list of text) and featured (list of run ids) to replace the generated ones",
    )
    args = p.parse_args(argv)
    store = ArtifactStore(args.store)
    if args.command == "pass-line-recompute":
        from rho_bench.evaluation.service import recompute_pass_line

        result = recompute_pass_line(
            read(args.case), args.run, args.assessment or args.run / "assessment", args.output
        )
        print(
            json.dumps(
                {"case_id": result["case_id"], "status": result["pass_line"]["status"]}, ensure_ascii=False
            )
        )
        return result
    if args.command == "attribution-run":
        from rho_bench.contracts.episode import EvaluatorConfig
        from rho_bench.evaluation.attribution.service import attribute_run

        evaluator = (
            EvaluatorConfig.model_validate(read(args.evaluator_config)) if args.evaluator_config else None
        )
        model = args.model or (evaluator and evaluator.attribution)
        if not model:
            raise ValueError("Give --model or an evaluator config with an attribution model")
        result = attribute_run(
            read(args.case),
            args.run,
            args.assessment or args.run / "assessment",
            args.output,
            {
                "model": model,
                "review_model": args.review_model or (evaluator and evaluator.attribution_review),
                "evaluator_version": evaluator.version if evaluator else None,
            },
        )
        result = {k: result[k] for k in ("case_id", "status")} | (
            {"label": result["label"]["sub"]} if result["status"] == "fail" else {}
        )
        print(json.dumps(result, ensure_ascii=False))
        return result
    if args.command == "attribution-report":
        from rho_bench.evaluation.attribution.report import render

        result = render(args.inputs, args.output, args.title, args.conclusions)
        print(
            json.dumps(
                {"runs": result["runs"], "failed": result["failed"], "output": str(args.output)},
                ensure_ascii=False,
            )
        )
        return result
    if args.command == "serve":
        from rho_bench.application.server import serve

        return serve(args.port)
    if args.command == "report-export":
        from rho_bench.application.reporting.export import export

        return print(export(args.batch, args.output, args.start))
    if args.command == "family-build":
        from rho_bench.production.experiments import build_family

        result = build_family(read(args.case), read(args.design), args.output, args.model)
        print(
            json.dumps(
                {"id": result["id"], "status": result["status"], "variants": list(result["variants"])},
                ensure_ascii=False,
            )
        )
        return result
    if args.command == "research-build":
        from rho_bench.production.research import derive

        result = derive(read(args.case), read(args.design), args.output, args.model)
        print(json.dumps({"id": result["id"], "status": result["status"]}, ensure_ascii=False))
        return result
    if args.command in ("research-plan", "research-produce", "research-batch-run", "research-report"):
        if args.command == "research-plan":
            from rho_bench.production.research_author import select_seeds

            result = select_seeds(
                args.planning,
                args.pilot,
                args.output,
                feedback=read(args.feedback) if args.feedback else None,
            )
        elif args.command == "research-produce":
            from rho_bench.application.research_batch import prepare_ten

            result = prepare_ten(args.selection, args.planning, args.output)
        elif args.command == "research-batch-run":
            from rho_bench.application.research_batch import run_ten

            result = run_ten(args.batch, args.run_id, run_config(args) or None)
        else:
            from rho_bench.application.reporting.research import report

            result = report(args.batch, args.output, args.run_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    if args.command in ("research-run", "research-review"):
        from rho_bench.application.research import run_suite, review_run

        config = RunConfig.model_validate(run_config(args))
        result = (
            run_suite(args.suite, args.run_id, config, args.workers)
            if args.command == "research-run"
            else review_run(args.suite, args.run_id, args.review_id, config.models.judge)
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    if args.command == "family-run":
        from rho_bench.application.experiments import run_family

        result = run_family(
            args.family,
            args.run_id,
            run_config(args) or None,
            args.repeats,
            args.workers,
            resume_from=args.resume_from,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    if args.command == "case-repair-variant":
        from rho_bench.orchestration.recovery.package import repair_variant

        result = repair_variant(args.family, args.arm, args.template, args.ticket, args.output)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    if args.command == "evaluation-run":
        from rho_bench.orchestration.recovery.cohort import run_cohort

        result = run_cohort(args.plan, args.store, args.per_agent, args.per_service_model)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["errors"]:
            raise SystemExit(1)
        return result
    if args.command == "evaluation-summary":
        from rho_bench.orchestration.recovery.cohort import summarize

        result = summarize(args.plan)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    if args.command in ("run", "report"):
        from rho_bench.application import benchmark

        if args.command == "report":
            result = benchmark.report(args.run)
        else:
            if args.models:
                os.environ["RHO_BENCH_MODELS"] = str(args.models.resolve())
            split = lambda value: [v.strip() for v in value.split(",") if v.strip()] if value else None
            selection = {
                k: v
                for k, v in {
                    "data": args.data,
                    "evaluator": args.evaluator,
                    "domains": args.domain or ["all"],
                    "variants": split(args.variants),
                    "families": split(args.families),
                    "num_families": args.num_families,
                    "trials": args.trials,
                }.items()
                if v is not None
            }
            from rho_bench.application.model_access import AccessError

            try:
                outcome = benchmark.run(
                    args.output, args.agent_models, args.store, args.max_concurrency, **selection
                )
            except AccessError as exc:
                # 配置问题：只给出原因和修改方法，不打印调用栈。
                print(f"error: {exc}", file=sys.stderr)
                raise SystemExit(1) from None
            result = outcome["summary"]
            for error in outcome["errors"]:
                print(f"error {error['case_id']} [{error['model']}]: {error['error']}")
        print(benchmark.table(result))
        if args.command == "run" and outcome["errors"]:
            raise SystemExit(1)
        return result
    if args.command == "case-evaluate":
        from rho_bench.orchestration.recovery.evaluation import evaluate

        with Scheduler().slot():
            result = evaluate(
                read(args.case),
                args.output,
                run_config(args),
                source=args.run,
                selected_receipt=args.selected_receipt,
                cooldown_directory=args.store / "provider-cooldowns",
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    if args.command == "case-export":
        from rho_bench.production.compilation.package import build_package, build_job_package

        if args.output.exists():
            raise ValueError("Use a new output path")
        inputs = (read(args.delivery), read(args.assets), read(args.persona))
        package = (
            build_job_package(inputs[0], read(args.job), inputs[1], inputs[2])
            if args.job
            else build_package(*inputs, scene_kind=args.scene, scene_version=args.scene_version)
        )
        write(args.output, package.model_dump())
        result = store.put("cases", package.model_dump())
    elif args.command.startswith("case-"):
        package = CasePackage.model_validate(read(args.case))
        config = RunConfig.model_validate(run_config(args))
        if args.output.exists():
            raise ValueError("Use a fresh output directory; completed evidence is immutable")
        case_ref = store.put("cases", package.model_dump())
        with Scheduler().slot():
            if args.command == "case-compile":
                from rho_bench.production.compilation.views import compile_views

                if package.compiled_views is not None:
                    raise ValueError("Case already has frozen views; use case-run")
                package = compile_views(package, args.output, config.models.compiler)
                result = store.put("cases", package.model_dump(), [case_ref])
            elif args.command == "case-run":
                from rho_bench.runtime.session.runner import run_package

                result = run_package(package, args.output, config)
                references = {"case": case_ref}
                if (args.output / "episode.json").exists():
                    references["episode"] = store.put(
                        "episodes", read(args.output / "episode.json"), [case_ref]
                    )
                if (args.output / "assessment/result.json").exists():
                    references["assessment"] = store.put(
                        "assessments",
                        {
                            "manifest": result,
                            "judge": read(args.output / "judge.json"),
                            "simulation_audit": read(args.output / "simulation-audit.json"),
                        },
                        list(references.values()),
                    )
                write(args.output / "artifact-refs.json", references)
            else:
                from rho_bench.evaluation.service import rejudge

                result = rejudge(package, args.run, args.output, config)
                episode_ref = store.put("episodes", read(args.run / "episode.json"), [case_ref])
                reference = store.put(
                    "assessments",
                    {
                        "result": result,
                        "judge": read(args.output / "judge.json"),
                        "simulation_audit": read(args.output / "simulation-audit.json"),
                        "provenance": read(args.output / "rejudge-provenance.json"),
                    },
                    [case_ref, episode_ref],
                )
                write(
                    args.output / "artifact-refs.json",
                    {"assessment": reference, "episode": episode_ref, "case": case_ref},
                )
        if args.evaluator_config:
            write(args.output / "evaluator-config.json", read(args.evaluator_config))
    elif args.command == "plan-init":
        from rho_bench.planning.workflow import init

        result = init(args.batch.resolve(), read(args.config))
        store.put("sources", result)
    elif args.command == "plan-stage":
        from rho_bench.planning.workflow import map_cards, customer_types, annotate

        result = {
            "stage": args.stage,
            "result": {"map": map_cards, "types": customer_types, "annotate": annotate}[args.stage](
                args.batch.resolve()
            ),
        }
    elif args.command == "plan-publish":
        from rho_bench.planning.release import publish

        result = publish(args.batch.resolve(), read(args.decision), store)
    elif args.command == "plan-seed-freeze":
        from rho_bench.application.seed_outcome_audit import run_freeze

        result = run_freeze(args.inventory, args.batch.resolve(), args.model, args.workers)
    elif args.command == "plan-select" and (args.batch / "seed-freeze.json").exists():
        from rho_bench.planning.selection.outcomes import select_frozen

        if args.preferences:
            p.error(
                "V4.1 five-arm selection reads outcome targets from the scene; free-text preferences are unsupported"
            )
        result = select_frozen(args.batch.resolve(), args.count, args.tolerance_pp)
    elif args.command == "plan-select":
        if not args.preferences or args.tolerance_pp is not None:
            p.error("Freeze V4.1 Seeds with plan-seed-freeze first; legacy planning requires --preferences")
        from rho_bench.planning.selection.batch import select

        result = select(args.batch.resolve(), args.count, args.preferences).model_dump()
        store.put("batches", result)
    elif args.command == "production-prepare":
        from rho_bench.production.batch import prepare

        prepare(args.batch.resolve(), read(args.config) if args.config else None)
        result = {"jobs": str(args.batch.resolve() / "jobs.json")}
    else:
        from rho_bench.production.author.loop import run

        jobs = read(args.jobs)
        scheduler = Scheduler()
        if not 1 <= args.workers <= scheduler.limit or not jobs:
            raise ValueError(f"Use 1..{scheduler.limit} workers and nonempty jobs")
        args.output.mkdir(parents=True, exist_ok=False)

        def one(pair):
            index, job = pair
            directory = args.output / f"case-{index:03}"
            try:
                result = run(job, directory)
                package_path = directory / "case-package.json"
                if package_path.exists():
                    package = CasePackage.model_validate(read(package_path))
                    write(
                        directory / "artifact-refs.json", {"case": store.put("cases", package.model_dump())}
                    )
                return result
            except Exception as exc:
                result = {"status": "execution_incomplete", "error": str(exc)}
                write(directory / "execution-error.json", result)
                return result

        result = scheduler.map(one, enumerate(jobs, 1), workers=args.workers)
        write(args.output / "summary.json", result)
        batch = args.jobs.resolve().parent
        if (batch / "run.json").exists() and args.output.resolve().is_relative_to(batch):
            from rho_bench.production.batch import inspect

            write(
                batch / "case-index.json",
                {
                    "cases": {
                        job["seed"]["id"]: {
                            "directory": str((args.output / f"case-{i:03}").resolve().relative_to(batch))
                        }
                        for i, job in enumerate(jobs, 1)
                    }
                },
            )
            inspect(batch, args.output.resolve())
            manifest = read(batch / "run.json")
            manifest.update(
                report_state="settled",
                full_pipeline_complete=all(r.get("full_pipeline_complete") for r in result),
            )
            write(batch / "run.json", manifest)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def entrypoint():
    """Console scripts must not pass a successful result object to sys.exit."""
    main()


if __name__ == "__main__":
    entrypoint()
