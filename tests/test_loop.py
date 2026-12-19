"""agent/v1/loop.py 테스트. 진짜 API를 부르지 않는다.

가짜 클라이언트에 "모델이 이렇게 응답했다"를 순서대로 넣어 두고,
루프가 기록을 올바른 순서와 모양으로 쌓는지 확인한다.
"""

from agent.v1.llm import LLM
from agent.v1.loop import RunResult, Step, execute_tool_uses, format_step, run_agent
from agent.v1.tools import Tool, Toolbox
from tests.fakes import MODEL, FakeClient, make_message, text, tool_use


def make_toolbox() -> Toolbox:
    def calculator(expression):
        return eval(expression, {"__builtins__": {}})  # 테스트용. 실제 도구에선 eval을 쓰지 않는다

    def broken(city):
        raise ConnectionError("날씨 서버 다운")

    schema = lambda key: {"type": "object", "properties": {key: {"type": "string"}}, "required": [key]}
    return Toolbox([
        Tool("get_weather", "기온을 알려 준다.", schema("city"), lambda city: "3°C"),
        Tool("calculator", "수식을 계산한다.", schema("expression"), calculator),
        Tool("broken_weather", "항상 실패한다.", schema("city"), broken),
    ])


def make_llm(*responses) -> LLM:
    return LLM(model=MODEL, client=FakeClient(*responses))


def run(llm, task="과제", **kwargs) -> tuple[RunResult, list[str]]:
    logs: list[str] = []
    result = run_agent(llm, make_toolbox(), task, log=logs.append, **kwargs)
    return result, logs


# ---------- execute_tool_uses ----------


def test_execute_tool_uses_skips_non_tool_blocks_and_matches_ids():
    response = make_message(
        text("확인해 볼게요."),
        tool_use("toolu_1", "get_weather", city="서울"),
        stop_reason="tool_use",
    )

    results, steps = execute_tool_uses(response, make_toolbox(), turn=1)

    assert results == [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "3°C"}]
    assert steps == [Step(1, "toolu_1", "get_weather", {"city": "서울"}, "3°C", False)]


def test_execute_tool_uses_marks_errors():
    response = make_message(tool_use("toolu_9", "broken_weather", city="서울"), stop_reason="tool_use")

    results, steps = execute_tool_uses(response, make_toolbox(), turn=2)

    assert results[0]["is_error"] is True
    assert results[0]["tool_use_id"] == "toolu_9"
    assert steps[0].is_error is True
    assert steps[0].turn == 2


# ---------- format_step ----------


def test_format_step():
    step = Step(1, "toolu_1", "get_weather", {"city": "서울"}, "3°C", False)
    assert format_step(step) == '[step 1] get_weather {"city": "서울"} → 3°C'


def test_format_step_error():
    step = Step(2, "toolu_2", "broken_weather", {"city": "서울"}, "에러: 다운", True)
    assert format_step(step) == '[step 2] broken_weather {"city": "서울"} → 에러: 다운 (에러)'


# ---------- run_agent ----------


def test_no_tool_use_finishes_in_one_turn():
    llm = make_llm(make_message(text("바로 답할게요.")))

    result, logs = run(llm, task="안녕")

    assert result.final_text == "바로 답할게요."
    assert result.stop == "end_turn"
    assert result.steps == []
    assert [m["role"] for m in result.messages] == ["user", "assistant"]
    assert result.messages[0] == {"role": "user", "content": "안녕"}
    assert logs == ["[final] 바로 답할게요."]


def test_sends_tool_list_every_turn():
    llm = make_llm(
        make_message(tool_use("toolu_1", "get_weather", city="서울"), stop_reason="tool_use"),
        make_message(text("3도예요.")),
    )

    run(llm)

    expected = make_toolbox().params()
    assert all(call["tools"] == expected for call in llm.client.messages.calls)


def test_one_tool_round_trip_history_shape():
    """기록 순서: user(과제) → assistant(tool_use) → user(tool_result) → assistant(답)."""
    first = make_message(
        text("확인할게요."),
        tool_use("toolu_1", "get_weather", city="서울"),
        stop_reason="tool_use",
    )
    llm = make_llm(first, make_message(text("서울은 3도예요.")))

    result, logs = run(llm, task="서울 날씨?")

    second_call = llm.client.messages.calls[1]["messages"]
    assert second_call[0] == {"role": "user", "content": "서울 날씨?"}
    assert second_call[1] == {"role": "assistant", "content": first.content}  # 블록 전체
    assert second_call[2] == {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "3°C"}],
    }
    assert result.final_text == "서울은 3도예요."
    assert result.stop == "end_turn"
    assert len(result.messages) == 4
    assert logs == ['[step 1] get_weather {"city": "서울"} → 3°C', "[final] 서울은 3도예요."]


