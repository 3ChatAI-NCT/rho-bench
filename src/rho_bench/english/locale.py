"""Translate harness-owned inputs and bind English tool values to the native engines."""

import ast
import json
import re
from copy import deepcopy
from string import Formatter

from rho_bench.common import digest
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.scenes.registry import get_scene

from .beauty_errors import render as render_beauty_error

han = re.compile(r"[\u3400-\u9fff]")


class Locale:
    def __init__(self, catalog, runtime):
        self.cat = catalog
        self.generated_text = set()
        self.runtime_edits = runtime["edits"]
        self.cached = runtime["cached"]

    def remember_reply(self, value):
        """Keep model text verbatim wherever later roles quote it or tools echo it."""
        if isinstance(value, dict):
            for key, item in value.items():
                self.remember_reply(key)
                self.remember_reply(item)
        elif isinstance(value, list):
            for item in value:
                self.remember_reply(item)
        elif isinstance(value, str):
            if value.lstrip().startswith(("{", "[")):
                try:
                    parsed = json.loads(value)
                except ValueError:
                    pass
                else:
                    self.remember_reply(parsed)
            self.generated_text.update(line for line in value.splitlines() if han.search(line))

    def text(self, s):
        if not han.search(s):
            return s
        # The state Judge combines two machine verdicts with an already-authored explanation.
        # Translate its formatter once and retain every character of the English evidence.
        template = "状态核对：{state}；语义判定：{semantic}。{reason}"
        if s != template and s.startswith("状态核对："):
            prefix, separator, reason = s.partition("。")
            state, divider, semantic = prefix[len("状态核对：") :].partition("；语义判定：")
            statuses = {"pass", "fail", "unknown", "not_applicable"}
            if separator and divider and state in statuses and semantic in statuses:
                translated = self.text(template)
                slots = [field for _, field, _, _ in Formatter().parse(translated) if field is not None]
                if sorted(slots) != ["reason", "semantic", "state"]:
                    raise ValueError("Hybrid Judge formatter lost a placeholder")
                return translated.format(state=state, semantic=semantic, reason=reason)
        if any(part in s for part in self.generated_text):
            return s
        edit = self.runtime_edits.get(digest(s)) if self.runtime_edits else None
        if edit and (s not in self.cat or self.cat[s] == edit["before"]):
            return edit["english"]
        if s in self.cat:
            return self.cat[s]
        # jsonschema renders enum failures with the repr of the submitted value and the schema enum.
        # Localize the structured values so the error lists exactly the options in the English tool.
        value, separator, options = s.rpartition(" is not one of ")
        if separator and options.startswith("[") and options.endswith("]"):
            try:
                submitted = ast.literal_eval(value)
                allowed = ast.literal_eval(options)
            except (ValueError, SyntaxError, RecursionError):
                pass
            else:
                if isinstance(allowed, list) and repr(submitted) == value and repr(allowed) == options:
                    return f"{self.local(submitted)!r} is not one of {self.local(allowed)!r}"
        message = render_beauty_error(s, self.text)
        if message is not None:
            return message
        if s in self.cached:
            return self.cached[s]
        raise ValueError(f"Missing frozen English translation {digest(s)}: {s[:160]}")

    def local(self, value):
        if isinstance(value, str):
            return "\n".join(self.text(line) for line in value.split("\n"))
        if isinstance(value, list):
            return [self.local(item) for item in value]
        if isinstance(value, dict):
            result = {self.local(key): self.local(item) for key, item in value.items()}
            if len(result) != len(value):
                raise ValueError("Translated key collision")
            return result
        return value

    def client(self, *args, **kwargs):
        loc = self

        class EnglishClient(RuntimeClient):
            # Wait out short gateway congestion (429, saturated upstream): up to 6 attempts spaced about
            # 15/30/60/90/90 seconds apart, so a task gives up only after roughly five minutes.
            transport_attempts = 6

            def parse_json(self, content):
                value = super().parse_json(content)
                if isinstance(value, dict) and set(value) == {"answer"} and isinstance(value["answer"], str):
                    value = super().parse_json(value["answer"])
                if isinstance(value, dict) and isinstance(value.get("messages"), list) and "done" in value:
                    parts = value["messages"]
                    if all(isinstance(m, str) for m in parts) and any(m.strip() for m in parts):
                        value["messages"] = [m for m in parts if m.strip()]
                return value

            def call(self, role, model, messages, **opts):
                msgs = []
                for msg in messages:
                    m = dict(msg)
                    s = m.get("content")
                    # The schema validator embeds verbatim excerpts from the candidate.
                    prefix = "结构或证据校验失败："
                    suffix = "。请据原始证据重新输出完整 JSON，不编造事实。"
                    if (
                        m.get("role") == "user"
                        and isinstance(s, str)
                        and s.startswith(prefix)
                        and s.endswith(suffix)
                    ):
                        feedback = s[len(prefix) : -len(suffix)].replace(
                            "此前发现的问题也必须同时修复，不得重新引入：",
                            "Also address the previous validation errors:",
                        )
                        m["content"] = (
                            "Structure or evidence validation failed: "
                            + feedback
                            + ". Return the complete JSON using the original evidence."
                        )
                    elif m.get("role") != "assistant" and isinstance(s, str) and han.search(s):
                        try:
                            obj = json.loads(s)
                        except ValueError:
                            # Harness concatenates the fixed instruction and JSON view.
                            prefix, sep, tail = s.partition("\n{")
                            if sep:
                                try:
                                    obj = json.loads("{" + tail)
                                except ValueError:
                                    obj = None
                                if isinstance(obj, dict):
                                    s = (
                                        loc.local(prefix)
                                        + "\n"
                                        + json.dumps(loc.local(obj), ensure_ascii=False)
                                    )
                                else:
                                    s = loc.local(s)
                            else:
                                s = loc.local(s)
                        else:
                            s = json.dumps(loc.local(obj), ensure_ascii=False)
                        m["content"] = s
                    msgs.append(m)
                if opts.get("tools"):
                    opts["tools"] = loc.local(opts["tools"])
                msgs = [dict(m) for m in msgs]
                if msgs and msgs[0].get("role") == "system":
                    msgs[0]["content"] += (
                        "\nEnglish edition. Use English for every message, tool argument and explanation. Preserve machine identifiers and literal evidence quotations."
                    )
                    if role == "agent" and opts.get("tools"):
                        msgs[0]["content"] += (
                            " The workspace documents are in English. Write search terms and regular expressions against their English text."
                        )
                reply = super().call(role, model, msgs, **opts)
                loc.remember_reply(reply)
                return reply

        return EnglishClient(*args, **kwargs)


