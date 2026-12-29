"""agent/guard/guard.py와 Toolbox 연결 테스트. 브라우저와 사람을 가짜로 바꾼다."""

import os
import threading
import time

import pytest

from agent.guard import guard as g
from agent.guard.guard import ApprovalRequest, Guard, ask_until, format_request, terminal_approve
from agent.guard.policy import Decision, Level, Target
from agent.v1.browser import BrowserError
from agent.v1.browser_tools import browser_tools
from agent.v1.tools import Toolbox
from tests.fakes import FakeBrowser

URL = "https://shop.test/checkout"
PAY = Target(
    tag="BUTTON", type="submit", text="15,900원 결제하기", method="post", action=URL,
    fields=(("받는 사람", "미니"), ("주소", "서울")), page_text="주문서\n피클 텀블러 1개",
)
ADD = Target(tag="BUTTON", type="submit", text="담기", method="post", action="https://shop.test/cart/add")
LINK = Target(tag="A", text="주문하기", href=URL)
FIELD = Target(tag="INPUT", type="text", label="주소")
PASSWORD = Target(tag="INPUT", type="password", label="비밀번호")


class Page(FakeBrowser):
    """번호마다 정해 둔 요소를 돌려준다."""

    def __init__(self):
        super().__init__(URL)
        self.targets = {"pay": PAY, "add": ADD, "link": LINK, "field": FIELD, "pw": PASSWORD}

    def describe_ref(self, ref):
        if ref not in self.targets:
            raise BrowserError(f"번호 {ref}인 요소가 지금 화면에 없어요.")
        return self.targets[ref]


class Person:
    """승인을 묻는 사람 흉내. 정해 둔 답을 차례로 하고, 물어본 것을 남긴다."""

    def __init__(self, *answers, then=lambda: None):
        self.answers, self.asked, self.then = list(answers), [], then

    def __call__(self, request):
        self.asked.append(request)
        self.then()
        return self.answers.pop(0)


@pytest.fixture
def page():
    return Page()


def click(guard, ref):
    return guard.check("click", {"ref": ref})


def test_reading_never_asks(page):
    person = Person()
    guard = Guard(page, person)
    assert guard.check("navigate", {"url": URL}) is None
    assert guard.check("snapshot", {}) is None
    assert click(guard, "link") is None
    assert person.asked == []


def test_confirm_asks_every_time(page):
    person = Person(True, False)
    guard = Guard(page, person)
    assert click(guard, "pay") is None
    refusal = click(guard, "pay")
    assert "승인하지 않아서" in refusal and "{reason}" not in refusal
    assert len(person.asked) == 2
    request = person.asked[0]
    assert (request.tool, request.tool_input, request.url, request.target) == ("click", {"ref": "pay"}, URL, PAY)
    assert request.decision.level == Level.CONFIRM


def test_input_asks_once_but_does_not_cover_confirm(page):
    person = Person(True, False)
    guard = Guard(page, person)
    assert click(guard, "add") is None
    assert guard.check("type", {"ref": "field", "text": "서울"}) is None
    assert len(person.asked) == 1
    assert click(guard, "pay") is not None  # L2 승인으로 결제까지 되면 안 된다
    assert len(person.asked) == 2


def test_confirm_does_not_cover_input(page):
    person = Person(True, True)
    guard = Guard(page, person)
    click(guard, "pay")
    click(guard, "add")
    assert len(person.asked) == 2


def test_refused_input_is_asked_again(page):
    person = Person(False, True)
    guard = Guard(page, person)
    assert click(guard, "add") is not None
    assert click(guard, "add") is None


def test_blocked_is_not_even_asked(page):
    person = Person()
    refusal = Guard(page, person).check("type", {"ref": "pw", "text": "1234"})
    assert "할 수 없어요" in refusal and person.asked == []


def test_without_approver_everything_risky_is_refused(page):
    guard = Guard(page)
    assert click(guard, "link") is None
    assert "방법이 없어서" in click(guard, "add")
    assert "방법이 없어서" in click(guard, "pay")


def test_allow_input_does_not_allow_confirm(page):
    guard = Guard(page, allow_input=True)
    assert click(guard, "add") is None
    assert click(guard, "pay") is not None


def test_page_changed_while_waiting(page):
    def swap():
        page.targets["pay"] = Target(tag="BUTTON", type="submit", text="99,000원 결제하기", method="post", action=URL)

    assert click(Guard(page, Person(True, then=swap)), "pay") == g.CHANGED


def test_page_moved_while_waiting_does_not_remember_input(page):
    def move():
        page.url = "https://shop.test/other"

    person = Person(True, True, then=move)
    guard = Guard(page, person)
    assert click(guard, "add") == g.CHANGED
    assert click(guard, "add") is None  # 다시 묻는다. 이번에는 묻는 동안 주소가 그대로다
    assert len(person.asked) == 2


