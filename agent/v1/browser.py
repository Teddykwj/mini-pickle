"""브라우저 모듈: Playwright를 감싸서 에이전트가 쓸 동작만 노출한다.

설계 결정 (D-006)
- 동기(sync) API를 쓴다. 2단계 루프가 동기라서 그대로 연결된다.
  6단계 MCP 서버는 비동기로 돌기 때문에 그때 비동기 버전이 필요하다 (래퍼가 얇아서 옮기기 쉽다).
- `with Browser(...) as browser:`로 쓴다. 에러가 나도 브라우저가 반드시 닫힌다.
- 요소는 Playwright 선택자 문자열로 가리킨다 (`"#login-button"`, `"text=Login"`, `"[data-test=title]"`).
  4단계에서 스냅샷에 `[ref]` 번호를 붙이고 번호로 가리키는 방식을 그 위에 추가한다.
- Playwright 예외는 `BrowserError`로 감싸고, **다음에 무엇을 하면 되는지** 메시지에 적는다.
  4단계에서는 이 메시지가 그대로 tool_result로 모델에게 간다 (2단계 실험 1의 교훈).

나중에 이 파일에 붙을 것
- 4단계: 스냅샷의 요소에 `[ref]` 번호 붙이기, 번호로 클릭/입력
- 6단계: MCP 서버가 같은 동작을 비동기로 노출
- 8단계: 비밀번호 입력은 금고가 이 모듈의 `fill`을 직접 불러서 하고, 모델에게는 결과만 알린다

사용 예
    with Browser(headless=False) as browser:
        browser.goto("https://www.saucedemo.com")
        browser.fill("#user-name", "standard_user")
        browser.click("#login-button")
        print(browser.snapshot())
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from types import TracebackType
from typing import Any

from playwright.sync_api import Browser as PlaywrightBrowser
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, Playwright, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from agent.guard.policy import CAPTCHA_WORDS, Target

DEFAULT_TIMEOUT_MS = 5_000
ERROR_PAGE_WAIT_MS = 2_000  # 실패한 이동 뒤 오류 페이지를 기다리는 최대 시간
DIAGNOSE_TIMEOUT_MS = 500  # 시간 초과 뒤 원인을 확인할 때 기다리는 최대 시간
SETTLE_QUIET_MS = 300  # 스냅샷이 이만큼 안 변하면 화면이 안정됐다고 본다
SETTLE_POLL_MS = 50  # 스냅샷을 다시 찍는 간격
SETTLE_LIMIT_MS = 3_000  # 계속 변하는 화면(시계, 광고)이라도 이만큼만 기다린다
REF_PATTERN = re.compile(r"(f\d+)?e\d+")  # e95. 페이지를 옮겨 다니거나 iframe 안이면 f1e2처럼 앞이 붙는다
TEXTBOX_LINE = re.compile(r"""^(\s*)- '?textbox "((?:[^"\\]|\\.)*)".*?:(?= |$)""")  # 들여쓰기, 이름
GOTO_ATTEMPTS = 3  # 이동이 앞선 이동에 끊겼을 때 다시 시도하는 최대 횟수


# 번호가 가리킨 요소의 실제 정보를 읽는다 (`describe_ref`). 키는 `Target`의 필드 이름과 같다.
# - 버튼 안의 글자나 아이콘을 가리켜도 감싼 버튼을 본다.
# - form.action은 같은 이름의 입력칸이 가로챌 수 있어서 속성(getAttribute)으로 읽는다.
DESCRIBE_JS = """el => {
  let e = el.closest('button, a, input, select, textarea, label') || el;
  if (e.tagName === 'LABEL' && e.control) e = e.control;
  const clean = s => (s || '').trim();
  const labelOf = x => clean(x.getAttribute('aria-label')) || clean(x.labels && x.labels[0] && x.labels[0].innerText);
  const form = e.form || null;
  const type = e.tagName === 'A' ? '' : clean(e.type);
  const submits = form && ['BUTTON', 'INPUT'].includes(e.tagName) && ['submit', 'image'].includes(type);
  const attr = (own, name) => e.getAttribute(own) ?? form.getAttribute(name);
  const link = e.tagName === 'A' ? e.getAttribute('href') : null;
  const main = document.querySelector('main') || document.body;
  return {
    tag: e.tagName,
    type,
    text: clean(e.innerText) || (['submit', 'button'].includes(type) ? clean(e.value) : ''),
    label: labelOf(e),
    name: clean(e.getAttribute('name')),
    href: link && !link.startsWith('#') ? e.href : '',
    method: submits ? (attr('formmethod', 'method') || 'get').toLowerCase() : '',
    action: submits ? new URL(attr('formaction', 'action') || location.href, document.baseURI).href : '',
    fields: submits ? [...form.elements].filter(x => x.name).map(x =>
      [labelOf(x) || x.name, x.type === 'password' ? '[가림]' : String(x.value)]) : [],
    page_text: clean(main.innerText).slice(0, 2000),
  };
}"""