def test_parallel_tool_uses_go_into_one_user_message():
    """한 응답에 tool_use가 두 개면, 결과 두 개를 user 메시지 하나에 순서대로 담는다."""
    llm = make_llm(
        make_message(
            tool_use("toolu_a", "get_weather", city="서울"),
            tool_use("toolu_b", "calculator", expression="3*9/5+32"),
            stop_reason="tool_use",
        ),
        make_message(text("끝")),
    )

    result, _ = run(llm)

    tool_results = llm.client.messages.calls[1]["messages"][2]["content"]
    assert [r["tool_use_id"] for r in tool_results] == ["toolu_a", "toolu_b"]
    assert [r["content"] for r in tool_results] == ["3°C", "37.4"]
    assert [s.turn for s in result.steps] == [1, 1]


def test_tool_error_is_reported_and_loop_continues():
    llm = make_llm(
        make_message(tool_use("toolu_1", "broken_weather", city="서울"), stop_reason="tool_use"),
        make_message(text("날씨 서버가 안 돼서 확인하지 못했어요.")),
    )

    result, _ = run(llm)

    tool_result = llm.client.messages.calls[1]["messages"][2]["content"][0]
    assert tool_result["is_error"] is True
    assert result.stop == "end_turn"
    assert result.steps[0].is_error is True


def test_stops_at_max_steps():
    """모델이 계속 도구만 부르면 max_steps번 호출 뒤 멈춘다 (무한 루프 방지)."""
    endless = [
        make_message(tool_use(f"toolu_{i}", "get_weather", city="서울"), stop_reason="tool_use")
        for i in range(10)
    ]
    llm = make_llm(*endless)

    result, _ = run(llm, max_steps=3)

    assert result.stop == "max_steps"
    assert len(llm.client.messages.calls) == 3
    assert len(result.steps) == 3


def test_other_stop_reason_is_reported():
    llm = make_llm(make_message(text("중간에 잘린 답"), stop_reason="max_tokens"))

    result, _ = run(llm)

    assert result.stop == "max_tokens"
    assert result.final_text == "중간에 잘린 답"


# ---------- 4단계: 긴 결과 로그, done으로 끝내기 ----------


def test_format_step_shortens_long_output_in_log():
    output = "첫 줄\n" + "가" * 5_000
    line = format_step(Step(1, "toolu_1", "snapshot", {}, output, False))
    assert "\n" not in line
    assert "첫 줄 가" in line
    assert line.endswith("…")
    assert len(line) < 200


def make_done_toolbox() -> Toolbox:
    def done(success, summary):
        if not summary:
            raise ValueError("summary가 비어 있어요")
        return "보고 완료"

    schema = {"type": "object", "properties": {}}
    return Toolbox([Tool("done", "끝낸다.", schema, done, ends_run=True)])


def test_done_tool_ends_run_with_report():
    llm = make_llm(
        make_message(tool_use("toolu_1", "done", success=True, summary="담았어요"), stop_reason="tool_use"),
    )  # 응답이 하나뿐이라 루프가 한 번 더 부르면 IndexError가 난다
    result = run_agent(llm, make_done_toolbox(), "과제", log=lambda line: None)
    assert result.stop == "done"
    assert result.report == {"success": True, "summary": "담았어요"}
    assert result.final_text == "담았어요"
    # 기록은 tool_use로 끝나지 않고 tool_result까지 짝이 맞아야 한다
    assert result.messages[-1]["role"] == "user"
    assert result.messages[-1]["content"][0]["tool_use_id"] == "toolu_1"


def test_failed_done_does_not_end_run():
    llm = make_llm(
        make_message(tool_use("toolu_1", "done", success=True, summary=""), stop_reason="tool_use"),
        make_message(tool_use("toolu_2", "done", success=False, summary="못 했어요"), stop_reason="tool_use"),
    )
    result = run_agent(llm, make_done_toolbox(), "과제", log=lambda line: None)
    assert len(result.steps) == 2
    assert result.report == {"success": False, "summary": "못 했어요"}


def test_ending_without_done_has_no_report():
    result = run_agent(make_llm(make_message(text("끝"))), make_done_toolbox(), "과제", log=lambda line: None)
    assert result.stop == "end_turn"
    assert result.report is None
