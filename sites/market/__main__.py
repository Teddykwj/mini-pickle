"""uv run python -m sites.market [--port 8001] [--db 경로] [--reset] [--scenario 이름]"""

from pathlib import Path

from sites.common import serve
from sites.market import seed
from sites.market.app import HOST, create_app
from sites.market.db import reset

if __name__ == "__main__":
    serve("피클마켓", HOST, 8001, Path(__file__).parent / "market.db", seed.SCENARIOS, create_app, reset)
