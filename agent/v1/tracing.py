"""트레이싱: 에이전트가 한 일을 Langfuse에 트리 모양으로 남긴다.

    과제 (agent)
    ├─ llm (generation)   모델이 본 기록, 답, 토큰, 비용
    ├─ click (tool)       입력, 결과
    ├─ llm (generation)
    └─ done (tool)

설계 결정 (D-008)
- `llm.py`와 `loop.py`는 트레이싱을 모른다. LLM과 Toolbox를 겉에서 감싸서 루프에 넘긴다.
- Langfuse 키가 없으면 아무것도 하지 않는다. 테스트와 오프라인 실행이 외부로 나가지 않는다.
- Langfuse가 죽어도 과제는 계속된다. 과제 중에는 서버를 기다리지 않는다.
- 보내기 직전에 비밀값을 가린다 (`mask_secrets`). 애초에 비밀값이 들어오지 않게 하는 게 먼저고, 이건 마지막 그물이다.
- `send`만 기록한다. 에이전트 루프는 `stream`을 쓰지 않는다.

주의: 화면 내용(스냅샷)이 외부 서비스로 나간다. 데모 사이트에서만 켠다.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from typing import Any

from anthropic.types import Message, MessageParam, ToolParam
from langfuse import Langfuse
from langfuse.span_filter import is_langfuse_span

from agent.v1.llm import LLM
from agent.v1.loop import RunResult
from agent.v1.tools import Toolbox, ToolOutput

MASK = "[가림]"


class Tracer:
    """LLM과 Toolbox를 감싸는 트레이서. client가 None이면 감싸지 않고 그대로 돌려준다."""

    def __init__(self, client: Langfuse | None = None) -> None:
        self.client = client
        self._trace_id: str | None = None  # 마지막 과제의 트레이스

    @classmethod
    def from_env(cls, secrets: Collection[str] = ()) -> Tracer:
        """환경 변수에 Langfuse 키가 있으면 켜고, 없으면 꺼진 트레이서를 만든다."""
        if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
            return cls()
        return cls(make_client(secrets))

    def llm(self, llm: LLM) -> LLM:
        return llm if self.client is None else _TracedLLM(llm, self.client)  # type: ignore[return-value]

    def toolbox(self, toolbox: Toolbox) -> Toolbox:
        return toolbox if self.client is None else _TracedToolbox(toolbox, self.client)  # type: ignore[return-value]

    @contextmanager
    def task(self, task: str) -> Iterator[_TaskRecord]:
        """과제 하나 = 트레이스 하나. 이 안에서 일어난 호출이 모두 아래에 매달린다."""
        record = _TaskRecord()
        if self.client is None:
            yield record
            return
        with self.client.start_as_current_observation(
            name="mini-pickle v1", as_type="agent", input=task
        ) as root:
            self._trace_id = root.trace_id
            try:
                yield record
            except BaseException as error:
                root.update(level="ERROR", status_message=type(error).__name__)
                raise
            if record.result is not None:
                root.update(
                    output={
                        "stop": record.result.stop,
                        "report": record.result.report,
                        "final_text": record.result.final_text,
                    }
                )

    def flush(self) -> None:
        """아직 보내지 않은 기록을 보낸다. 백그라운드로 보내므로 프로그램이 끝나기 전에 불러야 한다."""
        if self.client is not None:
            self.client.flush()

    def trace_url(self) -> str | None:
        """마지막 과제의 트레이스 주소. 꺼져 있거나 주소를 얻지 못하면 None.

        SDK가 이때 Langfuse 서버에 접속한다. 그래서 과제 중에는 부르지 않고, 실패해도 예외를 내지 않는다.
        """
        if self.client is None or self._trace_id is None:
            return None
        try:
            return self.client.get_trace_url(trace_id=self._trace_id)
        except Exception:
            return None


class _TaskRecord:
    """`Tracer.task` 블록 안에서 결과를 넣어 두는 자리."""

    result: RunResult | None = None


class _TracedLLM:
    """`LLM`과 똑같이 쓰되 `send`마다 generation을 남긴다. 나머지 속성은 원래 LLM으로 넘긴다."""

    def __init__(self, inner: LLM, client: Langfuse) -> None:
        self._inner = inner
        self._client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def send(self, messages: list[MessageParam], tools: list[ToolParam] | None = None) -> Message:
        cost_before = self._inner.total_cost
        with self._client.start_as_current_observation(
            name="llm",
            as_type="generation",
            model=self._inner.model,
            input=_plain(messages),
        ) as generation:
            try:
                response = self._inner.send(messages, tools=tools)
            except BaseException as error:
                generation.update(level="ERROR", status_message=type(error).__name__)
                raise
            generation.update(
                output=_plain(response.content),
                usage_details={
                    "input": response.usage.input_tokens,
                    "output": response.usage.output_tokens,
                },
                cost_details={"total": self._inner.total_cost - cost_before},
                metadata={"stop_reason": response.stop_reason},
            )
            return response


class _TracedToolbox:
    """`Toolbox`와 똑같이 쓰되 `execute`마다 도구 이름으로 기록을 남긴다."""

    def __init__(self, inner: Toolbox, client: Langfuse) -> None:
        self._inner = inner
        self._client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def execute(self, name: str, tool_input: dict[str, Any]) -> ToolOutput:
        with self._client.start_as_current_observation(
            name=name, as_type="tool", input=tool_input
        ) as span:
            output = self._inner.execute(name, tool_input)
            span.update(output=output.content, level="ERROR" if output.is_error else "DEFAULT")
            return output


def make_client(secrets: Collection[str] = (), **options: Any) -> Langfuse:
    """비밀값을 가리고, 우리가 남긴 기록만 보내는 Langfuse 클라이언트.

    Anthropic SDK도 호출마다 스스로 기록을 남기고 Langfuse는 기본으로 그것까지 받는다.
    그대로 두면 LLM 호출이 두 번씩 잡혀서 비용이 두 배로 보인다.
    """
    return Langfuse(
        mask=lambda *, data, **_: mask_secrets(data, secrets),
        should_export_span=is_langfuse_span,
        **options,
    )


def mask_secrets(data: Any, secrets: Collection[str]) -> Any:
    """data 안의 모든 문자열에서 secrets를 `[가림]`으로 바꾼 새 값을 돌려준다 (dict와 list 안쪽까지)."""
    if isinstance(data, str):
        for secret in secrets:
            if secret:
                data = data.replace(secret, MASK)
        return data
    if isinstance(data, dict):
        return {mask_secrets(k, secrets): mask_secrets(v, secrets) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask_secrets(item, secrets) for item in data]
    return data


def _plain(value: Any) -> Any:
    """SDK 블록을 dict로 바꾼다. thinking 서명은 길고 읽을 수 없어서 뺀다."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items() if k != "signature"}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value
