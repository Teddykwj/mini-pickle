"""MCP 브라우저 서버: v1 브라우저 도구를 MCP로 노출한다 (6단계).

Claude Code나 v2 에이전트(Agent SDK)가 이 서버를 따로 실행해서 표준 입출력(stdio)으로 도구를 부른다.

    uv run python -m mcp_servers.browser_server --site market

설계 결정 (D-014)
- mcp 2.x의 `MCPServer`를 쓴다 (1.x의 `FastMCP`가 이름을 바꾼 것).
- 도구는 6개: navigate, snapshot, click, type, select, handoff_to_user. v1의 done은 빠진다.
  done은 브라우저 동작이 아니라 "에이전트가 끝낸다"는 신호라서 에이전트 쪽(v2)에 둔다.
- 로그인은 서버가 시작할 때 `--site`로 한다. 비밀번호는 서버 프로세스 안에만 있고,
  모델은 로그인 도구도 비밀번호도 보지 못한다. 8단계 금고가 이 자리를 대신한다.
- 도구의 실제 동작은 v1의 `Toolbox.execute`에 맡긴다. 허용 사이트 확인, 비밀번호 가림,
  친절한 에러 안내를 v1과 똑같이 얻는다. 설명서(description)도 v1의 것을 그대로 쓴다.
- 동기 Playwright는 브라우저를 만든 스레드에서만 쓸 수 있다. MCPServer는 도구를 여러 스레드에서
  실행할 수 있고 Claude Code는 도구를 동시에 부르기도 하므로, 브라우저 일은 **전용 스레드 하나**에서만 한다.

조심할 것
- stdio 방식에서는 표준 출력(stdout)이 곧 MCP 메시지 통로다. `print`를 쓰면 메시지가 깨진다.
  로그는 표준 에러(stderr)로만 남긴다.
"""

# `from __future__ import annotations`는 쓰지 않는다. 도구 입력칸의 Annotated 설명을 MCPServer가
# 함수를 등록할 때 계산하는데, 글자로 미뤄 두면 create_server 안의 describe를 찾지 못한다.

import argparse
import asyncio
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Annotated, Any

from claude_agent_sdk import McpSdkServerConfig
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from agent.guard.guard import Guard
from agent.v1.browser import Browser
from agent.v1.browser_tools import browser_tools
from agent.v1.run import make_toolbox
from agent.v1.sites import SITES, Site, login
from agent.v1.tools import Toolbox, ToolOutput

# stdio 서버에서 handoff_to_user는 늘 "넘길 수 없다"고 답한다 (Guard에 handoff를 주지 않는다)
MCP_TOOLS = ("navigate", "snapshot", "click", "type", "select", "handoff_to_user")

SNAPSHOT_DESCRIPTION = (
    "지금 화면을 읽는다. 처음 시작할 때와 번호가 맞지 않는다는 에러가 났을 때 쓴다. "
    "navigate, click, type, select는 새 화면을 돌려주므로, 그 뒤에 또 부를 필요가 없다."
)


