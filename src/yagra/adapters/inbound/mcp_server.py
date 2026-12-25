"""Yagra MCP server. Provides validate / explain / list_templates / list_handlers as MCP tools."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

# These imports are lifted to the module level so that tests can monkeypatch them.
try:
    from yagra.application.services.workflow_file_store import WorkflowBackupNotFoundError
    from yagra.application.use_cases.workflow_persistence import (
        WorkflowRevisionConflictError,
        WorkflowValidationFailedError,
        rollback_workflow_from_backup,
        save_workflow_with_backup,
    )
except Exception:  # noqa: S110  # pragma: no cover – isolated import guard
    pass


def create_mcp_server() -> Any:  # noqa: C901 - 既存の関数。分割は別に扱う（ADR 0003）
    """Creates and returns the Yagra MCP server.

    Raises ImportError if the mcp library is not installed.

    Returns:
        A configured mcp.server.Server instance.

    Raises:
        ImportError: If the mcp library is not installed.
    """
    try:
        import mcp.server.stdio  # noqa: F401
        from mcp.server import Server
        from mcp.types import TextContent, Tool
    except ImportError as exc:
        raise ImportError(
            "The mcp package is required to use the MCP server.\n"
            "Install it with 'uv add yagra[mcp]' or 'pip install yagra[mcp]'."
        ) from exc

    async def list_tools() -> list[Tool]:
        """Returns the list of available MCP tools."""
        return [
            Tool(
                name="validate_workflow",
                description=(
                    "Validates a Yagra workflow YAML and returns the validation result as JSON. "
                    "Provide EITHER yaml_content (inline YAML string) OR workflow_path "
                    "(path to a YAML file), but not both. "
                    "When workflow_path is given, prompt_ref relative paths are automatically "
                    "resolved from the file's directory. "
                    "When yaml_content is given, pass base_dir to resolve relative paths. "
                    "When is_valid is false, issues contain fix suggestions (context.suggestion)."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "yaml_content": {
                            "type": "string",
                            "description": (
                                "The Yagra workflow YAML string to validate. "
                                "Provide either this or workflow_path (not both)."
                            ),
                        },
                        "workflow_path": {
                            "type": "string",
                            "description": (
                                "Absolute or CWD-relative path to the workflow YAML file. "
                                "Provide either this or yaml_content (not both)."
                            ),
                        },
                        "base_dir": {
                            "type": "string",
                            "description": (
                                "Base directory for resolving relative paths in prompt_ref "
                                "and other file references. Only used with yaml_content. "
                                "Ignored when workflow_path is provided."
                            ),
                        },
                    },
                },
            ),
            Tool(
                name="explain_workflow",
                description=(
                    "Statically analyzes a Yagra workflow YAML and returns execution paths, "
                    "required handlers, and variable flow as JSON. "
                    "Provide EITHER yaml_content (inline YAML string) OR workflow_path "
                    "(path to a YAML file), but not both. "
                    "When workflow_path is given, prompt_ref relative paths are automatically "
                    "resolved from the file's directory. "
                    "When yaml_content is given, pass base_dir to resolve relative paths."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "yaml_content": {
                            "type": "string",
                            "description": (
                                "The Yagra workflow YAML string to analyze. "
                                "Provide either this or workflow_path (not both)."
                            ),
                        },
                        "workflow_path": {
                            "type": "string",
                            "description": (
                                "Absolute or CWD-relative path to the workflow YAML file. "
                                "Provide either this or yaml_content (not both)."
                            ),
                        },
                        "base_dir": {
                            "type": "string",
                            "description": (
                                "Base directory for resolving relative paths in prompt_ref "
                                "and other file references. Only used with yaml_content. "
                                "Ignored when workflow_path is provided."
                            ),
                        },
                    },
                },
            ),
            Tool(
                name="list_templates",
                description="Returns the list of available Yagra workflow template names.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                },
            ),
            Tool(
                name="list_handlers",
                description=(
                    "Returns the list of Yagra built-in handlers and their params schemas. "
                    "Use this to check which keys can be specified in the params field of workflow YAML."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {},
                },
            ),
            Tool(
                name="get_template",
                description=(
                    "Returns the file contents of a Yagra workflow template. "
                    "Use list_templates first to see available template names. "
                    "Returns a 'files' dict mapping relative paths to file contents "
                    "(e.g. 'workflow.yaml', 'prompts/my_prompts.yaml'). "
                    "Useful for understanding the structure of a template before initializing it."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Template name (from list_templates)",
                        }
                    },
                    "required": ["name"],
                },
            ),
            Tool(
                name="propose_update",
                description=(
                    "Receive a candidate YAML proposed by the agent and return the diff "
                    "against the current workflow file together with the validation result. "
                    "Use this to preview changes before applying them."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "workflow_path": {
                            "type": "string",
                            "description": "Path to the existing workflow YAML file",
                        },
                        "candidate_yaml": {
                            "type": "string",
                            "description": "Proposed YAML content to apply",
                        },
                        "reason": {
                            "type": "string",
                            "description": "Reason for the proposed change",
                        },
                    },
                    "required": ["workflow_path", "candidate_yaml"],
                },
            ),
            Tool(
                name="apply_update",
                description=(
                    "Validate the candidate YAML and apply it to the workflow file with a backup. "
                    "By default, requires golden tests to pass (run_golden_tests: passed == total) "
                    "before writing the file. Pass last_golden_result from a prior run_golden_tests "
                    "call to avoid re-running; otherwise the server runs golden tests internally "
                    "against the current workflow_path using golden_dir. "
                    "When no golden cases are defined (total == 0), apply succeeds with "
                    "warnings=['no_golden_cases_defined'] instead of silently passing. "
                    "Set golden_pass_required=false to skip the golden gate (legacy behavior). "
                    "Returns backup_id which can be used to rollback if needed."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "workflow_path": {
                            "type": "string",
                            "description": "Path to the workflow YAML file to update",
                        },
                        "candidate_yaml": {
                            "type": "string",
                            "description": "New YAML content to apply",
                        },
                        "base_revision": {
                            "type": "string",
                            "description": (
                                "Expected current revision (for conflict detection). "
                                "Omit to skip conflict check."
                            ),
                        },
                        "backup_dir": {
                            "type": "string",
                            "description": "Directory for backups (default: .yagra/backups)",
                        },
                        "golden_pass_required": {
                            "type": "boolean",
                            "description": (
                                "Require golden tests to pass before apply. Default true. "
                                "When true, apply is blocked with error='golden_not_passed' if "
                                "passed != total. When no golden cases exist (total == 0), "
                                "apply succeeds with warnings=['no_golden_cases_defined']. "
                                "Set to false to skip the golden gate (legacy behavior)."
                            ),
                        },
                        "last_golden_result": {
                            "type": "object",
                            "description": (
                                "Result dict from a prior run_golden_tests call (expected fields: "
                                "total, passed, failed). If provided, the server reuses these "
                                "values and skips running golden tests again. If omitted, the "
                                "server runs run_golden_tests internally using golden_dir."
                            ),
                        },
                        "golden_dir": {
                            "type": "string",
                            "description": (
                                "Directory to search for golden cases when last_golden_result is "
                                "not provided. Defaults to '.yagra/golden'."
                            ),
                        },
                    },
                    "required": ["workflow_path", "candidate_yaml"],
                },
            ),
            Tool(
                name="rollback_update",
                description=(
                    "Restore the workflow file to a previous version identified by backup_id. "
                    "The current state is saved as a safety backup before rolling back."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "workflow_path": {
                            "type": "string",
                            "description": "Path to the workflow YAML file to rollback",
                        },
                        "backup_id": {
                            "type": "string",
                            "description": "Backup ID to restore from",
                        },
                        "backup_dir": {
                            "type": "string",
                            "description": "Directory for backups (default: .yagra/backups)",
                        },
                    },
                    "required": ["workflow_path", "backup_id"],
                },
            ),
            Tool(
                name="get_traces",
                description=(
                    "Retrieve raw execution trace data from local trace files. "
                    "Returns structured JSON traces with per-node execution details, "
                    "timing, token usage, and errors."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "trace_dir": {
                            "type": "string",
                            "description": ("Root trace directory. Defaults to '.yagra/traces'."),
                        },
                        "workflow_name": {
                            "type": "string",
                            "description": "Filter by workflow name.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": ("Maximum number of traces to return. Defaults to 20."),
                        },
                    },
                },
            ),
            Tool(
                name="analyze_traces",
                description=(
                    "Aggregate multiple execution traces and return statistical summary. "
                    "Provides per-node success rates, latency percentiles, "
                    "token consumption, and cost statistics."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "trace_dir": {
                            "type": "string",
                            "description": ("Root trace directory. Defaults to '.yagra/traces'."),
                        },
                        "workflow_name": {
                            "type": "string",
                            "description": "Filter by workflow name.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Limit traces to aggregate.",
                        },
                    },
                },
            ),
            Tool(
                name="run_golden_tests",
                description=(
                    "Run golden test cases against a workflow to verify regression. "
                    "Replays saved golden cases with LLM handlers mocked by recorded outputs, "
                    "then compares execution paths and node snapshots. "
                    "Use after propose_update to verify changes don't break existing behavior."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "workflow_path": {
                            "type": "string",
                            "description": "Path to the workflow YAML file to test against.",
                        },
                        "golden_dir": {
                            "type": "string",
                            "description": (
                                "Directory containing golden case files. "
                                "Defaults to '.yagra/golden/'."
                            ),
                        },
                        "case_name": {
                            "type": "string",
                            "description": (
                                "Specific golden case name to run. "
                                "If omitted, runs all cases for the workflow."
                            ),
                        },
                        "format": {
                            "type": "string",
                            "enum": ["json", "summary"],
                            "description": (
                                "Output format: 'json' for full structured results, "
                                "'summary' for a concise human-readable summary. "
                                "Defaults to 'json'."
                            ),
                        },
                    },
                    "required": ["workflow_path"],
                },
            ),
        ]

    async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:  # noqa: C901 - 既存の関数。分割は別に扱う（ADR 0003）
        """Executes an MCP tool.

        Args:
            name: Name of the tool to execute.
            arguments: Argument dictionary for the tool.

        Returns:
            List of TextContent containing the tool execution result.
        """
        if name == "validate_workflow":
            result = _tool_validate_workflow(
                yaml_content=arguments.get("yaml_content"),
                workflow_path=arguments.get("workflow_path"),
                base_dir=arguments.get("base_dir"),
            )
        elif name == "explain_workflow":
            result = _tool_explain_workflow(
                yaml_content=arguments.get("yaml_content"),
                workflow_path=arguments.get("workflow_path"),
                base_dir=arguments.get("base_dir"),
            )
        elif name == "list_templates":
            result = _tool_list_templates()
        elif name == "list_handlers":
            result = _tool_list_handlers()
        elif name == "get_template":
            result = _tool_get_template(arguments.get("name", ""))
        elif name == "propose_update":
            result = _tool_propose_update(
                workflow_path=arguments.get("workflow_path", ""),
                candidate_yaml=arguments.get("candidate_yaml", ""),
                reason=arguments.get("reason"),
            )
        elif name == "apply_update":
            result = _tool_apply_update(
                workflow_path=arguments.get("workflow_path", ""),
                candidate_yaml=arguments.get("candidate_yaml", ""),
                base_revision=arguments.get("base_revision"),
                backup_dir=arguments.get("backup_dir", ".yagra/backups"),
                golden_pass_required=arguments.get("golden_pass_required", True),
                last_golden_result=arguments.get("last_golden_result"),
                golden_dir=arguments.get("golden_dir", ".yagra/golden"),
            )
        elif name == "rollback_update":
            result = _tool_rollback_update(
                workflow_path=arguments.get("workflow_path", ""),
                backup_id=arguments.get("backup_id", ""),
                backup_dir=arguments.get("backup_dir", ".yagra/backups"),
            )
        elif name == "get_traces":
            result = _tool_get_traces(
                trace_dir=arguments.get("trace_dir", ".yagra/traces"),
                workflow_name=arguments.get("workflow_name"),
                limit=arguments.get("limit", 20),
            )
        elif name == "analyze_traces":
            result = _tool_analyze_traces(
                trace_dir=arguments.get("trace_dir", ".yagra/traces"),
                workflow_name=arguments.get("workflow_name"),
                limit=arguments.get("limit"),
            )
        elif name == "run_golden_tests":
            result = _tool_run_golden_tests(
                workflow_path=arguments.get("workflow_path", ""),
                golden_dir=arguments.get("golden_dir", ".yagra/golden"),
                case_name=arguments.get("case_name"),
                fmt=arguments.get("format", "json"),
            )
        else:
            result = {"error": f"Unknown tool: {name}"}

        return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False, indent=2))]

    server_class: Any = Server
    if hasattr(server_class, "list_tools"):  # mcp 1.x registers handlers with decorators
        server = server_class("yagra")
        server.list_tools()(list_tools)
        server.call_tool()(call_tool)
        return server
    return _create_server_for_mcp_v2(server_class, list_tools, call_tool)


def _create_server_for_mcp_v2(
    server_class: Any,
    list_tools: Callable[[], Awaitable[list[Any]]],
    call_tool: Callable[[str, dict[str, Any]], Awaitable[list[Any]]],
) -> Any:
    """Creates the server with the mcp 2.x API, keeping the behavior of 1.x.

    The 2.x low-level server neither validates tool arguments nor turns handler
    exceptions into tool results, so both are done here.

    Args:
        server_class: The ``mcp.server.Server`` class of mcp 2.x.
        list_tools: Returns the available tools.
        call_tool: Runs the named tool with the given arguments.

    Returns:
        A configured ``mcp.server.Server`` instance.
    """
    import jsonschema
    from mcp import types

    async def on_list_tools(_ctx: Any, _params: Any) -> Any:
        return types.ListToolsResult(tools=await list_tools())

    async def on_call_tool(_ctx: Any, params: Any) -> Any:
        arguments = params.arguments or {}
        try:
            for tool in await list_tools():
                if tool.name == params.name:
                    jsonschema.validate(arguments, tool.input_schema)
            return types.CallToolResult(content=await call_tool(params.name, arguments))
        except jsonschema.ValidationError as exc:
            message = f"Input validation error: {exc.message}"
        except Exception as exc:
            message = str(exc)
        return types.CallToolResult.model_validate(
            {"content": [{"type": "text", "text": message}], "isError": True}
        )

    return server_class(
        "yagra",
        version=_server_version(),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


def _server_version() -> str:
    """Returns the installed yagra version, or ``"0.0.0"`` when it is unknown."""
    from importlib.metadata import version as pkg_version

    try:
        return pkg_version("yagra")
    except Exception:
        return "0.0.0"


def _resolve_mcp_workflow_path(base_dir: str | None) -> Path:
    """Resolves the workflow path for MCP tool invocations.

    When base_dir is provided, returns ``Path(base_dir) / "_mcp_workflow.yaml"``
    so that ``workflow_path.parent`` equals *base_dir*, enabling correct
    relative-path resolution for ``prompt_ref`` and other file references.

    When base_dir is None, returns the legacy sentinel ``Path("<mcp>")``.

    Args:
        base_dir: Base directory string from the MCP tool argument, or None.

    Returns:
        Path to use as workflow_path in validate_workflow_payload_for_ui.
    """
    if base_dir is None:
        return Path("<mcp>")
    return Path(base_dir) / "_mcp_workflow.yaml"


def _tool_validate_workflow(
    yaml_content: str | None = None,
    workflow_path: str | None = None,
    base_dir: str | None = None,
) -> dict[str, Any]:
    """Implementation of the validate_workflow tool.

    Accepts either ``yaml_content`` (inline YAML string) or ``workflow_path``
    (path to a YAML file on disk).  When ``workflow_path`` is provided the file
    is read and its parent directory is used as base_dir for resolving relative
    paths (e.g. prompt_ref).

    Args:
        yaml_content: The Yagra workflow YAML string to validate.
            Mutually exclusive with *workflow_path*.
        workflow_path: Absolute or CWD-relative path to the workflow YAML file.
            Mutually exclusive with *yaml_content*.
        base_dir: Base directory for resolving relative paths in prompt_ref
            and other file references.  Only used with *yaml_content*.
            Ignored when *workflow_path* is provided.

    Returns:
        Dictionary containing the validation result (is_valid, issues).
    """
    import yaml as yaml_lib

    from yagra.application.use_cases.workflow_validation_reporter import (
        WorkflowValidationIssue,
        WorkflowValidationReport,
        validate_workflow_payload_for_ui,
    )

    # --- resolve input source ---
    if workflow_path is not None:
        try:
            resolved = Path(workflow_path).resolve()
            yaml_content = resolved.read_text(encoding="utf-8")
            base_dir = str(resolved.parent)
        except FileNotFoundError:
            issue = WorkflowValidationIssue(
                code="schema_error",
                message=f"workflow file not found: {workflow_path}",
                location=(),
            )
            return WorkflowValidationReport(issues=[issue]).to_dict()
        except OSError as exc:
            issue = WorkflowValidationIssue(
                code="schema_error",
                message=f"failed to read workflow file: {exc}",
                location=(),
            )
            return WorkflowValidationReport(issues=[issue]).to_dict()
    elif yaml_content is None:
        issue = WorkflowValidationIssue(
            code="schema_error",
            message="either yaml_content or workflow_path must be provided",
            location=(),
        )
        return WorkflowValidationReport(issues=[issue]).to_dict()

    try:
        payload = yaml_lib.safe_load(yaml_content)
    except yaml_lib.YAMLError as exc:
        issue = WorkflowValidationIssue(
            code="schema_error",
            message=f"YAML parse error: {exc}",
            location=(),
        )
        report = WorkflowValidationReport(issues=[issue])
        return report.to_dict()

    if not isinstance(payload, dict):
        issue = WorkflowValidationIssue(
            code="schema_error",
            message="workflow must be a mapping",
            location=(),
        )
        report = WorkflowValidationReport(issues=[issue])
        return report.to_dict()

    report = validate_workflow_payload_for_ui(
        payload=payload,
        workflow_path=_resolve_mcp_workflow_path(base_dir),
        bundle_root=None,
    )
    return report.to_dict()


def _tool_explain_workflow(
    yaml_content: str | None = None,
    workflow_path: str | None = None,
    base_dir: str | None = None,
) -> dict[str, Any]:
    """Implementation of the explain_workflow tool.

    Accepts either ``yaml_content`` (inline YAML string) or ``workflow_path``
    (path to a YAML file on disk).  When ``workflow_path`` is provided the file
    is read and its parent directory is used as base_dir for resolving relative
    paths (e.g. prompt_ref).

    Args:
        yaml_content: The Yagra workflow YAML string to analyze.
            Mutually exclusive with *workflow_path*.
        workflow_path: Absolute or CWD-relative path to the workflow YAML file.
            Mutually exclusive with *yaml_content*.
        base_dir: Base directory for resolving relative paths in prompt_ref
            and other file references.  Only used with *yaml_content*.
            Ignored when *workflow_path* is provided.

    Returns:
        Dictionary containing execution paths, required handlers, and variable flow.
        Returns a dictionary with an error key on validation failure.
    """
    import yaml as yaml_lib

    from yagra.application.use_cases.workflow_validation_reporter import (
        validate_workflow_payload_for_ui,
    )
    from yagra.domain.entities.graph_schema import GraphSpec

    try:
        from yagra.application.use_cases.workflow_explainer import explain_workflow
    except ImportError:
        return {"error": "explain_workflow is not yet available"}

    # --- resolve input source ---
    if workflow_path is not None:
        try:
            resolved = Path(workflow_path).resolve()
            yaml_content = resolved.read_text(encoding="utf-8")
            base_dir = str(resolved.parent)
        except FileNotFoundError:
            return {"error": f"workflow file not found: {workflow_path}"}
        except OSError as exc:
            return {"error": f"failed to read workflow file: {exc}"}
    elif yaml_content is None:
        return {"error": "either yaml_content or workflow_path must be provided"}

    try:
        payload = yaml_lib.safe_load(yaml_content)
    except yaml_lib.YAMLError as exc:
        return {"error": f"YAML parse error: {exc}"}

    if not isinstance(payload, dict):
        return {"error": "workflow must be a mapping"}

    report = validate_workflow_payload_for_ui(
        payload=payload,
        workflow_path=_resolve_mcp_workflow_path(base_dir),
        bundle_root=None,
    )
    if not report.is_valid:
        return {
            "error": "workflow validation failed",
            "issues": report.to_dict()["issues"],
        }

    spec = GraphSpec.model_validate(payload)
    return explain_workflow(spec, workflow_dir=Path(base_dir) if base_dir else None)


def _tool_list_templates() -> dict[str, Any]:
    """Implementation of the list_templates tool.

    Returns:
        Dictionary containing available templates with name, description, and use_case.
    """
    from yagra.application.services.template_initializer import list_templates_with_info

    return {
        "templates": [
            {"name": t.name, "description": t.description, "use_case": t.use_case}
            for t in list_templates_with_info()
        ]
    }


def _tool_list_handlers() -> dict[str, Any]:
    """Implementation of the list_handlers tool.

    Returns:
        Dictionary containing the list of built-in handlers and their params schemas.
    """
    from yagra.handlers.catalog import BUILTIN_HANDLERS_INFO

    return {
        "handlers": BUILTIN_HANDLERS_INFO,
        "custom_handler_guide": {
            "description": (
                "Custom handlers can be registered in the registry dict passed to Yagra.from_workflow(). "
                "The handler name in YAML must match the key in the registry."
            ),
            "signature": "def my_handler(state: dict, params: dict) -> dict",
            "rules": [
                "Must accept (state: dict, params: dict) and return a dict of state updates.",
                "The returned dict is merged into the workflow state (not replaced).",
                "For conditional branching: set state['__next__'] = '<condition_label>' in the returned dict.",
                "output_key in params is passed as-is from the workflow YAML; read it with params.get('output_key', 'output').",
                "Do NOT set output_key explicitly in YAML for conditional branch source nodes — omit it so __next__ is set automatically by the llm handler.",
            ],
            "example": (
                "def my_router(state: dict, params: dict) -> dict:\n"
                "    label = classify(state['input'])  # returns 'positive', 'negative', etc.\n"
                "    return {'__next__': label}\n\n"
                "registry = {'my_router': my_router, 'llm': create_llm_handler()}\n"
                "app = Yagra.from_workflow('workflow.yaml', registry=registry)"
            ),
        },
    }


def _tool_get_template(name: str) -> dict[str, Any]:
    """Implementation of the get_template tool.

    Returns the file contents of the named template as a dict mapping relative
    file paths to their UTF-8 string content.

    Args:
        name: Template name (from list_templates).

    Returns:
        Dictionary with ``name`` and ``files`` keys on success, or ``error``,
        ``name``, and ``available`` keys when the template is not found.
    """
    from yagra.application.services.template_initializer import (
        TemplateNotFoundError,
        get_template_files,
        list_templates,
    )

    try:
        files = get_template_files(name)
        return {"name": name, "files": files}
    except TemplateNotFoundError:
        return {
            "error": "template not found",
            "name": name,
            "available": list_templates(),
        }


def _tool_get_traces(
    trace_dir: str = ".yagra/traces",
    workflow_name: str | None = None,
    limit: int | None = 20,
) -> dict[str, Any]:
    """Implementation of the get_traces tool.

    Retrieves raw execution trace data from local trace files.

    Args:
        trace_dir: Root trace directory. Defaults to ``.yagra/traces``.
        workflow_name: Filter by workflow name. If None, load all workflows.
        limit: Maximum number of traces to return. Defaults to 20.

    Returns:
        Dictionary with ``traces`` and ``count`` keys on success,
        or ``error`` key on failure.
    """
    try:
        from yagra.application.use_cases.trace_aggregator import load_traces

        traces = load_traces(
            trace_dir=trace_dir,
            workflow_name=workflow_name,
            limit=limit,
        )
        return {"traces": traces, "count": len(traces)}
    except Exception as exc:
        return {"error": str(exc)}


def _tool_analyze_traces(
    trace_dir: str = ".yagra/traces",
    workflow_name: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Implementation of the analyze_traces tool.

    Aggregates multiple execution traces and returns statistical summary.

    Args:
        trace_dir: Root trace directory. Defaults to ``.yagra/traces``.
        workflow_name: Filter by workflow name. If None, load all workflows.
        limit: Limit traces to aggregate. If None, aggregate all available.

    Returns:
        Dictionary containing the aggregated summary on success.
        Returns a dictionary with ``error`` key when no traces are found
        or an exception occurs.
    """
    try:
        from yagra.application.use_cases.trace_aggregator import (
            aggregate_traces,
            load_traces,
        )

        traces = load_traces(
            trace_dir=trace_dir,
            workflow_name=workflow_name,
            limit=limit,
        )
        if not traces:
            return {
                "error": "No traces found",
                "trace_dir": trace_dir,
                "workflow_name": workflow_name,
            }
        summary = aggregate_traces(traces)
        return summary.to_dict()
    except Exception as exc:
        return {"error": str(exc)}


