"""Browser.describe_ref 테스트. 진짜 Chromium에서 버튼이 실제로 보내는 요청을 읽는지 본다."""

import re

import pytest

from agent.v1.browser import Browser, BrowserError

HTML = """<!doctype html><meta charset="utf-8"><title>주문</title>
<main><h1>주문서</h1>
<form method="post" action="/checkout">
  <label>받는 사람 <input name="recipient" value="미니"></label>
  <label>비밀번호 <input name="pw" type="password" value="secret-1"></label>
  <input type="hidden" name="action" value="가로채기">
  <button><span>결제하기</span></button>
  <button formaction="/draft" formmethod="get">임시 저장</button>
  <button type="button">계산</button>
</form>
<form><input name="q"><button>찾기</button></form>
<a href="/cart">장바구니</a> <a href="#">맨 위로</a>
</main>"""


@pytest.fixture(scope="module")
def browser():
    with Browser() as browser:
        browser.page.route("http://shop.test/**", lambda route: route.fulfill(body=HTML, content_type="text/html"))
        browser.goto("http://shop.test/order")
        yield browser


@pytest.fixture(scope="module")
def describe(browser):
    screen = browser.observe()

    def describe(role, name):
        found = re.search(rf'{role} "{name}".*?\[ref=(\w+)\]', screen)
        assert found, screen
        return browser.describe_ref(found[1])

    return describe


def test_submit_button_tells_where_it_sends(describe):
    target = describe("button", "결제하기")
    assert (target.tag, target.type, target.text) == ("BUTTON", "submit", "결제하기")
    assert (target.method, target.action) == ("post", "http://shop.test/checkout")
    assert target.fields == (("받는 사람", "미니"), ("비밀번호", "[가림]"), ("action", "가로채기"))
    assert target.page_text.startswith("주문서") and "secret-1" not in repr(target)


def test_button_can_override_the_form(describe):
    target = describe("button", "임시 저장")
    assert (target.method, target.action) == ("get", "http://shop.test/draft")


def test_form_without_attributes_uses_defaults(describe):
    target = describe("button", "찾기")
    assert (target.method, target.action) == ("get", "http://shop.test/order")


def test_script_button_sends_nothing(describe):
    target = describe("button", "계산")
    assert (target.type, target.method, target.action, target.fields) == ("button", "", "", ())


def test_links(describe):
    assert describe("link", "장바구니").href == "http://shop.test/cart"
    assert describe("link", "맨 위로").href == ""


def test_field_has_its_label(describe):
    target = describe("textbox", "받는 사람")
    assert (target.tag, target.type, target.label, target.name) == ("INPUT", "text", "받는 사람", "recipient")
    assert target.method == ""


def test_same_element_compares_equal(describe):
    assert describe("button", "결제하기") == describe("button", "결제하기")


def test_unknown_ref_gives_the_usual_hint(browser):
    with pytest.raises(BrowserError, match="snapshot"):
        browser.describe_ref("e999")
