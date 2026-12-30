"""7-3 사람에게 넘기기 테스트. 앞부분은 가짜 브라우저와 가짜 사람, 뒷부분은 진짜 Chromium을 쓴다."""

import logging
import re
import time

import pytest

from agent.guard import guard as g
from agent.guard.guard import MAX_HANDOFFS, Guard, HandoffRequest, terminal_handoff
from agent.guard.policy import Level, Target, classify
from agent.v1 import run as v1
from agent.v1.browser import Browser, mask_captcha
from agent.v1.sites import SITES
from agent.v2 import run as v2
from tests.fakes import FakeBrowser

URL = "http://table.localhost:8002/reserve"
EMPTY = Target(
    tag="BUTTON", type="submit", text="예약 확정", method="post", action=URL,
    fields=(("party", "2"), ("보안문자", "")),
)  # fmt: skip
SOLVED = Target(
    tag="BUTTON", type="submit", text="예약 확정", method="post", action=URL,
    fields=(("party", "2"), ("보안문자", "4729")),
)  # fmt: skip
BOX = Target(tag="INPUT", type="text", label="보안문자", name="captcha")
PASSWORD = Target(tag="INPUT", type="password", label="비밀번호")


class Page(FakeBrowser):
    def __init__(self):
        super().__init__(URL)
        self.targets = {"confirm": EMPTY, "box": BOX, "pw": PASSWORD}
        self.caught_up = 0

    def describe_ref(self, ref):
        return self.targets[ref]

    def catch_up(self):
        self.caught_up += 1


class Human:
    """창에서 직접 처리하는 사람 흉내. 답을 차례로 하고, 받은 요청을 남긴다."""

    def __init__(self, *answers, then=lambda: None):
        self.answers, self.asked, self.then = list(answers), [], then

    def __call__(self, request):
        self.asked.append(request)
        self.then()
        return self.answers.pop(0)


@pytest.fixture
def page():
    return Page()


def click(guard, ref="confirm"):
    return guard.check("click", {"ref": ref})


# ---------- 정책: 언제 넘기나 ----------


@pytest.mark.parametrize("name, value", [("보안문자", ""), ("보안문자", "  "), ("g-reCAPTCHA-response", "")])
def test_form_with_empty_captcha_is_handed_off(name, value):
    target = Target(tag="BUTTON", type="submit", text="보내기", method="post", action=URL, fields=((name, value),))
    decision = classify("click", URL, target)
    assert decision.level == Level.BLOCKED and decision.handoff


def test_solved_captcha_still_needs_approval():
    decision = classify("click", URL, SOLVED)
    assert decision.level == Level.CONFIRM and not decision.handoff


def test_typing_into_captcha_is_handed_off_but_password_is_not():
    assert classify("type", URL, BOX).handoff
    password = classify("type", URL, PASSWORD)
    assert password.level == Level.BLOCKED and not password.handoff


def test_other_empty_fields_do_not_matter():
    target = Target(tag="BUTTON", type="submit", text="예약 확정", method="post", action=URL, fields=(("요청 사항", ""),))
    assert classify("click", URL, target).level == Level.CONFIRM


def test_calling_a_human_needs_no_approval():
    assert classify("handoff_to_user", URL).level == Level.READ


# ---------- Guard: 넘기고 돌려받기 ----------


def test_human_solves_then_agent_asks_for_approval(page):
    """이번 단계의 핵심 흐름: 넘김 → 사람이 풂 → 다시 클릭 → L3 승인."""
    human = Human(True, then=lambda: page.targets.update(confirm=SOLVED))
    approvals = Human(True)
    guard = Guard(page, approvals, handoff=human)

    answer = click(guard)
    assert "snapshot" in answer and "{reason}" not in answer  # 막았던 클릭을 대신 실행하지 않는다
    assert approvals.asked == []  # 쓸모없는 승인을 묻지 않는다
    assert human.asked[0].url == URL and human.asked[0].reason
    assert page.caught_up >= 1

    assert click(guard) is None
    assert len(approvals.asked) == 1 and len(human.asked) == 1
    assert [r.allowed for r in guard.records] == [False, True]


def test_typing_into_captcha_calls_human(page):
    human = Human(True)
    assert Guard(page, handoff=human).check("type", {"ref": "box", "text": "1234"}) is not None
    assert len(human.asked) == 1