def _tool_propose_update(
    workflow_path: str,
    candidate_yaml: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Implementation of the propose_update tool.

    Reads the current workflow file, validates the candidate YAML, and returns
    a unified diff together with the validation report.

    Args:
        workflow_path: Path to the existing workflow YAML file.
        candidate_yaml: Proposed YAML content to apply.
        reason: Reason for the proposed change. Optional.

    Returns:
        Dictionary containing workflow_path, is_valid, issues, diff, reason,
        current_yaml, and candidate_yaml.  On error, returns a dict with an
        ``error`` key.
    """
    import difflib

    import yaml as yaml_lib

    from yagra.application.use_cases.workflow_validation_reporter import (
        validate_workflow_payload_for_ui,
    )

    resolved = Path(workflow_path).expanduser().resolve()
    if not resolved.exists():
        return {"error": f"workflow file not found: {workflow_path}"}

    try:
        current_yaml = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        return {"error": f"failed to read workflow file: {exc}"}

    try:
        candidate_payload = yaml_lib.safe_load(candidate_yaml)
    except yaml_lib.YAMLError as exc:
        return {"error": f"YAML parse error: {exc}"}

    if not isinstance(candidate_payload, dict):
        return {"error": "candidate_yaml must be a mapping"}

    report = validate_workflow_payload_for_ui(
        payload=candidate_payload,
        workflow_path=resolved,
        bundle_root=None,
    )

    diff_lines = list(
        difflib.unified_diff(
            current_yaml.splitlines(keepends=True),
            candidate_yaml.splitlines(keepends=True),
            fromfile="current",
            tofile="proposed",
        )
    )
    diff_str = "".join(diff_lines)

    return {
        "workflow_path": str(resolved),
        "is_valid": report.is_valid,
        "issues": [issue.to_dict() for issue in report.issues],
        "diff": diff_str,
        "reason": reason if reason is not None else "",
        "current_yaml": current_yaml,
        "candidate_yaml": candidate_yaml,
    }


def _tool_apply_update(  # noqa: C901 - 既存の関数。分割は別に扱う（ADR 0003）
    workflow_path: str,
    candidate_yaml: str,
    base_revision: str | None = None,
    backup_dir: str = ".yagra/backups",
    golden_pass_required: bool = True,
    last_golden_result: dict[str, Any] | None = None,
    golden_dir: str = ".yagra/golden",
) -> dict[str, Any]:
    """apply_update ツールの実装。

    候補 YAML をバリデーションしたうえでワークフローファイルに書き込み、書き込み前にバックアップを作成する。
    ``base_revision`` を省略した場合は現在のリビジョンを自動計算し、競合検出を行わずに適用する。

    デフォルトでは ``golden_pass_required=True`` により、apply の前に golden test の通過を要求する。
    呼び出し側が事前に ``run_golden_tests`` を実行済みの場合は ``last_golden_result`` にその戻り値をそのまま渡すことで
    再実行を避けられる。未指定時は内部で ``_tool_run_golden_tests`` を実行して判定する。
    golden case が 1 件も定義されていない場合は ``warnings: ["no_golden_cases_defined"]`` を返したうえで apply を許可する
    （silent success を避けるための明示 warning）。

    Args:
        workflow_path: 更新対象のワークフロー YAML パス。
        candidate_yaml: 適用する新しい YAML 内容。
        base_revision: 想定される現在のリビジョン。省略時は自動計算し、競合検出をスキップする。
        backup_dir: バックアップ保存ディレクトリ。
        golden_pass_required: True の場合（デフォルト）、apply 前に golden test の passed==total を要求する。
            False を渡すと従来挙動（golden チェックなし）。
        last_golden_result: 事前に実行した ``run_golden_tests`` の戻り値。渡された場合は ``total`` / ``passed`` /
            ``failed`` フィールドを参照して判定に再利用する。None の場合は内部で ``_tool_run_golden_tests`` を実行する。
        golden_dir: ``last_golden_result`` が None の場合に golden case を探索するディレクトリ。

    Returns:
        成功時は ``success`` / ``workflow_path`` / ``backup_id`` / ``saved_revision`` を含む辞書。
        golden case 未定義で warning 付き apply の場合は ``warnings`` キーも含む。
        失敗時は ``error`` キーを含む構造化エラー辞書を返す（例: ``golden_not_passed``、``revision_conflict`` 等）。
    """
    import yaml as yaml_lib

    from yagra.application.use_cases.workflow_edit_session import compute_workflow_revision

    try:
        candidate_payload = yaml_lib.safe_load(candidate_yaml)
    except yaml_lib.YAMLError as exc:
        return {"error": f"YAML parse error: {exc}"}

    if not isinstance(candidate_payload, dict):
        return {"error": "candidate_yaml must be a mapping"}

    resolved = Path(workflow_path).expanduser().resolve()
    if not resolved.exists():
        return {"error": f"workflow file not found: {workflow_path}"}

    # Golden test gate: save_workflow_with_backup より前に判定し、
    # fail 時は workflow ファイルを書き換えない。
    warnings_list: list[str] = []
    if golden_pass_required:
        passed, error_payload, warns = _assert_golden_passed(
            workflow_path=str(resolved),
            golden_dir=golden_dir,
            last_golden_result=last_golden_result,
        )
        if not passed and error_payload is not None:
            return error_payload
        warnings_list.extend(warns)

    effective_base_revision: str
    if base_revision is None:
        try:
            current_workflow = yaml_lib.safe_load(resolved.read_text(encoding="utf-8"))
        except (OSError, yaml_lib.YAMLError) as exc:
            return {"error": f"failed to read current workflow: {exc}"}
        if not isinstance(current_workflow, dict):
            return {"error": "current workflow file is not a mapping"}
        effective_base_revision = compute_workflow_revision(current_workflow, {})
    else:
        effective_base_revision = base_revision

    try:
        result = save_workflow_with_backup(
            workflow_path=resolved,
            candidate_workflow=candidate_payload,
            candidate_ui_state={},
            base_revision=effective_base_revision,
            backup_dir=backup_dir,
        )
    except WorkflowRevisionConflictError as exc:
        return {
            "error": "revision_conflict",
            "message": str(exc),
            "expected": exc.expected_revision,
            "actual": exc.actual_revision,
        }
    except WorkflowValidationFailedError as exc:
        return {
            "error": "validation_failed",
            "issues": [issue.to_dict() for issue in exc.report.issues],
        }
    except Exception as exc:
        return {"error": "apply_failed", "message": str(exc)}

    response: dict[str, Any] = {
        "success": True,
        "workflow_path": str(resolved),
        "backup_id": result.backup_id,
        "saved_revision": result.saved_revision,
    }
    if warnings_list:
        response["warnings"] = warnings_list
    return response


def _tool_rollback_update(
    workflow_path: str,
    backup_id: str,
    backup_dir: str = ".yagra/backups",
) -> dict[str, Any]:
    """Implementation of the rollback_update tool.

    Restores the workflow file from the specified backup.  The current state is
    preserved as a safety backup before overwriting.

    Args:
        workflow_path: Path to the workflow YAML file to rollback.
        backup_id: Backup ID to restore from.
        backup_dir: Directory for backups.

    Returns:
        Dictionary with ``success``, ``workflow_path``, ``restored_revision``,
        ``backup_id``, and ``safety_backup_id`` on success.  On error, returns a
        dict with an ``error`` key.
    """
    if not workflow_path:
        return {"error": "workflow_path is required"}
    if not backup_id:
        return {"error": "backup_id is required"}

    try:
        result = rollback_workflow_from_backup(
            workflow_path=workflow_path,
            backup_id=backup_id,
            backup_dir=backup_dir,
        )
    except WorkflowBackupNotFoundError as exc:
        return {"error": "backup_not_found", "message": str(exc)}
    except Exception as exc:
        return {"error": "rollback_failed", "message": str(exc)}

    return {
        "success": True,
        "workflow_path": str(Path(workflow_path).expanduser().resolve()),
        "restored_revision": result.restored_revision,
        "backup_id": result.backup_id,
        "safety_backup_id": result.safety_backup_id,
    }


def _tool_run_golden_tests(
    workflow_path: str,
    golden_dir: str = ".yagra/golden",
    case_name: str | None = None,
    fmt: str = "json",
) -> dict[str, Any]:
    """Implementation of the run_golden_tests tool.

    Runs golden test cases against a workflow YAML to detect regressions.
    LLM handlers are mocked with recorded golden outputs so no external
    API calls are made during testing.

    Args:
        workflow_path: Path to the workflow YAML file to test.
        golden_dir: Directory containing golden case files.
        case_name: Specific case name to run. If None, runs all cases
            for the workflow.
        fmt: Output format ('json' or 'summary').

    Returns:
        Dictionary containing test results. On success, includes
        ``results`` (list of per-case results) and ``summary`` keys.
        On error, returns a dict with an ``error`` key.
    """
    from yagra.adapters.outbound.local_golden_case_store import LocalGoldenCaseStore
    from yagra.application.use_cases.golden_test_runner import GoldenTestRunner
    from yagra.ports.outbound.golden_case_repository import (
        GoldenCaseNotFoundError,
        GoldenCaseRepositoryError,
    )

    resolved = Path(workflow_path).expanduser().resolve()
    if not resolved.exists():
        return {"error": f"workflow file not found: {workflow_path}"}

    workflow_name = resolved.stem

    repository = LocalGoldenCaseStore(base_dir=golden_dir)
    runner = GoldenTestRunner(repository=repository)

    try:
        if case_name is not None:
            golden_case = repository.load(workflow_name, case_name)
            results = [runner.run(golden_case=golden_case, workflow_path=resolved)]
        else:
            results = runner.run_all(
                workflow_name=workflow_name,
                workflow_path=resolved,
            )
    except GoldenCaseNotFoundError as exc:
        return {"error": "golden_case_not_found", "message": str(exc)}
    except GoldenCaseRepositoryError as exc:
        return {"error": "golden_case_repository_error", "message": str(exc)}
    except Exception as exc:
        return {"error": "test_execution_failed", "message": str(exc)}

    total = len(results)
    passed = sum(1 for r in results if r.passed)
    failed = total - passed

    if fmt == "summary":
        lines = [f"Golden tests for '{workflow_name}': {passed}/{total} passed"]
        for r in results:
            status = "PASS" if r.passed else "FAIL"
            lines.append(f"  [{status}] {r.case_name}: {r.summary}")
        return {
            "workflow_name": workflow_name,
            "total": total,
            "passed": passed,
            "failed": failed,
            "all_passed": failed == 0,
            "summary": "\n".join(lines),
        }

    return {
        "workflow_name": workflow_name,
        "total": total,
        "passed": passed,
        "failed": failed,
        "all_passed": failed == 0,
        "results": [r.model_dump(mode="json") for r in results],
    }


def _assert_golden_passed(
    workflow_path: str,
    golden_dir: str,
    last_golden_result: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any] | None, list[str]]:
    """Golden test の通過を判定する private helper。

    呼び出し側が事前に ``run_golden_tests`` を実行済みなら ``last_golden_result`` を再利用し、
    未指定なら内部で ``_tool_run_golden_tests`` を実行する。
    golden case が 1 件も定義されていない場合（``total == 0``）は、silent success 防止のため
    warning を返したうえで pass 扱いとする（呼び出し側がユーザーに明示できるように）。

    Args:
        workflow_path: 判定対象のワークフロー YAML パス（絶対パス推奨）。
        golden_dir: golden case を探索するディレクトリ。``last_golden_result`` が None の場合に使用する。
        last_golden_result: 事前実行済みの ``run_golden_tests`` 結果。``total`` / ``passed`` / ``failed`` を参照する。
            None の場合は内部で ``_tool_run_golden_tests`` を実行する。

    Returns:
        ``(passed, error_payload, warnings)`` の 3 要素タプル。

        - ``passed`` が True かつ ``error_payload`` が None の場合: apply を続行してよい。
        - ``passed`` が False の場合: ``error_payload`` を呼び出し元の戻り値としてそのまま使える構造化エラー辞書。
        - ``warnings`` は pass 時の注意喚起文字列リスト（例: ``["no_golden_cases_defined"]``）。空リストも返す。
    """
    if last_golden_result is not None:
        golden_result: dict[str, Any] = last_golden_result
    else:
        golden_result = _tool_run_golden_tests(
            workflow_path=workflow_path,
            golden_dir=golden_dir,
            case_name=None,
            fmt="json",
        )
        if "error" in golden_result:
            return (
                False,
                {
                    "error": "golden_check_failed",
                    "message": (
                        "Failed to run golden tests: "
                        f"{golden_result.get('message', golden_result['error'])}"
                    ),
                    "hint": (
                        "golden_dir を確認するか、golden_pass_required=False で明示的にスキップしてください"
                    ),
                },
                [],
            )

    total = int(golden_result.get("total", 0))
    passed_count = int(golden_result.get("passed", 0))
    failed_count = int(golden_result.get("failed", total - passed_count))

    if total == 0:
        # golden case 未定義: silent success を避けるため warning を必ず返す
        return True, None, ["no_golden_cases_defined"]

    if passed_count == total and failed_count == 0:
        return True, None, []

    return (
        False,
        {
            "error": "golden_not_passed",
            "message": (
                f"Golden tests did not fully pass: {passed_count}/{total} passed, "
                f"{failed_count} failed"
            ),
            "summary": {"total": total, "passed": passed_count, "failed": failed_count},
            "hint": (
                "run_golden_tests の失敗ケースを確認し、"
                "candidate_yaml を修正してから再度 apply_update を実行してください"
            ),
        },
        [],
    )


async def run_mcp_server() -> None:
    """Starts the MCP server in stdio mode.

    Raises:
        ImportError: If the mcp library is not installed.
    """
    import mcp.server.stdio
    from mcp.server.lowlevel.server import NotificationOptions
    from mcp.server.models import InitializationOptions

    server = create_mcp_server()
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="yagra",
                server_version=_server_version(),
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )
