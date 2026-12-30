"""agent/v1/run.py 테스트. 진짜 API도 브라우저도 쓰지 않고, 부품이 제대로 조립되는지만 본다."""

import pytest

from agent.v1.llm import LLM
from agent.v1.loop import RunResult
from agent.v1.run import MAX_STEPS, format_summary, parse_args, run_task
from agent.v1.sites import SAUCEDEMO
from tests.fakes import MODEL, FakeBrowser, FakeClient, make_message, text, tool_use

START_URL, PASSWORD = SAUCEDEMO.login_url, SAUCEDEMO.password


def make_llm(*responses) -> LLM:
    return LLM(model=MODEL, client=FakeClient(*responses))


def test_parse_args_defaults():
    args = parse_args(["가장 싼 상품 담아 줘"])
    assert args.task == "가장 싼 상품 담아 줘"
    assert args.headless is False
    assert args.max_steps == MAX_STEPS


def test_parse_args_options():
    args = parse_args(["--headless", "--max-steps", "5", "과제"])
    assert (args.task, args.headless, args.max_steps) == ("과제", True, 5)


def test_parse_args_requires_task():
    with pytest.raises(SystemExit):
        parse_args([])


def test_run_task_connects_llm_tools_and_browser():
    browser = FakeBrowser(url=START_URL)
    llm = make_llm(
        make_message(tool_use("toolu_1", "click", ref="e5"), stop_reason="tool_use"),
        make_message(tool_use("toolu_2", "done", success=True, summary="담았어요"), stop_reason="tool_use"),
    )
    logs: list[str] = []
    result = run_task(llm, browser, "담아 줘", log=logs.append)

    assert result.stop == "done"
    assert result.report == {"success": True, "summary": "담았어요"}
    assert browser.calls == [("observe",), ("click_ref", "e5"), ("observe",)]  # 맨 앞은 시작 화면
    assert len(logs) == 3  # 단계 2개 + [final]
    first_call = llm.client.messages.calls[0]
    assert [t["name"] for t in first_call["tools"]] == ["navigate", "snapshot", "click", "type", "select", "handoff_to_user", "done"]


def test_run_task_limits_site_and_steps():
    browser = FakeBrowser(url=START_URL)
    blocked = make_message(tool_use("toolu_1", "navigate", url="https://evil.test/"), stop_reason="tool_use")
    result = run_task(make_llm(blocked, blocked), browser, "과제", max_steps=2, log=lambda line: None)
    assert result.stop == "max_steps"
    assert all(step.is_error for step in result.steps)
    assert browser.calls == [("observe",)]  # 시작 화면만 읽고, 막힌 주소로는 가지 않는다
    assert SAUCEDEMO.allowed_hosts == ("www.saucedemo.com",)


def test_first_message_has_task_and_current_screen():
    """모델이 지금 어느 화면인지 알고 시작한다. 몰라서 첫 주소로 이동했다가 포기한 적이 있다."""
    browser = FakeBrowser(url=START_URL)
    llm = make_llm(make_message(text("끝")))
    run_task(llm, browser, "담아 줘", log=lambda line: None)
    first = llm.client.messages.calls[0]["messages"][0]["content"]
    assert first.startswith("담아 줘")
    assert f"<screen>\n{browser.screen}\n</screen>" in first


def test_password_shown_on_page_never_reaches_model():
    """saucedemo는 로그인 화면에 비밀번호를 적어 둔다. 5/39회에서 실제로 모델에게 전달됐다."""
    browser = FakeBrowser(url=START_URL)
    browser.screen = f"URL: {START_URL}/\n\n- text: {PASSWORD}"
    llm = make_llm(
        make_message(tool_use("toolu_1", "navigate", url=START_URL), stop_reason="tool_use"),
        make_message(text("끝")),
    )
    logs: list[str] = []
    result = run_task(llm, browser, "과제", log=logs.append)
    assert "[가림]" in repr(llm.client.messages.calls)  # 화면이 정말로 전달됐는지
    assert PASSWORD not in repr(llm.client.messages.calls)
    assert PASSWORD not in repr(result) + repr(logs)


@pytest.mark.parametrize(
    "stop, report, label",
    [
        ("done", {"success": True, "summary": ""}, "[done 성공]"),
        ("done", {"success": False, "summary": ""}, "[done 실패]"),
        ("max_steps", None, "[max_steps]"),
    ],
)
def test_format_summary(stop, report, label):
    llm = make_llm(make_message(input_tokens=12_000, output_tokens=300))
    llm.send([{"role": "user", "content": "과제"}])
    messages = [{"role": "user", "content": "과제"}, {"role": "assistant", "content": []}]
    result = RunResult(final_text="", stop=stop, steps=[], messages=messages, report=report)
    assert format_summary(result, llm) == f"{label} 턴 1 | 단계 0 | in=12000 out=300 | $0.001350"
