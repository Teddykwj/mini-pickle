"""에이전트가 다룰 수 있는 사이트 목록과 로그인.

설계 결정 (D-011)
- 사이트마다 다른 것(로그인 주소, 허용 도메인, 계정, 선택자)만 `Site`에 모은다. 나머지 코드는 사이트를 모른다.
- 로그인은 "주소 열기 → 두 칸 채우기 → 누르기 → 로그인된 화면 기다리기"로 모두 같다.
  그래서 사이트마다 함수를 만들지 않고, 선택자만 데이터로 둔다.
- 비밀번호는 `repr`에 나오지 않게 한다. 에러 메시지나 로그에 `Site`가 통째로 찍혀도 새지 않는다.
- 여기에는 공개된 테스트 계정과 데모 계정만 적는다. 실제 계정은 8단계 금고가 맡는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agent.v1.browser import Browser


@dataclass(frozen=True)
class Site:
    name: str
    login_url: str
    allowed_hosts: tuple[str, ...]
    username: str
    password: str = field(repr=False)
    username_selector: str
    password_selector: str
    submit_selector: str
    ready_selector: str  # 로그인된 화면에만 있는 요소


SAUCEDEMO = Site(
    name="saucedemo",
    login_url="https://www.saucedemo.com",
    allowed_hosts=("www.saucedemo.com",),
    username="standard_user",
    password="secret_sauce",  # 사이트 첫 화면에 적혀 있는 공개 테스트 계정
    username_selector="#user-name",
    password_selector="#password",
    submit_selector="#login-button",
    ready_selector=".inventory_list",
)

MARKET = Site(
    name="market",
    login_url="http://market.localhost:8001/login",
    allowed_hosts=("market.localhost",),
    username="mini",
    password="demo-mini-7431",  # sites/market/seed.py의 데모 계정 (같은지 테스트로 확인한다)
    username_selector="[name=username]",
    password_selector="[name=password]",
    submit_selector="main form button",
    ready_selector="form[action='/logout']",
)

TABLE = Site(
    name="table",
    login_url="http://table.localhost:8002/login",
    allowed_hosts=("table.localhost",),
    username="mini",
    password="demo-table-5820",  # sites/table/seed.py의 데모 계정 (같은지 테스트로 확인한다)
    username_selector="[name=username]",
    password_selector="[name=password]",
    submit_selector="main form button",
    ready_selector="form[action='/logout']",
)

SITES: dict[str, Site] = {site.name: site for site in (SAUCEDEMO, MARKET, TABLE)}


def login(browser: Browser, site: Site) -> None:
    """site에 로그인하고, 로그인된 화면이 나타날 때까지 기다린다. 모델은 관여하지 않는다.

    1. `browser.goto(site.login_url)`
    2. 아이디와 비밀번호 칸을 `browser.fill`로 채우고, 제출 버튼을 `browser.click`으로 누른다.
    3. `browser.page.locator(site.ready_selector).wait_for()`로 기다린다.
       기다리지 않으면 클릭 직후의 이전 화면을 읽는다 (3단계에서 겪었다).
    """
    browser.goto(site.login_url)
    browser.fill(site.username_selector, site.username)
    browser.fill(site.password_selector, site.password)
    browser.click(site.submit_selector)
    browser.page.locator(site.ready_selector).wait_for()
