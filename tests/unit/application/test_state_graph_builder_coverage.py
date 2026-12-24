"""Additional tests to cover missing lines in state_graph_builder.py."""

from __future__ import annotations

from typing import Any

import pytest

from yagra.adapters.outbound import InMemoryNodeRegistry
from yagra.application.use_cases.state_graph_builder import (
    GraphBuildError,
    _build_node_runner,
    _build_router,
    _invoke_handler,
    build_state_graph,
    build_state_schema_type,
)
from yagra.domain.entities import GraphSpec
from yagra.domain.entities.graph_schema import StateFieldSpec


def _make_spec(payload: dict[str, Any]) -> GraphSpec:
    return GraphSpec.model_validate(payload)


def _field(type_name: str, reducer: str | None = None) -> StateFieldSpec:
    return StateFieldSpec(type=type_name, reducer=reducer)


# ---------------------------------------------------------------------------
# build_state_schema_type: line 86 — unsupported field type raises GraphBuildError
# ---------------------------------------------------------------------------


def test_build_state_schema_type_raises_for_unsupported_type() -> None:
    """Line 86: GraphBuildError raised when an unknown type name is encountered.

    StateFieldSpec validates allowed types at the pydantic level, so we patch
    _PYTHON_TYPE_MAP to remove a known type, causing build_state_schema_type
    to hit the GraphBuildError branch.
    """
    from unittest.mock import patch

    import yagra.application.use_cases.state_graph_builder as _mod

    # Use a valid StateFieldSpec with type 'str', but remove 'str' from the map
    # so the lookup returns None and triggers the error.
    fake_spec = StateFieldSpec(type="str")
    schema = {"my_field": fake_spec}

    patched_map = {k: v for k, v in _mod._PYTHON_TYPE_MAP.items() if k != "str"}
    with patch.object(_mod, "_PYTHON_TYPE_MAP", patched_map):
        with pytest.raises(GraphBuildError, match="unsupported state field type"):
            build_state_schema_type(schema)


# ---------------------------------------------------------------------------
# build_state_graph: line 172 — trace_collector.wrap_node path
# ---------------------------------------------------------------------------


