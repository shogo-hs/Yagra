"""Tests for the workflow candidate filter of the Studio launcher."""

from pathlib import Path

import pytest

from yagra.application.services.studio_service import _is_workflow_candidate


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        ("workflow.yaml", True),
        ("flows/main.yaml", True),
        ("prompts/system.yaml", False),
        ("flows/Prompts/system.yaml", False),
        ("catalog/items.yaml", False),
        ("flows/template.yaml", False),
    ],
)
def test_is_workflow_candidate(relative: str, expected: bool) -> None:
    assert _is_workflow_candidate(Path(relative)) is expected