def mask_captcha(snapshot: str) -> str:
    """스냅샷에서 보안문자 칸에 든 값을 `[가림]`으로 바꾼다. 빈 칸과 다른 줄은 그대로 둔다.

    사람이 푼 뒤의 화면을 찍으면 답이 그대로 나온다 (직접 확인한 줄):
        - textbox "보안문자" [active] [ref=e3]: "4729"   →   - textbox "보안문자" [active] [ref=e3]: [가림]

    - textbox 줄이고, 따옴표 안의 이름에 `CAPTCHA_WORDS`(policy.py)가 있고, 뒤에 값이 있을 때만 바꾼다.
    - `- text: 보안문자` 같은 이름표나 `- img "보안문자 그림"`은 바꾸지 않는다.
    - 칸에 placeholder가 있으면 값이 다음 줄에 `- text: "4729"`로 따로 나온다. 그것도 가린다.
    """
    lines = []
    inside: int | None = None  # 보안문자 칸 안의 줄을 보는 중이면 그 칸의 들여쓰기
    for line in snapshot.split("\n"):
        indent = len(line) - len(line.lstrip())
        if inside is not None and indent > inside:
            if line.lstrip().startswith("- text:"):
                line = f"{line[:indent]}- text: [가림]"
        else:
            inside = None
            box = TEXTBOX_LINE.match(line)
            if box and any(word in box[2].lower() for word in CAPTCHA_WORDS):
                inside = indent
                if line[box.end() :].strip():
                    line = f"{box[0]} [가림]"
        lines.append(line)
    return "\n".join(lines)


class BrowserError(Exception):
    """브라우저 동작이 실패했을 때. 메시지는 사람(4단계부터는 모델)이 읽고 다음 행동을 정할 수 있게 쓴다."""


