"""uv run python -m sites.table [--port 8002] [--db 경로] [--reset] [--scenario 이름]"""

from pathlib import Path

from sites.common import serve
from sites.table import seed
from sites.table.app import HOST, create_app
from sites.table.db import reset

if __name__ == "__main__":
    serve("피클테이블", HOST, 8002, Path(__file__).parent / "table.db", seed.SCENARIOS, create_app, reset)
