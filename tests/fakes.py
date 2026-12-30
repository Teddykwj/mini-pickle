"""여러 테스트가 같이 쓰는 테스트 대역(test double).

`FakeClient`는 `anthropic.Anthropic`인 척하면서
(1) 어떤 인자로 호출됐는지 기록하고 (2) 미리 정해 둔 응답을 돌려준다.
응답 자리에 예외 객체를 넣으면 그 호출에서 예외를 낸다 (API 에러 흉내).
"""

from anthropic.types import Message, TextBlock, ToolUseBlock, Usage as ApiUsage

MODEL = "claude-haiku-5-5"


def make_message(*blocks, stop_reason="end_turn", input_tokens=10, output_tokens=5) -> Message:
    """API가 돌려줄 법한 Message 객체를 만든다."""
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model=MODEL,
        content=list(blocks) or [TextBlock(type="text", text="안녕하세요")],
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=ApiUsage(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def user(text: str) -> dict:
    return {"role": "user", "content": text}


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
    def __init__(self, responses: list, chunks: list[str]):
        self._responses = list(responses)
        self._chunks = chunks
        self.calls: list[dict] = []  # 호출될 때 받은 인자들

    def _next(self) -> Message:
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def _record(self, kwargs: dict) -> None:
        # messages는 호출 뒤에도 바뀔 수 있는 리스트라서, 호출 시점의 복사본을 남긴다.
        snapshot = dict(kwargs)
        if "messages" in snapshot:
            snapshot["messages"] = list(snapshot["messages"])
        self.calls.append(snapshot)

    def create(self, **kwargs) -> Message:
        self._record(kwargs)
        return self._next()

    def stream(self, **kwargs) -> FakeStream:
        self._record(kwargs)
        return FakeStream(self._chunks, self._next())


class FakeClient:
    def __init__(self, *responses, chunks: list[str] | None = None):
        self.messages = FakeMessages(list(responses), chunks or [])


def tool_use(id: str, name: str, **tool_input) -> ToolUseBlock:
    """모델이 보내는 도구 요청 블록. 예: tool_use("toolu_1", "get_weather", city="서울")"""
    return ToolUseBlock(type="tool_use", id=id, name=name, input=tool_input)


def text(value: str) -> TextBlock:
    return TextBlock(type="text", text=value)


class FakeBrowser:
    """`agent.v1.browser.Browser` 흉내. 불린 동작을 `calls`에 순서대로 남긴다.

    `error`를 넣으면 다음 동작이 그 예외를 내고, `url_after_click`을 넣으면 클릭 뒤 주소가 바뀐다.
    """

    screen = 'URL: https://shop.test/\n\n- button "담기" [ref=e5]'

    def __init__(self, url: str):
        self.url = url
        self.calls: list[tuple] = []
        self.error: BaseException | None = None
        self.url_after_click: str | None = None

    def _act(self, *call) -> None:
        self.calls.append(call)
        if self.error is not None:
            raise self.error

    def catch_up(self) -> None:
        """진짜는 사람이 창에서 한 일을 따라잡는다. 가짜의 url은 늘 최신이다."""

    def goto(self, url: str) -> None:
        self._act("goto", url)
        self.url = url

    def click_ref(self, ref: str) -> None:
        self._act("click_ref", ref)
        if self.url_after_click is not None:
            self.url = self.url_after_click

    def fill_ref(self, ref: str, text: str) -> None:
        self._act("fill_ref", ref, text)

    def select_ref(self, ref: str, option: str) -> None:
        self._act("select_ref", ref, option)

    def observe(self) -> str:
        self._act("observe")
        return self.screen
