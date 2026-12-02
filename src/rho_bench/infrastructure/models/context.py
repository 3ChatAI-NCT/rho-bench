"""Bounded model context and lossless source spans; no semantic filtering heuristics."""

import base64
import hashlib
import json
import math
import threading
from copy import deepcopy
from functools import cache
from pathlib import Path
from unittest import mock

import tiktoken
from tiktoken_ext import openai_public

# 随包附带的词表（tiktoken 默认运行时从网上下载）；文件名与 tiktoken 的下载地址一致。
VOCABULARIES = Path(__file__).with_name("vocabularies")
_LOADING = threading.Lock()


class ContextExceeded(ValueError):
    pass


@cache
def bundled_encoding(name):
    """A tiktoken encoding built from the vocabulary shipped with the package, without network access.

    tiktoken's own constructor supplies the split pattern, special tokens and the expected file hash;
    only the vocabulary download is replaced by the bundled file."""

    def load(url, expected_hash):
        path = VOCABULARIES / url.rsplit("/", 1)[-1]
        if not path.exists():
            raise FileNotFoundError(f"No bundled vocabulary for {name}: {path}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_hash:
            raise ValueError(f"Bundled vocabulary {path} does not match tiktoken's expected hash")
        lines = (line.split() for line in data.splitlines() if line)
        return {base64.b64decode(token): int(rank) for token, rank in lines}

    with _LOADING, mock.patch.object(openai_public, "load_tiktoken_bpe", load):
        return tiktoken.Encoding(**openai_public.ENCODING_CONSTRUCTORS[name]())


class TokenCounter:
    def __init__(self, profile):
        self.profile = profile
        self.encoding = bundled_encoding(profile["encoding"])

    def count(self, value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return math.ceil(
            len(self.encoding.encode(text, disallowed_special=())) * self.profile["safety_factor"]
        )

    def preflight(self, body):
        if body["model"] not in self.profile["models"]:
            raise ContextExceeded("No token/context profile for the requested model")
        # JSON serialization and a per-message allowance intentionally overcount chat framing.
        inputs = self.count({k: v for k, v in body.items() if k != "max_tokens"}) + 64
        outputs = body["max_tokens"]
        if outputs > self.profile["output_limit"]:
            raise ContextExceeded("Request output exceeds profile limit")
        # input_limit is the normal packing target at the maximum output size.
        # Shorter actual outputs leave legitimate room for intact repair evidence.
        available = self.profile["context_limit"] - outputs - self.profile["margin"]
        if inputs > available:
            raise ContextExceeded(
                f"Input, output reservation and margin exceed confirmed context allowance: "
                f"input {inputs} > available {available} (output {outputs})"
            )
        return inputs


def without_quotes(value):
    if isinstance(value, list):
        return [without_quotes(v) for v in value]
    if isinstance(value, dict):
        is_evidence = {"document_id", "location"} <= value.keys()
        return {k: without_quotes(v) for k, v in value.items() if not (is_evidence and k == "quote")}
    return value


def source_chunks(documents, counter, source_id, target=8000):
    """Split only packaging, preserving every character including blank lines and Unicode."""
    chunks = []
    for doc in documents:
        for block in doc["blocks"]:
            text = block["text"]
            start = 0
            while start < len(text) or (not text and start == 0):
                end = len(text)
                if counter.count(text[start:end]) > target:
                    low, high = start + 1, end
                    while low < high:
                        mid = (low + high + 1) // 2
                        if counter.count(text[start:mid]) <= target:
                            low = mid
                        else:
                            high = mid - 1
                    end = low
                    # Prefer a complete line if it preserves at least half the slice.
                    boundary = text.rfind("\n", start + (end - start) // 2, end)
                    if boundary >= 0:
                        end = boundary + 1
                part = text[start:end]
                location = block["location"]
                if start or end < len(text):
                    location += f"#chars:{start}-{end}"  # Python Unicode indices, half-open.
                chunks.append(
                    {
                        "source_id": source_id,
                        "document_id": doc["id"],
                        "block_id": block["location"],
                        "span": [start, end],
                        "location": location,
                        "text_hash": hashlib.sha256(part.encode()).hexdigest(),
                        "text": part,
                        "name": doc["name"],
                        "kind": doc["kind"],
                        "visibility": doc["visibility"],
                    }
                )
                if end == len(text):
                    break
                start = end
    return chunks


def batch_documents(chunks):
    result = []
    for chunk in chunks:
        if not result or result[-1]["id"] != chunk["document_id"]:
            result.append(
                {
                    "id": chunk["document_id"],
                    "name": chunk["name"],
                    "kind": chunk["kind"],
                    "visibility": chunk["visibility"],
                    "blocks": [],
                }
            )
        result[-1]["blocks"].append({"location": chunk["location"], "text": chunk["text"]})
    return result


def pack_chunks(chunks, counter, target=15000):
    batches, batch = [], []
    for chunk in chunks:
        # Keep source roles separate so templates never silently become business authority.
        if batch and (
            batch[-1]["kind"] != chunk["kind"] or counter.count(batch_documents(batch + [chunk])) > target
        ):
            batches.append(batch)
            batch = []
        batch.append(chunk)
    if batch:
        batches.append(batch)
    return batches


def cited_documents(value, documents):
    from .sources import citation_text

    pointers = {}

    def walk(item):
        if isinstance(item, dict):
            if {"document_id", "location"} <= item.keys():
                pointers[(item["document_id"], item["location"])] = item
            else:
                for child in item.values():
                    walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)

    walk(value)
    result = []
    for doc in documents:
        blocks = [
            {"location": loc, "text": citation_text(pointer, documents)}
            for (did, loc), pointer in pointers.items()
            if did == doc["id"]
        ]
        if blocks:
            result.append({**deepcopy(doc), "blocks": blocks})
    return result
