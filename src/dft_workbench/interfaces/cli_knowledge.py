"""CLI parser and handlers for ``dftw knowledge`` corpus commands."""

from __future__ import annotations

import argparse
import sys
from typing import Any


def register_knowledge_parser(groups: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    knowledge = groups.add_parser("knowledge", help="Local cited research corpus")
    knowledge_commands = knowledge.add_subparsers(dest="knowledge_command", required=True)

    knowledge_status = knowledge_commands.add_parser("status", help="Report catalog, ingestion and index state")
    knowledge_status.set_defaults(func=_cmd_knowledge_status)

    knowledge_sources = knowledge_commands.add_parser("sources", help="List catalogued sources")
    knowledge_sources.set_defaults(func=_cmd_knowledge_sources)

    knowledge_fetch = knowledge_commands.add_parser("fetch", help="Fetch catalogued sources and rebuild")
    knowledge_fetch.add_argument("--document", action="append", dest="documents")
    knowledge_fetch.add_argument("--source", dest="source_id")
    knowledge_fetch.add_argument("--topic")
    knowledge_fetch.add_argument("--collection", dest="collection_id")
    knowledge_fetch.add_argument("--limit", type=int)
    knowledge_fetch.add_argument("--force", action="store_true")
    knowledge_fetch.add_argument("--no-rebuild", action="store_true", dest="no_rebuild")
    knowledge_fetch.set_defaults(func=_cmd_knowledge_fetch)

    knowledge_rebuild = knowledge_commands.add_parser("rebuild", help="Build and publish a new index generation")
    knowledge_rebuild.add_argument("--incremental", action="store_true")
    knowledge_rebuild.set_defaults(func=_cmd_knowledge_rebuild)

    knowledge_tombstone = knowledge_commands.add_parser("tombstone", help="Withdraw or restore a document")
    knowledge_tombstone.add_argument("--document", required=True, dest="document_id")
    knowledge_tombstone.add_argument("--reason", required=True)
    knowledge_tombstone.add_argument("--restore", action="store_true")
    knowledge_tombstone.set_defaults(func=_cmd_knowledge_tombstone)

    knowledge_verify = knowledge_commands.add_parser("verify", help="Check indexed revisions and all passages (exit 1 for failed checks)")
    knowledge_verify.set_defaults(func=_cmd_knowledge_verify)

    knowledge_unlock = knowledge_commands.add_parser(
        "unlock", help="Explicitly release a stale maintenance lock (never automatic)"
    )
    knowledge_unlock.add_argument("--reason", required=True)
    knowledge_unlock.add_argument("--older-than", type=int, default=3600, dest="older_than")
    knowledge_unlock.set_defaults(func=_cmd_knowledge_unlock)

    knowledge_bench = knowledge_commands.add_parser("bench", help="Measure quality and search latency")
    knowledge_bench.add_argument("--queries", required=True, help="Annotated query file relative to the workspace")
    knowledge_bench.add_argument("--repeats", type=int, default=5)
    knowledge_bench.add_argument("--synthetic", default="", help="Comma-separated synthetic chunk tiers")
    knowledge_bench.add_argument("--limit", type=int, default=5)
    knowledge_bench.set_defaults(func=_cmd_knowledge_bench)

    knowledge_search = knowledge_commands.add_parser("search", help="Search the local corpus")
    knowledge_search.add_argument("query")
    knowledge_search.add_argument("--collection", dest="collection_id")
    knowledge_search.add_argument("--topic")
    knowledge_search.add_argument("--source-type", dest="source_type")
    knowledge_search.add_argument("--target-version", dest="target_version")
    knowledge_search.add_argument("--limit", type=int, default=5)
    knowledge_search.add_argument("--cursor")
    knowledge_search.set_defaults(func=_cmd_knowledge_search)

    knowledge_read = knowledge_commands.add_parser("read", help="Read one passage")
    knowledge_read.add_argument("--collection", required=True, dest="collection_id")
    knowledge_read.add_argument("--chunk", required=True, dest="chunk_id")
    knowledge_read.add_argument("--offset", type=int, default=0)
    knowledge_read.add_argument("--max-chars", type=int, default=6000, dest="max_chars")
    knowledge_read.set_defaults(func=_cmd_knowledge_read)


def _knowledge(args: argparse.Namespace, command: str, params: dict[str, Any]) -> int:
    from . import cli

    result = cli._runtime(args).call(command, params)
    payload = result.to_jsonable()
    success_statuses = {"ok", "partial", "unknown"}
    if args.as_json:
        print(cli._json_dump(payload))
    elif result.status.value in success_statuses:
        print(cli._json_dump(payload["data"]))
        for warning in payload["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
    else:
        error = payload["errors"][0]
        print(f"{error['code']}: {error['message']}", file=sys.stderr)
    if command == "knowledge.verify" and result.status.value == "ok" and payload["data"]["ok"] is False:
        return 1
    return 0 if result.status.value in success_statuses else 2


def _cmd_knowledge_status(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.status", {})


def _cmd_knowledge_sources(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.sources", {})


def _cmd_knowledge_fetch(args: argparse.Namespace) -> int:
    params: dict[str, Any] = {
        "rebuild": not args.no_rebuild,
        "force": args.force,
    }
    if args.documents:
        params["document_ids"] = args.documents
    if args.source_id:
        params["source_id"] = args.source_id
    if args.topic:
        params["topic"] = args.topic
    if args.collection_id:
        params["collection_id"] = args.collection_id
    if args.limit is not None:
        params["limit"] = args.limit
    return _knowledge(args, "knowledge.fetch", params)


def _cmd_knowledge_rebuild(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.rebuild", {"incremental": bool(args.incremental)})


def _cmd_knowledge_tombstone(args: argparse.Namespace) -> int:
    return _knowledge(
        args,
        "knowledge.tombstone",
        {
            "document_id": args.document_id,
            "reason": args.reason,
            "restore": bool(args.restore),
        },
    )


def _cmd_knowledge_verify(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.verify", {})


def _cmd_knowledge_unlock(args: argparse.Namespace) -> int:
    return _knowledge(
        args,
        "knowledge.unlock",
        {"reason": args.reason, "older_than_seconds": args.older_than},
    )


def _cmd_knowledge_bench(args: argparse.Namespace) -> int:
    sizes = []
    for value in args.synthetic.split(","):
        value = value.strip()
        if value:
            sizes.append(int(value))
    return _knowledge(
        args,
        "knowledge.bench",
        {
            "queries_path": args.queries,
            "repeats": args.repeats,
            "limit": args.limit,
            "synthetic_sizes": sizes,
        },
    )


def _cmd_knowledge_search(args: argparse.Namespace) -> int:
    params: dict[str, Any] = {"query": args.query, "limit": args.limit}
    if args.collection_id:
        params["collection_id"] = args.collection_id
    if args.topic:
        params["topic"] = args.topic
    if args.source_type:
        params["source_type"] = args.source_type
    if args.target_version:
        params["target_version"] = args.target_version
    if args.cursor:
        params["cursor"] = args.cursor
    return _knowledge(args, "knowledge.search", params)


def _cmd_knowledge_read(args: argparse.Namespace) -> int:
    return _knowledge(
        args,
        "knowledge.read",
        {
            "collection_id": args.collection_id,
            "chunk_id": args.chunk_id,
            "offset": args.offset,
            "max_chars": args.max_chars,
        },
    )
