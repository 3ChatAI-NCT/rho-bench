import json

from rho_bench.common import digest, write

from .client import Client


class RuntimeClient(Client):
    def parse_json(self, content):
        try:
            return json.loads(content)
        except json.JSONDecodeError as error:
            from .json_envelope import recover_object

            try:
                result, proof = recover_object(content)
            except (ValueError, TypeError):
                pass
            else:
                write(
                    self.directory / f"{self.counter:04}-envelope-recovery.json",
                    {
                        "source_text_hash": digest(content),
                        "result_hash": digest(result),
                        **proof,
                        "schema_validation": "still performed by structured caller",
                    },
                )
                return result
            text = content.rstrip()
            # Only an EOF after a complete object field: never invent values,
            # close nested containers, or repair unfinished strings.
            if error.pos < len(text) or not text.startswith("{") or not text.endswith(","):
                raise
            normalized = text[:-1] + "}"
            result = json.loads(normalized)
            write(
                self.directory / f"{self.counter:04}-syntax-recovery.json",
                {
                    "source_text_hash": digest(content),
                    "normalized_text_hash": digest(normalized),
                    "method": "remove final delimiter and close outer object at EOF",
                    "semantic_values_changed": False,
                    "schema_validation": "performed by structured caller after parsing",
                },
            )
            return result

    def call(self, role, model, messages, **kwargs):
        kwargs["max_tokens"] = max(kwargs.get("max_tokens", 0), 16000)
        return super().call(role, model, messages, **kwargs)
