"""Read-only, manifest-bound public documents exposed to the service agent."""

import fnmatch
import hashlib
import inspect
import json
import shutil
import subprocess
from pathlib import Path
from typing import get_type_hints
from pydantic import create_model
from rho_bench.contracts.base import Model

MAX_BYTES = 20000


def is_tool(kind):
    def decorate(fn):
        fn.tool_kind = kind
        hints = get_type_hints(fn)
        fields = {
            name: (hints[name], ... if p.default is inspect.Parameter.empty else p.default)
            for name, p in inspect.signature(fn).parameters.items()
            if name != "self"
        }
        fn.arguments_model = create_model(fn.__name__ + "Arguments", __base__=Model, **fields)
        return fn

    return decorate


class DocumentWorkspace:
    def _path(self, path):
        requested = Path(path)
        if requested.is_absolute() or ".." in requested.parts:
            raise ValueError("Use a relative path inside the document workspace")
        target = self.workspace / requested
        if any(
            (self.workspace / Path(*requested.parts[:i])).is_symlink()
            for i in range(1, len(requested.parts) + 1)
        ):
            raise ValueError("Symlinks are not accessible")
        if not target.resolve().is_relative_to(self.workspace):
            raise ValueError("Path outside document workspace")
        return target

    def _files(self, path="."):
        target = self._path(path)
        if not target.exists():
            raise ValueError("Document path not found")
        files = []
        for name, sha in self.document_manifest["files"].items():
            p = self._path(name)
            if p == target or p.is_relative_to(target):
                if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != sha:
                    raise ValueError(f"Public document changed: {name}")
                files.append(name)
        if not files and target.is_file():
            raise ValueError("File is not in the public document manifest")
        return sorted(files)

    @is_tool("DOCUMENT")
    def ls(self, path: str = ".", limit: int = 100):
        """列出公开工作目录的文件与子目录；路径相对工作目录。默认100项，上限200。"""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be 1..200")
        target = self._path(path)
        if not target.is_dir():
            raise ValueError("Not a document directory")
        names = set()
        for name in self._files(path):
            parts = (self.workspace / name).relative_to(target).parts
            names.add(parts[0] + ("/" if len(parts) > 1 else ""))
        return {"path": path, "entries": sorted(names)[:limit], "truncated": len(names) > limit}

    @is_tool("DOCUMENT")
    def find(self, pattern: str, path: str = ".", limit: int = 100):
        """按glob查找公开文件名，例如 *.md 或 docs/materials/*.md。返回相对路径；上限200。"""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be 1..200")
        rows = [
            name
            for name in self._files(path)
            if fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(Path(name).name, pattern)
        ]
        return {"files": rows[:limit], "truncated": len(rows) > limit}

    @is_tool("DOCUMENT")
    def read(self, path: str, offset: int = 1, limit: int = 120):
        """按行读取公开文档。offset从1开始，limit最多300行；返回行号、文件哈希与截断提示。"""
        if offset < 1 or not 1 <= limit <= 300:
            raise ValueError("offset >= 1 and limit must be 1..300")
        files = self._files(path)
        if len(files) != 1 or not self._path(path).is_file():
            raise ValueError("read requires one public file")
        name = files[0]
        lines = (self.workspace / name).read_text().splitlines()
        selected, size = [], 0
        for i in range(offset - 1, min(len(lines), offset - 1 + limit)):
            text = lines[i]
            remaining = MAX_BYTES - size
            raw = text.encode()
            if len(raw) > remaining:
                if not selected:
                    selected.append(
                        {
                            "line": i + 1,
                            "text": raw[:remaining].decode(errors="ignore"),
                            "line_truncated": True,
                        }
                    )
                break
            selected.append({"line": i + 1, "text": text})
            size += len(raw)
        last = selected[-1]["line"] if selected else offset - 1
        truncated = last < len(lines) or any(x.get("line_truncated") for x in selected)
        return {
            "path": name,
            "sha256": self.document_manifest["files"][name],
            "lines": selected,
            "total_lines": len(lines),
            "truncated": truncated,
            "next_offset": last + 1 if last < len(lines) else None,
        }

    @is_tool("DOCUMENT")
    def grep(
        self,
        pattern: str,
        path: str = ".",
        glob: str = "*.md",
        ignore_case: bool = False,
        literal: bool = False,
        context: int = 2,
        limit: int = 40,
    ):
        """用ripgrep检索公开文档，支持正则或literal字面匹配。返回文件、行号、上下文与哈希，随后可read查看。"""
        if not pattern or len(pattern) > 500 or not 0 <= context <= 5 or not 1 <= limit <= 100:
            raise ValueError("Invalid search bounds: pattern 1..500 chars, context 0..5, limit 1..100")
        files = [
            name
            for name in self._files(path)
            if fnmatch.fnmatchcase(name, glob) or fnmatch.fnmatchcase(Path(name).name, glob)
        ]
        if not files:
            return {"matches": [], "truncated": False}
        rg = shutil.which("rg")
        if not rg:
            raise ValueError("ripgrep is unavailable in this runtime")
        # Apply the shared result limit in manifest path order, including during replay.
        command = [
            rg,
            "--json",
            "--threads",
            "1",
            "--no-config",
            "--no-ignore",
            "--max-count",
            str(limit + 1),
            "-e",
            pattern,
        ]
        if ignore_case:
            command.append("-i")
        if literal:
            command.append("-F")
        command += ["--", *files]
        try:
            output = subprocess.run(
                command, check=False, cwd=self.workspace, capture_output=True, text=True, timeout=5
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Search timeout; narrow pattern/path") from exc
        if output.returncode not in (0, 1):
            raise ValueError("Invalid search expression")
        matches, size, truncated = [], 0, False
        for raw in output.stdout.splitlines():
            row = json.loads(raw)
            if row["type"] != "match":
                continue
            name, line = row["data"]["path"]["text"], row["data"]["line_number"]
            lines = (self.workspace / name).read_text().splitlines()
            excerpt = [
                {"line": i + 1, "text": lines[i]}
                for i in range(max(0, line - 1 - context), min(len(lines), line + context))
            ]
            item = {
                "path": name,
                "line": line,
                "context": excerpt,
                "sha256": self.document_manifest["files"][name],
            }
            encoded = json.dumps(item, ensure_ascii=False).encode()
            if len(matches) == limit or size + len(encoded) > MAX_BYTES:
                truncated = True
                break
            matches.append(item)
            size += len(encoded)
        return {
            "matches": matches,
            "truncated": truncated,
            "hint": "Use read(path, offset, limit) for full context",
        }