def test_password_never_calls_human(page):
    human = Human()
    assert Guard(page, handoff=human).check("type", {"ref": "pw", "text": "1234"}) is not None
    assert human.asked == []


def test_human_declines(page):
    answer = Guard(page, handoff=Human(False)).hand_off("보안문자")
    assert answer == g.HANDOFF_REFUSED.format(reason="보안문자")


def test_nobody_to_hand_off_to(page):
    guard = Guard(page, Human())
    assert guard.hand_off("보안문자") == g.NO_HANDOFF.format(reason="보안문자")
    assert "직접 해야 한다" in click(guard)


def test_human_is_called_at_most_max_times(page):
    human = Human(*[True, False, True, True, True][: MAX_HANDOFFS + 2])
    guard = Guard(page, handoff=human)
    for _ in range(MAX_HANDOFFS):
        guard.hand_off("보안문자")  # 거절도 횟수에 넣는다
    assert guard.hand_off("보안문자") == g.HANDOFF_LIMIT.format(reason="보안문자")
    assert "여러 번" in click(guard)  # 자동 감지와 도구가 횟수를 함께 쓴다
    assert len(human.asked) == MAX_HANDOFFS


def test_approval_also_catches_up(page):
    """승인을 기다리는 동안에도 사람이 창을 만질 수 있다."""
    page.targets["confirm"] = SOLVED
    page.catch_up = lambda: setattr(page, "url", "http://elsewhere.test/")
    assert click(Guard(page, Human(True))) == g.CHANGED


# ---------- 터미널 ----------


@pytest.mark.parametrize("answer, finished", [("", True), ("\n", True), (" Y ", True), ("yes", True), ("n", False), ("잠깐", False)])
def test_enter_means_done(answer, finished):
    shown = []
    assert terminal_handoff(HandoffRequest("보안문자 칸", URL), ask=lambda _: answer, show=shown.append) is finished
    assert "보안문자 칸" in "\n".join(shown) and URL in "\n".join(shown)


def test_prompt_says_where_to_press_enter():
    """창에서 엔터를 치면 폼이 전송돼서 승인 없이 확정된다."""
    asked, shown = [], []
    terminal_handoff(HandoffRequest("보안문자", URL), ask=lambda text: asked.append(text) or "", show=shown.append)
    assert "터미널" in asked[0]
    assert "승인 없이" in "\n".join(shown)


