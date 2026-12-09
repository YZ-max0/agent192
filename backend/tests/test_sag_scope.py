from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from deerflow.sag_scope import (
    MAX_LIBRARY_CODEPOINTS,
    MAX_SAG_LIBRARIES,
    SAG_SCOPE_KEY,
    SAG_SCOPE_RUNTIME_KEY,
    canonicalize_sag_scope,
    execution_sag_scope,
    strip_message_sag_scope,
)


def test_canonicalize_normalizes_whitespace_and_dedupes_stably() -> None:
    assert canonicalize_sag_scope({"version": 1, "mode": "selected", "libraries": [" b", "a ", "b"]}) == {
        "version": 1,
        "mode": "selected",
        "libraries": ["b", "a"],
    }


def test_canonicalize_defaults_to_all() -> None:
    assert canonicalize_sag_scope({"version": 1}) == {"version": 1, "mode": "all"}


@pytest.mark.parametrize("mode", ["all", "disabled"])
def test_unrestricted_modes_drop_any_selection(mode: str) -> None:
    assert canonicalize_sag_scope({"version": 1, "mode": mode}) == {"version": 1, "mode": mode}


def test_execution_scope_matches_canonical_form() -> None:
    scope = {"version": 1, "mode": "selected", "libraries": ["handbook"]}
    assert execution_sag_scope(scope) == canonicalize_sag_scope(scope)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"version": 2}, id="wrong-version"),
        pytest.param({"mode": "all"}, id="missing-version"),
        pytest.param({"version": 1, "mode": "everything"}, id="unknown-mode"),
        pytest.param({"version": 1, "mode": "selected"}, id="selected-without-libraries"),
        pytest.param({"version": 1, "mode": "selected", "libraries": []}, id="selected-empty"),
        pytest.param({"version": 1, "mode": "selected", "libraries": [""]}, id="blank-library"),
        pytest.param({"version": 1, "mode": "selected", "libraries": ["   "]}, id="whitespace-library"),
        pytest.param({"version": 1, "mode": "selected", "libraries": [1]}, id="non-string-library"),
        pytest.param({"version": 1, "mode": "all", "libraries": ["a"]}, id="all-with-selection"),
        pytest.param({"version": 1, "mode": "disabled", "libraries": ["a"]}, id="disabled-with-selection"),
        pytest.param({"version": 1, "mode": "all", "dataset_ids": ["a"]}, id="extra-field"),
    ],
)
def test_canonicalize_rejects_invalid_payloads(payload: Any) -> None:
    with pytest.raises(ValidationError):
        canonicalize_sag_scope(payload)


def test_canonicalize_rejects_too_many_libraries() -> None:
    with pytest.raises(ValidationError):
        canonicalize_sag_scope(
            {"version": 1, "mode": "selected", "libraries": [f"lib-{i}" for i in range(MAX_SAG_LIBRARIES + 1)]}
        )


def test_canonicalize_rejects_overlong_library_name() -> None:
    with pytest.raises(ValidationError):
        canonicalize_sag_scope({"version": 1, "mode": "selected", "libraries": ["x" * (MAX_LIBRARY_CODEPOINTS + 1)]})


def test_strip_message_sag_scope_removes_both_keys_and_keeps_siblings() -> None:
    scope = {"version": 1, "mode": "selected", "libraries": ["a"]}
    message = HumanMessage(
        content="hi",
        additional_kwargs={SAG_SCOPE_KEY: scope, SAG_SCOPE_RUNTIME_KEY: scope, "keep": True},
    )

    stripped = strip_message_sag_scope(message)

    assert stripped.additional_kwargs == {"keep": True}
    assert message.additional_kwargs[SAG_SCOPE_KEY] is not None


def test_strip_message_sag_scope_returns_same_object_when_untouched() -> None:
    message = AIMessage(content="hi", additional_kwargs={"keep": True})

    assert strip_message_sag_scope(message) is message
