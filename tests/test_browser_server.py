"""mcp_servers/browser_server.py 테스트.

진짜 브라우저 대신 FakeBrowser를, stdio 대신 메모리 연결(`mcp.client.Client(server)`)을 쓴다.
클라이언트 쪽에서 보이는 것(도구 목록, 결과 글, is_error)과 브라우저가 어느 스레드에서 불렸는지를 본다.
"""

import asyncio
import threading
import time
from contextlib import contextmanager

import pytest
from mcp.client import Client

from agent.v1.browser import BrowserError
from agent.v1.redact import MASK
from agent.v1.sites import Site
from mcp_servers import browser_server
from mcp_servers.browser_server import MCP_TOOLS, BrowserWorker, create_server, parse_args
from tests.fakes import FakeBrowser

SITE = Site(
    name="shop",
    login_url="https://shop.test/login",
    allowed_hosts=("shop.test",),
    username="mini",
    password="secret-pw-123",
    username_selector="#user",
    password_selector="#pw",
    submit_selector="#go",
    ready_selector="#ready",
)


class ThreadRecordingBrowser(FakeBrowser):
    """동작마다 어느 스레드에서 불렸는지도 남긴다. observe를 조금 느리게 해서 호출이 겹치게 한다."""

    def __init__(self, url: str):
        super().__init__(url)
        self.threads: set[int] = set()

    def _act(self, *call) -> None:
        self.threads.add(threading.get_ident())
        super()._act(*call)

    def observe(self) -> str:
        time.sleep(0.01)
        return super().observe()


@pytest.fixture
def browser():
    return ThreadRecordingBrowser(url="https://shop.test/")


@pytest.fixture
def events():
    """("open" | "login" | "close", 스레드 id)를 순서대로."""
    return []


@pytest.fixture
def worker(browser, events):
    @contextmanager
    def open_browser():
        events.append(("open", threading.get_ident()))
        try:
            yield browser
        finally:
            events.append(("close", threading.get_ident()))

    def log_in(opened, site):
        assert opened is browser and site is SITE
        events.append(("login", threading.get_ident()))

    worker = BrowserWorker(SITE, open_browser=open_browser, log_in=log_in)
    yield worker
    worker.close()


@pytest.fixture
def started(worker):
    worker.start()
    return worker


def call(worker, name, arguments):
    """서버를 만들고 메모리로 연결해서 도구 하나를 부른다. (결과 글, is_error, structured_content)"""

    async def go():
        async with Client(create_server(worker)) as client:
            result = await client.call_tool(name, arguments)
        return result.content[0].text, result.is_error, result.structured_content

    return asyncio.run(go())


# ---------- 도구 목록 ----------


def test_tools_are_v1_tools_without_done(worker):
    async def go():
        async with Client(create_server(worker)) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(go())}
    assert tuple(tools) == MCP_TOOLS
    assert MCP_TOOLS == ("navigate", "snapshot", "click", "type", "select", "handoff_to_user")  # done은 에이전트 쪽에 둔다
    assert "shop.test" in tools["navigate"].description  # v1 설명서 그대로, 허용 사이트 포함
    assert "시작 화면은 과제와 함께" not in tools["snapshot"].description  # MCP용 설명
    assert set(tools["type"].input_schema["required"]) == {"ref", "text"}
    assert tools["select"].input_schema["properties"]["option"]["description"]
    assert tools["snapshot"].annotations.read_only_hint is True
    assert not (tools["click"].annotations and tools["click"].annotations.read_only_hint)


# ---------- 시작과 끝 ----------


def test_start_opens_and_logs_in_on_one_worker_thread(started, events):
    assert [kind for kind, _ in events] == ["open", "login"]
    threads = {thread for _, thread in events}
    assert len(threads) == 1 and threading.get_ident() not in threads


def test_login_failure_stops_start(browser, events):
    def broken_login(opened, site):
        raise BrowserError("로그인 화면이 안 떠요")

    worker = BrowserWorker(SITE, open_browser=lambda: _nullcontext(browser), log_in=broken_login)
    try:
        with pytest.raises(BrowserError, match="로그인 화면"):
            worker.start()
    finally:
        worker.close()