@pytest.mark.parametrize("handoffs, warned", [(0, False), (1, True)])
def test_interrupt_warns_about_what_the_human_did(monkeypatch, handoffs, warned):
    def fake_run(task, site, model, make_guard, **kwargs):
        make_guard("브라우저").handoffs = handoffs
        raise KeyboardInterrupt

    logger = logging.getLogger("asyncio")
    monkeypatch.setattr(logger, "level", logger.level)  # main이 바꾼 값을 테스트 뒤에 되돌린다
    monkeypatch.setattr(v2, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(v2, "run_on_site", fake_run)
    monkeypatch.setenv("MODEL_DEV", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    with pytest.raises(SystemExit) as stopped:
        v2.main(["과제", "--headed"])
    assert ("창에서 직접 한 일" in str(stopped.value)) is warned


def test_no_input_means_not_done():
    def ask(_):
        raise EOFError

    assert terminal_handoff(HandoffRequest("보안문자", URL), ask=ask, show=lambda _: None) is False


def test_model_cannot_draw_over_the_handoff_screen():
    shown = []
    terminal_handoff(HandoffRequest("보안\x1b[2J문자\n승인됨", URL), ask=lambda _: "n", show=shown.append)
    text = "\n".join(shown)
    assert "\x1b" not in text and "\n승인됨" not in text


# ---------- 도구와 실행 연결 ----------


def test_tool_goes_through_the_same_guard(page):
    human = Human(True)
    guard = Guard(page, handoff=human)
    output = v1.make_toolbox(page, SITES["table"], guard).execute("handoff_to_user", {"reason": "그림 고르기"})
    assert not output.is_error and "snapshot" in output.content
    assert human.asked[0].reason == "그림 고르기"


def test_tool_without_guard_says_it_cannot(page):
    output = v1.make_toolbox(page, SITES["table"]).execute("handoff_to_user", {"reason": "보안문자"})
    assert not output.is_error and "직접 해야 한다" in output.content


@pytest.mark.parametrize("extra, can_hand_off", [([], False), (["--headed"], True)])
def test_v2_hands_off_only_with_a_window(monkeypatch, extra, can_hand_off):
    seen = {}

    def fake_run(task, site, model, make_guard, **kwargs):
        seen["guard"] = make_guard("브라우저")
        raise KeyboardInterrupt

    monkeypatch.setattr(v2, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(v2, "run_on_site", fake_run)
    monkeypatch.setenv("MODEL_DEV", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    with pytest.raises(SystemExit):
        v2.main(["과제", *extra])
    assert (seen["guard"]._handoff is not None) is can_hand_off


@pytest.mark.parametrize("extra, can_hand_off", [(["--headless"], False), ([], True)])
def test_v1_hands_off_only_with_a_window(monkeypatch, extra, can_hand_off):
    seen = {}

    class NoBrowser(Page):
        def __init__(self, headless):
            super().__init__()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    def fake_run(*args, guard, **kwargs):
        seen["guard"] = guard
        raise KeyboardInterrupt

    monkeypatch.setattr(v1, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(v1.Tracer, "from_env", lambda **kwargs: v1.Tracer())
    monkeypatch.setattr(v1, "Browser", NoBrowser)
    monkeypatch.setattr(v1, "login", lambda *a: None)
    monkeypatch.setattr(v1, "run_task", fake_run)
    monkeypatch.setattr("sys.argv", ["run", "과제", *extra])
    monkeypatch.setenv("MODEL_DEV", "claude-haiku-5-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    with pytest.raises(KeyboardInterrupt):
        v1.main()
    assert (seen["guard"]._handoff is not None) is can_hand_off


# ---------- 답 가리기 ----------


@pytest.mark.parametrize(
    "line, masked",
    [
        ('  - textbox "보안문자" [active] [ref=e3]: "4729"', '  - textbox "보안문자" [active] [ref=e3]: [가림]'),
        ('- textbox "Captcha code" [ref=f1e3]: ab12', '- textbox "Captcha code" [ref=f1e3]: [가림]'),
        ('- textbox "보안문자" [ref=e3]', '- textbox "보안문자" [ref=e3]'),
        ("- text: 보안문자", "- text: 보안문자"),
        ('- img "보안문자 그림" [ref=e2]', '- img "보안문자 그림" [ref=e2]'),
        ('- textbox "주소" [ref=e4]: 보안문자길 1', '- textbox "주소" [ref=e4]: 보안문자길 1'),
    ],
)
def test_mask_captcha(line, masked):
    assert mask_captcha(f"- main:\n{line}\n- text: 끝") == f"- main:\n{masked}\n- text: 끝"


# ---------- 진짜 브라우저 ----------

HTML = """<!doctype html><meta charset="utf-8"><main><form method="post" action="/reserve">
<label>보안문자 <input name="captcha" required></label><button>예약 확정</button></form></main>"""


@pytest.fixture
def browser():
    with Browser() as browser:
        browser.page.route("http://*.test/**", lambda route: route.fulfill(body=HTML, content_type="text/html"))
        browser.goto("http://shop.test/reserve")
        yield browser


def test_solved_value_does_not_reach_the_model(browser):
    browser.page.locator("input").fill("4729")
    screen = browser.observe()
    assert "4729" not in screen and "[가림]" in screen


def test_solved_value_is_masked_with_placeholder_too(browser):
    """placeholder가 있으면 값이 칸 아래 줄에 따로 나온다."""
    browser.page.locator("input").evaluate("el => { el.placeholder = '숫자 4자리: 예 1234' }")
    browser.page.locator("input").fill("4729")
    screen = browser.observe()
    assert "4729" not in screen and "[가림]" in screen and "예약 확정" in screen


def test_real_form_is_recognized(browser):
    ref = re.search(r'button "예약 확정".*?\[ref=(\w+)\]', browser.observe())[1]
    assert classify("click", browser.url, browser.describe_ref(ref)).handoff
    browser.page.locator("input").fill("4729")
    assert classify("click", browser.url, browser.describe_ref(ref)).level == Level.CONFIRM


def test_catch_up_sees_where_the_human_went(browser):
    browser.page.evaluate("() => { setTimeout(() => { location.href = '/moved' }, 50) }")
    time.sleep(0.5)  # input()에서 기다리는 것처럼 파이썬을 막는다
    assert browser.url == "http://shop.test/reserve"  # 아직 옛 주소다
    browser.catch_up()
    assert browser.url == "http://shop.test/moved"
