"""agent/v1/browser_tools.py 테스트. 브라우저를 띄우지 않고 FakeBrowser로 "무엇을 불렀나"만 본다."""

import pytest

from agent.v1.browser import BrowserError
from agent.v1.browser_tools import browser_tools, is_allowed
from agent.v1.tools import Toolbox
from tests.fakes import FakeBrowser

HOSTS = ("shop.test",)


@pytest.fixture
def browser():
    return FakeBrowser(url="https://shop.test/")


@pytest.fixture
def toolbox(browser):
    return Toolbox(browser_tools(browser, HOSTS))


# ---------- 허용한 사이트 ----------


@pytest.mark.parametrize("url", ["https://shop.test", "http://shop.test/a?b=1", "https://SHOP.test:8443/"])
def test_allowed_urls(url):
    assert is_allowed(url, HOSTS) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.test/",
        "https://shop.test.evil.test/",
        "https://evil.test/?next=shop.test",
        "https://shop.test@evil.test/",
        "https://sub.shop.test/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "shop.test",
        "http://[깨진 주소",
        "",
    ],
)
def test_blocked_urls(url):
    assert is_allowed(url, HOSTS) is False


def test_navigate_to_blocked_site_never_reaches_browser(toolbox, browser):
    output = toolbox.execute("navigate", {"url": "https://evil.test/"})
    assert output.is_error
    assert "shop.test" in output.content  # 어디로 갈 수 있는지 알려 준다
    assert browser.calls == []


def test_screen_outside_allowed_site_is_not_shown(toolbox, browser):
    """링크를 눌러 밖으로 나간 경우. 화면 내용은 감추고, 돌아올 방법을 알려 준다."""
    browser.url_after_click = "https://evil.test/"
    output = toolbox.execute("click", {"ref": "e1"})
    assert output.is_error
    assert browser.screen not in output.content
    assert "navigate" in output.content
    assert toolbox.execute("snapshot", {}).is_error


def test_site_is_checked_again_after_reading(toolbox, browser):
    """사람이 창에서 옮긴 주소는 화면을 읽는 동안에야 알게 된다."""

    def observe():
        browser.url = "https://evil.test/"
        return "바깥 화면"

    browser.observe = observe
    output = toolbox.execute("snapshot", {})
    assert output.is_error and "바깥 화면" not in output.content


# ---------- 도구 7개 ----------


def test_tool_names_and_schemas(toolbox):
    params = toolbox.params()
    assert [p["name"] for p in params] == ["navigate", "snapshot", "click", "type", "select", "handoff_to_user", "done"]
    for param in params:
        schema = param["input_schema"]
        assert schema["type"] == "object"
        assert set(schema.get("required", [])) == set(schema.get("properties", {}))
        assert len(param["description"]) >= 20  # 설명서는 성능이다 (2단계 실험 1)
    done = params[-1]["input_schema"]["properties"]
    assert done["success"]["type"] == "boolean"


@pytest.mark.parametrize(
    "name, tool_input, call",
    [
        ("navigate", {"url": "https://shop.test/cart"}, ("goto", "https://shop.test/cart")),
        ("click", {"ref": "e5"}, ("click_ref", "e5")),
        ("type", {"ref": "e7", "text": "텀블러"}, ("fill_ref", "e7", "텀블러")),
        ("select", {"ref": "e9", "option": "가격 낮은 순"}, ("select_ref", "e9", "가격 낮은 순")),
    ],
)
def test_actions_return_new_screen(toolbox, browser, name, tool_input, call):
    output = toolbox.execute(name, tool_input)
    assert not output.is_error
    assert browser.calls == [call, ("observe",)]  # 동작 먼저, 그다음 화면 읽기
    assert output.content == browser.screen


def test_snapshot_returns_screen(toolbox, browser):
    assert toolbox.execute("snapshot", {}).content == browser.screen
    assert browser.calls == [("observe",)]


def test_browser_error_reaches_model(toolbox, browser):
    browser.error = BrowserError("가려져 있어요")
    output = toolbox.execute("click", {"ref": "e5"})
    assert output.is_error
    assert "가려져 있어요" in output.content


def test_only_done_ends_run_and_it_does_nothing(toolbox, browser):
    output = toolbox.execute("done", {"success": True, "summary": "담았어요"})
    assert not output.is_error
    assert browser.calls == []
    assert [p["name"] for p in toolbox.params() if toolbox.ends_run(p["name"])] == ["done"]
