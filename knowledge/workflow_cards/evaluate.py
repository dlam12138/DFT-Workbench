"""Run the pinned offline workflow examples in an isolated output directory."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import sys
import tomllib
import uuid
from pathlib import Path

PACK = Path(__file__).absolute().parent
ROOT = PACK.parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))

from dft_workbench import Workbench  # noqa: E402
from dft_workbench.core.config import Config, default_config, require_supported_platform  # noqa: E402
from dft_workbench.core.errors import WorkbenchError  # noqa: E402

# Pin the local-only catalog *before* interpreting its ingest instructions.
INPUTS = {
    "cards/adsorption.md": "138f8d2d4810f93ce6c387d5b3ffa6650731f9bd8f7672bee281127136542b20",
    "cards/basins.md": "c48eda79b33917b58a93e88d395375266f53f4c0ab9c4f118a91e5a8802563a2",
    "cards/edges.md": "fe54ce4ca872a0dff6ae14df3c3d6c78253d1d5a602358c378bb67e867783835",
    "cards/gas.md": "b93e5cb960261481b1f3b5570dd759812be8bda449c1d33e20c734cc84d36655",
    "cards/handoff.md": "2893a2993d3cc55a5bc3d45da9d76567ef835694f08f47a449bf886b1e887e2f",
    "cards/modes.md": "02f2752b7fb7221cab8efb30d1277449beca148c308843fefe4bb13424c887ee",
    "cards/optics.md": "368b28224bd4df82bdea6a5791c05473979e21eaf124bd0475083a2bee4f2c40",
    "cards/pwscf.md": "8be4b437885df506987b942964271a9500f48bd15ea1b2833dce5073c00f60d6",
    "cards/spin.md": "cd192a682e6dd4ef0ea48f4a4098cd560397dd379f0663c8d0e9ff1efe9d6817",
    "cards/stopping.md": "60e370e901fbcb744402ad6698fdfb621392351585a66bbc327fd2454b55aae2",
    "cards/trajectory.md": "4f684e49845efcfca5e2a900fe4b9a991231ae018732a114882bb03df5a4a78a",
    "cards/verification.md": "4a591cf6d69020a1353b59af9bbce54f00aa9a3d6e159ac2631cd4febaba5b8e",
    "catalog.toml": "3dead4ca8135e09c4fd97733aaca31ad4892c7815bb3ae5e0c47b35eb36e7c79",
    "queries.toml": "94102019fe32200fc78eaff210e7c9007d67a5fa811c0709f4bf3e3e54e2f89c",
    "vocabulary.toml": "95db1e9c73ea924b5bfb8408f6f8829666505a2244204269dde2c14884a46aeb",
}


class CheckFailed(Exception):
    """An invariant failed. Only fixed descriptions may be displayed."""


def check(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ordinary(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    check(
        kind(info.st_mode)
        and not stat.S_ISLNK(info.st_mode)
        and not (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)),
        "Expected a local directory or regular file without links or junctions.",
    )


def snapshot(pack: Path) -> dict[str, bytes]:
    for directory in (pack.parent, pack, pack / "cards"):
        ordinary(directory, directory=True)
    files = {}
    for name, sha in INPUTS.items():
        path = pack / name
        ordinary(path, directory=False)
        with path.open("rb") as stream:
            data = stream.read(65537)
        check(len(data) <= 65536 and digest(data) == sha, f"Check the checkout and LF endings of {name}.")
        files[name] = data
    return files


def prepare(root: Path, files: dict[str, bytes]) -> tuple[Path, Workbench]:
    parent = root
    for name in ("output", "workflow-cards"):
        parent = parent / name
        parent.mkdir(exist_ok=True)
        ordinary(parent, directory=True)
    dest = parent / uuid.uuid4().hex
    dest.mkdir()
    workspace = dest / "inputs"
    (workspace / "cards").mkdir(parents=True)
    for name, data in files.items():
        with (workspace / name).open("xb") as stream:
            stream.write(data)
    raw = default_config()
    raw["core"]["enabled_plugins"] = ["knowledge"]
    raw["security"].update(output_root=str(dest / "results"), allowed_roots=[str(workspace)])
    raw["plugins"]["knowledge"] = {
        "workspace_id": "cards",
        "catalog_path": "catalog.toml",
        "vocabulary_path": "vocabulary.toml",
    }
    home = dest / "home"
    work = Workbench(Config(home=home, config_path=home / "config.toml", source=None, raw=raw))
    work.runtime.workspaces.add(workspace_id="cards", name="Workflow cards", path=workspace)
    return dest, work


def call(work: Workbench, name: str, **params) -> dict:
    result = work.call_dict(f"knowledge.{name}", **params)
    valid = result["status"] == "ok" or (name == "search" and result["status"] == "partial")
    check(valid and not result["errors"], f"knowledge.{name} did not complete successfully.")
    return result


def read_citations(work: Workbench, dest: Path, verified: dict) -> dict:
    """Compare each public read with the local fixture and its normalized range."""
    citations = {}
    normalized = dest / "results" / "knowledge" / "normalized"
    for path, sha in INPUTS.items():
        if not path.endswith(".md"):
            continue
        document = "workflow-" + Path(path).stem
        revisions = list((normalized / document).glob("rv_*"))
        check(len(revisions) == 1, "Expected exactly one revision per card.")
        folder = revisions[0]
        manifest = json.loads((folder / "manifest.json").read_bytes())
        text = (folder / "document.txt").read_bytes()
        check(
            manifest["content_sha256"] == sha and manifest["document_text_sha256"] == digest(text),
            "The stored revision does not match the input and normalized text.",
        )
        normalized_text = text.decode()
        lines = (folder / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        check(len(lines) == manifest["counts"]["chunks"] > 0, "Missing card chunks.")
        for line in lines:
            chunk = json.loads(line)
            key = chunk["chunk_id"]
            data = call(work, "read", collection_id="workflows", chunk_id=key)["data"]
            citation = data["citation"]
            start, end = chunk["char_start"], chunk["char_end"]
            location = {"local_path": path, "url": "", "page": None, "char_start": start, "char_end": end}
            check(
                key not in citations
                and data["chunk_id"] == key
                and not data["truncated"]
                and not data["stale"]
                and data["generation_id"] == verified["generation_id"]
                and data["index_revision"] == verified["index_revision"]
                and data["document_id"] == citation["document_id"] == document
                and data["revision_id"] == citation["revision_id"] == manifest["revision_id"] == folder.name
                and citation["content_sha256"] == sha
                and citation["local_path"] == path
                and not citation["url"]
                and citation["source_id"] == "workbench-cards"
                and data["applies_to"]["status"] == data["catalog_metadata"]["applies_to"]["status"] == "unknown"
                and data["location"] == location
                and 0 <= start < end <= len(normalized_text)
                and data["text"] == chunk["text"] == normalized_text[start:end]
                and digest(data["text"].encode()) == chunk["sha256"],
                "A public citation or text range did not match its immutable source.",
            )
            citations[key] = {
                "document_id": document,
                "revision_id": folder.name,
                "location": location,
                "content_sha256": sha,
            }
    check(len(citations) == verified["counts"]["chunks"], "Index and citation counts differ.")
    return citations


def search(work: Workbench, citations: dict, **params) -> dict:
    result = call(work, "search", limit=5, **params)
    target = params.get("target_version")
    data = result["data"]
    partial = bool(target and data["hits"])
    check(
        not data["truncated"]
        and result["status"] == ("partial" if partial else "ok")
        and (not partial or data["warnings"]),
        "Unexpected version or truncation status.",
    )
    for hit in data["hits"]:
        citation = citations[hit["chunk_id"]]
        check(
            all(hit[key] == citation[key] for key in ("revision_id", "document_id", "location"))
            and hit["applies_to"]["status"] == hit["catalog_metadata"]["applies_to"]["status"] == "unknown"
            and hit["effective_version_status"] == ("unknown" if target else None),
            "Search and read disagree about a citation or its applicability.",
        )
    return result


def replay(work: Workbench, cases: list, report: dict, citations: dict) -> list[dict]:
    ranking = []
    for case, row in zip(cases, report["quality"]["details"], strict=True):
        params = {k: case[k] for k in ("query", "target_version", "topic") if k in case}
        result = search(work, citations, **params)
        data = result["data"]
        check(
            row["id"] == case["id"]
            and result["status"] == row["status"]
            and [hit["document_id"] for hit in data["hits"]] == row["returned"]
            and all(data[key] == row[key] for key in ("match_mode", "index_revision", "generation_id")),
            "The benchmark and the public search replay differ.",
        )
        detail = {k: row[k] for k in ("id", "group", "language", "match_mode", "rank", "status")}
        detail["chunk_ids"] = [hit["chunk_id"] for hit in data["hits"]]
        ranking.append(detail)
    return ranking


def metrics(group: dict) -> dict:
    return {
        k: group[k]
        for k in (
            "group_denominators",
            "hit_at_5_answerable",
            "mrr_at_k_answerable",
            "no_answer_accuracy",
            "no_answer_successes",
            "execution_errors",
            "forbidden_hits",
            "version_violations",
        )
    }


def evaluate(
    root: Path = ROOT,
    *,
    pack: Path = PACK,
    synthetic: bool = False,
    query: str | None = None,
    target_version: str | None = None,
) -> tuple[Path, dict]:
    require_supported_platform()
    files = snapshot(pack)
    cases = tomllib.loads(files["queries.toml"].decode())["queries"]
    dest, work = prepare(root, files)
    fetched = call(work, "fetch", collection_id="workflows")["data"]
    verified = call(work, "verify")["data"]
    check(
        fetched["counts"] == {"parsed": 12}
        and verified["ok"]
        and verified["raw_snapshots_checked"] == 12
        and verified["counts"]["documents"] == verified["counts"]["revisions"] == 12,
        "The card index is incomplete.",
    )
    citations = read_citations(work, dest, verified)
    report = call(
        work,
        "bench",
        queries_path="queries.toml",
        repeats=3,
        limit=5,
        synthetic_sizes=[10000, 100000] if synthetic else [],
    )["data"]
    quality = report["quality"]
    check(
        report["metric_version"] == "2.0"
        and report["run_status"] == "completed"
        and report["identity"]["query_set"]["bytes_sha256"] == INPUTS["queries.toml"]
        and quality["execution_errors"] == report["latency"]["execution_errors"] == 0
        and report["corpus"]["generation_id"] == verified["generation_id"],
        "Incomplete benchmark or changed index identity.",
    )
    ranking = replay(work, cases, report, citations)
    summary = {
        "inputs_sha256": INPUTS,
        "bench_report": "results/" + report["report_path"],
        "metric_version": report["metric_version"],
        "query_set": report["identity"]["query_set"],
        "corpus": report["corpus"],
        "verified": verified["raw_snapshots_checked"],
        "citations": citations,
        "overall": metrics(quality),
        "languages": {g["language"]: metrics(g) for g in quality["groups"]["language"]},
        "misses": [r["id"] for r in ranking if r["group"] == "answerable" and not r["rank"]],
        "false_positives": [r["id"] for r in ranking if r["group"] == "no_answer" and r["chunk_ids"]],
        "ranking": ranking,
        "latency": report["latency"],
        "synthetic": report["synthetic"],
    }
    with (dest / "summary.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    if query is not None:
        params = {"target_version": target_version} if target_version is not None else {}
        result = search(work, citations, query=query, **params)
        print(f"Search {result['status']} · {result['data']['returned']} hits · version applicability unknown")
        for hit in result["data"]["hits"]:
            loc = hit["location"]
            print(f"{hit['title']}  {loc['local_path']} [{loc['char_start']},{loc['char_end']})  {hit['chunk_id']}")
    return dest, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic", action="store_true", help="Also measure 10k and 100k synthetic chunks.")
    parser.add_argument("--query", help="After evaluation, find up to five cited passages for one question.")
    parser.add_argument("--target-version", help="Check the requested VASP version with --query.")
    args = parser.parse_args()
    if args.target_version and not args.query:
        parser.error("--target-version requires --query")
    if args.query is not None and not 1 <= len(args.query.strip()) <= 512:
        parser.error("Provide a question with 1 to 512 characters.")
    if args.target_version is not None and not re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,31}", args.target_version):
        parser.error("Provide a VASP version such as 6.5.0.")
    try:
        dest, summary = evaluate(**vars(args))
    except CheckFailed as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except WorkbenchError as exc:
        print(exc.code, file=sys.stderr)
        return 1
    except Exception:
        print("Evaluation failed. Check the source files, Python environment and output directory.", file=sys.stderr)
        return 1
    for language, scores in [("all", summary["overall"]), *summary["languages"].items()]:
        print(
            f"{language}  Hit@5 {scores['hit_at_5_answerable']}  MRR@5 {scores['mrr_at_k_answerable']}  "
            f"no-answer {scores['no_answer_successes']}/{scores['group_denominators']['no_answer']}"
        )
    print("Misses", ", ".join(summary["misses"]) or "none")
    print("False positives", ", ".join(summary["false_positives"]) or "none")
    print(f"{len(summary['citations'])} citations checked. See {dest / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
