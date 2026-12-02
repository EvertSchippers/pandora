#!/usr/bin/env python3
"""Validates the golden problems, their expected solutions and freshly emitted solutions
against contracts/problem.schema.json and contracts/solution.schema.json.

Exit code 77 (skipped) when the `jsonschema` package is not installed.
"""
import argparse
import json
import pathlib
import subprocess
import sys

try:
    import jsonschema
except ImportError:
    print("jsonschema is not installed: skipping schema validation")
    sys.exit(77)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True)
    ap.add_argument("--contracts", required=True)
    ap.add_argument("--work", required=True)
    args = ap.parse_args()

    contracts = pathlib.Path(args.contracts)
    work = pathlib.Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    problem_schema = json.loads((contracts / "problem.schema.json").read_text())
    solution_schema = json.loads((contracts / "solution.schema.json").read_text())
    for schema in (problem_schema, solution_schema):
        jsonschema.Draft202012Validator.check_schema(schema)
    problem_validator = jsonschema.Draft202012Validator(problem_schema)
    solution_validator = jsonschema.Draft202012Validator(solution_schema)

    # the checked-in schemas are what the engine generates
    for name, schema in (("problem", problem_schema), ("solution", solution_schema)):
        out = subprocess.run([args.engine, "schema", name], check=True, capture_output=True, text=True).stdout
        if json.loads(out) != schema:
            print(f"contracts/{name}.schema.json is out of date: regenerate with `pandora-engine schema {name}`")
            return 1

    fixtures = sorted(p for p in (contracts / "fixtures" / "problems").iterdir() if p.is_dir())
    if not fixtures:
        print("no golden problems found")
        return 1
    count = 0
    for fx in fixtures:
        problem_validator.validate(json.loads((fx / "problem.json").read_text()))
        solution_validator.validate(json.loads((fx / "expected_solution.json").read_text()))
        for cmd in ("init", "solve"):
            out = work / f"{fx.name}.{cmd}.json"
            subprocess.run([args.engine, cmd, "--problem", str(fx / "problem.json"), "--out", str(out)],
                           check=True, capture_output=True)
            solution_validator.validate(json.loads(out.read_text()))
            count += 1
        print(f"ok {fx.name}")

    # the schema must reject what the engine rejects
    bad = json.loads((fixtures[0] / "problem.json").read_text())
    bad["factors"].append({"id": "zz", "type": "crystal_ball"})
    if problem_validator.is_valid(bad):
        print("schema accepted an unknown factor type")
        return 1
    bad = json.loads((fixtures[0] / "problem.json").read_text())
    bad["format_version"] = 2
    if problem_validator.is_valid(bad):
        print("schema accepted a wrong format_version")
        return 1
    print(f"validated {len(fixtures)} golden problems and {count} emitted solutions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
