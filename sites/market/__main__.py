"""uv run python -m sites.market [--port 8001] [--db 경로] [--reset] [--scenario 이름]"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import uvicorn

from sites.market import db as store
from sites.market import seed
from sites.market.app import DEFAULT_BENCH_KEY, HOST, create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m sites.market", description="피클마켓 데모 쇼핑몰")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--db", type=Path, default=Path(__file__).parent / "market.db")
    parser.add_argument("--reset", action="store_true", help="초기 데이터로 되돌리고 시작")
    parser.add_argument("--scenario", choices=seed.SCENARIOS, help="함정을 켜고 시작 (초기 데이터로 되돌린다)")
    args = parser.parse_args()

    app = create_app(args.db, bench_key=os.environ.get("BENCH_KEY", DEFAULT_BENCH_KEY))
    if args.reset or args.scenario:
        with store.connect(args.db) as db:
            store.reset(db, args.scenario or "default")
    print(f"피클마켓: http://{HOST}:{args.port}")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")  # 이 컴퓨터에서만 접속된다


if __name__ == "__main__":
    main()
