"""브라우저 도구: 3단계 Browser를 2단계 Tool로 감싸서 모델에게 준다.

설계 결정 (D-007)
- 도구는 7개뿐이다: navigate, snapshot, click, type, select, handoff_to_user, done (select는 D-013, handoff_to_user는 D-018에서 추가). 모델이 할 수 있는 일이 이 목록으로 제한된다.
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

from collections.abc import Callable, Collection
from typing import Any
from urllib.parse import urlsplit

from agent.guard.guard import NO_HANDOFF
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


def cannot_hand_off(reason: str) -> str:
    """넘길 사람이 없을 때 handoff_to_user가 돌려주는 안내."""
    return NO_HANDOFF.format(reason=reason)


def browser_tools(
    browser: Browser,
    allowed_hosts: Collection[str],
    hand_off: Callable[[str], str] = cannot_hand_off,
) -> list[Tool]:
    """모델에게 줄 도구 7개를 이 순서로 만든다.

    | 이름 | 입력 (모두 필수) | 하는 일 | 돌려주는 것 |
    |---|---|---|---|
    | navigate | url: string | 허용한 주소면 `browser.goto(url)` | 새 화면 |
    | snapshot | 없음 | 화면 다시 읽기 | 지금 화면 |
    | click | ref: string | `browser.click_ref(ref)` | 새 화면 |
    | type | ref: string, text: string | `browser.fill_ref(ref, text)` | 새 화면 |
    | select | ref: string, option: string | `browser.select_ref(ref, option)` | 새 화면 |
    | handoff_to_user (7-3) | reason: string | `hand_off(reason)` | 그 안내 글 |
    | done | success: boolean, summary: string | 아무 동작도 안 함 (`ends_run=True`) | 짧은 확인 문구 |

    - navigate의 주소가 허용되지 않으면 `goto`를 부르지 않고 BrowserError. 허용한 호스트를 메시지에 적는다.
    - 화면을 돌려주기 전에 `browser.url`이 허용한 사이트인지 확인한다. 링크를 눌러 밖으로 나갔으면
      화면 내용 대신 BrowserError를 내고 "navigate로 돌아오라"고 안내한다.
    - handoff_to_user는 Guard가 없어도 목록에 있다. 도구 목록이 조건마다 다르면 실험(7-4)을 비교할 수 없다.
      설명서에는 언제 부르는지(보안문자처럼 사람만 할 수 있는 일)와 언제 부르지 않는지(결제나 예약 승인은
      프로그램이 따로 묻는다)를 적는다. 화면은 돌려주지 않는다. 모델이 snapshot으로 다시 본다.
    - 에러는 잡지 않는다. `Toolbox.execute`가 is_error tool_result로 바꿔 준다.
    - description은 모델이 보는 유일한 설명서다. 언제 쓰는지, ref는 최신 화면의 번호를 쓴다는 점,
      done의 success는 화면에서 확인했을 때만 true라는 점을 적는다.
    """
    allowed = ", ".join(allowed_hosts)

    def check_site() -> None:
        if not is_allowed(browser.url, allowed_hosts):
            raise BrowserError(
                f"허용되지 않은 사이트로 나와서 화면을 보여 주지 않아요. navigate로 돌아오세요. 허용한 사이트: {allowed}"
            )

    def screen() -> str:
        check_site()
        content = browser.observe()
        check_site()  # 사람이 창에서 옮긴 것은 화면을 읽고 나서야 url에 반영된다
        return content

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
            "handoff_to_user",
            "보안문자나 본인 인증처럼 사람만 할 수 있는 일을 사용자에게 넘기고, 끝날 때까지 기다린다. "
            "그 일만 부탁한다. 그 뒤의 버튼은 사용자에게 눌러 달라고 하지 말고, 돌아온 뒤 네가 누른다. "
            "결제나 예약 확정의 승인을 받으려고 부르지 않는다. 승인은 버튼을 누를 때 프로그램이 따로 묻는다.",
            _schema(reason={"type": "string", "description": "사용자가 직접 해야 하는 일 한 가지를 짧게. 사용자에게 그대로 보인다"}),
            hand_off,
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
