"""Production calls the public package Runtime, never a concrete scene runner."""

from pathlib import Path
from rho_bench.common import read, write
from rho_bench.contracts.episode import RunConfig, ModelRoles
from rho_bench.scenes.registry import get_scene
from rho_bench.production.compilation.package import build_job_package
from rho_bench.production.compilation.views import compile_views, reuse_compiled_views
from rho_bench.runtime.session.runner import run_package
from rho_bench.production.acceptance.reassessment import reusable_run, reassess_frozen_run


def trial(spec, job, directory):
    config = job["runtime_validation"]
    adapter = get_scene(job.get("scene_kind", "beauty"), job.get("scene_version", "v25"))
    assets = adapter.compile_assets(config["source_snapshot"])
    package = build_job_package(spec, job, assets, read(config["persona"]))
    model = config.get("model", job.get("model", "gpt-6-sol"))
    roles = ModelRoles.model_validate(config.get("models") or {k: model for k in ModelRoles.model_fields})
    previous_path = Path(directory).parent / "case-package.json"
    if previous_path.exists():
        from rho_bench.contracts.case import CasePackage

        previous = CasePackage.model_validate(read(previous_path))
        if previous.compiled_views is not None and all(
            getattr(package, key) == getattr(previous, key)
            for key in ("schema_version", "scene_kind", "scene_version", "execution", "assets", "persona")
        ):
            package = reuse_compiled_views(package, previous)
            write(
                Path(directory).with_name(Path(directory).name + "-compilation-reuse.json"),
                package.compilation["frozen_reuse"],
            )
    package = compile_views(
        package, Path(directory).with_name(Path(directory).name + "-compilation"), roles.compiler
    )
    write(Path(directory).parent / "case-package.json", package.model_dump())
    run_config = RunConfig(
        models=roles, purpose="production_trial", simulation_retries=config.get("simulation_retries", 1)
    )
    # The author loop still spends one revision/validation attempt and performs its
    # independent runtime review. Only unchanged execution avoids another dialogue.
    directory = Path(directory)
    if directory.name.startswith("runtime-") and directory.name[8:].isdigit():
        number = int(directory.name[8:])
        previous_run = directory.with_name(f"runtime-{number - 1}")
        if number > 1 and reusable_run(package, previous_run, run_config):
            return reassess_frozen_run(package, previous_run, directory, run_config)
    return run_package(package, directory, run_config)
