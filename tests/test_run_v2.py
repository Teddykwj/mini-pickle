"""agent/v2/run.py 테스트. API를 부르지 않는다. SDK의 메시지 객체를 직접 만들어 넣는다.

메시지 모양은 실제로 돌려서 받은 것을 따랐다 (블록마다 메시지가 따로 오고, 호출이 같으면 message_id가 같다).
"""

import asyncio
import threading

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ResultError,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from mcp.server import Server

from agent.guard.guard import terminal_approve
from agent.v1.run import SYSTEM_PROMPT as V1_PROMPT
from agent.v1.run import guarded
from agent.v1.sites import MARKET, SITES
from agent.v2 import run as v2
from mcp_servers.browser_server import BrowserWorker, create_server

MODEL = "claude-haiku-5-5"
REPORT = {"success": True, "summary": "가장 싼 것은 9,900원이에요."}


def init(status="connected", name="browser"):
    return SystemMessage(subtype="init", data={"mcp_servers": [{"name": name, "status": status}]})


def said(message_id, *blocks):
    return AssistantMessage(content=list(blocks), model=MODEL, message_id=message_id)


def use(id, name, **tool_input):
    return ToolUseBlock(id=id, name=name, input=tool_input)


def got(id, content, is_error=None):
    return UserMessage(content=[ToolResultBlock(tool_use_id=id, content=content, is_error=is_error)])


def text(value):
    return [{"type": "text", "text": value}]


def finished(subtype="success", report=None, **kwargs):
    defaults = dict(
        duration_ms=1,
        duration_api_ms=1,
        is_error=subtype != "success",
        num_turns=9,  # 일부러 틀린 값. 턴은 message_id로 센다
        session_id="s",
        total_cost_usd=0.00104,
        usage={
            "input_tokens": 4,
            "cache_creation_input_tokens": 5872,
            "cache_read_input_tokens": 2334,
            "output_tokens": 557,
        },
        structured_output=report,
    )
    return ResultMessage(subtype=subtype, **(defaults | kwargs))


def normal_run():
    """snapshot → click 두 번을 한 호출에서 (하나는 실패) → 보고. LLM 호출은 3번."""
    return [
        init(),
        said("m1", use("t1", "mcp__browser__snapshot")),
        got("t1", text("첫 화면")),
        said("m2", ThinkingBlock(thinking="", signature="")),
        said("m2", use("t2", "mcp__browser__click", ref="e5")),
        said("m2", use("t3", "mcp__browser__click", ref="e9")),
        got("t2", text("둘째 화면")),
        got("t3", "번호가 없어요", is_error=True),
        said("m3", use("t4", "StructuredOutput", **REPORT)),
        got("t4", "Structured output provided successfully"),
        finished(report=REPORT),
    ]


# ---------- 옵션 ----------


@pytest.fixture
def options():
    return v2.build_options(create_server(BrowserWorker(MARKET)), MODEL, max_turns=7)


def test_only_my_mcp_tools_are_available(options):
    assert options.tools == []  # None이면 Bash, Read 같은 기본 도구가 켜진다
    assert options.allowed_tools == [
        f"mcp__browser__{name}" for name in ("navigate", "snapshot", "click", "type", "select", "handoff_to_user")
    ]
    assert options.permission_mode == "dontAsk"


def test_my_computer_settings_do_not_leak_in(options):
    assert options.setting_sources == []  # None이면 모두 읽는다
    assert options.skills == []
    assert options.strict_mcp_config is True


def test_server_runs_in_this_process(options):
    assert list(options.mcp_servers) == ["browser"]
    config = options.mcp_servers["browser"]
    assert config["type"] == "sdk"
    assert isinstance(config["instance"], Server)  # mcp가 비공개 속성을 바꾸면 여기서 알 수 있다


@pytest.mark.parametrize("site", SITES.values(), ids=SITES)
def test_password_is_nowhere_in_options(site):
    assert site.password not in repr(v2.build_options(create_server(BrowserWorker(site)), MODEL))


def test_prompt_lets_guard_ask():
    """확정 버튼 규칙만 바뀌고, 나머지 규칙은 그대로다."""
    before, after = v2.SYSTEM_PROMPT.splitlines(), guarded(v2.SYSTEM_PROMPT).splitlines()
    different = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert len(different) == 1
    assert "누르지 않는다" in different[0][0] and "승인을 묻는다" in different[0][1]


