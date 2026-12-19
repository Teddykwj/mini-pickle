"""agent/v1/tools.py 테스트."""

import pytest

from agent.v1.tools import Tool, Toolbox, ToolOutput

WEATHER_SCHEMA = {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"],
}


def make_tool(name="get_weather", func=lambda city: f"{city} 3°C") -> Tool:
    return Tool(
        name=name,
        description="도시의 현재 기온(섭씨)을 알려 준다.",
        input_schema=WEATHER_SCHEMA,
        func=func,
    )


# ---------- Tool.to_param ----------


def test_to_param_has_only_api_fields():
    """func는 파이썬 함수라 API로 보낼 수 없다. 설명서 세 가지만 담는다."""
    assert make_tool().to_param() == {
        "name": "get_weather",
        "description": "도시의 현재 기온(섭씨)을 알려 준다.",
        "input_schema": WEATHER_SCHEMA,
    }


# ---------- Toolbox ----------


def test_params_keeps_order():
    toolbox = Toolbox([make_tool("b_tool"), make_tool("a_tool")])
    assert [p["name"] for p in toolbox.params()] == ["b_tool", "a_tool"]


def test_duplicate_names_raise():
    with pytest.raises(ValueError):
        Toolbox([make_tool("same"), make_tool("same")])


def test_execute_passes_input_as_keyword_arguments():
    toolbox = Toolbox([make_tool()])
    assert toolbox.execute("get_weather", {"city": "서울"}) == ToolOutput("서울 3°C")


def test_execute_converts_result_to_str():
    toolbox = Toolbox([make_tool(func=lambda city: 37.4)])
    assert toolbox.execute("get_weather", {"city": "서울"}) == ToolOutput("37.4")


def test_execute_unknown_tool_is_error_not_exception():
    output = Toolbox([make_tool()]).execute("no_such_tool", {})
    assert output.is_error is True
    assert "no_such_tool" in output.content


def test_execute_exception_is_error_not_exception():
    def broken(city):
        raise ConnectionError("날씨 서버가 응답하지 않음")

    output = Toolbox([make_tool(func=broken)]).execute("get_weather", {"city": "서울"})

    assert output.is_error is True
    assert "날씨 서버가 응답하지 않음" in output.content


def test_execute_wrong_input_is_error_not_exception():
    """모델이 스키마와 다른 입력을 보내도(인자 이름 틀림) 루프가 죽으면 안 된다."""
    output = Toolbox([make_tool()]).execute("get_weather", {"town": "서울"})
    assert output.is_error is True


def test_ends_run_only_for_marked_tools():
    plain = Tool("plain", "보통 도구", {"type": "object", "properties": {}}, lambda: "ok")
    done = Tool("done", "끝내는 도구", {"type": "object", "properties": {}}, lambda: "ok", ends_run=True)
    toolbox = Toolbox([plain, done])
    assert toolbox.ends_run("done") is True
    assert toolbox.ends_run("plain") is False
    assert toolbox.ends_run("없는_도구") is False
    assert "ends_run" not in done.to_param()  # API가 모르는 키라서 보내면 안 된다


def test_secrets_are_masked_in_every_output():
    """성공한 결과, 에러 메시지, 없는 도구 이름까지 모델에게 가는 글은 모두 가린다."""

    def echo(text):
        return f"화면: {text}"

    def broken(text):
        raise ValueError(f"실패: {text}")

    schema = {"type": "object", "properties": {"text": {"type": "string"}}}
    tools = [Tool("echo", "그대로 돌려준다", schema, echo), Tool("broken", "실패한다", schema, broken)]
    toolbox = Toolbox(tools, secrets=["hunter2"])
    for name in ("echo", "broken", "hunter2"):
        output = toolbox.execute(name, {"text": "hunter2"})
        assert "hunter2" not in output.content
        assert "[가림]" in output.content
