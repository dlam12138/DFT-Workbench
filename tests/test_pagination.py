from __future__ import annotations

from dft_workbench.core.pagination import paged_result


def test_returned_page_has_no_mutable_references_to_upstream_tables():
    sources = [{"role": "data", "sha256": "a" * 64}]
    rows = [{"values": [1, 2]}, {"values": [3, 4]}]
    common = {"layout_version": "test", "source_files": sources}
    first = paged_result("test.pages", {"offset": 0, "limit": 1}, common, rows)
    token = first.data["dataset_id"]
    first.data["source_files"][0]["sha256"] = "b" * 64
    first.data["rows"][0]["values"][0] = 99
    assert sources[0]["sha256"] == "a" * 64
    assert rows[0]["values"] == [1, 2]
    second = paged_result("test.pages", {"offset": 1, "limit": 1, "expected_id": token}, common, rows)
    assert second.data["source_files"] == sources
    assert second.data["rows"] == [rows[1]]
    second.data["source_files"][0]["sha256"] = "c" * 64
    assert first.data["source_files"][0]["sha256"] == "b" * 64
    assert sources[0]["sha256"] == "a" * 64
