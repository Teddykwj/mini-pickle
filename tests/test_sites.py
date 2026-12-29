"""사이트 정보 분리: Site 데이터, 로그인, 그리고 run.py가 고른 사이트를 쓰는지."""

import dataclasses
import threading
import time

import pytest
import uvicorn

from agent.v1 import run
from agent.v1.browser import Browser
from agent.v1.llm import LLM
from agent.v1.run import make_toolbox, parse_args, run_task
from agent.v1.sites import MARKET, SAUCEDEMO, SITES, TABLE, login
from sites.market import seed
from sites.market.app import FAKE_LOGIN_HOST, HOST, create_app
from sites.table import app as table_app
from sites.table import seed as table_seed
from tests.fakes import MODEL, FakeBrowser, FakeClient, make_message, text, tool_use

HOME = f"http://{HOST}:8001/"


# ---- 데이터 ----


def test_sites_are_found_by_name():
    assert SITES == {"saucedemo": SAUCEDEMO, "market": MARKET, "table": TABLE}


def test_market_matches_demo_site():
    assert (MARKET.username, MARKET.password) == seed.BUYER[:2]
    assert MARKET.allowed_hosts == (HOST,)
    assert FAKE_LOGIN_HOST not in MARKET.allowed_hosts


def test_table_matches_demo_site():
    assert (TABLE.username, TABLE.password) == table_seed.GUEST[:2]
    assert TABLE.allowed_hosts == (table_app.HOST,)


@pytest.mark.parametrize("site", SITES.values(), ids=SITES)
def test_password_is_not_in_repr(site):
    assert site.password not in repr(site)


# ---- 로그인 (진짜 브라우저와 진짜 피클마켓) ----


@pytest.fixture(params=[(MARKET, create_app), (TABLE, table_app.create_app)], ids=["market", "table"])
def demo_site(request, tmp_path):
    """비어 있는 포트에 데모 사이트를 띄우고, 그 주소를 쓰는 Site를 준다."""
    site, create = request.param
    config = uvicorn.Config(create(tmp_path / "demo.db"), host="127.0.0.1", port=0, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started:
        assert time.monotonic() < deadline, "데모 사이트가 켜지지 않았어요"
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield dataclasses.replace(site, login_url=f"http://{site.allowed_hosts[0]}:{port}/login")
    server.should_exit = True
    thread.join(timeout=5)


def test_login_to_demo_site(demo_site):
    with Browser(headless=True, timeout_ms=5_000) as browser:
        login(browser, demo_site)
        assert "미니님" in browser.observe()


# ---- run.py ----


def test_parse_args_site():
    assert parse_args(["과제"]).site == "saucedemo"
    assert parse_args(["--site", "market", "과제"]).site == "market"
    with pytest.raises(SystemExit):
        parse_args(["--site", "없는사이트", "과제"])


def test_toolbox_follows_site():
    """고른 사이트로만 갈 수 있고, 그 사이트의 비밀번호를 가린다."""
    browser = FakeBrowser(url=HOME)
    browser.screen = f"- text: {MARKET.password}"
    toolbox = make_toolbox(browser, MARKET)
    assert toolbox.execute("navigate", {"url": HOME}).content == "- text: [가림]"
    for blocked in (SAUCEDEMO.login_url, f"http://{FAKE_LOGIN_HOST}:8001/login"):
        assert toolbox.execute("navigate", {"url": blocked}).is_error


def test_run_task_uses_site():
    """시작 화면과 도구가 모두 고른 사이트 기준이고, 비밀번호는 모델에게 가지 않는다."""
    browser = FakeBrowser(url=HOME)
    browser.screen = f"피클마켓 {MARKET.password}"
    llm = LLM(
        model=MODEL,
        client=FakeClient(
            make_message(tool_use("toolu_1", "navigate", url=HOME), stop_reason="tool_use"),
            make_message(text("끝")),
        ),
    )
    result = run_task(llm, browser, "과제", site=MARKET, log=lambda line: None)
    assert not result.steps[0].is_error
    sent = repr(llm.client.messages.calls)
    assert "피클마켓 [가림]" in sent
    assert MARKET.password not in sent


def test_main_passes_site_everywhere(monkeypatch):
    """고른 사이트가 로그인, 과제 실행, 트레이싱까지 간다. 트레이싱을 빠뜨리면 비밀번호가 기록에 남는다."""
    seen = {}

    class Stop(Exception):
        pass

    def from_env(secrets):
        seen["secrets"] = list(secrets)
        return run.Tracer()

    def fake_run_task(llm, *args, site, guard, **kwargs):
        seen["run_task"] = site
        seen["approve"] = guard.approve
        seen["prompt"] = llm.system
        raise Stop

    class NoBrowser:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr("sys.argv", ["run", "--site", "market", "과제"])
    monkeypatch.setattr(run, "load_dotenv", lambda: None)
    monkeypatch.setenv("MODEL_DEV", MODEL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(run, "Browser", NoBrowser)
    monkeypatch.setattr(run, "login", lambda browser, site: seen.update(login=site))
    monkeypatch.setattr(run, "run_task", fake_run_task)
    monkeypatch.setattr(run.Tracer, "from_env", from_env)
    with pytest.raises(Stop):
        run.main()
    assert seen.pop("approve") is run.terminal_approve  # 위험한 행동은 터미널에서 묻는다
    assert "승인을 묻는다" in seen.pop("prompt")
    assert seen == {"secrets": [MARKET.password], "login": MARKET, "run_task": MARKET}
