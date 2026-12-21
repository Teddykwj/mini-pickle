"""agent/v1/browser.py 테스트. 인터넷 없이 로컬 HTML 파일로 확인한다.

진짜 Chromium을 headless로 띄운다 (가짜가 아니다). 브라우저를 띄우는 데 1초쯤 걸려서
대부분의 테스트는 브라우저 하나를 같이 쓴다 (`browser` fixture, 모듈 단위).
"""

import re
import time
from pathlib import Path

import pytest

from agent.v1.browser import SETTLE_LIMIT_MS, Browser, BrowserError

SHOP_HTML = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>피클마켓</title>
<style>.hidden { display: none; }</style></head>
<body>
  <h1>피클마켓</h1>
  <label for="q">검색어</label>
  <input id="q" type="text">
  <ul>
    <li class="item"><span class="name">텀블러</span> <span class="price">12000</span></li>
    <li class="item"><span class="name">머그컵</span> <span class="price">8000</span></li>
  </ul>
  <button id="add">담기</button>
  <button class="dup">같은 버튼</button>
  <button class="dup">같은 버튼</button>
  <p id="status">장바구니: 0개</p>
  <div class="hidden"><span class="secret">숨은 글자</span></div>
  <script>
    let count = 0;
    document.getElementById("add").onclick = () => {
      count += 1;
      document.getElementById("status").textContent = "장바구니: " + count + "개";
    };
  </script>
