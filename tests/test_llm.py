"""agent/v1/llm.py 테스트.

진짜 API를 부르지 않는다. `FakeClient`가 `anthropic.Anthropic`인 척하면서
(1) 어떤 인자로 호출됐는지 기록하고 (2) 미리 정해 둔 응답을 돌려준다.
그래서 돈이 들지 않고, 매번 같은 결과가 나온다.
"""

import copy

import pytest
from anthropic.types import Message, TextBlock, ThinkingBlock, Usage as ApiUsage

from agent.v1.llm import LLM, Usage, text_of

MODEL = "claude-haiku-5-5"


# ---------- 테스트 대역(test double) ----------


def make_message(*blocks, input_tokens=10, output_tokens=5) -> Message:
    """API가 돌려줄 법한 Message 객체를 만든다."""
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model=MODEL,
        content=list(blocks) or [TextBlock(type="text", text="안녕하세요")],
        stop_reason="end_turn",
        stop_sequence=None,
        usage=ApiUsage(input_tokens=input_tokens, output_tokens=output_tokens),
    )


class FakeStream:
    """`client.messages.stream(...)`이 돌려주는 객체 흉내. `with` 문으로 쓴다."""

    def __init__(self, chunks: list[str], final: Message):
        self.text_stream = iter(chunks)
        self._final = final

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self) -> Message:
        return self._final


class FakeMessages:
    def __init__(self, responses: list[Message], chunks: list[str]):
        self._responses = list(responses)
        self._chunks = chunks
        self.calls: list[dict] = []  # 호출될 때 받은 인자들

    def create(self, **kwargs) -> Message:
        self.calls.append(kwargs)
        return self._responses.pop(0)

    def stream(self, **kwargs) -> FakeStream:
        self.calls.append(kwargs)
        return FakeStream(self._chunks, self._responses.pop(0))


class FakeClient:
    def __init__(self, *responses: Message, chunks: list[str] | None = None):
        self.messages = FakeMessages(list(responses), chunks or [])


def user(text: str) -> dict:
    return {"role": "user", "content": text}


# ---------- text_of ----------


def test_text_of_returns_text_block():
    msg = make_message(TextBlock(type="text", text="안녕"))
    assert text_of(msg) == "안녕"


def test_text_of_skips_thinking_blocks():
    """요즘 모델은 thinking 블록이 text보다 먼저 올 수 있다. content[0]만 보면 틀린다."""
    msg = make_message(
        ThinkingBlock(type="thinking", thinking="", signature="sig"),
        TextBlock(type="text", text="답이에요"),
    )
    assert text_of(msg) == "답이에요"


def test_text_of_without_text_block_is_empty():
    msg = make_message(ThinkingBlock(type="thinking", thinking="", signature="sig"))
    assert text_of(msg) == ""


# ---------- 생성자 ----------


def test_unknown_model_raises():
    with pytest.raises(ValueError):
        LLM(model="no-such-model", client=FakeClient())


def test_starts_with_zero_usage():
    llm = LLM(model=MODEL, client=FakeClient())
    assert llm.total_usage == Usage(0, 0)
    assert llm.total_cost == 0


# ---------- send ----------


def test_send_passes_model_system_messages_and_max_tokens():
    client = FakeClient(make_message())
    llm = LLM(model=MODEL, system="너는 비서야", max_tokens=321, client=client)
    messages = [user("안녕")]

    llm.send(messages)

    call = client.messages.calls[0]
    assert call["model"] == MODEL
    assert call["system"] == "너는 비서야"
    assert call["max_tokens"] == 321
    assert call["messages"] == messages


def test_send_without_system_omits_system_key():
    """system=None을 그대로 보내지 말고, 키 자체를 빼야 한다."""
    client = FakeClient(make_message())
    llm = LLM(model=MODEL, client=client)

    llm.send([user("안녕")])

    assert "system" not in client.messages.calls[0]


def test_send_returns_api_message_as_is():
    reply = make_message()
    llm = LLM(model=MODEL, client=FakeClient(reply))

    assert llm.send([user("안녕")]) is reply


def test_send_does_not_modify_messages():
    """무상태: 기록에 assistant 턴을 붙이는 건 호출하는 쪽의 일이다."""
    llm = LLM(model=MODEL, client=FakeClient(make_message()))
    messages = [user("안녕")]
    before = copy.deepcopy(messages)

    llm.send(messages)

    assert messages == before


def test_usage_accumulates_across_calls():
    client = FakeClient(
        make_message(input_tokens=10, output_tokens=5),
        make_message(input_tokens=30, output_tokens=7),
    )
    llm = LLM(model=MODEL, client=client)

    llm.send([user("1")])
    llm.send([user("2")])

    assert llm.total_usage == Usage(input_tokens=40, output_tokens=12)


def test_total_cost_uses_price_table():
    # haiku: 입력 $0.10 / 출력 $0.50 (100만 토큰당)
    # 10,000 × 0.10 / 1,000,000 + 2,000 × 0.50 / 1,000,000 = 0.001 + 0.001
    client = FakeClient(make_message(input_tokens=10_000, output_tokens=2_000))
    llm = LLM(model=MODEL, client=client)

    llm.send([user("안녕")])

    assert llm.total_cost == pytest.approx(0.002)


# ---------- stream ----------


def test_stream_calls_on_text_for_each_chunk_and_returns_final_message():
    final = make_message(TextBlock(type="text", text="안녕하세요"), input_tokens=8, output_tokens=3)
    client = FakeClient(final, chunks=["안녕", "하세요"])
    llm = LLM(model=MODEL, client=client)
    received: list[str] = []

    result = llm.stream([user("hi")], on_text=received.append)

    assert received == ["안녕", "하세요"]
    assert result is final
    assert llm.total_usage == Usage(input_tokens=8, output_tokens=3)


def test_stream_does_not_modify_messages():
    client = FakeClient(make_message(), chunks=["a"])
    llm = LLM(model=MODEL, client=client)
    messages = [user("안녕")]
    before = copy.deepcopy(messages)

    llm.stream(messages, on_text=lambda t: None)

    assert messages == before
