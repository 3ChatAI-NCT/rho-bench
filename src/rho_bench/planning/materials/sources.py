"""Immutable input packages with original files, located text and explicit visibility."""

import fnmatch
import hashlib
import io
import re
import shutil
import tempfile
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath

from rho_bench.common import ROOT, digest, read, write
from rho_bench.infrastructure.paths import safe_id

from rho_bench.infrastructure.paths import SOURCES

TEXT_TYPES = {".md", ".txt", ".json", ".yaml", ".yml", ".csv"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def extract(data, suffix):
    """Return located blocks; no execution of source macros, HTML or scripts."""
    if suffix in TEXT_TYPES:
        text = data.decode("utf-8-sig")
        return [{"location": f"line:{n}", "text": line} for n, line in enumerate(text.splitlines(), 1)]
    if suffix == ".pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as book:
            return [
                {"location": f"page:{i + 1}", "text": page.get_text(sort=True)} for i, page in enumerate(book)
            ]
    if suffix == ".docx":
        from docx import Document
        from docx.table import Table

        blocks = []
        for i, block in enumerate(Document(io.BytesIO(data)).iter_inner_content(), 1):
            if isinstance(block, Table):
                blocks.extend(
                    {"location": f"block:{i}/row:{j}", "text": " | ".join(c.text for c in row.cells)}
                    for j, row in enumerate(block.rows, 1)
                )
            else:
                blocks.append({"location": f"block:{i}", "text": block.text})
        return blocks
    if suffix == ".xlsx":
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
        try:
            return [
                {
                    "location": f"sheet:{sheet.title}/row:{row[0].row}",
                    "text": " | ".join(f"{c.coordinate}={c.value}" for c in row if c.value is not None),
                }
                for sheet in book
                for row in sheet.iter_rows()
                if row and any(c.value is not None for c in row)
            ]
        finally:
            book.close()
    return None


def zip_name(info):
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("utf-8")
        except (UnicodeError, ValueError):
            pass
    return unicodedata.normalize("NFC", name)


def source_files(path):
    path = Path(path).expanduser().resolve(strict=True)
    if path.is_file() and path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            seen = set()
            for info in archive.infolist():
                name = zip_name(info)
                relative = PurePosixPath(name)
                if info.is_dir() or "__MACOSX" in relative.parts or relative.name == ".DS_Store":
                    continue
                if relative.is_absolute() or ".." in relative.parts or "\\" in name:
                    raise ValueError(f"Unsafe archive path: {name}")
                if name in seen:
                    raise ValueError(f"Duplicate archive path: {name}")
                seen.add(name)
                yield name, archive.read(info)
    elif path.is_dir():
        for file in sorted(path.rglob("*")):
            if not file.is_file() or file.name == ".DS_Store":
                continue
            if not file.resolve().is_relative_to(path):
                raise ValueError(f"Source symlink escapes input: {file.name}")
            yield unicodedata.normalize("NFC", str(file.relative_to(path))), file.read_bytes()
    else:
        yield path.name, path.read_bytes()


def import_sources(config, root=SOURCES):
    """CLI-only import. All semantic sufficiency decisions belong to the P0 model."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=root))
    try:
        documents, groups = [], []
        for group in config["inputs"]:
            gid = safe_id(group["id"])
            if gid in {g["id"] for g in groups}:
                raise ValueError("Duplicate source group")
            groups.append({"id": gid, "kind": group["kind"]})
            for name, data in source_files(group["path"]):
                relative = f"{gid}/{name}"
                doc_id = "doc-" + digest(relative)[:16]
                visibility = group.get("visibility", "authoring_only")
                model_input = group.get("model_input", True)
                for rule in group.get("rules", []):
                    if fnmatch.fnmatch(name, rule["glob"]):
                        visibility = rule.get("visibility", visibility)
                        model_input = rule.get("model_input", model_input)
                if visibility not in {"authoring_only", "agent_workspace", "knowledge_tool_only"}:
                    raise ValueError(f"Unknown visibility: {visibility}")
                suffix = Path(name).suffix.lower()
                target = staging / "originals" / doc_id / Path(name).name
                target.parent.mkdir(parents=True)
                target.write_bytes(data)
                blocks, error = None, None
                try:
                    blocks = extract(data, suffix)
                except Exception as exc:  # noqa: BLE001 -- preserve format-specific parser failures
                    error = f"{type(exc).__name__}: {exc}"
                extracted = {"document_id": doc_id, "blocks": blocks or []}
                write(staging / "extracted" / f"{doc_id}.json", extracted)
                status = "failed" if error else "unsupported" if blocks is None else "extracted"
                if status == "extracted" and not any(b["text"].strip() for b in blocks):
                    status, error = (
                        "needs_review",
                        "No text extracted; inspect the original (possibly scanned)",
                    )
                documents.append(
                    {
                        "id": doc_id,
                        "group": gid,
                        "kind": group["kind"],
                        "name": relative,
                        "format": suffix,
                        "original": str(target.relative_to(staging)),
                        "sha256": sha(data),
                        "size_bytes": len(data),
                        "extracted": f"extracted/{doc_id}.json",
                        "text_hash": digest(extracted),
                        "visibility": visibility,
                        "model_input": bool(model_input and blocks is not None),
                        "parse_status": status,
                        "error": error,
                    }
                )
        payload = {
            "schema_version": "production-inputs-1",
            "scene_id": safe_id(config["scene_id"]),
            "title": config["title"],
            "revision": config["revision"],
            "groups": groups,
            "documents": sorted(documents, key=lambda d: d["name"]),
        }
        content_hash = digest(payload)
        sid = f"source-{content_hash[:20]}"
        package = {**payload, "id": sid, "content_hash": content_hash}
        write(staging / "manifest.json", package)
        destination = root / sid
        if destination.exists():
            load_sources(sid, root, verify=True)
            return read(destination / "manifest.json")
        staging.rename(destination)
        return package
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def load_sources(source_id, root=SOURCES, verify=False):
    folder = Path(root) / safe_id(source_id)
    package = read(folder / "manifest.json")
    if (
        digest({k: v for k, v in package.items() if k not in {"id", "content_hash"}})
        != package["content_hash"]
    ):
        raise ValueError("Input manifest hash mismatch")
    if package["id"] != source_id:
        raise ValueError("Input ID mismatch")
    if verify:
        for row in package["documents"]:
            if sha((folder / row["original"]).read_bytes()) != row["sha256"]:
                raise ValueError(f"Original source changed: {row['name']}")
            if digest(read(folder / row["extracted"])) != row["text_hash"]:
                raise ValueError(f"Extraction changed: {row['name']}")
    return package


def source_catalog(root=SOURCES):
    return [load_sources(p.parent.name, root) for p in sorted(Path(root).glob("source-*/manifest.json"))]


def document(source_id, document_id, root=SOURCES):
    package = load_sources(source_id, root)
    row = next((d for d in package["documents"] if d["id"] == document_id), None)
    if row is None:
        raise FileNotFoundError(document_id)
    data = read(Path(root) / source_id / row["extracted"])
    if digest(data) != row["text_hash"]:
        raise ValueError("Extraction changed")
    return {**row, **data}


def model_documents(source_id, root=SOURCES):
    package = load_sources(source_id, root, verify=True)
    return [
        {
            k: v
            for k, v in document(source_id, d["id"], root).items()
            if k in {"id", "name", "kind", "visibility", "blocks", "parse_status"}
        }
        for d in package["documents"]
        if d["model_input"]
    ]


def citation_text(citation, documents):
    doc = next((d for d in documents if d["id"] == citation["document_id"]), None)
    if doc is None:
        return ""
    blocks = {b["location"]: b["text"] for b in doc["blocks"]}
    location = citation["location"]
    if location in blocks:
        return blocks[location]
    offset = re.fullmatch(r"(.+)#chars:(\d+)-(\d+)", location)
    if offset:
        base, start, end = offset.groups()
        start, end = int(start), int(end)
        original = blocks.get(base)
        if original is not None and 0 <= start < end <= len(original):
            return original[start:end]
        return ""
    # A contiguous range in one existing coordinate namespace. This includes
    # spreadsheet/table rows, but never guesses a cross-table or gapped range.
    span = re.fullmatch(r"(.+:)(\d+)-(\d+)", location)
    if span:
        prefix, first, last = span.groups()
        first, last = int(first), int(last)
        if 0 < first <= last and last - first < len(blocks):
            keys = [f"{prefix}{i}" for i in range(first, last + 1)]
            if all(k in blocks for k in keys):
                return "\n".join(blocks[k] for k in keys)
    return ""


def citation_error(citation, documents, object_path):
    doc = next((d for d in documents if d["id"] == citation.get("document_id")), None)
    locations = [b["location"] for b in doc["blocks"]] if doc else []
    return {
        "object_path": object_path,
        "error_type": "unknown_or_empty_location",
        "document_id": citation.get("document_id"),
        "requested_span": citation.get("location"),
        "legal_locations": locations,
        "offset_format": "<existing block>#chars:<start>-<end>, Unicode indices, start inclusive/end exclusive",
        "actual_text": citation_text(citation, documents) if doc else "",
        "nearby_context": doc["blocks"][:2] if doc else [],
    }


def validate_citations(value, documents):
    """Validate literal evidence and location, not semantic applicability."""
    errors = {}

    def walk(item):
        if isinstance(item, list):
            for entry in item:
                walk(entry)
        elif isinstance(item, dict):
            if {"document_id", "location", "quote"} <= item.keys():
                check(item)
            for entry in item.values():
                walk(entry)

    def check(citation):
        text = citation_text(citation, documents)
        if not citation["quote"] or citation["quote"] not in text:
            matches = [
                {"document_id": d["id"], "location": b["location"]}
                for d in documents
                for b in d["blocks"]
                if citation["quote"] and citation["quote"] in b["text"]
            ]
            errors[digest(citation)] = {
                "document_id": citation["document_id"],
                "location": citation["location"],
                "invalid_quote_start": citation["quote"][:70],
                "actual_text_at_location": text[:220],
                "exact_matches_elsewhere": matches[:3],
            }

    walk(value)
    if errors:
        raise ValueError(
            "Evidence not found at declared location. Quotes must be exact continuous text; "
            "do not change rule classifications or combine nonadjacent lines. "
            "Short exact excerpts are sufficient. All mismatches: "
            + __import__("json").dumps(list(errors.values())[:12], ensure_ascii=False)
        )
