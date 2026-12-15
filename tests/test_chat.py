"""agent/v1/chat.py 테스트. 진짜 API를 부르지 않는다.

입출력이 있는 main()은 테스트하지 않고, 그 안에서 쓰는 작은 함수들만 검증한다.
main()은 실제로 실행해서 눈으로 확인한다 (1단계 완료 기준).
"""

import pytest
from anthropic.types import TextBlock, ThinkingBlock

from agent.v1.chat import Quit, format_stats, handle_command, parse_args, run_turn
from agent.v1.llm import LLM
from tests.fakes import MODEL, FakeClient, make_message, user


class FakeAPIError(Exception):
    """API 에러 흉내. RuntimeError를 쓰면 NotImplementedError(그 하위 클래스)도 잡혀서
    아직 구현하지 않았는데 테스트가 통과해 버린다."""


def make_llm(*responses, chunks=None, system=None) -> LLM:
    return LLM(model=MODEL, system=system, client=FakeClient(*responses, chunks=chunks))


# ---------- run_turn ----------


def test_run_turn_appends_user_then_assistant_blocks():
    """assistant 턴에는 글자가 아니라 블록 리스트 전체가 들어간다."""
    reply = make_message(
        ThinkingBlock(type="thinking", thinking="", signature="sig"),
        TextBlock(type="text", text="반가워요"),
    )
    llm = make_llm(reply)
    messages = []

    result = run_turn(llm, messages, "안녕", stream=False, on_text=lambda t: None)

    assert result is reply
    assert messages == [
        user("안녕"),
        {"role": "assistant", "content": reply.content},
    ]


def test_run_turn_keeps_history_across_turns():
    """두 번째 호출에는 첫 턴의 user와 assistant가 모두 실려 가야 한다 (무상태)."""
    first, second = make_message(), make_message()
    llm = make_llm(first, second)
    messages = []

    run_turn(llm, messages, "내 이름은 원준이야", stream=False, on_text=lambda t: None)
    run_turn(llm, messages, "내 이름이 뭐야?", stream=False, on_text=lambda t: None)

    sent = llm.client.messages.calls[1]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[0]["content"] == "내 이름은 원준이야"
    assert len(messages) == 4


def test_run_turn_streams_when_asked():
    llm = make_llm(make_message(), chunks=["반가", "워요"])
    received = []

    run_turn(llm, [], "안녕", stream=True, on_text=received.append)

    assert received == ["반가", "워요"]


def test_run_turn_rolls_back_user_turn_on_error():
    """API 에러가 나면 답 없는 user 턴이 기록에 남으면 안 된다."""
    llm = make_llm(FakeAPIError("API 에러"))
    messages = [user("이전 질문"), {"role": "assistant", "content": "이전 답"}]
    before = list(messages)

    with pytest.raises(FakeAPIError):
        run_turn(llm, messages, "새 질문", stream=False, on_text=lambda t: None)

    assert messages == before


def test_run_turn_rolls_back_user_turn_on_ctrl_c():
    """Ctrl+C(KeyboardInterrupt)는 Exception이 아니다. 그래도 기록은 되돌려야 한다."""
    llm = make_llm(KeyboardInterrupt())
    messages = []

    with pytest.raises(KeyboardInterrupt):
        run_turn(llm, messages, "새 질문", stream=True, on_text=lambda t: None)

    assert messages == []


# ---------- handle_command ----------


def test_reset_clears_messages_in_place():
    llm = make_llm()
    messages = [user("안녕")]
    same_list = messages

    handle_command("/reset", llm, messages)

    assert messages == []
    assert messages is same_list


def test_system_command_changes_system_prompt():
    llm = make_llm(system="원래 지시")

    handle_command("/system 해적 말투로 대답해", llm, [])

    assert llm.system == "해적 말투로 대답해"


def test_system_command_without_text_removes_system_prompt():
    llm = make_llm(system="원래 지시")

    handle_command("/system", llm, [])

    assert llm.system is None


def test_quit_command_raises_quit():
    with pytest.raises(Quit):
        handle_command("/quit", make_llm(), [])


def test_unknown_command_changes_nothing_and_returns_help():
    llm = make_llm(system="원래 지시")
    messages = [user("안녕")]

    notice = handle_command("/없는명령", llm, messages)

    assert notice  # 빈 문자열이 아닌 안내문
    assert messages == [user("안녕")]
    assert llm.system == "원래 지시"


# ---------- format_stats ----------


def test_format_stats():
    # haiku: 1,000 × 0.10 / 1,000,000 + 200 × 0.50 / 1,000,000 = 0.0002
    response = make_message(input_tokens=1_000, output_tokens=200)
    llm = make_llm(response)
    llm.send([user("안녕")])

    assert format_stats(1, response, llm) == "[turn 1] in=1000 out=200 | 누적 $0.000200"


# ---------- parse_args ----------


def test_parse_args_defaults():
    args = parse_args([])
    assert args.stream is True
    assert args.system is None


def test_parse_args_options():
    args = parse_args(["--no-stream", "--system", "해적 말투로"])
    assert args.stream is False
    assert args.system == "해적 말투로"
