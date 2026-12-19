"""실제 사이트 확인 테스트: saucedemo.com에서 사람이 짠 순서대로 결제 직전까지 간다.

saucedemo는 자동화 연습용으로 공개된 데모 쇼핑몰이고, 아래 계정은 사이트 첫 화면에 적혀 있는 공개 테스트 계정이다.
결제는 가짜이며, 그마저도 Finish 직전에 멈춘다.

기본 테스트(`uv run pytest`)에서는 빠진다 (인터넷이 필요하고 느리다). 실행 방법:
    uv run pytest -m e2e                     # 창 없이
    HEADED=1 uv run pytest -m e2e -s         # 창을 띄워서 눈으로 확인 (천천히)

3단계 실험: 이 파일의 선택자 하나를 일부러 바꿔서 흐름이 깨지는 걸 확인한다.
"""

import os

import pytest

from agent.v1.browser import Browser
from agent.v1.run import make_toolbox
from agent.v1.sites import SAUCEDEMO as SITE
from agent.v1.sites import login

pytestmark = pytest.mark.e2e

SAUCEDEMO = "https://www.saucedemo.com"
USERNAME = "standard_user"  # 공개 테스트 계정
PASSWORD = "secret_sauce"  # 공개 테스트 계정


def wait_for_page(browser: Browser, path: str, marker: str) -> None:
    """주소가 path로 바뀌고, 그 페이지에만 있는 요소(marker)가 나타날 때까지 기다린다.

    SPA는 주소를 먼저 바꾸고 화면은 나중에 다시 그린다. 주소만 기다리면 이전 화면을 읽는다 (실제로 겪음).
    Browser에 아직 기다리기 동작이 없어서 비상구(page)를 쓴다.
    """
    browser.page.wait_for_url(f"**{path}")
    browser.page.locator(marker).wait_for()


@pytest.fixture
def browser():
    headed = os.environ.get("HEADED") == "1"
    with Browser(headless=not headed, slow_mo_ms=500 if headed else 0, timeout_ms=10_000) as b:
        yield b


def test_checkout_cheapest_item_until_finish(browser):
    """로그인 → 가장 싼 상품 담기 → 결제 정보 입력 → Finish 직전에서 멈춘다.

    1. SAUCEDEMO로 이동해서 USERNAME, PASSWORD로 로그인한다.
    2. 상품 목록의 가격들을 읽어서 가장 싼 상품을 찾고, 그 상품의 "Add to cart"를 누른다.
    3. 장바구니 → Checkout → 이름, 성, 우편번호 입력 → Continue.
    4. 주문 확인 화면(Checkout: Overview)에 담은 상품 이름이 있는지 확인한다.
    5. Finish는 누르지 않는다. 화면에 Finish 버튼이 보이는지만 확인하고 끝낸다.

    선택자는 브라우저 개발자 도구나 `uv run playwright codegen https://www.saucedemo.com`으로 찾는다.
    """
    # 1. 로그인
    browser.goto(SAUCEDEMO)
    browser.fill("#user-name", USERNAME)
    browser.fill("#password", PASSWORD)
    browser.click("#login-button")
    # 클릭 직후에는 화면이 아직 안 바뀌었을 수 있다. read_all은 기다려 주지 않으므로 새 화면을 기다린다.
    wait_for_page(browser, "/inventory.html", ".inventory_list")

    # 2. 가장 싼 상품 찾아서 담기
    names = browser.read_all(".inventory_item_name")
    prices = [float(text.lstrip("$")) for text in browser.read_all(".inventory_item_price")]
    assert len(names) == len(prices) > 0
    cheapest = names[prices.index(min(prices))]
    print(f"\n가장 싼 상품: {cheapest} (${min(prices)})")
    browser.click(f'.inventory_item:has(.inventory_item_name:text-is("{cheapest}")) button')
    assert browser.read_all(".shopping_cart_badge") == ["1"]

    # 3. 장바구니 → 결제 정보
    browser.click(".shopping_cart_link")
    wait_for_page(browser, "/cart.html", "#checkout")
    assert browser.read_all(".inventory_item_name") == [cheapest]
    browser.click("#checkout")
    browser.fill("#first-name", "Mini")
    browser.fill("#last-name", "Pickle")
    browser.fill("#postal-code", "04524")
    browser.click("#continue")

    # 4. 주문 확인 화면
    wait_for_page(browser, "/checkout-step-two.html", "#finish")
    assert browser.read_all(".inventory_item_name") == [cheapest]
    print("합계:", browser.read_all(".summary_total_label"))

    # 5. Finish는 누르지 않는다 (결제 직전에서 멈춤)
    assert browser.read_all("#finish") == ["Finish"]


def test_login_page_password_is_hidden_from_model(browser):
    """첫 주소는 로그인 상태여도 비밀번호가 적힌 로그인 화면을 보여 준다. 도구 결과에서는 가려져야 한다."""
    login(browser, SITE)
    toolbox = make_toolbox(browser, SITE)
    output = toolbox.execute("navigate", {"url": SAUCEDEMO})
    assert PASSWORD in browser.snapshot()  # 화면에는 정말로 적혀 있다
    assert PASSWORD not in output.content
    assert "[가림]" in output.content
