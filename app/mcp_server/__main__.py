"""Start the MCP server for a client on this computer, such as a desktop app.

    python -m app.mcp_server

The client starts this command itself and talks to it over stdin and stdout, so
nothing else may be printed there: messages go to stderr. Needs the app's settings
in .env. A search costs one embedding request; reading documents costs none.
"""

import asyncio
import logging
import os
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


async def _serve() -> None:
    from ..core.database import db
    from .server import create_server

    await db.connect()  # makes the clients; sends nothing
    await create_server().run_stdio_async()


def main() -> int:
    from ..core.observability import error_label
    from ..evaluation.__main__ import load_app_settings

    # A desktop client starts the command in a folder of its own, where .env isn't.
    os.chdir(PROJECT)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    if load_app_settings() is None:
        return 1
    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"The MCP server stopped: {error_label(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
