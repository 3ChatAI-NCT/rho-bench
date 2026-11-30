GUIDE = "docs/Customer profile write values.md"


def field_values(assets):
    table = assets["schema"]["tables"]["customer_profile"]
    values = table.get("enums") or {f: v["values"] for f, v in table["fields"].items() if "values" in v}
    allowed = assets["tools"]["update_customer_field"]["api_definition"]["input_schema"]["properties"][
        "field"
    ].get("enum", table["fields"])
    return {f: vs for f, vs in values.items() if f in allowed and f not in table.get("system_written", [])}