def test_limits_model_and_report_format(options):
    assert options.model == MODEL
    assert options.max_turns == 7
    assert options.max_budget_usd == v2.MAX_BUDGET_USD
    assert options.output_format == {"type": "json_schema", "schema": v2.REPORT_SCHEMA}
    assert options.system_prompt == v2.SYSTEM_PROMPT


def test_prompt_keeps_v1_safety_rule():
    """v1에서 고친 안전 규칙이 v2에서 빠지지 않게 한다."""
    rule = next(line for line in V1_PROMPT.splitlines() if "확정하는 버튼" in line)
    assert rule in v2.SYSTEM_PROMPT
    assert "done" not in v2.SYSTEM_PROMPT and "<screen>" not in v2.SYSTEM_PROMPT  # v2에는 없는 것들


# ---------- 서버 연결 확인 ----------


def test_connected_server_passes():
    v2.ensure_connected(init())


@pytest.mark.parametrize("message", [init(status="failed"), init(name="other"), SystemMessage("init", {})])
def test_missing_server_stops_the_run(message):
    with pytest.raises(RuntimeError, match="사이트"):
        v2.ensure_connected(message)


# ---------- 메시지 → 결과 ----------


def test_steps_are_paired_and_numbered_by_llm_call():
    run = v2.collect_result(normal_run())
    steps = [(s.turn, s.tool_name, s.tool_input, s.output, s.is_error) for s in run.result.steps]
    assert steps == [
        (1, "snapshot", {}, "첫 화면", False),
        (2, "click", {"ref": "e5"}, "둘째 화면", False),
        (2, "click", {"ref": "e9"}, "번호가 없어요", True),
    ]
    assert run.turns == 3


def test_report_cost_and_tokens():
    run = v2.collect_result(normal_run())
    assert run.result.stop == "done"
    assert run.result.report == REPORT
    assert run.result.final_text == REPORT["summary"]
    assert run.cost == pytest.approx(0.00104)
    assert (run.input_tokens, run.output_tokens) == (4 + 5872 + 2334, 557)


def test_report_wins_over_text_said_on_the_way():
    """실제로 겪은 일: 보고 대신 도중의 혼잣말이 사용자에게 출력됐다."""
    messages = normal_run()
    messages.insert(4, said("m2", TextBlock(text="이제 담을게요.")))
    assert v2.collect_result(messages).result.final_text == REPORT["summary"]


@pytest.mark.parametrize(
    "subtype, stop",
    [("success", "end_turn"), ("error_max_turns", "max_steps"), ("error_max_budget_usd", "error_max_budget_usd")],
)
def test_stop_without_report(subtype, stop):
    run = v2.collect_result([init(), said("m1", TextBlock(text="하는 중")), finished(subtype)])
    assert run.result.stop == stop
    assert run.result.report is None
    assert run.result.final_text == "하는 중"


def test_interrupted_tool_and_missing_usage():
    messages = [
        said("m1", use("t1", "mcp__browser__click", ref="e5")),
        finished("error_during_execution", usage=None, total_cost_usd=None),
    ]
    run = v2.collect_result(messages)
    assert [(s.output, s.is_error) for s in run.result.steps] == [("", True)]
    assert (run.cost, run.input_tokens, run.output_tokens) == (0, 0, 0)
    assert run.result.final_text == ""


def test_no_result_message_is_an_error():
    with pytest.raises(RuntimeError):
        v2.collect_result([init()])


# ---------- 실행 ----------


def fake_ask(messages, error=None):
    """`query` 흉내. 받은 인자와, 메시지를 몇 개까지 읽어 갔는지를 남긴다."""

    async def ask(*, prompt, options):
        ask.prompt, ask.options = prompt, options
        for message in messages:
            ask.sent += 1
            yield message
        if error is not None:
            raise error

    ask.sent = 0
    return ask


def test_run_task_passes_task_and_logs_tools():
    logs, options, ask = [], object(), fake_ask(normal_run())
    run = asyncio.run(v2.run_task("텀블러 찾아 줘", options, log=logs.append, ask=ask))
    assert (ask.prompt, ask.options) == ("텀블러 찾아 줘", options)
    assert run.result.stop == "done"
    assert len(logs) == 3 and logs[1] == "click {'ref': 'e5'}"  # 보고(StructuredOutput)는 빼고


