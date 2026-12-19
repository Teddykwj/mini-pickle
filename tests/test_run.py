"""agent/v1/run.py 테스트. 진짜 API도 브라우저도 쓰지 않고, 부품이 제대로 조립되는지만 본다."""

import pytest

from agent.v1.llm import LLM
from agent.v1.loop import RunResult
from agent.v1.run import ALLOWED_HOSTS, MAX_STEPS, PASSWORD, START_URL, format_summary, parse_args, run_task
from tests.fakes import MODEL, FakeBrowser, FakeClient, make_message, text, tool_use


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
    assert browser.calls == [("click_ref", "e5"), ("observe",)]
    assert len(logs) == 3  # 단계 2개 + [final]
    first_call = llm.client.messages.calls[0]
    assert [t["name"] for t in first_call["tools"]] == ["navigate", "snapshot", "click", "type", "done"]


def test_run_task_limits_site_and_steps():
    browser = FakeBrowser(url=START_URL)
    blocked = make_message(tool_use("toolu_1", "navigate", url="https://evil.test/"), stop_reason="tool_use")
    result = run_task(make_llm(blocked, blocked), browser, "과제", max_steps=2, log=lambda line: None)
    assert result.stop == "max_steps"
    assert all(step.is_error for step in result.steps)
    assert browser.calls == []
    assert ALLOWED_HOSTS == ("www.saucedemo.com",)


def test_password_never_reaches_model():
    """run_task가 모델에게 보내는 것 어디에도 비밀번호가 없다."""
    llm = make_llm(make_message(text("끝")))
    run_task(llm, FakeBrowser(url=START_URL), "과제", log=lambda line: None)
    assert PASSWORD not in repr(llm.client.messages.calls)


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
