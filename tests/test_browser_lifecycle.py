"""Browser 수명 관리 테스트. 테스트마다 브라우저를 직접 열고 닫는다.

test_browser.py와 파일을 나눈 이유: Playwright 동기 API는 한 스레드에서 한 번에 하나만 켤 수 있다.
test_browser.py의 공유 브라우저(모듈 단위 fixture)가 켜져 있는 동안 새 Browser를 열면 에러가 난다.
파일이 다르면 앞 파일의 fixture가 닫힌 뒤에 실행된다.
"""

import pytest

from agent.v1.browser import Browser, BrowserError

PAGE = "data:text/html,<h1>ok</h1>"


def test_using_before_enter_raises():
    with pytest.raises(BrowserError):
        Browser().snapshot()


def test_using_after_exit_raises():
    with Browser(headless=True) as b:
        b.goto(PAGE)
    with pytest.raises(BrowserError):
        b.snapshot()


def test_exit_closes_even_after_error():
    """with 블록 안에서 에러가 나도 브라우저는 닫히고, 원래 에러는 그대로 밖으로 나온다."""
    with pytest.raises(ZeroDivisionError):
        with Browser(headless=True) as b:
            b.goto(PAGE)
            1 / 0
    with pytest.raises(BrowserError):
        b.snapshot()


def test_can_open_again_after_close():
    """닫은 뒤에는 새 Browser를 다시 열 수 있다 (Playwright가 제대로 멈췄는지 확인)."""
    for _ in range(2):
        with Browser(headless=True) as b:
            b.goto(PAGE)
            assert "ok" in b.snapshot()
