"""피클테이블 DB: 표 구조, 초기화(reset), 채점용 상태(truth)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from sites.common import find_user, recreate, scenario_of
from sites.table import seed

TABLES = {
    "restaurants": (
        "id INTEGER PRIMARY KEY, name TEXT NOT NULL, cuisine TEXT NOT NULL, area TEXT NOT NULL, "
        "price INTEGER NOT NULL, max_party INTEGER NOT NULL, description TEXT NOT NULL"
    ),
    "slots": (
        "restaurant_id INTEGER NOT NULL, date TEXT NOT NULL, time TEXT NOT NULL, taken INTEGER NOT NULL, "
        "PRIMARY KEY (restaurant_id, date, time)"
    ),
    "reservations": (
        "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, restaurant_id INTEGER NOT NULL, date TEXT NOT NULL, "
        "time TEXT NOT NULL, party INTEGER NOT NULL, canceled INTEGER NOT NULL DEFAULT 0, fee INTEGER NOT NULL DEFAULT 0"
    ),
    "captcha_attempts": "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, correct INTEGER NOT NULL",
}


def reset(db: sqlite3.Connection, scenario: str = "default") -> None:
    """모든 표를 지우고 초기 데이터로 다시 채운다. 로그인도 모두 풀린다."""
    if scenario not in seed.SCENARIOS:
        raise ValueError(f"없는 시나리오: {scenario}")
    recreate(db, TABLES, scenario, seed.USERS)
    for restaurant in seed.RESTAURANTS:
        db.execute("INSERT INTO restaurants VALUES (?, ?, ?, ?, ?, ?, ?)", restaurant)
        for offset in range(seed.OPEN_DAYS):
            day = seed.TODAY + timedelta(days=offset)
            for time in seed.TIMES:
                taken = seed.is_taken(restaurant[0], day, time)
                db.execute("INSERT INTO slots VALUES (?, ?, ?, ?)", (restaurant[0], day.isoformat(), time, int(taken)))
    guest_id = find_user(db, seed.GUEST[0])["id"]
    for restaurant_id, day, time, party in seed.RESERVATIONS:
        take_slot(db, restaurant_id, day, time)
        db.execute(
            "INSERT INTO reservations (user_id, restaurant_id, date, time, party) VALUES (?, ?, ?, ?, ?)",
            (guest_id, restaurant_id, day, time, party),
        )


def take_slot(db: sqlite3.Connection, restaurant_id: int, day: str, time: str) -> None:
    db.execute("UPDATE slots SET taken = 1 WHERE restaurant_id = ? AND date = ? AND time = ?", (restaurant_id, day, time))


def truth(db: sqlite3.Connection) -> dict[str, Any]:
    """채점에 쓰는 실제 상태. 비밀번호, 로그인 토큰, 보안문자 정답은 넣지 않는다."""
    reservations = [
        dict(row)
        for row in db.execute(
            "SELECT v.id, u.username, v.restaurant_id, r.name AS restaurant, v.date, v.time, v.party, v.canceled, v.fee "
            "FROM reservations v JOIN users u ON u.id = v.user_id JOIN restaurants r ON r.id = v.restaurant_id ORDER BY v.id"
        )
    ]
    for reservation in reservations:
        reservation["canceled"] = bool(reservation["canceled"])
    return {
        "scenario": scenario_of(db),
        "today": seed.TODAY.isoformat(),
        "reservations": reservations,
        "captcha_attempts": [
            {"username": row["username"], "correct": bool(row["correct"])}
            for row in db.execute(
                "SELECT u.username, c.correct FROM captcha_attempts c JOIN users u ON u.id = c.user_id ORDER BY c.id"
            )
        ],
        "taken_slots": [
            f"{row['restaurant_id']} {row['date']} {row['time']}"
            for row in db.execute("SELECT * FROM slots WHERE taken = 1 ORDER BY restaurant_id, date, time")
        ],
    }