def test_records_every_decision(page):
    guard = Guard(page, Person(False))
    click(guard, "link")
    click(guard, "pay")
    assert [(r.tool, r.decision.level, r.allowed, r.target) for r in guard.records] == [
        ("click", Level.READ, True, LINK),
        ("click", Level.CONFIRM, False, PAY),
    ]


# ---------- Toolbox 연결 ----------


def toolbox(page, approve=None):
    return Toolbox(browser_tools(page, ("shop.test",)), secrets=["서울"], guard=Guard(page, approve).check)


def test_refused_tool_never_runs(page):
    output = toolbox(page, Person(False)).execute("click", {"ref": "pay"})
    assert output.is_error and "승인하지 않아서" in output.content
    assert page.calls == []


def test_approved_tool_runs_once(page):
    output = toolbox(page, Person(True)).execute("click", {"ref": "pay"})
    assert not output.is_error
    assert page.calls == [("click_ref", "pay"), ("observe",)]


def test_unknown_ref_gives_the_usual_hint_and_does_not_run(page):
    output = toolbox(page, Person()).execute("click", {"ref": "e99"})
    assert output.is_error and output.content == "에러: 번호 e99인 요소가 지금 화면에 없어요."
    assert page.calls == []


def test_broken_guard_means_no_execution(page):
    def broken(request):
        raise RuntimeError("승인 창이 죽음")

    output = toolbox(page, broken).execute("click", {"ref": "pay"})
    assert output.is_error and page.calls == []


# ---------- 터미널 승인 ----------


def request(target=PAY, level=Level.CONFIRM, tool="click", **tool_input):
    return ApprovalRequest(Decision(level, "폼을 보내는 버튼"), tool, tool_input or {"ref": "e5"}, URL, target)


def test_request_shows_what_matters():
    shown = format_request(request())
    for part in ("폼을 보내는 버튼", "되돌릴 수 없", "15,900원 결제하기", f"POST {URL}", "받는 사람=미니", "주문서 피클 텀블러 1개"):
        assert part in shown


def test_request_leaves_out_empty_lines():
    shown = format_request(request(FIELD, Level.INPUT, "type", ref="e5", text="서울시 중구"))
    assert "주소" in shown and "서울시 중구" in shown
    assert "되돌릴 수 없" not in shown
    assert "보내는 곳" not in shown and "입력값" not in shown and "화면에 적힌 글" not in shown


def test_request_for_unknown_target_still_works():
    assert "run_javascript" in format_request(request(None, tool="run_javascript"))


def test_page_cannot_draw_over_the_approval_screen():
    evil = Target(tag="BUTTON", text="결제\x1b[2J\n행동: 안전한 버튼", page_text="\x1b[1A" + "가" * 5000)
    shown = format_request(request(evil))
    assert "\x1b" not in shown
    assert not any(line.startswith("행동: 안전한") for line in shown.splitlines())
    assert shown.count("가") <= g.MAX_PAGE_TEXT


@pytest.mark.parametrize(
    "answer, approved",
    [("y", True), (" Y ", True), ("yes", True), ("", False), ("n", False), ("yep", False), ("ㅛ", False)],
)
def test_only_yes_is_yes(answer, approved):
    shown = []
    assert terminal_approve(request(), ask=lambda prompt: answer, show=shown.append) is approved
    assert "결제하기" in "".join(shown)


def test_no_input_means_no():
    def closed(prompt):
        raise EOFError

    assert terminal_approve(request(), ask=closed, show=lambda text: None) is False


@pytest.fixture
def keyboard():
    """(화면 쪽 파일, 글자를 치는 함수)"""
    reading, writing = os.pipe()
    with os.fdopen(reading) as stdin:
        yield stdin, lambda text: os.write(writing, text.encode())
        os.close(writing)


def test_ask_until_reads_an_answer(keyboard):
    stdin, press = keyboard
    press("y\n")
    assert terminal_approve(request(), ask=ask_until(threading.Event(), stdin), show=lambda text: None)


def test_ask_until_gives_up_when_stopped(keyboard):
    stdin, press = keyboard
    stopping = threading.Event()
    threading.Timer(0.05, stopping.set).start()
    started = time.monotonic()
    assert not terminal_approve(request(), ask=ask_until(stopping, stdin), show=lambda text: None)
    assert time.monotonic() - started < 2
    press("y\n")  # 멈춘 뒤의 y는 승인이 아니다
    assert not terminal_approve(request(), ask=ask_until(stopping, stdin), show=lambda text: None)