</body></html>
"""


@pytest.fixture(scope="module")
def shop_url(tmp_path_factory) -> str:
    path: Path = tmp_path_factory.mktemp("site") / "shop.html"
    path.write_text(SHOP_HTML, encoding="utf-8")
    return path.as_uri()


@pytest.fixture(scope="module")
def browser():
    # 실패 테스트가 오래 걸리지 않게 대기 시간을 짧게 둔다
    with Browser(headless=True, timeout_ms=1_000) as b:
        yield b


@pytest.fixture
def shop(browser, shop_url):
    """매 테스트마다 페이지를 새로 연다 (앞 테스트의 클릭이 남지 않게)."""
    browser.goto(shop_url)
    return browser


# ---------- 이동 ----------


def test_goto_changes_url(shop, shop_url):
    assert shop.url == shop_url


def test_goto_missing_file_raises_browser_error(browser):
    with pytest.raises(BrowserError) as error:
        browser.goto("file:///no/such/file.html")
    assert "file:///no/such/file.html" in str(error.value)


def test_goto_works_after_failed_goto(browser, shop_url):
    """실패한 이동 뒤에 Chromium이 오류 페이지로 한 번 더 이동한다. 그게 다음 goto를 끊으면 안 된다.

    타이밍에 따라 가끔만 실패하는 경쟁 상태라서 여러 번 반복한다.
    (`wait_for_load_state()`로 기다리는 구현은 이 테스트를 대부분 통과하지 못한다.)
    """
    for _ in range(10):
        with pytest.raises(BrowserError):
            browser.goto("file:///no/such/file.html")
        browser.goto(shop_url)
        assert browser.url == shop_url


# ---------- 관찰 ----------


def test_snapshot_shows_roles_and_names(shop):
    snap = shop.snapshot()
    assert '- heading "피클마켓"' in snap
    assert '- button "담기"' in snap
    assert '- textbox "검색어"' in snap  # label과 연결된 입력칸은 이름이 붙는다


def test_snapshot_hides_invisible_elements(shop):
    assert "숨은 글자" not in shop.snapshot()


def test_snapshot_is_much_shorter_than_html(shop):
    """3단계 실험의 축소판. 스냅샷에는 script, style, 속성이 없다."""
    assert len(shop.snapshot()) < len(shop.html()) / 2


def test_html_returns_page_source(shop):
    assert "<h1>피클마켓</h1>" in shop.html()


# ---------- 동작 ----------


def test_click_runs_page_script(shop):
    shop.click("#add")
    shop.click("#add")
    assert '장바구니: 2개' in shop.snapshot()


def test_fill_sets_input_value(shop):
    shop.fill("#q", "텀블러")
    shop.fill("#q", "머그컵")  # 덮어쓴다 (이어 붙이지 않는다)
    assert shop.page.input_value("#q") == "머그컵"


def test_read_all_returns_texts_in_order(shop):
    assert shop.read_all(".price") == ["12000", "8000"]


def test_read_all_without_match_is_empty(shop):
    assert shop.read_all(".no-such-class") == []


# ---------- 에러 메시지 (4단계에서 모델이 읽는다) ----------


def test_click_missing_element_raises_helpful_error(shop):
    with pytest.raises(BrowserError) as error:
        shop.click("#no-such-button")
    message = str(error.value)
    assert "#no-such-button" in message
    assert "snapshot" in message  # 다음 행동 안내


def test_click_ambiguous_selector_raises_helpful_error(shop):
    with pytest.raises(BrowserError) as error:
        shop.click(".dup")
    message = str(error.value)
    assert ".dup" in message
    assert "2" in message  # 몇 개가 걸렸는지


def test_fill_missing_element_raises_browser_error(shop):
    with pytest.raises(BrowserError):
        shop.fill("#no-such-input", "텀블러")


# 요소가 있는데도 못 누르는 경우. "찾지 못했어요, 선택자를 고치세요"라고 하면 모델이 엉뚱한 선택자를 찾아 헤맨다.


def _click_error(shop, script: str) -> str:
    shop.page.evaluate(script)
    with pytest.raises(BrowserError) as error:
        shop.click("#add")
    message = str(error.value)
    assert "#add" in message
    assert "찾지 못했어요" not in message
    return message


def test_click_covered_element_says_covered(shop):
    message = _click_error(
        shop,
        """() => { const d = document.createElement("div");
            d.style = "position:fixed; inset:0; background:white"; document.body.append(d); }""",
    )
    assert "가려져" in message
    assert "snapshot" in message


def test_click_hidden_element_says_not_visible(shop):
    message = _click_error(shop, '() => { document.getElementById("add").style.display = "none"; }')
    assert "보이지 않아요" in message


def test_click_disabled_element_says_disabled(shop):
    message = _click_error(shop, '() => { document.getElementById("add").disabled = true; }')
    assert "비활성화" in message


# ---------- 번호(ref)로 다루기 ----------


def ref_of(screen: str, line_part: str, nth: int = 0) -> str:
    """화면에서 line_part가 들어간 줄의 번호를 꺼낸다."""
    lines = [line for line in screen.splitlines() if line_part in line]
    return re.search(r"\[ref=(\w+)\]", lines[nth]).group(1)


def test_observe_shows_url_and_refs(shop, shop_url):
    screen = shop.observe()
    assert screen.startswith(f"URL: {shop_url}")
    assert ref_of(screen, 'button "담기"')


def test_click_ref_distinguishes_same_named_buttons(shop):
    """이름이 같은 버튼도 번호로는 구분된다 (saucedemo의 "Add to cart" 6개)."""
    shop.page.evaluate(
        """() => document.querySelectorAll(".dup").forEach((b, i) => {
            b.onclick = () => { document.getElementById("status").textContent = "눌림: " + i; }; })"""
    )
    shop.click_ref(ref_of(shop.observe(), 'button "같은 버튼"', nth=1))
    assert "눌림: 1" in shop.snapshot()


def test_fill_ref_sets_input_value(shop):
    shop.fill_ref(ref_of(shop.observe(), 'textbox "검색어"'), "머그컵")
    assert shop.page.input_value("#q") == "머그컵"


def test_observe_waits_for_delayed_change(shop):
    """SPA처럼 클릭하고 조금 뒤에 화면이 바뀌어도 새 화면을 돌려준다."""
    shop.page.evaluate(
        """() => { document.getElementById("add").onclick = () =>
            setTimeout(() => { document.getElementById("status").textContent = "새 화면"; }, 150); }"""
    )
    shop.click("#add")
    assert "새 화면" in shop.observe()


def test_observe_does_not_wait_forever(shop):
    shop.page.evaluate(
        """() => { let n = 0; setInterval(() => {
            document.getElementById("status").textContent = "시계 " + n++; }, 50); }"""
    )
    start = time.monotonic()
    assert "시계" in shop.observe()
    assert time.monotonic() - start < SETTLE_LIMIT_MS / 1000 + 1.5


def test_unknown_ref_fails_fast_with_help(shop):
    shop.observe()
    start = time.monotonic()
    with pytest.raises(BrowserError) as error:
        shop.click_ref("e9999")
    assert time.monotonic() - start < 0.5  # timeout(1초)을 다 기다리지 않는다
    assert "e9999" in str(error.value)
    assert "혹시" not in str(error.value)  # 비슷한 번호가 없으면 추측하지 않는다
    assert "snapshot" in str(error.value)


def test_ref_without_prefix_gets_suggestion(shop, shop_url):
    """페이지를 옮겨 다니면 번호가 f1e5처럼 된다. 앞을 빼고 e5라고 쓰면 맞는 번호를 알려 주되, 대신 누르지는 않는다."""
    ref = ""
    for _ in range(3):
        ref = ref_of(shop.observe(), 'button "담기"')
        if ref.startswith("f"):
            break
        shop.goto(shop_url)
    assert ref.startswith("f"), "앞부분이 붙은 번호가 나오지 않았어요"
    with pytest.raises(BrowserError) as error:
        shop.click_ref(ref[ref.index("e") :])
    assert f'button "담기" [ref={ref}]' in str(error.value)
    # snapshot()은 Playwright의 번호를 초기화하므로 여기서는 글자만 읽는다
    assert shop.read_all("#status") == ["장바구니: 0개"]
    shop.click_ref(ref)  # 알려 준 번호는 바로 쓸 수 있다
    assert shop.read_all("#status") == ["장바구니: 1개"]


def test_ref_of_previous_page_is_explained(shop, shop_url):
    """화면 여러 개를 연 뒤 지나간 화면의 번호를 쓰면, Playwright 원문 대신 이유와 지금 주소를 알려 준다."""
    shop.goto(shop_url)
    old = ref_of(shop.observe(), 'button "담기"')
    shop.goto(shop_url + "?second")
    shop.observe()
    start = time.monotonic()
    for act in (shop.click_ref, lambda ref: shop.fill_ref(ref, "x"), lambda ref: shop.select_ref(ref, "x")):
        with pytest.raises(BrowserError) as error:
            act(old)
        assert "지나간 화면" in str(error.value) and "?second" in str(error.value)
        assert "Invalid frame" not in str(error.value)
    assert time.monotonic() - start < 1
    assert shop.read_all("#status") == ["장바구니: 0개"]


# ---------- 드롭다운 ----------


@pytest.fixture
def sort_ref(shop):
    """드롭다운을 하나 추가하고 번호를 준다. 고르면 #status에 고른 값이 나온다."""
    shop.page.evaluate(
        """() => {
            document.body.insertAdjacentHTML("beforeend",
                "<label>정렬 <select id=sort><option value=a>기본순</option><option value=b>가격 낮은 순</option></select></label>");
            document.getElementById("sort").onchange = (e) => {
                document.getElementById("status").textContent = "정렬: " + e.target.value; };
        }"""
    )
    return ref_of(shop.observe(), 'combobox "정렬"')


