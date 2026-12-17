"""LLM 모듈: mini-pickle의 모든 LLM 호출이 지나가는 단 하나의 통과 지점.

설계 결정 (1단계에서 함께 정함)
1. 대화 기록은 호출하는 쪽이 들고 있는다. LLM은 기록을 받아 응답 하나를 돌려줄 뿐이다 (무상태).
2. 반환값은 SDK의 `Message` 객체 그대로다. content 블록과 stop_reason을 직접 다루며 배운다.
3. 토큰 사용량과 비용은 LLM 객체가 호출마다 누적한다.

나중에 이 파일에 붙을 것
- 4단계: 트레이싱 (호출마다 입력, 출력, 토큰, 지연 시간 기록)
- 8단계: Redactor (보내기 전에 비밀값 마스킹)

사용 예
    llm = LLM(model=os.environ["MODEL_DEV"], system="너는 친절한 비서야")
    messages = [{"role": "user", "content": "내 이름은 원준이야"}]
    response = llm.send(messages)
    messages.append({"role": "assistant", "content": response.content})
    print(text_of(response), llm.total_usage, llm.total_cost)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

import anthropic
from anthropic.types import Message, MessageParam, ToolParam

# 모델별 단가 (USD, 100만 토큰당): (입력, 출력)
# 출처: Claude API 가격표. 모델을 바꾸면 공식 가격표에서 확인해서 추가한다.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}


@dataclass
class Usage:
    """지금까지 누적된 토큰 수."""

    input_tokens: int = 0
    output_tokens: int = 0


def text_of(message: Message) -> str:
    """응답에서 사람이 읽을 텍스트만 꺼낸다.

    `message.content`는 블록 리스트다. `thinking` 같은 다른 블록은 건너뛰고
    `type == "text"`인 블록의 text만 순서대로 이어 붙여 돌려준다.
    text 블록이 하나도 없으면 빈 문자열을 돌려준다.
    """
    return "".join(block.text for block in message.content if block.type == "text")


class LLM:
    """Claude API 호출을 감싸는 얇은 층.

    대화 기록을 들고 있지 않는다. 같은 LLM 객체로 여러 대화를 해도 서로 섞이지 않는다.
    """

    def __init__(
        self,
        model: str,
        system: str | None = None,
        max_tokens: int = 1024,
        client: anthropic.Anthropic | None = None,
    ) -> None:
        """
        Args:
            model: 모델 ID. `PRICES_PER_MTOK`에 없는 모델이면 비용을 계산할 수 없으므로
                ValueError를 낸다 (나중에 터지는 것보다 처음에 터지는 게 낫다).
            system: system 프롬프트. None이면 API 요청에 system을 아예 넣지 않는다.
            max_tokens: 응답 하나의 최대 출력 토큰 수.
            client: 테스트에서 가짜 클라이언트를 넣기 위한 자리 (의존성 주입).
                None이면 `anthropic.Anthropic()`을 만든다. API 키는 환경변수에서 읽힌다.
        """
        if model not in PRICES_PER_MTOK:
            raise ValueError(
                f"단가를 모르는 모델입니다: {model!r}. PRICES_PER_MTOK에 추가하세요."
            )

        self.model = model
        self.system = system
        self.max_tokens = max_tokens
        self.client = client if client is not None else anthropic.Anthropic()
        self._usage = Usage()

    @property
    def total_usage(self) -> Usage:
        """이 객체로 지금까지 호출한 모든 요청의 토큰 합계."""
        return replace(self._usage)

    @property
    def total_cost(self) -> float:
        """`total_usage`를 `PRICES_PER_MTOK`의 단가로 계산한 누적 비용 (USD)."""
        input_price, output_price = PRICES_PER_MTOK[self.model]
        return (
            self._usage.input_tokens * input_price
            + self._usage.output_tokens * output_price
        ) / 1_000_000

    def _request_kwargs(
        self,
        messages: list[MessageParam],
        tools: list[ToolParam] | None = None,
    ) -> dict:
        """API 요청 인자를 만든다. send와 stream이 같이 쓴다.

        system이 None이면 키 자체를 넣지 않는다. tools도 None이면 키를 넣지 않는다 (2단계).
        """
        kwargs: dict = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": messages,
        }
        if self.system is not None:
            kwargs["system"] = self.system
        if tools is not None:
            kwargs["tools"] = tools
        return kwargs

    def _record_usage(self, response: Message) -> None:
        """응답 하나의 토큰 수를 누적값에 더한다. send와 stream이 같이 쓴다."""
        self._usage.input_tokens += response.usage.input_tokens
        self._usage.output_tokens += response.usage.output_tokens

    def send(
        self,
        messages: list[MessageParam],
        tools: list[ToolParam] | None = None,
    ) -> Message:
        """대화 기록 전체를 보내고 응답 하나를 받는다.

        - `tools`를 주면 요청에 도구 목록을 함께 보낸다 (2단계, 에이전트 루프가 쓴다).

        - `messages`를 수정하지 않는다. assistant 턴을 기록에 붙이는 건 호출하는 쪽의 일이다.
        - 응답의 usage를 누적한다.
        - 받은 `Message`를 그대로 돌려준다.
        """
        response = self.client.messages.create(**self._request_kwargs(messages, tools))
        self._record_usage(response)
        return response

    def stream(
        self,
        messages: list[MessageParam],
        on_text: Callable[[str], None],
        tools: list[ToolParam] | None = None,
    ) -> Message:
        """`send`와 같지만 스트리밍으로 받는다. `tools`도 send와 같다.

        - 텍스트 조각이 도착할 때마다 `on_text(조각)`을 부른다. (예: `on_text=lambda t: print(t, end="")`)
        - 스트림이 끝나면 완성된 `Message`를 돌려주고, 그 usage를 누적한다.
        - `send`와 마찬가지로 `messages`를 수정하지 않는다.
        """
        with self.client.messages.stream(**self._request_kwargs(messages, tools)) as stream:
            for text in stream.text_stream:
                on_text(text)
            response = stream.get_final_message()

        self._record_usage(response)
        return response