def test_build_state_graph_wraps_nodes_with_trace_collector() -> None:
    """Line 172: When trace_collector is provided, wrap_node is called for each non-subgraph node."""
    payload = {
        "version": "1.0",
        "start_at": "node_a",
        "end_at": ["node_a"],
        "nodes": [{"id": "node_a", "handler": "my_handler"}],
        "edges": [],
    }
    spec = _make_spec(payload)

    call_log: list[str] = []

    def my_handler(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        call_log.append("executed")
        return dict(state)

    registry = InMemoryNodeRegistry({"my_handler": my_handler})

    wrapped_log: list[str] = []

    class _FakeTraceCollector:
        def wrap_node(self, node_id: str, handler: Any, handler_name: str) -> Any:
            wrapped_log.append(node_id)
            return handler  # return the original handler unchanged

    compiled = build_state_graph(spec, registry, trace_collector=_FakeTraceCollector())
    compiled.invoke({})

    assert "node_a" in wrapped_log
    assert "executed" in call_log


# ---------------------------------------------------------------------------
# build_state_graph: line 192 — add_node after spec validation (covered indirectly;
# this test targets a node using conditional edges to ensure full build_state_graph path)
# ---------------------------------------------------------------------------


def test_build_state_graph_conditional_edge_adds_correctly() -> None:
    """Line 192 coverage: state_graph.add_node called for conditional-source nodes."""
    payload = {
        "version": "1.0",
        "start_at": "router",
        "end_at": ["branch_a", "branch_b"],
        "nodes": [
            {"id": "router", "handler": "router_handler"},
            {"id": "branch_a", "handler": "leaf_handler"},
            {"id": "branch_b", "handler": "leaf_handler"},
        ],
        "edges": [
            {"source": "router", "target": "branch_a", "condition": "a"},
            {"source": "router", "target": "branch_b", "condition": "b"},
        ],
    }
    spec = _make_spec(payload)

    def router_handler(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        return {"__next__": state.get("route", "a")}

    def leaf_handler(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        return {"done": True}

    registry = InMemoryNodeRegistry(
        {"router_handler": router_handler, "leaf_handler": leaf_handler}
    )

    compiled = build_state_graph(spec, registry)
    result = compiled.invoke({"route": "a"})
    assert result["done"] is True


# ---------------------------------------------------------------------------
# _split_edges: line 282 — duplicate conditional edge label raises
# ---------------------------------------------------------------------------


def test_split_edges_raises_on_duplicate_conditional_label() -> None:
    """Line 282: Duplicate condition label from same source raises GraphBuildError."""
    payload = {
        "version": "1.0",
        "start_at": "router",
        "end_at": ["branch_a"],
        "nodes": [
            {"id": "router", "handler": "h"},
            {"id": "branch_a", "handler": "h"},
        ],
        "edges": [
            {"source": "router", "target": "branch_a", "condition": "same_label"},
            {"source": "router", "target": "branch_a", "condition": "same_label"},
        ],
    }
    spec = _make_spec(payload)
    registry = InMemoryNodeRegistry({"h": lambda s: s})

    with pytest.raises(GraphBuildError, match="duplicate conditional edge label"):
        build_state_graph(spec, registry)


# ---------------------------------------------------------------------------
# _validate_edge_source_conflicts: lines 297-298 — mixed conditional+normal edges
# ---------------------------------------------------------------------------


def test_validate_edge_source_conflicts_raises_for_mixed_edges() -> None:
    """Lines 297-298: Mixing conditional and unconditional edges from same source raises."""
    payload = {
        "version": "1.0",
        "start_at": "source",
        "end_at": ["dest_a", "dest_b"],
        "nodes": [
            {"id": "source", "handler": "h"},
            {"id": "dest_a", "handler": "h"},
            {"id": "dest_b", "handler": "h"},
        ],
        "edges": [
            {"source": "source", "target": "dest_a"},
            {"source": "source", "target": "dest_b", "condition": "maybe"},
        ],
    }
    spec = _make_spec(payload)
    registry = InMemoryNodeRegistry({"h": lambda s: s})

    with pytest.raises(GraphBuildError, match="mixed conditional and normal edges"):
        build_state_graph(spec, registry)


# ---------------------------------------------------------------------------
# _build_subgraph_node: lines 411-412 — load_graph_spec_from_workflow raises
# ---------------------------------------------------------------------------


def test_build_subgraph_node_raises_when_load_fails(tmp_path: Any) -> None:
    """Lines 411-412: When loading a subgraph YAML raises, GraphBuildError is re-raised."""
    # Create a syntactically valid file so the "not found" check passes,
    # but then make load_graph_spec_from_workflow raise
    sub_yaml = tmp_path / "broken_sub.yaml"
    sub_yaml.write_text("this is not valid yaml content: [")

    payload = {
        "version": "1.0",
        "start_at": "sub",
        "end_at": ["sub"],
        "nodes": [
            {
                "id": "sub",
                "handler": "subgraph",
                "params": {"workflow_ref": str(sub_yaml)},
            },
        ],
        "edges": [],
    }
    spec = _make_spec(payload)
    registry = InMemoryNodeRegistry({})

    with pytest.raises(GraphBuildError, match="failed to load subgraph"):
        build_state_graph(spec, registry, workflow_path=None)


# ---------------------------------------------------------------------------
# _build_node_runner: line 443 — non-mapping return from handler
# ---------------------------------------------------------------------------


def test_build_node_runner_raises_when_handler_returns_non_mapping() -> None:
    """Line 443: GraphBuildError raised when handler returns a non-Mapping value."""

    def bad_handler(state: dict[str, Any], params: dict[str, Any]) -> Any:
        return "this is not a mapping"  # noqa: PGH003

    runner = _build_node_runner(handler=bad_handler, node_params={})

    with pytest.raises(GraphBuildError, match="node handler must return a mapping"):
        runner({"key": "value"})


# ---------------------------------------------------------------------------
# _invoke_handler: lines 480-484 — both signatures fail with TypeError
# ---------------------------------------------------------------------------


def test_invoke_handler_raises_when_both_signatures_fail() -> None:
    """Lines 480-484: When handler(state, params) and handler(state) both raise TypeError."""

    def bad_handler() -> None:
        # Accepts zero arguments — both invocation attempts will raise TypeError
        pass

    with pytest.raises(GraphBuildError, match="node handler invocation failed"):
        _invoke_handler(handler=bad_handler, state={}, node_params={})


def test_invoke_handler_falls_back_to_single_arg_signature() -> None:
    """When handler(state, params) raises TypeError, handler(state) is tried next."""

    def single_arg_handler(state: dict[str, Any]) -> dict[str, Any]:
        return {"result": state.get("input", "none")}

    result = _invoke_handler(handler=single_arg_handler, state={"input": "test"}, node_params={})
    assert result == {"result": "test"}


# ---------------------------------------------------------------------------
# _build_router: lines 497-498 (non-string __next__) and 502-503 (unknown label)
# ---------------------------------------------------------------------------


def test_build_router_raises_when_next_is_not_string() -> None:
    """Lines 497-498: Router raises GraphBuildError when state['__next__'] is not a str."""
    route_map = {"option_a": "node_a", "option_b": "node_b"}
    router = _build_router(source="my_source", route_map=route_map)

    with pytest.raises(GraphBuildError, match="requires string '__next__'"):
        router({"__next__": 42})  # int instead of str

    with pytest.raises(GraphBuildError, match="requires string '__next__'"):
        router({})  # missing __next__ → None


def test_build_router_raises_when_next_label_is_unknown() -> None:
    """Lines 502-503: Router raises GraphBuildError when __next__ value not in route_map."""
    route_map = {"option_a": "node_a", "option_b": "node_b"}
    router = _build_router(source="my_source", route_map=route_map)

    with pytest.raises(GraphBuildError, match="unknown conditional route"):
        router({"__next__": "nonexistent_option"})


def test_build_router_returns_label_when_valid() -> None:
    """Happy path: router returns the correct label when __next__ is valid."""
    route_map = {"yes": "node_yes", "no": "node_no"}
    router = _build_router(source="checker", route_map=route_map)

    assert router({"__next__": "yes"}) == "yes"
    assert router({"__next__": "no"}) == "no"


# ---------------------------------------------------------------------------
# build_state_graph: line 192 — fan-out add_conditional_edges path
# ---------------------------------------------------------------------------


def test_build_state_graph_fan_out_edge_reaches_add_conditional_edges() -> None:
    """Line 192: build_state_graph calls state_graph.add_conditional_edges for fan-out edges."""
    payload = {
        "version": "1.0",
        "start_at": "prepare",
        "end_at": ["aggregate"],
        "state_schema": {
            "items": {"type": "list"},
            "results": {"type": "list", "reducer": "add"},
        },
        "nodes": [
            {"id": "prepare", "handler": "prepare_handler"},
            {"id": "process_item", "handler": "process_handler"},
            {"id": "aggregate", "handler": "aggregate_handler"},
        ],
        "edges": [
            {
                "source": "prepare",
                "target": "process_item",
                "fan_out": {"items_key": "items", "item_key": "item"},
            },
            {"source": "process_item", "target": "aggregate"},
        ],
    }
    spec = _make_spec(payload)

    def prepare_handler(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        return {"items": ["a", "b"]}

    def process_handler(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        return {"results": [state.get("item", "")]}

    def aggregate_handler(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        return {"done": True}

    registry = InMemoryNodeRegistry(
        {
            "prepare_handler": prepare_handler,
            "process_handler": process_handler,
            "aggregate_handler": aggregate_handler,
        }
    )

    # build_state_graph must reach line 192 (fan-out add_conditional_edges)
    compiled = build_state_graph(spec, registry)
    assert compiled is not None


# ---------------------------------------------------------------------------
# fallback routing for every edge shape
# ---------------------------------------------------------------------------

_FALLBACK_EDGES: dict[str, list[dict[str, Any]]] = {
    "terminal": [],
    "single": [{"source": "a", "target": "c"}],
    "multiple": [{"source": "a", "target": "c"}, {"source": "a", "target": "d"}],
    "conditional": [
        {"source": "a", "target": "c", "condition": "x"},
        {"source": "a", "target": "d", "condition": "y"},
    ],
    "fan_out": [
        {"source": "a", "target": "c", "fan_out": {"items_key": "items", "item_key": "item"}}
    ],
}


def _recording_handler(calls: list[str], name: str) -> Any:
    """Returns a handler that records its name and returns an empty update."""

    def _handler(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        calls.append(name)
        return {}

    return _handler


def _run_fallback_graph(
    shape: str, *, fail: bool, start: dict[str, Any] | None = None
) -> list[str]:
    """Runs a graph whose node ``a`` declares ``fallback: b`` and returns the called nodes."""
    calls: list[str] = []

    def primary(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        calls.append("a")
        if fail:
            raise RuntimeError("boom")
        update: dict[str, Any] = {"items": [1, 2]}
        if shape == "conditional" and not start:
            update["__next__"] = "x"
        return update

    payload: dict[str, Any] = {
        "version": "1.0",
        "start_at": "a",
        "end_at": ["a", "b"] if shape == "terminal" else ["b", "c", "d"],
        "nodes": [
            {"id": "a", "handler": "a", "fallback": "b"},
            *({"id": name, "handler": name} for name in ("b", "c", "d")),
        ],
        "edges": _FALLBACK_EDGES[shape],
    }
    if shape in ("multiple", "fan_out"):
        # Parallel nodes need separate channels instead of a single dict state.
        payload["state_schema"] = {"items": {"type": "list"}}
        if shape == "multiple":
            payload["state_schema"] = {"items": {"type": "list", "reducer": "add"}}
    registry = InMemoryNodeRegistry(
        {"a": primary, **{n: _recording_handler(calls, n) for n in ("b", "c", "d")}}
    )
    graph = build_state_graph(_make_spec(payload), registry)
    graph.invoke(start or {}, {"recursion_limit": 10})
    return calls


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        ("terminal", ["a"]),
        ("single", ["a", "c"]),
        ("multiple", ["a", "c", "d"]),
        ("conditional", ["a", "c"]),
        ("fan_out", ["a", "c", "c"]),
    ],
)
def test_fallback_node_follows_its_own_edges_on_success(shape: str, expected: list[str]) -> None:
    """ノードが fallback を宣言していても、成功したら元の辺どおりに 1 回だけ進む (#55)."""
    calls = _run_fallback_graph(shape, fail=False)
    assert calls[0] == "a"
    assert sorted(calls) == expected


@pytest.mark.parametrize("shape", sorted(_FALLBACK_EDGES))
def test_fallback_node_routes_to_fallback_on_failure(shape: str) -> None:
    """どの形の辺でも、失敗したら fallback 先だけに進む."""
    assert _run_fallback_graph(shape, fail=True) == ["a", "b"]


def test_leftover_fallback_label_is_not_treated_as_failure() -> None:
    """前のノードが残した __fallback__ を、成功した条件分岐ノードの失敗と取り違えない."""
    with pytest.raises(GraphBuildError, match="unknown conditional route"):
        _run_fallback_graph("conditional", fail=False, start={"__next__": "__fallback__"})


def test_fallback_node_keeps_branch_labels_in_graph_drawing() -> None:
    """描いた図の条件分岐のラベルが、fallback を宣言しても残る."""
    spec = _make_spec(
        {
            "version": "1.0",
            "start_at": "a",
            "end_at": ["b", "c", "d"],
            "nodes": [
                {"id": "a", "handler": "h", "fallback": "b"},
                *({"id": name, "handler": "h"} for name in ("b", "c", "d")),
            ],
            "edges": _FALLBACK_EDGES["conditional"],
            "state_schema": {"items": {"type": "list", "reducer": "add"}},
        }
    )
    graph = build_state_graph(spec, InMemoryNodeRegistry({"h": lambda state, params: {}}))
    labels = {edge.target: edge.data for edge in graph.get_graph().edges if edge.source == "a"}
    assert labels == {"b": "__fallback__", "c": "x", "d": "y"}


def test_fallback_node_with_retry_and_no_edges_stops_after_recovery() -> None:
    """再試行で成功した終端ノードは、もう一度実行されずに終わる."""
    calls: list[str] = []

    def flaky(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        calls.append("a")
        if len(calls) == 1:
            raise RuntimeError("boom")
        return {}

    spec = _make_spec(
        {
            "version": "1.0",
            "start_at": "a",
            "end_at": ["a", "b"],
            "nodes": [
                {
                    "id": "a",
                    "handler": "a",
                    "fallback": "b",
                    "retry": {"max_attempts": 2, "base_delay_seconds": 0.01},
                },
                {"id": "b", "handler": "b"},
            ],
            "edges": [],
        }
    )
    registry = InMemoryNodeRegistry({"a": flaky, "b": _recording_handler(calls, "b")})
    build_state_graph(spec, registry).invoke({}, {"recursion_limit": 10})
    assert calls == ["a", "a"]


def test_conditional_node_recovers_after_returning_from_fallback() -> None:
    """失敗して fallback 先から戻ってきた条件分岐ノードは、次に成功したらラベルどおりに進む."""
    calls: list[str] = []

    def flaky(state: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        calls.append("a")
        if len(calls) == 1:
            raise RuntimeError("boom")
        return {"__next__": "x"}

    spec = _make_spec(
        {
            "version": "1.0",
            "start_at": "a",
            "end_at": ["c", "d"],
            "nodes": [
                {"id": "a", "handler": "a", "fallback": "b"},
                *({"id": name, "handler": name} for name in ("b", "c", "d")),
            ],
            "edges": [*_FALLBACK_EDGES["conditional"], {"source": "b", "target": "a"}],
        }
    )
    registry = InMemoryNodeRegistry(
        {"a": flaky, **{n: _recording_handler(calls, n) for n in ("b", "c", "d")}}
    )
    build_state_graph(spec, registry).invoke({}, {"recursion_limit": 10})
    assert calls == ["a", "b", "a", "c"]
