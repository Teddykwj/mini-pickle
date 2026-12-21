"""브라우저 도구: 3단계 Browser를 2단계 Tool로 감싸서 모델에게 준다.

설계 결정 (D-007)
- 도구는 6개뿐이다: navigate, snapshot, click, type, select, done (select는 D-013에서 추가). 모델이 할 수 있는 일이 이 목록으로 제한된다.
- navigate, click, type, select는 동작한 뒤의 새 화면(`browser.observe()`)을 함께 돌려준다.
  모델이 매번 snapshot을 따로 부르지 않아도 되고, 이전 화면을 보고 판단하는 일도 막는다.
- 허용한 사이트(allowed_hosts) 밖으로는 가지 못하고, 밖의 화면 내용은 모델에게 보여 주지 않는다.
  7단계 Guard가 생기기 전까지의 최소 안전장치다.
- 끝낼 때는 done(success, summary)을 부른다. "해냈다"와 "못 했다"를 구분해서 남긴다.

아직 막지 못하는 것
- 새 탭으로 열리는 링크: Browser가 탭 하나만 다뤄서 모델에게는 아무 일도 없는 것처럼 보인다.
- 결제 확정 같은 위험한 클릭: 지금은 시스템 프롬프트로만 막는다. 코드로 막는 건 7단계 Guard다.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from urllib.parse import urlsplit

from agent.v1.browser import Browser, BrowserError
from agent.v1.tools import Tool


def is_allowed(url: str, allowed_hosts: Collection[str]) -> bool:
    """url이 http(s)이고 호스트가 allowed_hosts 중 하나와 **정확히** 같은지.

    - `urllib.parse.urlsplit(url).hostname`으로 비교한다 (포트는 보지 않는다).
    - 문자열 포함 여부로 비교하면 안 된다: `https://www.saucedemo.com.evil.test`나
      `https://evil.test/?x=www.saucedemo.com`이 통과한다.
    - `file://`, `javascript:`, `data:`와 깨진 주소는 False.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and host in allowed_hosts


def browser_tools(browser: Browser, allowed_hosts: Collection[str]) -> list[Tool]:
    """모델에게 줄 도구 6개를 이 순서로 만든다.

    | 이름 | 입력 (모두 필수) | 하는 일 | 돌려주는 것 |
    |---|---|---|---|
    | navigate | url: string | 허용한 주소면 `browser.goto(url)` | 새 화면 |
    | snapshot | 없음 | 화면 다시 읽기 | 지금 화면 |
    | click | ref: string | `browser.click_ref(ref)` | 새 화면 |
    | type | ref: string, text: string | `browser.fill_ref(ref, text)` | 새 화면 |
    | select | ref: string, option: string | `browser.select_ref(ref, option)` | 새 화면 |
    | done | success: boolean, summary: string | 아무 동작도 안 함 (`ends_run=True`) | 짧은 확인 문구 |

    - navigate의 주소가 허용되지 않으면 `goto`를 부르지 않고 BrowserError. 허용한 호스트를 메시지에 적는다.
    - 화면을 돌려주기 전에 `browser.url`이 허용한 사이트인지 확인한다. 링크를 눌러 밖으로 나갔으면
      화면 내용 대신 BrowserError를 내고 "navigate로 돌아오라"고 안내한다.
    - 에러는 잡지 않는다. `Toolbox.execute`가 is_error tool_result로 바꿔 준다.
    - description은 모델이 보는 유일한 설명서다. 언제 쓰는지, ref는 최신 화면의 번호를 쓴다는 점,
      done의 success는 화면에서 확인했을 때만 true라는 점을 적는다.
    """
    allowed = ", ".join(allowed_hosts)

    def screen() -> str:
        if not is_allowed(browser.url, allowed_hosts):
            raise BrowserError(
                f"허용되지 않은 사이트로 나와서 화면을 보여 주지 않아요. navigate로 돌아오세요. 허용한 사이트: {allowed}"
            )
        return browser.observe()

    def navigate(url: str) -> str:
        if not is_allowed(url, allowed_hosts):
            raise BrowserError(f"이동할 수 없는 주소예요: {url}. 허용한 사이트: {allowed}")
        browser.goto(url)
        return screen()

    def click(ref: str) -> str:
        browser.click_ref(ref)
        return screen()

    def type_text(ref: str, text: str) -> str:
        browser.fill_ref(ref, text)
        return screen()

    def select(ref: str, option: str) -> str:
        browser.select_ref(ref, option)
        return screen()

    def done(success: bool, summary: str) -> str:
        return "보고를 받았어요."

    ref_field = {"type": "string", "description": "가장 최근 화면에 나온 요소 번호를 통째로. [ref=e12]이면 e12, [ref=f1e12]이면 f1e12"}
    return [
        Tool(
            "navigate",
            f"주소로 이동하고 새 화면을 돌려준다. 링크나 버튼으로 갈 수 있으면 click을 쓴다. 허용한 사이트: {allowed}",
            _schema(url={"type": "string", "description": "https://로 시작하는 전체 주소"}),
            navigate,
        ),
        Tool(
            "snapshot",
            "지금 화면을 다시 읽는다. 번호가 맞지 않는다는 에러가 났을 때 쓴다. "
            "시작 화면은 과제와 함께 주어지고 navigate, click, type, select는 새 화면을 돌려주므로, 그 뒤에 또 부를 필요가 없다.",
            _schema(),
            screen,
        ),
        Tool(
            "click",
            "번호로 요소 하나를 클릭하고 새 화면을 돌려준다. 화면이 바뀌면 번호도 바뀌므로 최근 화면의 번호를 쓴다.",
            _schema(ref=ref_field),
            click,
        ),
        Tool(
            "type",
            "번호로 입력칸 하나를 비우고 글자를 넣은 뒤 새 화면을 돌려준다.",
            _schema(ref=ref_field, text={"type": "string", "description": "입력할 글자"}),
            type_text,
        ),
        Tool(
            "select",
            "드롭다운(combobox 안에 option이 있는 요소)에서 항목 하나를 고르고 새 화면을 돌려준다. "
            "click으로는 고를 수 없다.",
            _schema(
                ref=ref_field | {"description": "option이 아니라 combobox의 번호를 통째로"},
                option={"type": "string", "description": "고를 항목의 이름. 화면의 option에 적힌 그대로"},
            ),
            select,
        ),
        Tool(
            "done",
            "과제를 끝내고 결과를 보고한다. 다 했거나 더 진행할 수 없을 때 마지막으로 한 번, 다른 도구 없이 혼자 부른다.",
            _schema(
                success={
                    "type": "boolean",
                    "description": "과제를 해낸 것을 화면에서 확인했을 때만 true. 못 했거나 확실하지 않으면 false",
                },
                summary={"type": "string", "description": "사용자에게 보여 줄 결과. 한 일과 못 한 일, 질문의 답"},
            ),
            done,
            ends_run=True,
        ),
    ]


def _schema(**properties: dict[str, Any]) -> dict[str, Any]:
    """모든 입력이 필수인 JSON Schema."""
    return {"type": "object", "properties": properties, "required": list(properties)}
