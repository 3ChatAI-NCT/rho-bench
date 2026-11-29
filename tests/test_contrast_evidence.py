import pytest
from rho_bench.common import write
from rho_bench.production.review.contrast_evidence import contrast_pair_schema
from rho_bench.production.submission import check


def fixture(tmp_path, citation):
    seed = tmp_path / "seed.json"
    package = tmp_path / "package.json"
    schema = tmp_path / "schema.json"
    write(seed, {"authorization": ["First child may be booked independently."]})
    write(package, {"a/b": {"~rule": "Missing contact range affects R5 only."}})
    write(
        schema,
        {
            "type": "object",
            "properties": {"Known-Need": contrast_pair_schema()},
            "required": ["Known-Need"],
            "additionalProperties": False,
        },
    )
    return (
        {
            "schema": str(schema),
            "stage": "contrast",
            "files": {"seed": str(seed), "package": str(package)},
            "validator": {"kind": "independent_contrast"},
        },
        {
            "Known-Need": {
                "verdict": "revise",
                "evidence": "Reviewer determines semantic applicability.",
                "citations": [citation],
            }
        },
    )


def test_submission_accepts_source_bound_quotes_and_escaped_pointers(tmp_path):
    spec, value = fixture(
        tmp_path,
        {"file": "package", "pointer": "/a~1b/~0rule", "quote": "Missing contact range affects R5 only."},
    )
    assert check(spec, value) == value


@pytest.mark.parametrize(
    "citation",
    [
        {"file": "seed", "pointer": "/authorization/0", "quote": "Missing contact range affects R5 only."},
        {"file": "missing", "pointer": "/authorization/0", "quote": "First child"},
        {"file": "seed", "pointer": "/authorization/-1", "quote": "First child"},
        {"file": "seed", "pointer": "/authorization/9", "quote": "First child"},
        {"file": "seed", "pointer": "/authorization", "quote": "First child"},
    ],
)
def test_submission_rejects_false_source_attribution(tmp_path, citation):
    spec, value = fixture(tmp_path, citation)
    with pytest.raises(ValueError):
        check(spec, value)


def test_classified_verdict_cannot_call_uncertainty_a_pass(tmp_path):
    from rho_bench.production.review.contrast_evidence import validate_contrast_citations

    seed = tmp_path / "seed.json"
    write(seed, {"rule": "quoted evidence"})
    value = {
        "Known-Need": {
            "verdict": "pass",
            "assessment": "uncertain",
            "evidence": "Unresolved scope of authorization.",
            "citations": [{"file": "seed", "pointer": "/rule", "quote": "quoted evidence"}],
        }
    }
    with pytest.raises(ValueError, match="disagree"):
        validate_contrast_citations(value, {"seed": str(seed)})


@pytest.mark.parametrize(
    ("value", "expected"), [(None, "null"), (False, "false"), (0, "0"), ({"b": 2, "a": 1}, '{"a":1,"b":2}')]
)
def test_non_string_json_values_require_exact_compact_citation(tmp_path, value, expected):
    from rho_bench.production.review.contrast_evidence import validate_contrast_citations

    source = tmp_path / "source.json"
    write(source, {"state": value})
    valid = {
        "Known-Need": {
            "verdict": "revise",
            "evidence": "Exact state value is relevant here.",
            "citations": [{"file": "state", "pointer": "/state", "quote": expected}],
        }
    }
    validate_contrast_citations(valid, {"state": str(source)})
    valid["Known-Need"]["citations"][0]["quote"] = "approximate"
    with pytest.raises(ValueError, match="exact compact value"):
        validate_contrast_citations(valid, {"state": str(source)})


def test_verdict_mismatch_identifies_group_arm_and_both_values():
    from rho_bench.production.review.contrast_evidence import validate_contrast_citations

    value = {
        "Known-Need": {"assessment": "clear", "verdict": "revise", "citations": []},
        "Explicit-Request": {"assessment": "uncertain", "verdict": "pass", "citations": []},
    }
    with pytest.raises(ValueError) as caught:
        validate_contrast_citations(value, {}, prefix="/fidelity")
    assert "/fidelity/Known-Need" in str(caught.value)
    assert "/fidelity/Explicit-Request" in str(caught.value)
    assert "no verdict was changed automatically" in str(caught.value)