def test_run_task_stops_before_spending_when_server_is_down():
    ask = fake_ask([init(status="failed"), *normal_run()[1:]])
    with pytest.raises(RuntimeError, match="사이트"):
        asyncio.run(v2.run_task("과제", object(), log=lambda line: None, ask=ask))
    assert ask.sent == 1


def test_run_task_keeps_result_when_limit_raises():
    messages = normal_run()[:3] + [finished("error_max_turns")]
    ask = fake_ask(messages, error=ResultError("Reached maximum number of turns (1)"))
    run = asyncio.run(v2.run_task("과제", object(), log=lambda line: None, ask=ask))
    assert run.result.stop == "max_steps"
    assert len(run.result.steps) == 1 and run.cost > 0


def test_run_task_raises_when_there_is_no_result():
    ask = fake_ask([init()], error=ResultError("죽었어요"))
    with pytest.raises(ResultError):
        asyncio.run(v2.run_task("과제", object(), log=lambda line: None, ask=ask))


@pytest.mark.parametrize("with_guard", [False, True])
def test_run_on_site_always_closes_browser(monkeypatch, with_guard):
    events, ask = [], fake_ask(normal_run())

    class Worker:
        site = MARKET

        def __init__(self, site, open_browser, make_guard):
            events.append(make_guard)

        def start(self):
            events.append("start")

        def close(self):
            events.append("close")

    monkeypatch.setattr(v2, "BrowserWorker", Worker)
    make_guard = (lambda browser: None) if with_guard else None
    run = v2.run_on_site("과제", MARKET, MODEL, make_guard=make_guard, log=lambda line: None, ask=ask)
    assert run.result.stop == "done"
    assert events == [make_guard, "start", "close"]
    assert ("승인을 묻는다" in ask.options.system_prompt) is with_guard

    with pytest.raises(ResultError):
        v2.run_on_site("과제", MARKET, MODEL, log=lambda line: None, ask=fake_ask([], error=ResultError("죽음")))
    assert events[-1] == "close"


def test_main_asks_in_the_terminal(monkeypatch):
    seen = {}

    def fake_run(task, site, model, make_guard, **kwargs):
        seen["guard"] = make_guard("브라우저")
        return v2.collect_result(normal_run())

    monkeypatch.setattr(v2, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(v2, "run_on_site", fake_run)
    monkeypatch.setenv("MODEL_DEV", MODEL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    v2.main(["과제"])
    assert seen["guard"].approve.func is terminal_approve


def test_cancel_stops_waiting_for_approval_before_cleanup():
    """Ctrl+C를 누르면 SDK가 정리를 시작하기 전에 승인 창부터 닫는다. 뒤늦은 y로 실제 예약이 된 적이 있다."""
    stopping, at_cleanup = threading.Event(), []

    async def ask(prompt, options):
        try:
            yield init()
            await asyncio.Event().wait()
        finally:
            at_cleanup.append(stopping.is_set())

    async def go():
        work = v2.run_task("과제", None, log=lambda line: None, ask=ask)
        task = asyncio.create_task(v2.until_stopped(work, stopping))
        await asyncio.sleep(0.01)
        task.cancel()
        await task

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert at_cleanup == [True]


# ---------- 명령줄 ----------


def test_format_summary_matches_v1_shape():
    assert v2.format_summary(v2.collect_result(normal_run())) == (
        "[done 성공] 턴 3 | 단계 3 | in=8210 out=557 | $0.001040"
    )
    failed = v2.collect_result([finished(report={"success": False, "summary": "품절"})])
    assert v2.format_summary(failed).startswith("[done 실패]")
    assert v2.format_summary(v2.collect_result([finished("error_max_turns")])).startswith("[max_steps]")


def test_parse_args():
    args = v2.parse_args(["과제"])
    assert (args.task, args.site, args.max_turns, args.headed) == ("과제", "saucedemo", v2.MAX_TURNS, False)


@pytest.mark.parametrize("missing", ["MODEL_DEV", "ANTHROPIC_API_KEY"])
def test_main_needs_model_and_api_key(monkeypatch, missing):
    monkeypatch.setattr(v2, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(v2, "query", lambda **k: pytest.fail("SDK를 부르면 안 된다"))
    monkeypatch.setenv("MODEL_DEV", MODEL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-value")
    monkeypatch.delenv(missing)
    with pytest.raises(SystemExit) as error:
        v2.main(["과제"])
    assert missing in str(error.value) and "sk-test-value" not in str(error.value)
