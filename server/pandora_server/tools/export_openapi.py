"""Write the served OpenAPI document to ``contracts/openapi.yaml``.

python -m pandora_server.tools.export_openapi [path]
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from pandora_server.api.deps import Container
from pandora_server.main import create_app

HEADER = (
    "# Pandora ToolBox HTTP API. Generated from the server (do not edit by hand):\n"
    "#   cd server && uv run python -m pandora_server.tools.export_openapi\n"
    "# Must agree with contracts/README.md §2; a server test fails when this file is out of date.\n"
)


def _no_container() -> Container:
    raise RuntimeError("not wired")


def render() -> str:
    schema = create_app(container_factory=_no_container).openapi()
    return HEADER + yaml.safe_dump(schema, sort_keys=False, allow_unicode=True, width=110)


def main() -> None:
    default = Path(__file__).resolve().parents[3] / "contracts" / "openapi.yaml"
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else default
    target.write_text(render())
    print(f"wrote {target}")


if __name__ == "__main__":
    main()