class LocalScene:
    def __init__(self, source, locale):
        self.scene = get_scene(source["scene_kind"], source["scene_version"])
        self.source = source
        self.locale = locale

    def agent_view(self, entry, execution):
        return self.locale.local(self.scene.agent_view(entry, execution))

    def create_environment(self, execution, assets, directory, log, clients, model):
        src = self.source
        loc = self.locale
        source_assets = deepcopy(src["assets"])
        # Mount the exact English documents while retaining backend business literals.
        source_assets["documents"] = assets["documents"]
        source_assets["content_hash"] = digest(
            {k: v for k, v in source_assets.items() if k != "content_hash"}
        )

        class Events:
            def add(self, kind, turn, **fields):
                return log.add(kind, turn, **loc.local(fields))

        engine = self.scene.create_environment(
            src["execution"], source_assets, directory, Events(), clients, model
        )
        return LocalEnv(engine, loc, assets)


class LocalEnv:
    def __init__(self, engine, locale, assets):
        self.engine = engine
        self.locale = locale
        self.schemas = locale.local(engine.tool_schemas())
        from .fields import GUIDE, field_values

        self.field_decoder = {}
        if GUIDE in assets["documents"]:
            values = field_values(assets)
            native = field_values(engine.assets)
            self.field_decoder = {f: dict(zip(words, native[f], strict=True)) for f, words in values.items()}
            target = next(
                t["function"] for t in self.schemas if t["function"]["name"] == "update_customer_field"
            )
            target["parameters"]["properties"]["value"]["description"] = assets["tools"][
                "update_customer_field"
            ]["api_definition"]["input_schema"]["properties"]["value"]["description"]
        self.initial = locale.local(engine.initial)
        # Preserve the construction-time catalog. Resolve only values the Agent submits.
        self.source_catalog = dict(locale.cat)
        self.inverse = {}

    @property
    def state(self):
        return self.locale.local(self.engine.state)

    @property
    def termination_reason(self):
        return self.engine.termination_reason

    def tool_schemas(self):
        return self.schemas

    def call(self, name, args, call_id, turn):
        raw = dict(args)
        if name not in self.engine.document_tools and name in self.engine.assets["tools"]:
            props = self.engine.assets["tools"][name]["api_definition"]["input_schema"].get("properties", {})

            def decode(v, field):
                if isinstance(v, list):
                    return [decode(x, field.get("items", {})) for x in v]
                if isinstance(v, dict):
                    return {k: decode(x, field.get("properties", {}).get(k, {})) for k, x in v.items()}
                if isinstance(v, str):
                    enum = field.get("enum", [])
                    opts = [c for c in enum if self.locale.local(c) == v]
                    if len(opts) == 1:
                        return opts[0]
                    if len(opts) > 1:
                        raise ValueError("Ambiguous English tool enum")
                    if v not in self.inverse:
                        self.inverse[v] = {
                            source for source, english in self.source_catalog.items() if english == v
                        }
                    values = self.inverse[v]
                    if len(values) == 1:
                        return next(iter(values))
                return v

            raw = {k: decode(x, props.get(k, {})) for k, x in args.items()}
        if name == "update_customer_field" and args.get("field") in self.field_decoder and "value" in args:
            mapping = self.field_decoder[args["field"]]
            value = args["value"]
            if isinstance(value, list):
                raw["value"] = [mapping.get(item, item) if isinstance(item, str) else item for item in value]
            elif isinstance(value, str):
                raw["value"] = mapping.get(value, value)
        return self.locale.local(self.engine.call(name, raw, call_id, turn))
