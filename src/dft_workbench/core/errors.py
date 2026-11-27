"""Stable error codes and sanitized exceptions for every public interface."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """Codes are part of the public contract; never reuse or rename one casually."""

    CONFIG_INVALID = "CONFIG_INVALID"
    CONFIG_WRITE_FAILED = "CONFIG_WRITE_FAILED"
    PLATFORM_UNSUPPORTED = "PLATFORM_UNSUPPORTED"

    PLUGIN_NOT_FOUND = "PLUGIN_NOT_FOUND"
    PLUGIN_MANIFEST_INVALID = "PLUGIN_MANIFEST_INVALID"
    PLUGIN_API_INCOMPATIBLE = "PLUGIN_API_INCOMPATIBLE"
    PLUGIN_DEPENDENCY_MISSING = "PLUGIN_DEPENDENCY_MISSING"
    PLUGIN_INIT_FAILED = "PLUGIN_INIT_FAILED"
    PLUGIN_DISABLED = "PLUGIN_DISABLED"

    COMMAND_UNKNOWN = "COMMAND_UNKNOWN"
    COMMAND_DUPLICATE = "COMMAND_DUPLICATE"
    COMMAND_OWNERSHIP_VIOLATION = "COMMAND_OWNERSHIP_VIOLATION"

    TOOL_NOT_EXPOSED = "TOOL_NOT_EXPOSED"
    TOOL_DECLARATION_INVALID = "TOOL_DECLARATION_INVALID"
    TOOL_DUPLICATE = "TOOL_DUPLICATE"
    TOOL_OWNERSHIP_VIOLATION = "TOOL_OWNERSHIP_VIOLATION"
    TOOL_NAME_CONFLICT = "TOOL_NAME_CONFLICT"

    ARGUMENT_INVALID = "ARGUMENT_INVALID"

    MCP_BUSY = "MCP_BUSY"
    MCP_TIMEOUT = "MCP_TIMEOUT"
    MCP_MESSAGE_TOO_LARGE = "MCP_MESSAGE_TOO_LARGE"
    MCP_WORKER_FAILED = "MCP_WORKER_FAILED"

    WORKSPACE_NOT_FOUND = "WORKSPACE_NOT_FOUND"
    WORKSPACE_EXISTS = "WORKSPACE_EXISTS"
    WORKSPACE_INVALID = "WORKSPACE_INVALID"
    CALCULATION_INVALID = "CALCULATION_INVALID"

    PATH_INVALID = "PATH_INVALID"
    PATH_OUTSIDE_WORKSPACE = "PATH_OUTSIDE_WORKSPACE"
    PATH_SYMLINK_DENIED = "PATH_SYMLINK_DENIED"
    PATH_NOT_FILE = "PATH_NOT_FILE"
    PATH_NOT_DIRECTORY = "PATH_NOT_DIRECTORY"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    FILE_UNREADABLE = "FILE_UNREADABLE"
    OUTPUT_EXISTS = "OUTPUT_EXISTS"

    EXPORT_MANIFEST_INVALID = "EXPORT_MANIFEST_INVALID"
    EXPORT_VERIFICATION_FAILED = "EXPORT_VERIFICATION_FAILED"

    COMPUTE_JOB_NOT_FOUND = "COMPUTE_JOB_NOT_FOUND"
    COMPUTE_APPROVAL_REQUIRED = "COMPUTE_APPROVAL_REQUIRED"
    COMPUTE_PLAN_CHANGED = "COMPUTE_PLAN_CHANGED"
    COMPUTE_SSH_FAILED = "COMPUTE_SSH_FAILED"
    COMPUTE_RESULT_INVALID = "COMPUTE_RESULT_INVALID"

    PLOT_BACKEND_UNAVAILABLE = "PLOT_BACKEND_UNAVAILABLE"
    PLOT_BACKEND_FAILED = "PLOT_BACKEND_FAILED"
    PLOT_TIMEOUT = "PLOT_TIMEOUT"
    PLOT_VERIFICATION_FAILED = "PLOT_VERIFICATION_FAILED"
    PLOT_MANIFEST_INVALID = "PLOT_MANIFEST_INVALID"

    KNOWLEDGE_INDEX_UNAVAILABLE = "KNOWLEDGE_INDEX_UNAVAILABLE"
    KNOWLEDGE_INDEX_BUSY = "KNOWLEDGE_INDEX_BUSY"
    KNOWLEDGE_REVISION_UNAVAILABLE = "KNOWLEDGE_REVISION_UNAVAILABLE"
    KNOWLEDGE_QUERY_INVALID = "KNOWLEDGE_QUERY_INVALID"
    KNOWLEDGE_CATALOG_INVALID = "KNOWLEDGE_CATALOG_INVALID"
    KNOWLEDGE_FETCH_FAILED = "KNOWLEDGE_FETCH_FAILED"
    KNOWLEDGE_PARSE_FAILED = "KNOWLEDGE_PARSE_FAILED"
    KNOWLEDGE_SCHEMA_INVALID = "KNOWLEDGE_SCHEMA_INVALID"
    KNOWLEDGE_PDF_UNAVAILABLE = "KNOWLEDGE_PDF_UNAVAILABLE"
    KNOWLEDGE_OCR_UNAVAILABLE = "KNOWLEDGE_OCR_UNAVAILABLE"
    KNOWLEDGE_OCR_MODEL_MISMATCH = "KNOWLEDGE_OCR_MODEL_MISMATCH"
    KNOWLEDGE_OCR_FAILED = "KNOWLEDGE_OCR_FAILED"

    INTERNAL_ERROR = "INTERNAL_ERROR"


# A request-shaped failure is reported as `invalid`; an execution/configuration
# failure is reported as `error`. This mapping is kept in one place so CLI, MCP,
# and Python API cannot disagree.
INVALID_ERROR_CODES: frozenset[str] = frozenset(
    {
        ErrorCode.CONFIG_INVALID,
        ErrorCode.ARGUMENT_INVALID,
        ErrorCode.WORKSPACE_NOT_FOUND,
        ErrorCode.WORKSPACE_EXISTS,
        ErrorCode.WORKSPACE_INVALID,
        ErrorCode.CALCULATION_INVALID,
        ErrorCode.PATH_INVALID,
        ErrorCode.PATH_OUTSIDE_WORKSPACE,
        ErrorCode.PATH_SYMLINK_DENIED,
        ErrorCode.PATH_NOT_FILE,
        ErrorCode.PATH_NOT_DIRECTORY,
        ErrorCode.FILE_TOO_LARGE,
        ErrorCode.FILE_UNREADABLE,
        ErrorCode.OUTPUT_EXISTS,
        ErrorCode.EXPORT_MANIFEST_INVALID,
        ErrorCode.COMPUTE_JOB_NOT_FOUND,
        ErrorCode.COMPUTE_APPROVAL_REQUIRED,
        ErrorCode.COMPUTE_PLAN_CHANGED,
        ErrorCode.PLOT_MANIFEST_INVALID,
        ErrorCode.KNOWLEDGE_QUERY_INVALID,
        ErrorCode.PLUGIN_NOT_FOUND,
    }
)


class WorkbenchError(Exception):
    """Expected, public-safe failure.

    ``message`` must never contain a raw traceback, absolute host path, file body,
    token, or other sensitive value. Diagnostics belong in the local audit log.
    """

    def __init__(
        self,
        code: ErrorCode | str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = str(code)
        self.message = message
        self.details = details or {}
        super().__init__(message)

    def as_public_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            result["details"] = dict(self.details)
        return result
