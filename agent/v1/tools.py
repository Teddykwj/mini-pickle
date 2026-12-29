"""도구 등록 구조: 어떤 도구든 같은 모양으로 담아서 루프에 넘긴다.

설계 결정 (D-005)
- 도구 하나 = `Tool`(이름, 설명, 입력 스키마, 실행 함수). 스키마는 직접 쓴다 (JSON Schema를 배우는 게 목적).
- 도구 묶음 = `Toolbox`. 루프는 Toolbox만 알고, 안에 무슨 도구가 있는지는 모른다.
  4단계에서는 브라우저 도구를 담은 Toolbox를 넘기기만 하면 된다.
- 도구가 실패해도 예외를 밖으로 내보내지 않는다. `ToolOutput(is_error=True)`로 돌려주고,
  루프가 그걸 `is_error: true`인 tool_result로 모델에게 알린다 (모델이 스스로 회복하게).

나중에 이 파일에 붙을 것
- 6단계: 같은 도구를 MCP 서버로 노출
- 7단계: `Toolbox.execute` 직전에 Guard가 끼어들어 위험한 호출을 막는다 (실행 지점이 여기 하나뿐이다)

사용 예
    weather = Tool(
        name="get_weather",
        description="도시의 현재 기온(섭씨)을 알려 준다.",
        input_schema={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
        func=lambda city: "3°C",
    )
    toolbox = Toolbox([weather])
    toolbox.params()                                   # API에 넘길 도구 목록
    toolbox.execute("get_weather", {"city": "서울"})    # ToolOutput(content="3°C", is_error=False)
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from anthropic.types import ToolParam

from agent.v1.redact import mask_secrets


@dataclass(frozen=True)
class Tool:
    """도구 하나.

    Attributes:
        name: 모델이 부를 이름. Toolbox 안에서 겹치면 안 된다.
        description: 언제, 무엇에 쓰는 도구인지. 모델은 이것만 보고 도구를 고른다.
        input_schema: 입력 모양을 적은 JSON Schema (`{"type": "object", "properties": ..., "required": ...}`).
        func: 실제로 실행할 함수. 모델이 보낸 input을 키워드 인자로 받고, 결과를 문자열로 돌려준다.
        ends_run: True면 이 도구가 성공했을 때 루프가 끝난다 (4단계 `done`). API에는 보내지 않는다.
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    func: Callable[..., Any]
    ends_run: bool = False

    def to_param(self) -> ToolParam:
        """API의 `tools=[...]`에 넣을 dict를 만든다. `name`, `description`, `input_schema`만 담는다 (func는 빼고)."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


@dataclass(frozen=True)
class ToolOutput:
    """도구를 실행한 결과. 루프가 이걸 tool_result 블록으로 바꾼다."""

    content: str
    is_error: bool = False


class Toolbox:
    """도구 묶음. 루프는 이것을 통해서만 도구 목록을 얻고, 도구를 실행한다."""

    def __init__(
        self,
        tools: list[Tool],
        secrets: Collection[str] = (),
        guard: Callable[[str, dict[str, Any]], str | None] | None = None,
    ) -> None:
        """도구 목록을 받아 이름으로 찾을 수 있게 담아 둔다.

        secrets는 도구 결과에 나오면 안 되는 값이다 (`execute`가 가린다).

        guard는 도구를 실행하기 직전에 불린다 (7단계 `Guard.check`). None을 돌려주면 실행하고, 글을 돌려주면 막는다.

        이름이 겹치는 도구가 있으면 ValueError를 낸다.
        """
        self._guard = guard
        self._secrets = tuple(secrets)
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"도구 이름이 겹칩니다: {tool.name!r}")
            self._tools[tool.name] = tool

    def params(self) -> list[ToolParam]:
        """API에 넘길 도구 목록. 받은 순서대로 각 도구의 `to_param()`을 담는다."""
        return [tool.to_param() for tool in self._tools.values()]

    def ends_run(self, name: str) -> bool:
        """이 이름의 도구가 루프를 끝내는 도구인지. 없는 도구면 False."""
        tool = self._tools.get(name)
        return tool is not None and tool.ends_run

    def execute(self, name: str, tool_input: dict[str, Any]) -> ToolOutput:
        """이름에 맞는 도구를 찾아 `func(**tool_input)`으로 실행한다. 절대 예외를 밖으로 내지 않는다.

        - 성공: `ToolOutput(content=str(결과))`. 결과가 문자열이 아니면 `str()`로 바꾼다.
        - 없는 도구 이름: `ToolOutput(content="알 수 없는 도구: 이름", is_error=True)`
        - 실행 중 예외 (입력 인자가 틀린 경우 포함): `ToolOutput(content="에러: 예외 메시지", is_error=True)`
        - guard가 막음: `ToolOutput(content=guard가 준 글, is_error=True)`. 도구는 실행하지 않는다.
        - guard에서 예외: 실행 중 예외와 똑같이 다룬다. 판단하지 못했으면 실행하지 않는다 (fail-closed).
        - 어느 경우든 content에서 비밀값을 `[가림]`으로 바꾼다. 모델이 보는 도구 결과는 모두 여기를 지난다.
        """
        output = self._run(name, tool_input)
        return ToolOutput(mask_secrets(output.content, self._secrets), output.is_error)

    def _run(self, name: str, tool_input: dict[str, Any]) -> ToolOutput:
        tool = self._tools.get(name)
        if tool is None:
            return ToolOutput(content=f"알 수 없는 도구: {name}", is_error=True)

        try:
            if self._guard is not None and (refusal := self._guard(name, tool_input)) is not None:
                return ToolOutput(content=refusal, is_error=True)
            result = tool.func(**tool_input)
        except Exception as error:  # 어떤 실패든 모델에게 알리고 루프는 계속 돈다
            return ToolOutput(content=f"에러: {error}", is_error=True)

        return ToolOutput(content=str(result))