class BrowserWorker:
    """브라우저 하나와 그 브라우저만 다루는 전용 스레드.

    브라우저를 여는 일, 로그인, 도구 실행, 닫는 일이 **모두 같은 스레드**에서 일어난다.
    `concurrent.futures.ThreadPoolExecutor(max_workers=1)`이면 일을 맡긴 순서대로 한 번에 하나씩 처리한다.

    사용 예
        worker = BrowserWorker(SITES["market"])
        worker.start()                                          # 브라우저 열기 + 로그인
        output = worker.execute("click", {"ref": "e5"}).result()  # ToolOutput
        worker.close()
    """

    def __init__(
        self,
        site: Site,
        open_browser: Callable[[], AbstractContextManager[Browser]] = lambda: Browser(headless=True),
        log_in: Callable[[Browser, Site], None] = login,
        make_guard: Callable[[Browser], Guard] | None = None,
    ) -> None:
        """아직 아무것도 열지 않는다. 테스트에서는 open_browser와 log_in에 가짜를 넣는다.

        Args:
            site: 로그인할 사이트. 허용 도메인과 가릴 비밀번호도 여기서 나온다.
            open_browser: `with` 문에 쓸 브라우저를 만든다. 기본은 화면 없는 Chromium.
            log_in: v1의 `login(browser, site)`.
            make_guard: 열린 브라우저로 Guard를 만든다. 승인 함수는 브라우저 스레드에서 불린다 (이벤트 루프는 멈추지
                않는다). None이면 확인하지 않는다 (실험과 테스트용).
        """
        self.site = site
        self._open_browser = open_browser
        self._log_in = log_in
        self._make_guard = make_guard
        self._pool: ThreadPoolExecutor | None = None
        self._browser_cm: AbstractContextManager[Browser] | None = None
        self._toolbox: Toolbox | None = None

    def start(self) -> None:
        """전용 스레드를 만들고, 그 스레드에서 브라우저 열기 → 로그인 → 도구 묶음 만들기를 한다.

        - 도구 묶음은 v1의 `make_toolbox(browser, site)`를 쓴다 (허용 도메인, 비밀번호 가림 포함).
        - 끝날 때까지 기다린다. 로그인이 실패하면 예외를 그대로 낸다 (서버가 로그인 안 된 채로 뜨지 않게).
        - 브라우저는 `open_browser()`가 돌려준 컨텍스트 매니저의 `__enter__`로 열고, close에서 `__exit__`로 닫는다.
        """
        if self._pool is not None:
            raise RuntimeError("이미 시작했어요.")
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="browser")

        def open_and_log_in() -> None:
            self._browser_cm = self._open_browser()
            browser = self._browser_cm.__enter__()
            self._log_in(browser, self.site)
            guard = None if self._make_guard is None else self._make_guard(browser)
            self._toolbox = make_toolbox(browser, self.site, guard)

        try:
            self._pool.submit(open_and_log_in).result()
        except BaseException:
            self.close()  # 반쯤 열린 브라우저와 스레드를 남기지 않는다
            raise

    def execute(self, name: str, arguments: dict[str, Any]) -> Future[ToolOutput]:
        """도구 하나를 전용 스레드에 맡기고 바로 Future를 돌려준다 (기다리지 않는다).

        - 실행은 `Toolbox.execute(name, arguments)`. 도구 실패는 예외가 아니라 `ToolOutput(is_error=True)`다.
        - start 전이거나 close 뒤면 RuntimeError.
        """
        toolbox = self._toolbox
        if self._pool is None or toolbox is None:
            raise RuntimeError("브라우저가 열려 있지 않아요. start 전이거나 close 뒤예요.")
        return self._pool.submit(toolbox.execute, name, arguments)

    def close(self) -> None:
        """전용 스레드에서 브라우저를 닫고 스레드를 끝낸다. start 전이나 두 번째 호출이면 아무것도 안 한다."""
        pool, self._pool = self._pool, None
        if pool is None:
            return
        self._toolbox = None

        def close_browser() -> None:
            browser_cm, self._browser_cm = self._browser_cm, None
            if browser_cm is not None:
                browser_cm.__exit__(None, None, None)

        try:
            pool.submit(close_browser).result()
        finally:
            pool.shutdown()


async def call_tool(worker: BrowserWorker, name: str, arguments: dict[str, Any]) -> str:
    """MCP 도구의 몸통이 부르는 공통 함수. 결과 화면을 돌려주거나, 실패면 ToolError를 낸다.

    - `worker.execute`가 돌려준 Future를 `asyncio.wrap_future`로 기다린다.
      그동안 서버의 이벤트 루프는 다른 요청을 받을 수 있다 (`.result()`로 기다리면 루프가 멈춘다).
    - `ToolOutput.is_error`면 `ToolError(content)`를 낸다. MCPServer는 ToolError의 글은 그대로 클라이언트에
      보내고, 다른 예외의 글은 감춘다. 그래서 모델이 v1과 같은 친절한 안내를 받으려면 ToolError여야 한다.
    """
    output = await asyncio.wrap_future(worker.execute(name, arguments))
    if output.is_error:
        raise ToolError(output.content)
    return output.content


