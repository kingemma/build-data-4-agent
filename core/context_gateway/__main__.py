"""MCP Context Gateway CLI：python -m core.context_gateway。"""

from __future__ import annotations

import argparse
import asyncio

from core.context_gateway import bootstrap_gateway, create_gateway
from core.context_gateway.transport import run_sse, run_stdio


async def build_gateway(use_fixtures: bool):
    if use_fixtures:
        return await bootstrap_gateway()
    return create_gateway()


def main() -> None:
    parser = argparse.ArgumentParser(description="Domain Data Platform MCP Gateway")
    parser.add_argument("--transport", choices=("stdio", "sse"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--bootstrap-fixtures",
        action="store_true",
        help="仅在本地开发时注入夹具数据",
    )
    args = parser.parse_args()

    gateway = asyncio.run(build_gateway(args.bootstrap_fixtures))
    if args.transport == "stdio":
        run_stdio(gateway)
    else:
        run_sse(gateway, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
