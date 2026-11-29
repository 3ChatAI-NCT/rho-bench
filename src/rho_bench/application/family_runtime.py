"""Pin generator code and prompts for all attempts in a production batch."""

import fcntl
import hashlib
import shutil
from pathlib import Path
from rho_bench.common import ROOT, read, write


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def freeze_runtime(output, *, base_manifest=None, replacements=None):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    root = output / "runtime"
    with (output / "runtime.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        manifest = output / "runtime-manifest.json"
        if manifest.exists():
            saved = read(manifest)
            if saved["root"] != str(root):
                raise ValueError("Runtime snapshot location changed")
            for relative, expected in saved["files"].items():
                if file_hash(root / relative) != expected:
                    raise ValueError(f"Frozen runtime changed: {relative}")
            return root
        if root.exists():
            raise ValueError("Incomplete runtime snapshot preserved; use a fresh batch output")
        source_root = ROOT
        if base_manifest:
            original = read(base_manifest)
            source_root = Path(original["root"])
            if source_root.parent != Path(base_manifest).resolve().parent:
                raise ValueError("Base runtime does not match its manifest location")
            for relative, expected in original["files"].items():
                if file_hash(source_root / relative) != expected:
                    raise ValueError(f"Base runtime changed: {relative}")
        root.mkdir()
        shutil.copytree(
            source_root / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
        )
        shutil.copytree(
            source_root / "agents/pi",
            root / "agents/pi",
            ignore=shutil.ignore_patterns("node_modules", "__pycache__", "*.log"),
        )
        shutil.copy2(source_root / "pyproject.toml", root / "pyproject.toml")
        for relative, replacement in (replacements or {}).items():
            destination = (root / relative).resolve()
            if not destination.is_relative_to(root) or not destination.is_file():
                raise ValueError("Runtime replacement must identify an existing source file")
            shutil.copy2(replacement, destination)
        files = {str(path.relative_to(root)): file_hash(path) for path in root.rglob("*") if path.is_file()}
        # Dependencies are shared; source and prompts above are actual copies.
        for relative in (".venv", "agents/pi/node_modules", "materials"):
            source = source_root / relative
            if source.exists():
                (root / relative).symlink_to(source, target_is_directory=True)
        write(
            manifest,
            {
                "root": str(root),
                "source_root": str(source_root),
                "files": files,
                **(
                    {"replacement_sources": {key: str(value) for key, value in replacements.items()}}
                    if replacements
                    else {}
                ),
                "shared_dependencies": [".venv", "agents/pi/node_modules", "materials"],
            },
        )
        return root
