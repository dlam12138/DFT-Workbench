"""One command bus for Python, CLI and MCP plotting."""

from .operation_services import SumoOperationService
from .services import SumoService


def register(registry, context):
    registry.command(
        "sumo.plot",
        lambda ctx, params: SumoService(ctx).plot(params),
        description="Render and verify electronic-structure figures without Origin.",
    )
    registry.command(
        "sumo.validate",
        lambda ctx, params: SumoService(ctx).validate(params["manifest_path"]),
        description="Recheck a plotting run's file sizes, hashes and data-readback evidence.",
    )
    registry.command(
        "sumo.capabilities",
        lambda ctx, params: SumoOperationService(ctx).capabilities(params),
        description="Discover the configured Sumo 3 operation APIs, input roles, parameter schemas and evidence limits.",
    )
    for operation in ("bandplot", "dosplot", "phonon_bandplot", "optplot", "bandstats", "kgen"):
        registry.command(
            f"sumo.{operation}",
            lambda ctx, params, operation=operation: SumoOperationService(ctx).run(operation, params),
            description=f"Run the typed Sumo 3 {operation} operation from guarded workspace inputs.",
            read_only=False,
        )
