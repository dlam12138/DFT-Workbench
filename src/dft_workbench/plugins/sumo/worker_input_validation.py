"""Validate structured inputs before passing snapshots to Sumo or Phonopy."""

from __future__ import annotations

import json
import math
from pathlib import Path

MAX_OUTPUT_BYTES = 500 * 1024 * 1024


MAX_JSON_BYTES = 20 * 1024 * 1024


MAX_TREE_NODES = 500_000


MAX_TREE_DEPTH = 64


_ALLOWED_MSON = {
    ("pymatgen.phonon.bandstructure", "PhononBandStructureSymmLine"),
    ("pymatgen.core.structure", "Structure"),
    ("pymatgen.core.lattice", "Lattice"),
    ("pymatgen.core.sites", "PeriodicSite"),
    ("pymatgen.core.sites", "Site"),
    ("pymatgen.core.composition", "Composition"),
    ("pymatgen.core.periodic_table", "Element"),
    ("pymatgen.core.periodic_table", "Species"),
}


class OperationFailure(Exception):
    def __init__(self, code: str, reason_code: str):
        self.code = code
        self.reason_code = reason_code
        super().__init__(reason_code)


def _finite_tree(value, *, depth=0, budget=None):
    if budget is None:
        budget = [MAX_TREE_NODES]
    budget[0] -= 1
    if budget[0] < 0 or depth > MAX_TREE_DEPTH:
        raise OperationFailure("CALCULATION_INVALID", "input_structure_limit")
    if isinstance(value, bool) or value is None or isinstance(value, str):
        if isinstance(value, str) and len(value) > 1_000_000:
            raise OperationFailure("CALCULATION_INVALID", "input_string_limit")
        return
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise OperationFailure("CALCULATION_INVALID", "non_finite_value")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 256:
                raise OperationFailure("CALCULATION_INVALID", "input_key_invalid")
            _finite_tree(item, depth=depth + 1, budget=budget)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _finite_tree(item, depth=depth + 1, budget=budget)
        return
    # numpy arrays/scalars are allowed only after conversion by a fixed adapter.
    if hasattr(value, "tolist"):
        _finite_tree(value.tolist(), depth=depth + 1, budget=budget)
        return
    if hasattr(value, "item"):
        _finite_tree(value.item(), depth=depth + 1, budget=budget)
        return
    raise OperationFailure("CALCULATION_INVALID", "output_type_unsupported")


def _safe_yaml(path: Path) -> Path:
    import yaml
    from yaml.tokens import AliasToken, AnchorToken

    raw = path.read_bytes()
    if len(raw) > MAX_JSON_BYTES:
        raise OperationFailure("CALCULATION_INVALID", "yaml_size_limit")
    text = raw.decode("utf-8")
    nodes = 0
    for token in yaml.scan(text):
        nodes += 1
        if nodes > MAX_TREE_NODES:
            raise OperationFailure("CALCULATION_INVALID", "yaml_node_limit")
        if isinstance(token, (AliasToken, AnchorToken)):
            raise OperationFailure("CALCULATION_INVALID", "yaml_alias_denied")
    from yaml.events import MappingEndEvent, MappingStartEvent, SequenceEndEvent, SequenceStartEvent

    depth = 0
    for event in yaml.parse(text):
        if isinstance(event, (MappingStartEvent, SequenceStartEvent)):
            depth += 1
            if depth > MAX_TREE_DEPTH:
                raise OperationFailure("CALCULATION_INVALID", "yaml_depth_limit")
        elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
            depth -= 1
    data = yaml.safe_load(text)
    _finite_tree(data)
    if not isinstance(data, dict):
        raise OperationFailure("CALCULATION_INVALID", "yaml_root_invalid")

    def deny_mson(value):
        if isinstance(value, dict):
            if any(key in value for key in ("@module", "@class", "@version")):
                raise OperationFailure("CALCULATION_INVALID", "yaml_object_tag_denied")
            for item in value.values():
                deny_mson(item)
        elif isinstance(value, list):
            for item in value:
                deny_mson(item)

    deny_mson(data)
    safe = path.with_name(path.stem + ".safe.yaml")
    safe.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return safe


def _safe_json(path: Path, *, mson=False) -> object:
    if path.stat().st_size > MAX_JSON_BYTES:
        raise OperationFailure("CALCULATION_INVALID", "json_size_limit")
    data = json.loads(path.read_text(encoding="utf-8"))
    _finite_tree(data)

    def visit(value):
        if isinstance(value, dict):
            module, cls = value.get("@module"), value.get("@class")
            if module is not None or cls is not None:
                if not mson or (module, cls) not in _ALLOWED_MSON:
                    raise OperationFailure("CALCULATION_INVALID", "json_object_tag_denied")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(data)
    if not isinstance(data, dict):
        raise OperationFailure("CALCULATION_INVALID", "json_root_invalid")
    return data


def _check_hdf5(path: Path) -> None:
    import h5py

    total = 0
    links = 0
    visited = set()
    with h5py.File(path, "r") as h5:
        def inspect(group, depth=0):
            nonlocal total, links
            address = h5py.h5o.get_info(group.id).addr
            if depth > MAX_TREE_DEPTH or address in visited:
                raise OperationFailure("CALCULATION_INVALID", "hdf5_recursive_group_denied")
            visited.add(address)
            for key in group.keys():
                links += 1
                if links > 100_000:
                    raise OperationFailure("CALCULATION_INVALID", "hdf5_object_limit")
                link = group.get(key, getlink=True)
                if isinstance(link, (h5py.ExternalLink, h5py.SoftLink)):
                    raise OperationFailure("CALCULATION_INVALID", "hdf5_indirect_link_denied")
                item = group[key]
                if isinstance(item, h5py.Group):
                    inspect(item, depth + 1)
                elif isinstance(item, h5py.Dataset):
                    if item.is_virtual or item.external is not None:
                        raise OperationFailure("CALCULATION_INVALID", "hdf5_external_storage_denied")
                    total += int(item.size) * int(item.dtype.itemsize)
                    if total > MAX_OUTPUT_BYTES:
                        raise OperationFailure("CALCULATION_INVALID", "hdf5_data_limit")

        inspect(h5)
