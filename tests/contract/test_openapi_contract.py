"""Drift guard between this API and the contract the mobile app is generated from
(hoardr/mock-server/openapi.yaml, ARCHITECTURE.md §10 "Contract").

- Every contract operation is registered here with the same method, path and
  operationId (stubs included), and nothing extra is.
- For implemented operations: success status codes, request/response field names
  (camelCase), required fields, and schema *names* match — the app's TS code refers
  to schemas by name (components["schemas"]["Item"]).

Set HOARDR_CONTRACT_PATH to point elsewhere; skipped when the file isn't there.
"""

import os
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from app.main import app

# The app's checkout is called Hoardr or hoardr, depending on who cloned it (Linux cares).
_SIBLINGS = Path(__file__).resolve().parents[3]
_DEFAULT = next(
    (
        p
        for name in ("Hoardr", "hoardr")
        if (p := _SIBLINGS / name / "mock-server" / "openapi.yaml").exists()
    ),
    _SIBLINGS / "hoardr" / "mock-server" / "openapi.yaml",
)
CONTRACT = Path(os.environ.get("HOARDR_CONTRACT_PATH", _DEFAULT))
pytestmark = pytest.mark.skipif(not CONTRACT.exists(), reason=f"no contract at {CONTRACT}")

METHODS = {"get", "post", "put", "patch", "delete"}
Op = tuple[str, str]  # (METHOD, path)


def _load() -> tuple[dict[str, Any], dict[str, Any]]:
    contract = YAML(typ="safe").load(CONTRACT.read_text())
    return contract, app.openapi()


def _ops(spec: dict[str, Any]) -> dict[Op, dict[str, Any]]:
    return {
        (method.upper(), path): op
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in METHODS
    }


def _implemented(op: dict[str, Any]) -> bool:
    return "not implemented" not in op.get("summary", "")


def _ref_name(schema: dict[str, Any]) -> str | None:
    """The named schema a response points at, seeing through nullable wrappers."""
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    for key in ("allOf", "anyOf"):
        refs = [s for s in schema.get(key, []) if "$ref" in s]
        if len(refs) == 1:
            return _ref_name(refs[0])
    return None


def _shape(spec: dict[str, Any], schema: dict[str, Any]) -> tuple[set[str], set[str]]:
    """(property names, required names) of an object schema, resolving $ref/allOf."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return _shape(spec, spec["components"]["schemas"][name])
    props: set[str] = set(schema.get("properties", {}))
    required: set[str] = set(schema.get("required", []))
    for part in schema.get("allOf", []):
        p, r = _shape(spec, part)
        props |= p
        required |= r
    return props, required


def _json_schema(container: dict[str, Any] | None) -> dict[str, Any] | None:
    if not container:
        return None
    return container.get("content", {}).get("application/json", {}).get("schema")


def _response(spec: dict[str, Any], op: dict[str, Any], code: str) -> dict[str, Any] | None:
    resp = op["responses"].get(code)
    if resp and "$ref" in resp:
        resp = spec["components"]["responses"][resp["$ref"].rsplit("/", 1)[-1]]
    return _json_schema(resp)


def test_every_contract_operation_is_registered() -> None:
    contract, ours = _load()
    theirs, mine = _ops(contract), _ops(ours)
    missing = {k: v["operationId"] for k, v in theirs.items() if k not in mine}
    extra = {k: v["operationId"] for k, v in mine.items() if k not in theirs}
    assert not missing, f"contract operations not registered: {missing}"
    assert not extra, f"operations not in the contract: {extra}"
    mismatched = {
        k: (theirs[k]["operationId"], mine[k]["operationId"])
        for k in theirs
        if theirs[k]["operationId"] != mine[k]["operationId"]
    }
    assert not mismatched


def test_implemented_operations_match_contract_shapes() -> None:
    contract, ours = _load()
    theirs, mine = _ops(contract), _ops(ours)
    problems: list[str] = []
    for key, mine_op in mine.items():
        if not _implemented(mine_op):
            continue
        their_op = theirs[key]
        name = their_op["operationId"]
        their_ok = {c for c in their_op["responses"] if c.startswith("2")}
        my_ok = {c for c in mine_op["responses"] if c.startswith("2")}
        if their_ok - my_ok:
            problems.append(f"{name}: missing success codes {their_ok - my_ok}")

        pairs = [
            (f"response {c}", _response(contract, their_op, c), _response(ours, mine_op, c))
            for c in their_ok
        ]
        pairs.append(
            (
                "request",
                _json_schema(their_op.get("requestBody")),
                _json_schema(mine_op.get("requestBody")),
            )
        )
        for where, theirs_s, mine_s in pairs:
            if theirs_s is None:
                continue
            if mine_s is None:
                problems.append(f"{name} {where}: no JSON schema")
                continue
            their_name = _ref_name(theirs_s)
            if their_name and their_name != _ref_name(mine_s):
                problems.append(f"{name} {where}: schema name {_ref_name(mine_s)} != {their_name}")
            tp, tr = _shape(contract, theirs_s)
            mp, mr = _shape(ours, mine_s)
            if tp != mp:
                problems.append(
                    f"{name} {where}: fields differ: contract-only {tp - mp}, ours-only {mp - tp}"
                )
            if where != "request" and tr - mr:
                problems.append(
                    f"{name} {where}: fields required by contract but optional here: {tr - mr}"
                )
    assert not problems, "\n".join(problems)


def test_report_progress() -> None:
    _, ours = _load()
    ops = _ops(ours).values()
    done = sum(_implemented(op) for op in ops)
    print(f"\ncontract coverage: {done}/{len(ops)} operations implemented")
