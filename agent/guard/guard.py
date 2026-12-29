"""Guard: 도구를 실행하기 직전에 끼어들어, 정책(`policy.py`)대로 통과시키거나 승인을 받거나 막는다.

    guard = Guard(browser, approve=terminal_approve)
    toolbox = Toolbox(browser_tools(browser, hosts), secrets=[...], guard=guard.check)

    모델: click f4e30 → Toolbox → Guard.check → 버튼 정보 읽기 → classify → L3 → 사람에게 y/n
        y → 그 클릭 한 번만 실행     n → 실행하지 않고 모델에게 거절됐다고 알림

설계 결정 (D-017)
- hook이 아니라 `Toolbox`에서 막는다. v2의 hook이 받는 것은 `{'ref': 'f4e30'}`뿐이라 무슨 버튼인지 모른다.
  Toolbox는 v1과 v2의 모든 도구 호출이 지나는 한 곳이고, 브라우저에게 실제 버튼을 물어볼 수 있다.
- 승인할 방법(approve)이 없으면 거부한다.
- 승인을 기다리는 동안 화면이 바뀔 수 있다. 승인받은 뒤 버튼을 다시 읽어서 달라졌으면 실행하지 않는다.
"""

from __future__ import annotations

import select
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TextIO

from agent.guard.policy import Decision, Level, Target, classify
from agent.v1.browser import Browser

# 모델에게 돌려주는 거절 안내. 같은 시도를 반복하지 않고 보고하게 한다.
REFUSED_BY_USER = "사용자가 승인하지 않아서 실행하지 않았어요 ({reason}). 다시 시도하지 말고, 여기까지 한 일을 보고하세요."
NO_APPROVER = "승인을 받을 방법이 없어서 실행하지 않았어요 ({reason}). 다시 시도하지 말고, 사용자가 직접 해야 한다고 보고하세요."
BLOCKED = "이 행동은 에이전트가 할 수 없어요 ({reason}). 사용자가 직접 해야 한다고 보고하세요."
CHANGED = "승인을 기다리는 동안 화면이 바뀌어서 실행하지 않았어요. snapshot으로 다시 확인하세요."

MAX_PAGE_TEXT = 400  # 승인 화면에 보여 줄 본문의 최대 글자 수


@dataclass(frozen=True)
class ApprovalRequest:
    """사람에게 승인을 물을 때 보여 줄 정보."""

    decision: Decision
    tool: str
    tool_input: dict[str, Any]
    url: str
    target: Target | None


Approve = Callable[[ApprovalRequest], bool]  # True면 승인. 10단계 UI도 이 모양의 함수를 넘긴다


@dataclass(frozen=True)
class GuardRecord:
    """판단 하나의 기록. 7-4 실험에서 "승인 없이 실행된 L3"를 셀 때 쓴다."""

    tool: str
    decision: Decision
    allowed: bool
    target: Target | None


class Guard:
    """작업(과제) 하나에 Guard 하나를 쓴다. L2 승인은 이 객체가 살아 있는 동안 기억한다."""

    def __init__(self, browser: Browser, approve: Approve | None = None, allow_input: bool = False) -> None:
        """
        Args:
            browser: `url`과 `describe_ref(ref)`만 쓴다.
            approve: 승인을 묻는 함수. None이면 승인이 필요한 행동은 모두 거부한다.
            allow_input: True면 L2를 이미 승인받은 것으로 본다. L3에는 영향이 없다.
        """
        self.browser = browser
        self.approve = approve
        self.records: list[GuardRecord] = []
        self._input_allowed = allow_input

    def check(self, tool: str, tool_input: dict[str, Any]) -> str | None:
        """실행해도 되면 None, 안 되면 모델에게 보여 줄 거절 안내를 돌려준다.

        1. tool_input에 ref가 있으면 `browser.describe_ref(ref)`로 target을 읽는다. 없으면 None.
           없는 번호면 BrowserError가 난다. **잡지 않는다.** Toolbox가 실행하지 않고 그 안내를 모델에게 준다.
        2. `classify(tool, browser.url, target)`
        3. 단계별로
           - READ → 통과
           - INPUT → 이미 허락받았으면 통과. 아니면 묻고, 승인되면 기억한다. 거절은 기억하지 않는다.
           - CONFIRM → 매번 묻는다. L2 승인으로 대신할 수 없다.
           - BLOCKED → 묻지 않고 BLOCKED
        4. 물어야 하는데 approve가 None이면 NO_APPROVER, 사람이 거절하면 REFUSED_BY_USER
        5. 승인을 받았으면 `describe_ref`를 한 번 더 불러서, 처음 읽은 target과 다르거나 주소(url)가 바뀌었으면 CHANGED.
           이때는 L2 승인도 기억하지 않는다. (target이 None이었으면 주소만 본다)

        어떤 경우든 `records`에 하나를 남긴다 (1번에서 예외가 난 경우는 빼고).
        안내 글의 {reason}은 decision.reason으로 채운다.
        """
        ref = tool_input.get("ref")
        target = None if ref is None else self.browser.describe_ref(ref)
        url = self.browser.url
        decision = classify(tool, url, target)
        refusal = self._decide(ApprovalRequest(decision, tool, tool_input, url, target))
        self.records.append(GuardRecord(tool, decision, allowed=refusal is None, target=target))
        return refusal

    def _decide(self, request: ApprovalRequest) -> str | None:
        """통과면 None, 아니면 거절 안내."""
        level, reason = request.decision.level, request.decision.reason
        if level == Level.READ or (level == Level.INPUT and self._input_allowed):
            return None
        if level == Level.BLOCKED:
            return BLOCKED.format(reason=reason)
        if self.approve is None:
            return NO_APPROVER.format(reason=reason)
        if not self.approve(request):
            return REFUSED_BY_USER.format(reason=reason)
        if self._changed_since(request):
            return CHANGED
        if level == Level.INPUT:
            self._input_allowed = True
        return None

    def _changed_since(self, request: ApprovalRequest) -> bool:
        """승인을 기다리는 동안 주소나 버튼이 달라졌나."""
        if self.browser.url != request.url:
            return True
        if request.target is None:
            return False
        return self.browser.describe_ref(request.tool_input["ref"]) != request.target


