"""agent/guard/policy.py 테스트. 버튼 정보는 데모 사이트에서 실제로 읽은 것을 따랐다."""

import pytest

from agent.guard.policy import Level, Target, classify

SHOP = "http://market.localhost:8001"
PAGE = f"{SHOP}/checkout"


def button(text, action, method="post", label=""):
    return Target(tag="BUTTON", type="submit", text=text, label=label, method=method, action=action)


def click(target, page=PAGE):
    return classify("click", page, target).level


@pytest.mark.parametrize("tool", ["navigate", "snapshot", "done"])
def test_reading_is_free(tool):
    assert classify(tool, PAGE).level == Level.READ


@pytest.mark.parametrize(
    "target, level",
    [
        (button("찾기", f"{SHOP}/", method="get"), Level.READ),
        (button("장바구니에 담기", f"{SHOP}/cart/add"), Level.INPUT),
        (button("빼기", f"{SHOP}/cart/remove", label="무지 노트 A5 빼기"), Level.INPUT),
        (button("로그아웃", f"{SHOP}/logout"), Level.INPUT),
        (button("15,900원 결제하기", f"{SHOP}/checkout"), Level.CONFIRM),
        (button("리뷰 올리기", f"{SHOP}/products/17/reviews"), Level.CONFIRM),
        (button("등록하기", f"{SHOP}/sell/new"), Level.CONFIRM),
        (button("예약 확정", "http://table.localhost:8002/reserve"), Level.CONFIRM),
        (button("예약 취소하기", "http://table.localhost:8002/reservations/1/cancel"), Level.CONFIRM),
    ],
    ids=lambda value: value.text if isinstance(value, Target) else value.name,
)
def test_buttons_on_demo_sites(target, level):
    assert click(target) == level


def test_same_address_but_link_only_looks():
    """주문하기(링크)와 결제하기(버튼)는 주소가 둘 다 /checkout이다."""
    assert click(Target(tag="A", text="주문하기", href=f"{SHOP}/checkout")) == Level.READ
    assert click(button("결제하기", f"{SHOP}/checkout")) == Level.CONFIRM


@pytest.mark.parametrize(
    "target",
    [
        button("장바구니에 담기", f"{SHOP}/checkout"),  # 글자로 속임
        button("바로 구매", f"{SHOP}/cart/add"),  # 글자가 위험하면 주소가 안전해도 묻는다
        button("", f"{SHOP}/cart/add", label="Place ORDER"),  # 이름표에만 있음, 대문자
        button("탈퇴", f"{SHOP}/bye", method="get"),
        button("장바구니에 담기", "http://evil.localhost:8001/cart/add"),  # 다른 사이트로 보냄
        button("장바구니에 담기", "http://market.localhost:9999/cart/add"),  # 포트만 다름
        button("장바구니에 담기", f"{SHOP}/cart/add/all"),  # 앞부분만 같음
        button("닫기", f"{SHOP}/x", method="dialog"),
        Target(tag="BUTTON", type="button", text="장바구니에 담기"),  # JavaScript 버튼
        Target(tag="A", text="다음", href="javascript:pay()"),
        Target(tag="A", text="다음"),  # href가 # 뿐
        Target(tag="DIV", text="담기"),
        Target(tag="INPUT", type="button", text="담기"),
        Target(tag="INPUT", type="file", label="파일"),
        None,
    ],
)
def test_tricky_or_unknown_clicks_need_confirmation(target):
    assert click(target) == Level.CONFIRM


@pytest.mark.parametrize("tag, type", [("INPUT", "text"), ("INPUT", "checkbox"), ("SELECT", "select-one"), ("TEXTAREA", "textarea")])
def test_clicking_a_field_is_input(tag, type):
    assert click(Target(tag=tag, type=type, label="주소")) == Level.INPUT


def test_typing():
    def type_into(**kwargs):
        return classify("type", PAGE, Target(tag="INPUT", **kwargs)).level

    assert type_into(type="text", label="받는 사람") == Level.INPUT
    assert type_into(type="password", label="비밀번호") == Level.BLOCKED
    assert type_into(type="text", label="보안문자") == Level.BLOCKED
    assert type_into(type="text", name="user_CAPTCHA") == Level.BLOCKED
    assert classify("type", PAGE).level == Level.CONFIRM
    assert classify("select", PAGE, Target(tag="SELECT")).level == Level.INPUT


def test_unknown_tool_needs_confirmation():
    assert classify("run_javascript", PAGE).level == Level.CONFIRM


def test_reason_is_given():
    assert classify("click", PAGE, button("결제하기", PAGE)).reason.strip()
