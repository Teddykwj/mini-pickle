"""에이전트 루프: LLM + 도구 + 반복문. mini-pickle v1의 심장.

    while 턴 <= max_steps:
        응답 = LLM(기록, 도구 목록)
        기록에 응답(블록 전체)을 붙인다
        stop_reason이 tool_use가 아니면 → 종료
        tool_use마다 도구 실행 → tool_result를 모아 user 메시지 하나로 붙인다

설계 결정 (D-005)
- 루프는 `LLM`과 `Toolbox`를 인자로 받는다 (의존성 주입). 테스트에서는 가짜 LLM 응답을, 4단계에서는
  브라우저 도구를, 7단계에서는 Guard를 씌운 Toolbox를 넣는다.
- 최종 답만이 아니라 `RunResult`(최종 답, 종료 이유, 단계 기록, 전체 기록)를 돌려준다.
  4단계 트레이싱, 9단계 검증기와 벤치가 단계 기록을 쓴다.
- 최대 턴을 넘으면 예외 대신 `stop="max_steps"`로 결과에 남긴다 (실패 유형으로 기록할 수 있게).

용어
- 턴(turn): LLM 호출 한 번. `max_steps`는 LLM 호출 횟수의 상한이다.
- 단계(Step): 도구 실행 한 번. 한 턴에 tool_use가 여러 개면 단계도 여러 개다.

사용 예
    result = run_agent(llm, toolbox, "서울 날씨를 화씨로 바꿔서 메모해 줘")
    result.final_text   # "서울은 37.4°F예요. 메모했어요."
    result.stop         # "end_turn"
    result.steps        # [Step(turn=1, tool_name="get_weather", ...), ...]
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from anthropic.types import Message, MessageParam, ToolResultBlockParam

from agent.v1.llm import LLM, text_of
from agent.v1.tools import Toolbox

MAX_STEPS = 10
MAX_LOG_OUTPUT = 120  # 로그 한 줄에 보여 줄 도구 결과의 최대 글자 수


@dataclass
class Step:
    """도구 실행 한 번의 기록."""

    turn: int  # 몇 번째 LLM 호출의 요청이었나 (1부터)
    tool_use_id: str
    tool_name: str
    tool_input: dict[str, Any]
    output: str
    is_error: bool


@dataclass
class RunResult:
    """루프 한 번(과제 하나)의 결과.

    Attributes:
        final_text: 마지막 응답의 텍스트 (`text_of`). 도중에 멈췄으면 그때까지의 마지막 텍스트.
        stop: 종료 이유.
            - "done": 모델이 끝내는 도구(`Tool.ends_run`)를 성공적으로 불렀다 (4단계, D-007).
            - "end_turn": 모델이 도구 요청 없이 답을 마쳤다 (정상 종료). "stop_sequence"도 정상 종료로 본다.
            - "max_steps": 최대 턴까지 도구 요청이 계속됐다.
            - 그 밖: 마지막 응답의 stop_reason 그대로 ("max_tokens", "refusal" 등).
        steps: 실행한 도구 기록, 실행 순서대로.
        messages: 과제 문장부터 마지막 메시지까지의 전체 기록.
        report: stop이 "done"일 때 모델이 끝내는 도구에 넣은 입력 (예: {"success": True, "summary": "…"}).
            모델의 **주장**이지 사실이 아니다. 9단계 검증기가 실제 상태와 비교한다. 그 밖에는 None.
    """

    final_text: str
    stop: str
    steps: list[Step] = field(default_factory=list)
    messages: list[MessageParam] = field(default_factory=list)
    report: dict[str, Any] | None = None


def execute_tool_uses(
    response: Message,
    toolbox: Toolbox,
    turn: int,
) -> tuple[list[ToolResultBlockParam], list[Step]]:
    """응답 안의 tool_use 블록을 순서대로 실행하고, tool_result 블록과 단계 기록을 만든다.

    - tool_use가 아닌 블록(text, thinking)은 건너뛴다.
    - 각 tool_use마다 `toolbox.execute(이름, input)`을 부른다.
    - tool_result 모양:
        성공 → {"type": "tool_result", "tool_use_id": id, "content": 결과}
        실패 → 위에 "is_error": True를 더한다
    - 돌려주는 두 리스트는 같은 순서, 같은 길이다.
    """
    results: list[ToolResultBlockParam] = []
    steps: list[Step] = []

    for block in response.content:
        if block.type != "tool_use":
            continue

        output = toolbox.execute(block.name, block.input)

        result: ToolResultBlockParam = {
            "type": "tool_result",
            "tool_use_id": block.id,  # 이 id로 어떤 요청의 결과인지 짝을 맞춘다
            "content": output.content,
        }
        if output.is_error:
            result["is_error"] = True
        results.append(result)

        steps.append(
            Step(
                turn=turn,
                tool_use_id=block.id,
                tool_name=block.name,
                tool_input=block.input,
                output=output.content,
                is_error=output.is_error,
            )
        )

    return results, steps


def format_step(step: Step) -> str:
    """단계 하나를 로그 한 줄로 만든다.

    형식: `[step 1] get_weather {"city": "서울"} → 3°C`
    - input은 `json.dumps(..., ensure_ascii=False)`로 (한글이 깨지지 않게)
    - 실패한 단계는 끝에 ` (에러)`를 붙인다
    - 4단계: 결과가 여러 줄이거나 `MAX_LOG_OUTPUT`자보다 길면, 줄바꿈을 공백으로 바꾸고
      앞 `MAX_LOG_OUTPUT`자 + `…`만 보여 준다 (스냅샷이 수천 자라서). `Step.output`에는 전체가 남는다.
    """
    tool_input = json.dumps(step.tool_input, ensure_ascii=False)
    output = " ".join(step.output.splitlines())
    if len(output) > MAX_LOG_OUTPUT:
        output = output[:MAX_LOG_OUTPUT] + "…"
    line = f"[step {step.turn}] {step.tool_name} {tool_input} → {output}"
    if step.is_error:
        line += " (에러)"
    return line


def run_agent(
    llm: LLM,
    toolbox: Toolbox,
    task: str,
    max_steps: int = MAX_STEPS,
    log: Callable[[str], None] = print,
) -> RunResult:
    """과제 하나를 끝까지 수행한다.

    1. 기록을 `[{"role": "user", "content": task}]`로 시작한다.
    2. 턴마다 `llm.send(기록, tools=toolbox.params())`를 부르고, 응답 블록 전체를 assistant 턴으로 붙인다.
    3. stop_reason이 "tool_use"가 아니면 종료한다 (종료 이유는 `RunResult.stop` 설명대로).
    4. "tool_use"면 `execute_tool_uses`로 실행하고, tool_result들을 **user 메시지 하나**로 붙인다.
       단계마다 `log(format_step(단계))`를 부른다.
       - 4단계: 끝내는 도구(`toolbox.ends_run`)가 에러 없이 실행됐으면 tool_result까지 붙이고 종료한다.
         stop="done", report=그 도구의 입력, 최종 답=report의 "summary" (없으면 응답 텍스트).
    5. `max_steps`번 호출해도 끝나지 않으면 `stop="max_steps"`로 종료한다.
    6. 끝나면 `log(f"[final] {최종 답}")`을 부르고 RunResult를 돌려준다.
    """
    messages: list[MessageParam] = [{"role": "user", "content": task}]
    steps: list[Step] = []
    tool_params = toolbox.params()
    final_text = ""
    report: dict[str, Any] | None = None
    stop = "max_steps"  # 아래 for 문이 break 없이 끝나면 이 값이 남는다

    for turn in range(1, max_steps + 1):
        response = llm.send(messages, tools=tool_params)
        messages.append({"role": "assistant", "content": response.content})
        final_text = text_of(response)

        if response.stop_reason != "tool_use":
            stop = _normalize_stop(response.stop_reason)
            break

        results, new_steps = execute_tool_uses(response, toolbox, turn)
        for step in new_steps:
            log(format_step(step))
        steps.extend(new_steps)

        # 이번 턴의 결과는 전부 user 메시지 하나에 담는다
        messages.append({"role": "user", "content": results})

        # 결과까지 붙인 뒤에 끝낸다. 짝 없는 tool_use가 남으면 이 기록으로 대화를 이어 갈 수 없다
        ending = next((s for s in new_steps if not s.is_error and toolbox.ends_run(s.tool_name)), None)
        if ending is not None:
            stop = "done"
            report = ending.tool_input
            final_text = report.get("summary") or final_text
            break

    log(f"[final] {final_text}")
    return RunResult(
        final_text=final_text, stop=stop, steps=steps, messages=messages, report=report
    )


def _normalize_stop(stop_reason: str | None) -> str:
    """도구 요청 없이 끝난 응답의 stop_reason을 RunResult.stop 값으로 바꾼다."""
    if stop_reason in ("end_turn", "stop_sequence"):
        return "end_turn"
    return stop_reason or "unknown"
