"""Use the canonical scene JSON Schema without inventing a second owner model."""

from copy import deepcopy
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError


def model_for_schema(schema, fixed_fields=None):
    Draft202012Validator.check_schema(schema)

    class SchemaValue:
        @classmethod
        def model_json_schema(cls):
            result = deepcopy(schema)
            for key, value in (fixed_fields or {}).items():
                result["properties"][key] = {
                    **result["properties"][key],
                    "const": value,
                    "description": "Program-owned frozen field; supplied automatically from admitted contract",
                }
            return result

        @classmethod
        def model_validate(cls, value):
            value = deepcopy(value)
            if isinstance(value, dict):
                value.update(deepcopy(fixed_fields or {}))
            try:
                Draft202012Validator(schema).validate(value)
            except ValidationError as error:
                path = "/" + "/".join(
                    str(p).replace("~", "~0").replace("/", "~1") for p in error.absolute_path
                )
                raise ValueError(f"{path}: {error.message}") from error
            result = cls()
            result.value = deepcopy(value)
            return result

        def model_dump(self):
            return deepcopy(self.value)

    return SchemaValue
