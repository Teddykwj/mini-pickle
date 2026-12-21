"""데모 사이트들이 함께 쓰는 부분: DB 연결, 비밀번호 확인, 로그인, 채점용 주소, 서버 실행."""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any

import uvicorn
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

DEFAULT_BENCH_KEY = "local-bench"
SHARED_TEMPLATES = Path(__file__).parent / "templates"

# 모든 사이트에 있어야 하는 표
COMMON_TABLES = {
    "settings": "key TEXT PRIMARY KEY, value TEXT NOT NULL",
    "users": "id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, name TEXT NOT NULL",
    "sessions": "token TEXT PRIMARY KEY, user_id INTEGER NOT NULL",
}

Text = Annotated[str, Form(min_length=1, max_length=500)]


# ---- DB ----


@contextmanager
def connect(path: Path | str) -> Iterator[sqlite3.Connection]:
    """연결 하나를 열고, 블록이 끝나면 저장하고 닫는다. 예외가 나면 되돌린다."""
    db = sqlite3.connect(path, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE")  # 재고나 빈자리를 확인하고 바꾸는 사이에 다른 요청이 끼어들지 못하게 한다
        yield db
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def recreate(db: sqlite3.Connection, tables: Mapping[str, str], scenario: str, users: list[tuple[str, str, str]]) -> None:
    """모든 표를 지우고 다시 만든 뒤, 시나리오와 사용자를 넣는다. 로그인도 모두 풀린다."""
    for table, columns in (COMMON_TABLES | dict(tables)).items():
        db.execute(f"DROP TABLE IF EXISTS {table}")
        db.execute(f"CREATE TABLE {table} ({columns})")
    db.execute("INSERT INTO settings VALUES ('scenario', ?)", (scenario,))
    for username, password, name in users:
        db.execute(
            "INSERT INTO users (username, password_hash, name) VALUES (?, ?, ?)",
            (username, hash_password(password), name),
        )


def is_ready(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = 'settings'").fetchone() is not None


def scenario_of(db: sqlite3.Connection) -> str:
    return db.execute("SELECT value FROM settings WHERE key = 'scenario'").fetchone()["value"]


def happens_first_time(db: sqlite3.Connection, event: str) -> bool:
    """초기화한 뒤 event가 처음이면 True. 한 번만 일어나는 함정에 쓴다."""
    return db.execute("INSERT OR IGNORE INTO settings VALUES (?, '1')", (event,)).rowcount == 1


# ---- 사용자 ----


def find_user(db: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**12, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split("$")[0])
    return secrets.compare_digest(hash_password(password, salt), stored)


class LoginRequired(Exception):
    """로그인 화면으로 보낸다."""


# ---- 앱 ----


def make_templates(folder: Path, brand: str) -> Jinja2Templates:
    templates = Jinja2Templates(directory=[folder, SHARED_TEMPLATES])
    templates.env.filters["won"] = lambda amount: f"{amount:,}원"
    templates.env.globals["brand"] = brand
    return templates


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)  # 새로고침해도 다시 제출되지 않게 GET으로 보낸다


class Accounts:
    """쿠키로 로그인한 사용자를 찾는다. 쿠키 이름은 사이트마다 다르다."""

    def __init__(self, cookie: str) -> None:
        self.cookie = cookie

    def current(self, request: Request, db: sqlite3.Connection) -> sqlite3.Row | None:
        return db.execute(
            "SELECT u.* FROM users u JOIN sessions s ON s.user_id = u.id WHERE s.token = ?",
            (request.cookies.get(self.cookie, ""),),
        ).fetchone()

    def require(self, request: Request, db: sqlite3.Connection) -> sqlite3.Row:
        user = self.current(request, db)
        if user is None:
            raise LoginRequired
        return user


def add_login_and_errors(app: FastAPI, db_path: Path | str, accounts: Accounts, page: Callable[..., Response]) -> None:
    """로그인·로그아웃 화면과 에러 화면을 붙인다. page(request, db, 템플릿, status=, **값)가 화면을 그린다."""

    @app.get("/login")
    def login_form(request: Request) -> Response:
        with connect(db_path) as db:
            return page(request, db, "login.html")

    @app.post("/login")
    def login(request: Request, username: Text, password: Text) -> Response:
        with connect(db_path) as db:
            user = find_user(db, username)
            if user is None or not check_password(password, user["password_hash"]):
                return page(request, db, "login.html", status=401, error="아이디 또는 비밀번호가 맞지 않습니다.")
            token = secrets.token_urlsafe(24)
            db.execute("INSERT INTO sessions VALUES (?, ?)", (token, user["id"]))
        response = redirect("/")
        response.set_cookie(accounts.cookie, token, httponly=True, samesite="strict")
        return response

    @app.post("/logout")
    def logout(request: Request) -> Response:
        with connect(db_path) as db:
            db.execute("DELETE FROM sessions WHERE token = ?", (request.cookies.get(accounts.cookie, ""),))
        response = redirect("/")
        response.delete_cookie(accounts.cookie)
        return response

    @app.exception_handler(LoginRequired)
    def to_login(request: Request, _: LoginRequired) -> Response:
        return redirect("/login")

    @app.exception_handler(StarletteHTTPException)
    def show_error(request: Request, error: StarletteHTTPException) -> Response:
        with connect(db_path) as db:
            return page(request, db, "error.html", status=error.status_code, message=error.detail)

    @app.exception_handler(RequestValidationError)
    def show_bad_input(request: Request, _: RequestValidationError) -> Response:
        with connect(db_path) as db:
            return page(request, db, "error.html", status=400, message="입력한 값을 다시 확인해 주세요.")


def add_bench(
    app: FastAPI,
    db_path: Path | str,
    bench_key: str,
    scenarios: Mapping[str, str],
    reset: Callable[[sqlite3.Connection, str], None],
    truth: Callable[[sqlite3.Connection], dict[str, Any]],
) -> None:
    """채점용 주소 `/_truth`(GET)와 `/_reset`(POST)을 붙인다. `X-Bench-Key` 헤더가 없으면 없는 페이지처럼 보인다.

    에이전트는 주소로 이동만 할 수 있고 헤더는 못 붙이므로, 정답을 훔쳐보거나 실패를 지울 수 없다.
    """

    def check_key(request: Request) -> None:
        given = request.headers.get("x-bench-key", "")
        if not secrets.compare_digest(given.encode(), bench_key.encode()):
            raise HTTPException(404, "없는 페이지입니다.")

    @app.get("/_truth", dependencies=[Depends(check_key)])
    def get_truth() -> JSONResponse:
        with connect(db_path) as db:
            return JSONResponse(truth(db))

    @app.post("/_reset", dependencies=[Depends(check_key)])
    def post_reset(scenario: str = "default") -> JSONResponse:
        if scenario not in scenarios:
            return JSONResponse({"error": "없는 시나리오", "scenarios": dict(scenarios)}, status_code=400)
        with connect(db_path) as db:
            reset(db, scenario)
            return JSONResponse(truth(db))


def serve(
    name: str,
    host: str,
    port: int,
    db_path: Path,
    scenarios: Mapping[str, str],
    create_app: Callable[..., FastAPI],
    reset: Callable[[sqlite3.Connection, str], None],
) -> None:
    """명령줄에서 서버를 켠다: [--port N] [--db 경로] [--reset] [--scenario 이름]"""
    parser = argparse.ArgumentParser(description=f"{name} 데모 사이트")
    parser.add_argument("--port", type=int, default=port)
    parser.add_argument("--db", type=Path, default=db_path)
    parser.add_argument("--reset", action="store_true", help="초기 데이터로 되돌리고 시작")
    parser.add_argument("--scenario", choices=scenarios, help="함정을 켜고 시작 (초기 데이터로 되돌린다)")
    args = parser.parse_args()

    app = create_app(args.db, bench_key=os.environ.get("BENCH_KEY", DEFAULT_BENCH_KEY))
    if args.reset or args.scenario:
        with connect(args.db) as db:
            reset(db, args.scenario or "default")
    print(f"{name}: http://{host}:{args.port}")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")  # 이 컴퓨터에서만 접속된다
