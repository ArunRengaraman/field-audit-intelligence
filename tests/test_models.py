import pytest

from app import models
from app.models import AssessResult, LinkResult, NoteResult, PlanResult, ThemesResult


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


@pytest.mark.parametrize("model", [NoteResult, AssessResult, ThemesResult, LinkResult, PlanResult])
def test_llm_schemas_are_strict(model):
    schema = models.strict_schema(model)
    assert "$defs" not in schema
    objects = [n for n in _walk(schema) if n.get("type") == "object"]
    assert objects, "expected at least one object schema"
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert sorted(obj["required"]) == sorted(obj["properties"].keys())


def test_draft_finding_defaults():
    f = models.DraftFinding(status="observation", standard_id=None, evidence=[], severity=None, reasoning="x")
    assert f.verify_on_site is False
