"""agent/v1/browser.py 테스트. 인터넷 없이 로컬 HTML 파일로 확인한다.

진짜 Chromium을 headless로 띄운다 (가짜가 아니다). 브라우저를 띄우는 데 1초쯤 걸려서
대부분의 테스트는 브라우저 하나를 같이 쓴다 (`browser` fixture, 모듈 단위).
"""

from pathlib import Path

import pytest

from agent.v1.browser import Browser, BrowserError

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