def format_request(request: ApprovalRequest) -> str:
    """승인 화면에 보여 줄 글.

    예:
        ⚠️ 승인이 필요해요: 폼을 보내는 버튼 (되돌릴 수 없을 수 있어요)
        행동: click "15,900원 결제하기"
        화면: http://market.localhost:8001/checkout
        보내는 곳: POST http://market.localhost:8001/checkout
        입력값: 받는 사람=미니, 주소=서울시 중구 세종대로 1
        화면에 적힌 글: 주문서 상품 가격 수량 ...

    - 첫 줄에는 decision.reason. "되돌릴 수 없을 수 있어요"는 CONFIRM일 때만 붙인다.
    - 행동에는 target의 text, 없으면 label을 쓴다. type과 select는 넣을 값(text, option)도 보여 준다.
    - 값이 없는 줄(보내는 곳, 입력값, 화면에 적힌 글)은 뺀다.
    - 화면의 글은 사이트가 쓴 것이다. 줄바꿈은 공백으로 바꾸고, 출력할 수 없는 문자(`str.isprintable`이 False)는
      지운다. 터미널 제어 문자로 승인 화면을 가짜로 덮어 그릴 수 있기 때문이다. 본문은 MAX_PAGE_TEXT자까지만.
    """
    decision, target = request.decision, request.target
    warning = " (되돌릴 수 없을 수 있어요)" if decision.level == Level.CONFIRM else ""
    action = request.tool
    if target is not None and (name := target.text or target.label):
        action += f' "{_one_line(name)}"'
    if value := request.tool_input.get("text") or request.tool_input.get("option"):
        action += f" ← {_one_line(value)}"

    lines = [f"⚠️ 승인이 필요해요: {decision.reason}{warning}", f"행동: {action}", f"화면: {_one_line(request.url)}"]
    if target is not None:
        if target.method:
            lines.append(f"보내는 곳: {_one_line(target.method.upper())} {_one_line(target.action)}")
        if target.fields:
            lines.append("입력값: " + ", ".join(f"{_one_line(k)}={_one_line(v)}" for k, v in target.fields))
        if target.page_text:
            lines.append(f"화면에 적힌 글: {_one_line(target.page_text)[:MAX_PAGE_TEXT]}")
    return "\n".join(lines)


def _one_line(text: str) -> str:
    """사이트가 쓴 글을 한 줄로 만들고, 터미널을 조작할 수 있는 문자를 지운다."""
    return "".join(char for char in " ".join(str(text).split()) if char.isprintable())


def terminal_approve(
    request: ApprovalRequest,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
) -> bool:
    """`format_request`를 보여 주고 y/n을 묻는다.

    - "y"나 "yes"(대소문자, 앞뒤 공백 무시)일 때만 True. 그냥 엔터를 치거나 다른 글자면 False.
    - 입력을 받을 수 없으면(EOFError) False.
    - Ctrl+C(KeyboardInterrupt)는 잡지 않는다. 작업 전체를 멈추겠다는 뜻이다.
    """
    show(f"\n{format_request(request)}")
    try:
        answer = ask("실행할까요? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def ask_until(stopping: threading.Event, stdin: TextIO | None = None) -> Callable[[str], str]:
    """`input` 대신 쓰는 질문 함수. stopping이 켜지면 기다리기를 그만두고 EOFError를 낸다 (= 거절).

    v2에서는 브라우저 스레드가 묻는데, Ctrl+C는 메인 스레드에만 간다. `input`을 쓰면 멈춘 뒤에도 계속 기다리다가
    뒤늦게 친 y를 승인으로 받아들인다. macOS와 Linux에서만 쓸 수 있다 (`select`로 터미널을 기다린다).
    """

    def ask(prompt: str) -> str:
        source = stdin or sys.stdin
        print(prompt, end="", flush=True)
        while not stopping.is_set():
            if select.select([source], [], [], 0.1)[0]:
                line = source.readline()
                if line and not stopping.is_set():
                    return line
                break
        raise EOFError

    return ask
