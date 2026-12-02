#!/usr/bin/env python3
"""Self-consistency of the contract files — the CI job `contracts`. Needs only `pyyaml` and `jsonschema`.

  * problem/solution schemas are valid JSON Schema (2020-12)
  * golden problems and their expected solutions validate against them; so does the problem the
    server's builder produces (server/tests/golden/problem_small.json)
  * tracks.bin files have the documented layout and ordering
  * camera-model fixtures are well-formed and their bearings are unit vectors
  * openapi.yaml is an OpenAPI 3 document whose internal $refs resolve and which covers every
    endpoint of the README table

That the server serves exactly openapi.yaml, that the UI types match it and that the engine
emits exactly these schemas is checked by the server, UI and engine jobs.
"""

from __future__ import annotations

import json
import math
import re
import struct
import sys
from pathlib import Path

import jsonschema
import yaml

HERE = Path(__file__).resolve().parent
errors: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        errors.append(message)


def validate(validator: jsonschema.Draft202012Validator, doc: object, name: str) -> None:
    for err in list(validator.iter_errors(doc))[:5]:
        errors.append(f"{name}: {'/'.join(str(p) for p in err.absolute_path)}: {err.message[:200]}")


def check_tracks(path: Path) -> None:
    data = path.read_bytes()
    check(len(data) >= 16 and data[:4] == b"PTRK", f"{path}: bad magic")
    if len(data) < 16:
        return
    version, n = struct.unpack("<IQ", data[4:16])
    check(version == 1, f"{path}: version {version}")
    check(len(data) == 16 + 20 * n, f"{path}: {n} records announced, {(len(data) - 16) / 20} present")
    previous = (-1, -1)
    for i in range(min(n, (len(data) - 16) // 20)):
        track, frame, bx, by, bz = struct.unpack_from("<IIfff", data, 16 + 20 * i)
        if (frame, track) <= previous:
            errors.append(f"{path}: record {i} is not sorted by (frame_index, track_id)")
            break
        previous = (frame, track)
        if abs(math.sqrt(bx * bx + by * by + bz * bz) - 1.0) > 1e-4:
            errors.append(f"{path}: record {i} is not a unit bearing")
            break


def main() -> int:
    problem_schema = json.loads((HERE / "problem.schema.json").read_text())
    solution_schema = json.loads((HERE / "solution.schema.json").read_text())
    for schema in (problem_schema, solution_schema):
        jsonschema.Draft202012Validator.check_schema(schema)
    problems = jsonschema.Draft202012Validator(problem_schema)
    solutions = jsonschema.Draft202012Validator(solution_schema)

    golden = sorted(p for p in (HERE / "fixtures" / "problems").iterdir() if p.is_dir())
    check(len(golden) >= 3, "fewer than three golden problems")
    for directory in golden:
        problem = json.loads((directory / "problem.json").read_text())
        validate(problems, problem, f"{directory.name}/problem.json")
        validate(
            solutions,
            json.loads((directory / "expected_solution.json").read_text()),
            f"{directory.name}/expected_solution.json",
        )
        check((directory / "truth.json").is_file(), f"{directory.name}: truth.json missing")
        if problem.get("tracks"):
            check_tracks(directory / problem["tracks"]["file"])
    server_golden = HERE.parent / "server" / "tests" / "golden" / "problem_small.json"
    if server_golden.is_file():
        validate(problems, json.loads(server_golden.read_text()), "server/tests/golden/problem_small.json")

    fixtures = sorted((HERE / "fixtures" / "camera_models").glob("*.json"))
    check(len(fixtures) >= 2, "camera model fixtures missing")
    for path in fixtures:
        doc = json.loads(path.read_text())
        check({"model", "params", "width", "height", "cases"} <= set(doc), f"{path.name}: missing keys")
        for case in doc.get("cases", []):
            b = case["bearing"]
            ok = len(case["pixel"]) == 2 and len(b) == 3 and abs(math.sqrt(sum(v * v for v in b)) - 1.0) < 1e-9
            check(ok, f"{path.name}: malformed case {case}")

    api = yaml.safe_load((HERE / "openapi.yaml").read_text())
    check(str(api.get("openapi", "")).startswith("3."), "openapi.yaml: not OpenAPI 3")
    text = json.dumps(api)
    for ref in sorted(set(re.findall(r'"\$ref": "#/([^"]+)"', text))):
        node = api
        for part in ref.split("/"):
            node = node.get(part) if isinstance(node, dict) else None
        check(node is not None, f"openapi.yaml: unresolved $ref #/{ref}")
    served = {
        (method.upper(), path)
        for path, item in api.get("paths", {}).items()
        for method in item
        if method in ("get", "put", "post", "delete", "patch")
    }
    readme = (HERE / "README.md").read_text()
    rows = re.findall(r"^\| (GET|PUT|POST|DELETE|PATCH) \| `([^`?]+)", readme, flags=re.M)
    check(len(rows) > 20, "README.md: endpoint table not found")
    for method, path in rows:
        check((method, "/api/v1" + path) in served, f"README.md lists {method} {path}, openapi.yaml does not have it")

    for e in errors:
        print("FAIL", e)
    print(
        f"contracts: {len(golden)} golden problems, {len(fixtures)} camera fixtures, {len(served)} API operations, {len(errors)} problem(s)"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
