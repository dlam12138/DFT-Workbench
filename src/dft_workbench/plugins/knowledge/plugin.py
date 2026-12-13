"""Knowledge plugin: two read-only tools plus local maintenance commands."""

from .services import KnowledgeService


def register(registry, context):
    registry.command(
        "knowledge.search",
        lambda ctx, params: KnowledgeService(ctx).search(params),
        description="Search the local research corpus and return cited passages.",
    )
    registry.command(
        "knowledge.read",
        lambda ctx, params: KnowledgeService(ctx).read(params),
        description="Read one immutable passage with its citation.",
    )
    registry.command(
        "knowledge.status",
        lambda ctx, params: (
            KnowledgeService(ctx).index_summary()
            if params.get("summary_only")
            else KnowledgeService(ctx).status()
        ),
        description="Report catalog, ingestion and index state.",
    )
    registry.command(
        "knowledge.sources",
        lambda ctx, params: KnowledgeService(ctx).sources(),
        description="List catalogued sources and their ingestion state.",
    )
    registry.command(
        "knowledge.fetch",
        lambda ctx, params: KnowledgeService(ctx).fetch(
            document_ids=params.get("document_ids"),
            source_id=params.get("source_id"),
            topic=params.get("topic"),
            collection_id=params.get("collection_id"),
            limit=params.get("limit"),
            force=bool(params.get("force", False)),
            rebuild=bool(params.get("rebuild", True)),
        ),
        description="Fetch or re-read catalogued sources and rebuild the index incrementally.",
        read_only=False,
    )
    registry.command(
        "knowledge.rebuild",
        lambda ctx, params: KnowledgeService(ctx).rebuild(incremental=bool(params.get("incremental", False))),
        description="Build and publish a new immutable index generation.",
        read_only=False,
    )
    registry.command(
        "knowledge.tombstone",
        lambda ctx, params: KnowledgeService(ctx).tombstone(
            document_id=str(params.get("document_id", "")),
            reason=str(params.get("reason", "")),
            restore=bool(params.get("restore", False)),
        ),
        description="Withdraw or restore a document without rewriting history.",
        read_only=False,
    )
    registry.command(
        "knowledge.verify",
        lambda ctx, params: KnowledgeService(ctx).verify(),
        description="Verify the active index, revision snapshots and every cited passage. Inspect data.ok.",
    )
    registry.command(
        "knowledge.unlock",
        lambda ctx, params: KnowledgeService(ctx).unlock(
            reason=str(params.get("reason", "")),
            older_than_seconds=int(params.get("older_than_seconds", 3600)),
        ),
        description="Explicitly release a stale maintenance lock; never automatic.",
        read_only=False,
    )
    registry.command(
        "knowledge.bench",
        lambda ctx, params: KnowledgeService(ctx).bench(
            queries_path=str(params.get("queries_path", "")),
            repeats=int(params.get("repeats", 5)),
            synthetic_sizes=params.get("synthetic_sizes"),
            limit=int(params.get("limit", 5)),
        ),
        description="Measure annotated retrieval quality and local search latency.",
    )