class Browser:
    """Chromium 하나, 탭(page) 하나를 다루는 얇은 래퍼.

    Playwright 동기 API는 한 스레드에서 한 번에 하나만 켤 수 있다. 그래서 Browser도 동시에 하나만 연다.
    """

    def __init__(
        self,
        headless: bool = True,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
        slow_mo_ms: int = 0,
    ) -> None:
        """
        Args:
            headless: True면 창 없이 실행한다 (테스트용). False면 창이 보인다 (눈으로 확인할 때).
            timeout_ms: 요소를 기다리는 최대 시간. 넘으면 BrowserError.
            slow_mo_ms: 동작마다 이만큼 천천히 실행한다. headed 모드에서 눈으로 따라가기 좋다.

        여기서는 설정만 저장한다. 실제로 브라우저를 띄우는 건 `__enter__`다.
        """
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.slow_mo_ms = slow_mo_ms
        self._playwright: Playwright | None = None
        self._browser: PlaywrightBrowser | None = None
        self._page: Page | None = None

    # ---------- 수명 관리 ----------

    def __enter__(self) -> Browser:
        """Playwright를 시작하고 Chromium, 탭 하나를 연다. 모든 동작의 기본 대기 시간을 `timeout_ms`로 맞춘다."""
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(
                headless=self.headless, slow_mo=self.slow_mo_ms
            )
            self._page = self._browser.new_page()
            self._page.set_default_timeout(self.timeout_ms)
        except BaseException:
            # 여는 도중 실패하면 __exit__가 불리지 않는다. 여기서 직접 정리한다.
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """브라우저와 Playwright를 닫는다. 이미 닫혔거나 열다가 실패했어도 에러 없이 끝난다.

        닫은 뒤에 다른 메서드를 부르면 BrowserError가 나야 한다.
        """
        browser, playwright = self._browser, self._playwright
        self._page = self._browser = self._playwright = None
        try:
            if browser is not None:
                browser.close()
        finally:
            if playwright is not None:
                playwright.stop()
        # None을 돌려주므로 with 블록 안의 에러는 삼키지 않고 그대로 밖으로 나간다

    @property
    def page(self) -> Page:
        """현재 탭. 열리지 않았거나 닫혔으면 BrowserError("브라우저가 열려 있지 않아요 …").

        테스트와 실험에서 Playwright를 직접 만질 때 쓰는 비상구다. 에이전트 도구는 이걸 쓰지 않는다.
        """
        if self._page is None:
            raise BrowserError(
                "브라우저가 열려 있지 않아요. `with Browser() as browser:` 블록 안에서 쓰세요."
            )
        return self._page

    # ---------- 동작 ----------

    @property
    def url(self) -> str:
        """현재 주소. 8단계 금고가 "등록된 사이트에서만 비밀번호 입력"을 확인할 때도 쓴다."""
        return self.page.url

    def catch_up(self) -> None:
        """사람을 기다리는 동안 창에서 일어난 일을 따라잡는다. 부르고 나면 `url`이 실제 주소와 같다.

        동기 Playwright는 파이썬이 `input()`에서 기다리는 동안 브라우저의 소식을 받지 못한다. 그래서 사람이 창에서
        페이지를 옮겨도 `url`은 옛 주소다. 그대로 화면을 읽으면 허용하지 않은 사이트의 내용이 모델에게 간다 (직접 확인).

        - 페이지에 무엇이든 물어보면 밀린 소식이 처리된다 (`page.evaluate("location.href")`로 확인했다).
        - 이동하는 중이면 `page.wait_for_load_state()`로 기다린다. Playwright 예외는 BrowserError로 감싼다.
        """
        for attempt in (1, 2):
            try:
                self.page.evaluate("location.href")
                self.page.wait_for_load_state()
                return
            except PlaywrightError as error:  # 묻는 순간 이동하면 한 번은 실패할 수 있다
                if attempt == 2:
                    raise BrowserError(f"브라우저 창의 상태를 확인하지 못했어요: {_first_line(error)}") from error

    def goto(self, url: str) -> None:
        """주소로 이동하고 페이지가 뜰 때까지 기다린다.

        실패하면 BrowserError. 메시지에 주소와 원인(예: ERR_FILE_NOT_FOUND, 시간 초과)을 넣는다.

        주의: 네트워크 오류(net::ERR_…)로 이동이 실패하면 Chromium이 곧이어 오류 페이지(chrome-error://)로
        한 번 더 이동한다. 그대로 두면 다음 goto가 "interrupted by another navigation"으로 끊긴다.
        그래서 오류 페이지 주소가 될 때까지 기다린 뒤 BrowserError를 낸다. 그래도 드물게(약 1%) 오류 페이지 이동이
        늦게 끼어들 수 있어서, 다음 goto가 그 이유로 끊기면 기다렸다가 다시 시도한다 (`_goto_settled`).
        `wait_for_load_state()`로는 안 된다: 이전 페이지가 이미 load 상태라 바로 돌아온다 (15회 중 9회 실패).
        """
        try:
            self._goto_settled(url)
        except PlaywrightError as error:
            if "net::ERR_" in str(error):
                # 네트워크 오류면 Chromium이 곧이어 오류 페이지로 이동한다. 그 이동이 끝나야 다음 goto가 안전하다.
                # (wait_for_load_state()는 이전 페이지가 이미 load 상태라 바로 돌아와서 소용없다.)
                self._wait_for_error_page()
            raise BrowserError(
                f"페이지로 이동하지 못했어요: {url} ({_first_line(error)}). "
                "주소가 맞는지 확인하세요."
            ) from error

    def click(self, selector: str) -> None:
        """선택자에 맞는 요소 하나를 클릭한다. Playwright가 요소가 보이고 누를 수 있을 때까지 기다려 준다.

        - 시간 안에 누르지 못하면: BrowserError. 원인(없음, 보이지 않음, 비활성화, 가려짐)을 구분하고
          원인에 맞는 다음 행동을 안내한다 (예: 가려졌으면 "팝업을 먼저 닫으세요")
        - 요소가 여러 개면: BrowserError("선택자에 맞는 요소가 {n}개예요: {selector} …")
          더 구체적인 선택자를 쓰라는 안내 포함
        """
        self._act(selector, lambda locator: locator.click())

    def fill(self, selector: str, text: str) -> None:
        """입력칸을 비우고 text를 넣는다. 에러 처리는 `click`과 같다."""
        self._act(selector, lambda locator: locator.fill(text))

    def read_all(self, selector: str) -> list[str]:
        """선택자에 맞는 모든 요소의 보이는 글자를 순서대로 돌려준다. 하나도 없으면 빈 리스트 (에러 아님).

        예: `read_all(".inventory_item_price")` → `["$29.99", "$9.99", ...]`
        """
        return self.page.locator(selector).all_inner_texts()

    # ---------- 관찰 ----------

    def snapshot(self) -> str:
        """페이지의 접근성 트리(aria snapshot)를 YAML 비슷한 문자열로 돌려준다.

        예:
            - heading "Swag Labs" [level=1]
            - textbox "Username"
            - button "Login"

        HTML보다 훨씬 짧고 의미(역할과 이름) 중심이다. 4단계에서 모델이 보는 화면이 이것이다.
        """
        return self.page.locator("body").aria_snapshot()

    def html(self) -> str:
        """페이지 전체 HTML. 스냅샷과 길이를 비교하는 실험용."""
        return self.page.content()

    # ---------- 번호(ref)로 다루기: 4단계, 모델용 (D-007) ----------

    def observe(self) -> str:
        """모델에게 보여 줄 화면. 안정될 때까지 기다린 뒤, 요소마다 번호가 붙은 스냅샷을 돌려준다.

        예:
            URL: https://www.saucedemo.com/inventory.html

            - generic [ref=e94]: $7.99
            - button "Add to cart" [ref=e95] [cursor=pointer]

        - 번호 붙은 스냅샷: `page.locator("body").aria_snapshot(mode="ai")`
        - 기다리기: 스냅샷을 짧은 간격으로 다시 찍어서 `SETTLE_QUIET_MS` 동안 같으면 끝낸다.
          계속 변해도 `SETTLE_LIMIT_MS`가 지나면 마지막 것을 돌려준다 (에러 아님).
          saucedemo에서 클릭 직후 바로 읽으면 새 화면이 0/10, 이렇게 기다리면 10/10이었다.
        - 돌려주기 전에 `mask_captcha`를 거친다 (7-3).
        """
        started = unchanged_since = time.monotonic()
        screen = self._ref_snapshot()
        while True:
            now = time.monotonic()
            if (now - unchanged_since) * 1000 >= SETTLE_QUIET_MS:
                break
            if (now - started) * 1000 >= SETTLE_LIMIT_MS:
                break
            time.sleep(SETTLE_POLL_MS / 1000)
            latest = self._ref_snapshot()
            if latest != screen:
                screen = latest
                unchanged_since = time.monotonic()
        return f"URL: {self.url}\n\n{mask_captcha(screen)}"

    def click_ref(self, ref: str) -> None:
        """`observe()`에 나온 번호의 요소를 클릭한다. 번호는 선택자 `aria-ref=e95`로 찾는다.

        - 번호 모양(`e95`, iframe 안이면 `f1e2`)이 아니면 BrowserError. 모델이 보낸 글자가 그대로
          선택자로 쓰이지 않게 막는다.
        - 지금 화면에 없는 번호면 기다리지 않고 바로 BrowserError. 번호와 함께 "snapshot으로 최신 번호를
          확인하라"고 안내한다.
        - 그 밖의 실패(가려짐, 비활성화 등)는 `click`과 같다.
        """
        self._act(self._ref_selector(ref), lambda locator: locator.click())

    def fill_ref(self, ref: str, text: str) -> None:
        """번호의 입력칸을 비우고 text를 넣는다. 에러 처리는 `click_ref`와 같다."""
        self._act(self._ref_selector(ref), lambda locator: locator.fill(text))

    def select_ref(self, ref: str, option: str) -> None:
        """번호의 드롭다운(`<select>`)에서 화면에 보이는 이름이 option인 항목을 고른다.

        드롭다운이 아니거나 그런 항목이 없으면 기다리지 않고 BrowserError. 고를 수 있는 이름을 모두 알려 준다.
        """
        selector = self._ref_selector(ref)
        choices: list[str] | None = None

        def read_choices(locator: Locator) -> None:
            nonlocal choices
            choices = locator.evaluate(
                "el => el.tagName === 'SELECT' ? [...el.options].map(o => o.label.trim()) : null"
            )

        self._act(selector, read_choices)
        if choices is None:
            raise BrowserError(f"번호 {ref}인 요소는 드롭다운이 아니에요. 입력칸이면 type, 버튼이면 click을 쓰세요.")
        if option not in choices:
            raise BrowserError(f"드롭다운에 {option!r} 항목이 없어요. 고를 수 있는 항목: {', '.join(choices)}")
        self._act(selector, lambda locator: locator.select_option(label=option))

    def describe_ref(self, ref: str) -> Target:
        """번호가 가리킨 요소의 실제 정보. Guard가 누르기 전에 무슨 버튼인지 확인할 때 쓴다 (D-017).

        - 화면을 바꾸지 않는다. `DESCRIBE_JS`를 그 요소에서 실행하고(`locator.evaluate`) 결과로 `Target`을 만든다.
          JS가 준 fields는 리스트의 리스트다. `Target`은 frozen이고 서로 비교하므로 튜플의 튜플로 바꾼다.
        - 번호 확인과 에러 안내는 `click_ref`와 같다 (`_ref_selector`, `_act`).
        """
        found: dict[str, Any] = {}
        self._act(self._ref_selector(ref), lambda locator: found.update(locator.evaluate(DESCRIBE_JS)))
        found["fields"] = tuple((name, value) for name, value in found["fields"])
        return Target(**found)

    # ---------- 내부 ----------

    def _ref_snapshot(self) -> str:
        """요소마다 `[ref=e95]` 번호가 붙은 스냅샷. 찍는 순간 화면이 이동하면 BrowserError."""
        try:
            return self.page.locator("body").aria_snapshot(mode="ai")
        except PlaywrightError as error:
            raise BrowserError(
                f"화면을 읽지 못했어요 ({_first_line(error)}). snapshot()을 다시 시도하세요."
            ) from error

    def _ref_selector(self, ref: str) -> str:
        """번호를 선택자로 바꾼다. 모양이 틀리거나 지금 화면에 없으면 기다리지 않고 BrowserError."""
        if not REF_PATTERN.fullmatch(ref):
            raise BrowserError(
                f"번호 모양이 아니에요: {ref!r}. snapshot에 나온 [ref=f1e12]의 f1e12처럼 번호만 쓰세요."
            )
        selector = f"aria-ref={ref}"
        try:
            found = self.page.locator(selector).count()
        except PlaywrightError as error:
            if "Invalid frame" not in str(error):
                raise BrowserError(f"번호 {ref}를 찾지 못했어요: {_first_line(error)}") from error
            raise BrowserError(
                f"번호 {ref}는 지금 화면의 번호가 아니에요. 지나간 화면의 번호일 수 있어요. 지금 화면은 {self.url}이고, "
                "마지막으로 연 화면의 번호만 쓸 수 있어요. 다른 화면을 조작하려면 그 화면으로 다시 이동하세요."
            ) from error
        if found == 0:
            raise BrowserError(f"번호 {ref}인 요소가 지금 화면에 없어요. {self._ref_hint(ref)}")
        return selector

    def _ref_hint(self, ref: str) -> str:
        """없는 번호를 썼을 때의 안내. 앞부분(f1)만 빠뜨린 것 같으면 그 요소를 보여 준다.

        대신 눌러 주지는 않는다. 이전 화면의 번호일 수도 있어서, 맞는지는 모델이 이름을 보고 정한다.
        """
        similar = re.search(rf"^\s*- (.*\[ref=f\d+{ref}\])", self._ref_snapshot(), re.MULTILINE)
        if similar:
            return f"번호는 앞의 f까지 통째로 써야 해요. 혹시 이 요소인가요? {similar[1]}"
        return "화면이 바뀌었을 수 있으니 snapshot으로 최신 번호를 확인하세요."

    def _goto_settled(self, url: str) -> None:
        """page.goto와 같지만, 앞선 이동이 늦게 끼어들어 끊긴 경우를 견딘다.

        끊기면 끼어든 이동이 끝나기를 기다린다. 이미 목적지에 와 있으면 성공이고, 아니면 다시 간다.
        """
        for attempt in range(1, GOTO_ATTEMPTS + 1):
            try:
                self.page.goto(url)
                return
            except PlaywrightError as error:
                message = str(error)
                if "interrupted by another navigation" not in message or attempt == GOTO_ATTEMPTS:
                    raise
                if 'navigation to "chrome-error://' in message:
                    self._wait_for_error_page()
                else:
                    try:
                        self.page.wait_for_load_state()
                    except PlaywrightError:
                        pass
                if self.page.url == url:
                    return

    def _wait_for_error_page(self) -> None:
        """Chromium이 오류 페이지(chrome-error://)로 이동을 마칠 때까지 잠깐 기다린다. 안 오면 그냥 넘어간다."""
        try:
            self.page.wait_for_url("chrome-error://**", timeout=ERROR_PAGE_WAIT_MS)
        except PlaywrightError:
            pass

    def _act(self, selector: str, action: Callable[[Locator], None]) -> None:
        """요소 하나에 동작을 하고, Playwright 예외를 다음 행동을 알려 주는 BrowserError로 바꾼다."""
        locator = self.page.locator(selector)
        try:
            action(locator)
        except PlaywrightTimeoutError as error:
            reason = self._why_timed_out(selector, locator, str(error))
            raise BrowserError(f"{reason} ({self.timeout_ms}ms 기다림)") from error
        except PlaywrightError as error:
            if "strict mode violation" in str(error):
                raise BrowserError(
                    f"선택자에 맞는 요소가 {locator.count()}개예요: {selector}. "
                    "하나만 가리키도록 더 구체적인 선택자를 쓰세요."
                ) from error
            if "Element is not an <input>" in str(error):
                raise BrowserError(
                    f"글자를 넣을 수 있는 입력칸이 아니에요: {selector}. 드롭다운이면 select, 버튼이면 click을 쓰세요."
                ) from error
            raise BrowserError(f"{selector}에서 동작이 실패했어요: {_first_line(error)}") from error

    def _why_timed_out(self, selector: str, locator: Locator, log: str) -> str:
        """시간 초과의 원인을 구분한다. 요소가 있는데 "찾지 못했어요"라고 하면 다음 행동을 잘못 안내하게 된다."""
        try:
            if locator.count() == 0:
                return (
                    f"요소를 찾지 못했어요: {selector}. "
                    "snapshot()으로 현재 페이지를 확인하고 선택자를 고치세요."
                )
            if not locator.is_visible():
                return (
                    f"요소가 있지만 화면에 보이지 않아요: {selector}. "
                    "snapshot()을 보고 이 요소를 나타나게 하는 동작(메뉴 열기 등)을 먼저 하세요."
                )
            if not locator.is_enabled(timeout=DIAGNOSE_TIMEOUT_MS):
                return (
                    f"요소가 비활성화되어 있어요: {selector}. "
                    "snapshot()을 보고 먼저 채우거나 선택해야 할 항목이 있는지 확인하세요."
                )
        except PlaywrightError:
            pass  # 확인하는 사이에 화면이 바뀌었다. 아래의 일반 안내로 넘어간다.
        if "intercepts pointer events" in log:
            return (
                f"요소가 다른 요소에 가려져 있어요: {selector}. "
                "snapshot()으로 팝업이나 안내창이 떠 있는지 확인하고 먼저 닫으세요."
            )
        return f"시간 안에 동작을 끝내지 못했어요: {selector}. snapshot()으로 현재 페이지를 확인하세요."


def _first_line(error: Exception) -> str:
    """Playwright 에러 메시지는 호출 기록까지 여러 줄이다. 첫 줄만 쓴다."""
    lines = str(error).strip().splitlines()
    return lines[0] if lines else type(error).__name__