def test_close_closes_browser_on_same_thread_and_twice_is_safe(started, events):
    started.close()
    started.close()
    assert [kind for kind, _ in events] == ["open", "login", "close"]
    assert events[-1][1] == events[0][1]


def test_execute_needs_start(worker):
    with pytest.raises(RuntimeError):
        worker.execute("snapshot", {})


def test_execute_after_close_fails(started):
    started.close()
    with pytest.raises(RuntimeError):
        started.execute("snapshot", {})


# ---------- 도구 실행 ----------


def test_click_returns_new_screen_as_text_only(started, browser):
    text, is_error, structured = call(started, "click", {"ref": "e5"})
    assert not is_error
    assert text == browser.screen
    assert structured is None  # 같은 화면을 JSON으로 한 번 더 보내지 않는다
    assert browser.calls == [("click_ref", "e5"), ("observe",)]


def test_browser_error_text_reaches_client(started, browser):
    browser.error = BrowserError("가려져 있어요")
    text, is_error, _ = call(started, "click", {"ref": "e5"})
    assert is_error
    assert "가려져 있어요" in text


def test_blocked_site_never_reaches_browser(started, browser):
    text, is_error, _ = call(started, "navigate", {"url": "https://evil.test/"})
    assert is_error
    assert "shop.test" in text
    assert browser.calls == []


def test_password_on_screen_is_masked(started, browser):
    browser.screen = f"URL: https://shop.test/\n\n- text: 비밀번호는 {SITE.password}"
    text, is_error, _ = call(started, "snapshot", {})
    assert not is_error
    assert SITE.password not in text
    assert MASK in text


def test_concurrent_calls_all_run_on_the_browser_thread(started, browser, events):
    """Claude Code는 도구를 동시에 부르기도 한다. 그래도 브라우저는 로그인한 그 스레드에서만 쓰인다."""

    async def go():
        async with Client(create_server(started)) as client:
            calls = [client.call_tool("click", {"ref": f"e{i}"}) for i in range(6)]
            return await asyncio.gather(*calls)

    results = asyncio.run(go())
    assert not any(result.is_error for result in results)
    login_thread = events[1][1]
    assert browser.threads == {login_thread}
    assert sum(call[0] == "click_ref" for call in browser.calls) == 6


def test_guard_runs_on_the_browser_thread_and_blocks(browser):
    """승인을 묻는 동안 이벤트 루프가 멈추지 않으려면 Guard도 브라우저 스레드에서 불려야 한다."""
    threads = []

    class NoGuard:
        hand_off = None

        def __init__(self, opened):
            assert opened is browser

        def check(self, name, arguments):
            threads.append(threading.get_ident())
            return "막았어요" if name == "click" else None

    worker = BrowserWorker(
        SITE, open_browser=lambda: _nullcontext(browser), log_in=lambda opened, site: None, make_guard=NoGuard
    )
    worker.start()
    try:
        text, is_error, _ = call(worker, "click", {"ref": "e5"})
        assert is_error and "막았어요" in text and browser.calls == []
        assert not call(worker, "snapshot", {})[1]
        assert browser.threads == set(threads) and threading.get_ident() not in threads
    finally:
        worker.close()


@pytest.mark.parametrize("extra, allowed", [([], False), (["--allow-input"], True)])
def test_stdio_server_never_confirms(monkeypatch, extra, allowed):
    """stdio 서버는 물어볼 사람이 없다. 입력은 미리 허락할 수 있지만 확정은 늘 거부한다."""
    made = {}

    class Worker:
        def __init__(self, site, open_browser, make_guard):
            made["guard"] = make_guard("브라우저")

        start = close = lambda self: None

    class Server:
        def run(self, transport):
            assert transport == "stdio"

    monkeypatch.setattr(browser_server, "BrowserWorker", Worker)
    monkeypatch.setattr(browser_server, "create_server", lambda worker: Server())
    browser_server.main(["--site", "market", *extra])
    assert made["guard"]._handoff is None
    assert made["guard"].approve is None and made["guard"]._input_allowed is allowed


# ---------- 실행 인자 ----------


def test_parse_args_defaults():
    args = parse_args([])
    assert args.site == "market" and args.headed is False
    assert parse_args(["--site", "table", "--headed"]).site == "table"


@contextmanager
def _nullcontext(value):
    yield value