def test_select_ref_picks_option_by_visible_name(shop, sort_ref):
    shop.select_ref(sort_ref, "가격 낮은 순")
    assert 'option "가격 낮은 순" [selected]' in shop.observe()
    assert shop.read_all("#status") == ["정렬: b"]  # 사이트의 change 이벤트도 일어난다


def test_select_ref_unknown_option_lists_choices(shop, sort_ref):
    start = time.monotonic()
    with pytest.raises(BrowserError) as error:
        shop.select_ref(sort_ref, "리뷰순")
    assert time.monotonic() - start < 0.5
    assert "기본순" in str(error.value) and "가격 낮은 순" in str(error.value)
    assert shop.read_all("#status") == ["장바구니: 0개"]


def test_select_and_fill_point_to_each_other(shop, sort_ref):
    """입력칸에 select를, 드롭다운에 fill을 쓰면 맞는 동작을 알려 준다."""
    with pytest.raises(BrowserError, match="드롭다운이 아니에요"):
        shop.select_ref(ref_of(shop.observe(), 'textbox "검색어"'), "기본순")
    with pytest.raises(BrowserError, match="드롭다운이면 select"):
        shop.fill_ref(sort_ref, "가격 낮은 순")


@pytest.mark.parametrize("ref", ["#add", "", "e1 >> button", "text=담기", "e1\n"])
def test_ref_must_look_like_a_ref(shop, ref):
    """모델이 보낸 글자가 선택자로 쓰이면 안 된다."""
    shop.observe()
    with pytest.raises(BrowserError):
        shop.click_ref(ref)
    with pytest.raises(BrowserError):
        shop.fill_ref(ref, "x")
    assert "장바구니: 0개" in shop.snapshot()