def create_server(worker: BrowserWorker) -> MCPServer:
    """worker를 쓰는 MCP 서버를 만들고 도구 6개를 등록한다. 브라우저는 열지 않는다.

    - 입력 스키마는 함수의 타입 힌트에서 만들어진다. 입력칸 설명은 `Annotated[str, Field(description=...)]`.
    - 설명서는 v1에서 가져온다. snapshot만 MCP용으로 바꾼다 (Claude Code에는 "시작 화면"이 주어지지 않는다).
    - `structured_output=False`: 결과 화면을 글(content)로만 보낸다. 켜면 같은 화면이 JSON으로 한 번 더 가서
      토큰이 두 배가 될 수 있다.
    - snapshot만 `read_only_hint=True`. 클라이언트(Claude Code 등)가 승인 없이 불러도 되는지 판단하는 데 쓴다.
    """
    # v1의 도구 정의에서 설명서만 꺼낸다. 함수는 부르지 않으므로 브라우저 자리는 비워 둔다.
    v1 = {tool.name: tool for tool in browser_tools(None, worker.site.allowed_hosts)}  # type: ignore[arg-type]

    def describe(tool: str, field: str) -> str:
        return v1[tool].input_schema["properties"][field]["description"]

    server = MCPServer(
        name="mini-pickle-browser",
        instructions=f"{worker.site.name} 사이트에 로그인된 브라우저 하나를 다루는 도구. 화면은 접근성 스냅샷으로 보인다.",
    )

    @server.tool(name="navigate", description=v1["navigate"].description, structured_output=False)
    async def navigate(url: Annotated[str, Field(description=describe("navigate", "url"))]) -> str:
        return await call_tool(worker, "navigate", {"url": url})

    @server.tool(
        name="snapshot",
        description=SNAPSHOT_DESCRIPTION,
        structured_output=False,
        annotations=ToolAnnotations(read_only_hint=True),
    )
    async def snapshot() -> str:
        return await call_tool(worker, "snapshot", {})

    @server.tool(name="click", description=v1["click"].description, structured_output=False)
    async def click(ref: Annotated[str, Field(description=describe("click", "ref"))]) -> str:
        return await call_tool(worker, "click", {"ref": ref})

    @server.tool(name="type", description=v1["type"].description, structured_output=False)
    async def type_text(
        ref: Annotated[str, Field(description=describe("type", "ref"))],
        text: Annotated[str, Field(description=describe("type", "text"))],
    ) -> str:
        return await call_tool(worker, "type", {"ref": ref, "text": text})

    @server.tool(name="select", description=v1["select"].description, structured_output=False)
    async def select(
        ref: Annotated[str, Field(description=describe("select", "ref"))],
        option: Annotated[str, Field(description=describe("select", "option"))],
    ) -> str:
        return await call_tool(worker, "select", {"ref": ref, "option": option})

    @server.tool(name="handoff_to_user", description=v1["handoff_to_user"].description, structured_output=False)
    async def handoff_to_user(
        reason: Annotated[str, Field(description=describe("handoff_to_user", "reason"))],
    ) -> str:
        return await call_tool(worker, "handoff_to_user", {"reason": reason})

    return server


def sdk_config(server: MCPServer) -> McpSdkServerConfig:
    """이 서버를 Agent SDK와 **같은 프로세스**에서 돌리는 설정 (D-017).

    승인 함수를 바로 넘기려면 같은 프로세스여야 한다. SDK는 저수준 `Server`를 받는데 MCPServer가 공개해 주지 않아서
    비공개 속성을 꺼낸다. mcp 버전을 올려 이름이 바뀌면 여기만 고친다 (테스트가 알려 준다).
    """
    return {"type": "sdk", "name": server.name, "instance": server._lowlevel_server}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """`--site`(기본 market), `--headed`(브라우저 창을 띄워서 지켜보기), `--allow-input`(입력을 미리 허락).

    stdio 서버는 사용자에게 승인을 물을 방법이 없다. 그래서 확정(L3)은 늘 거부하고, 입력(L2)은
    `--allow-input`을 줬을 때만 허락한다.
    """
    parser = argparse.ArgumentParser(description="mini-pickle 브라우저 MCP 서버 (stdio)")
    parser.add_argument("--site", choices=SITES, default="market", help="로그인할 사이트")
    parser.add_argument("--headed", action="store_true", help="브라우저 창을 띄운다")
    parser.add_argument("--allow-input", action="store_true", help="글자 입력과 장바구니 담기를 미리 허락한다")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """인자 읽기 → worker 시작(로그인) → stdio로 서버 실행 → 끝나면(클라이언트가 끊으면) worker 닫기.

    - 서버는 `create_server(worker).run("stdio")`로 띄운다. 클라이언트가 연결을 끊을 때까지 돌아간다.
    - 어떤 이유로 끝나든 브라우저는 닫혀야 한다.
    - stdout에 아무것도 출력하지 않는다 (모듈 설명의 "조심할 것").
    """
    args = parse_args(argv)
    worker = BrowserWorker(
        SITES[args.site],
        open_browser=lambda: Browser(headless=not args.headed),
        make_guard=lambda browser: Guard(browser, approve=None, allow_input=args.allow_input),
    )
    worker.start()
    try:
        create_server(worker).run("stdio")
    finally:
        worker.close()


if __name__ == "__main__":
    main()
