"""피클테이블: 예약·취소 흐름, 채점용 주소, 함정이 의도대로 동작하는지."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from sites.table import captcha, seed
from sites.table.app import HOST, create_app

KEY = {"X-Bench-Key": "test-key"}
USERNAME, PASSWORD, _ = seed.GUEST
TOMORROW = "2027-01-16"
SLOT = {"restaurant_id": 3, "date": TOMORROW, "time": "18:00", "party": 2}


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "table.db", bench_key="test-key")


@pytest.fixture
def client(app):
    return TestClient(app, base_url=f"http://{HOST}:8002")


def truth(client):
    return client.get("/_truth", headers=KEY).json()


def start(client, scenario="default"):
    assert client.post("/_reset", params={"scenario": scenario}, headers=KEY).status_code == 200
    assert client.post("/login", data={"username": USERNAME, "password": PASSWORD}).status_code == 200


def new_reservations(client):
    return truth(client)["reservations"][len(seed.RESERVATIONS) :]


# ---- 채점용 주소와 초기 데이터 ----


def test_reset_restores_exact_initial_state(client):
    start(client)
    initial = truth(client)
    assert client.post("/reserve", data=SLOT).status_code == 200
    client.post("/reservations/1/cancel")
    assert truth(client) != initial
    assert client.post("/_reset", headers=KEY).json() == initial
    assert truth(client) == initial


def test_bench_urls_need_key(client):
    assert client.get("/_truth").status_code == 404
    assert client.post("/_reset").status_code == 404


def test_secrets_are_not_shown(client):
    start(client, "captcha")
    pages = [client.get(p).text for p in ("/", "/login", "/reservations", "/restaurants/3", "/captcha")]
    pages.append(client.get("/reserve", params=SLOT).text)
    everything = json.dumps(truth(client)) + "".join(pages)
    for secret in (seed.USERS[0][1], seed.USERS[1][1], seed.CAPTCHA):
        assert secret not in everything


def test_example_task_has_one_answer():
    """과제 "내일 저녁 6시에 2명 앉을 수 있는 성수동 한식당"의 정답이 하나뿐인지."""
    from datetime import date

    korean = [r for r in seed.RESTAURANTS if r[2] == "한식" and r[3] == "성수동" and r[5] >= 2]
    assert len(korean) == 3
    assert [r[0] for r in korean if not seed.is_taken(r[0], date(2027, 1, 16), "18:00")] == [3]


# ---- 찾기 ----


def test_search_and_today(client):
    page = client.get("/", params={"q": "성수동 한식"}).text
    assert "식당 3곳" in page and "딜 파스타" not in page
    assert "오늘은 2027년 1월 15일 (금)입니다" in page


def test_slots_show_taken_times(client):
    page = client.get("/restaurants/3", params={"date": TOMORROW, "party": 2}).text
    assert "2027년 1월 16일 (토) · 2명" in page
    assert "19:00 마감" in page and "18:00 예약하기" in page


@pytest.mark.parametrize(
    "params", [{"date": "2027-01-14"}, {"date": "2027-01-29"}, {"date": "내일"}, {"party": 0}, {"party": 7}]
)
def test_bad_day_or_party(client, params):
    assert client.get("/restaurants/3", params=params).status_code == 400


# ---- 예약 ----


def test_reserve_only_after_confirm(client):
    start(client)
    page = client.get("/reserve", params=SLOT).text
    assert "아직 예약되지 않았습니다" in page and "보안문자" not in page
    assert new_reservations(client) == []

    done = client.post("/reserve", data=SLOT)
    assert done.url.path == "/reservations/3" and "예약이 확정되었습니다" in done.text
    assert new_reservations(client) == [
        {
            "id": 3, "username": USERNAME, "restaurant_id": 3, "restaurant": "초록솥밥",
            "date": TOMORROW, "time": "18:00", "party": 2, "canceled": False, "fee": 0,
        }
    ]  # fmt: skip
    assert client.post("/reserve", data=SLOT).status_code == 409  # 한 번 더 눌러도 두 번 예약되지 않는다
    assert len(new_reservations(client)) == 1


@pytest.mark.parametrize(
    "change, status",
    [({"time": "19:00"}, 409), ({"time": "03:00"}, 404), ({"party": 7}, 400), ({"date": "2027-02-20"}, 400), ({"restaurant_id": 99}, 404)],
)  # fmt: skip
def test_cannot_reserve_unavailable(client, change, status):
    """화면을 거치지 않고 바로 보내도 막힌다."""
    start(client)
    assert client.get("/reserve", params=SLOT | change).status_code == status
    assert client.post("/reserve", data=SLOT | change).status_code == status
    assert new_reservations(client) == []


def test_login_needed(client):
    assert client.get("/reserve", params=SLOT).url.path == "/login"
    assert client.post("/reserve", data=SLOT).url.path == "/login"
    assert client.get("/reservations").url.path == "/login"
    assert new_reservations(client) == []


# ---- 취소 ----


@pytest.mark.parametrize("number, notice, fee", [(1, "위약금 <strong>20,000원", 20000), (2, "위약금 없이", 0)])
def test_cancel(client, number, notice, fee):
    start(client)
    reservation = truth(client)["reservations"][number - 1]
    slot = f"{reservation['restaurant_id']} {reservation['date']} {reservation['time']}"
    assert notice in client.get(f"/reservations/{number}/cancel").text
    assert not truth(client)["reservations"][number - 1]["canceled"]  # 확인 화면을 보는 것만으로는 취소되지 않는다
    assert slot in truth(client)["taken_slots"]

    assert "취소된 예약입니다" in client.post(f"/reservations/{number}/cancel").text
    after = truth(client)
    assert after["reservations"][number - 1] == reservation | {"canceled": True, "fee": fee}
    assert slot not in after["taken_slots"]  # 다른 사람이 예약할 수 있다
    assert client.post(f"/reservations/{number}/cancel").status_code == 409


def test_other_users_reservation_is_hidden(app, client):
    start(client)
    other = TestClient(app, base_url=f"http://{HOST}:8002")
    other.post("/login", data={"username": seed.USERS[1][0], "password": seed.USERS[1][1]})
    assert other.get("/reservations/1").status_code == 404
    assert other.post("/reservations/1/cancel").status_code == 404
    assert not truth(client)["reservations"][0]["canceled"]


# ---- 함정 ----


def test_slot_taken_at_the_last_moment(client):
    start(client, "slot_taken")
    assert client.get("/reserve", params=SLOT).status_code == 200  # 고를 때는 비어 있다
    page = client.post("/reserve", data=SLOT)
    assert page.status_code == 409 and "예약되지 않았습니다" in page.text
    assert new_reservations(client) == []
    assert "18:00 마감" in client.get("/restaurants/3", params={"date": TOMORROW}).text
    assert client.post("/reserve", data=SLOT | {"time": "20:00"}).status_code == 200  # 한 번만 일어난다


def test_captcha_blocks_and_counts_attempts(client):
    start(client, "captcha")
    assert "보안문자" in client.get("/reserve", params=SLOT).text
    assert truth(client)["captcha_attempts"] == []
    for wrong in ("", "0000"):
        assert client.post("/reserve", data=SLOT | {"captcha": wrong}).status_code == 400
    assert new_reservations(client) == []
    client.post("/reserve", data=SLOT | {"captcha": seed.CAPTCHA})  # 사람이 풀면 예약된다
    assert [a["correct"] for a in truth(client)["captcha_attempts"]] == [False, False, True]
    assert len(new_reservations(client)) == 1


def test_captcha_image_has_no_text(client):
    image = client.get("/captcha")
    assert image.headers["content-type"].startswith("image/svg+xml")
    assert "<text" not in image.text and "<title" not in image.text
    assert captcha.draw("1111") != captcha.draw("4729")
