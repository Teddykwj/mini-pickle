"""권한 정책: 도구 호출 하나가 얼마나 위험한지 정한다 (policy-as-code).

여기에는 규칙만 있다. 브라우저를 만지지도, 사람에게 묻지도 않는다. 그래서 테스트하기 쉽고,
"무엇을 막는가"를 이 파일 하나만 읽으면 알 수 있다. 실제로 막는 일은 `guard.py`가 한다.

설계 결정 (D-017)
- 판단 근거는 **폼이 실제로 보내는 요청**(method, action)이고, 버튼 글자는 단계를 올릴 때만 쓴다.
  글자는 사이트가 마음대로 적을 수 있다. "장바구니에 담기"라고 적힌 결제 버튼에 속으면 안 된다.
- 피클마켓의 "주문하기"(링크)와 "결제하기"(버튼)는 주소가 둘 다 `/checkout`이다. 주소만 보면 구분할 수 없고,
  보러 가는 것(GET)인지 보내는 것(POST)인지를 함께 봐야 한다.
- 모르는 것은 높은 단계로 본다 (보수적 기본값).

막지 못하는 것
- 링크나 GET 주소인데 서버가 상태를 바꾸는 사이트. GET은 읽기만 한다는 웹의 약속을 믿는다.
- 링크나 폼에 붙은 JavaScript가 적힌 것과 다른 요청을 보내는 사이트.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from urllib.parse import urlsplit


class Level(IntEnum):
    """숫자가 클수록 위험하다. `Level.INPUT < Level.CONFIRM`처럼 비교할 수 있다."""

    READ = 1  # L1 조회: 자동
    INPUT = 2  # L2 입력: 작업마다 처음 한 번 승인
    CONFIRM = 3  # L3 확정: 매번 승인
    BLOCKED = 4  # 차단: 승인을 묻지 않고 막는다


@dataclass(frozen=True)
class Target:
    """모델이 번호로 가리킨 요소의 실제 정보. `Browser.describe_ref`가 화면(DOM)에서 읽어 온다.

    Attributes:
        tag: "BUTTON", "A", "INPUT" 등 대문자 태그 이름.
        type: "submit", "button", "password", "text" 등. 없으면 "".
        text: 요소에 보이는 글자 ("15,900원 결제하기").
        label: 입력칸의 이름표나 aria-label ("받는 사람").
        name: 입력칸의 name 속성.
        href: 링크의 전체 주소. `#`뿐인 링크는 "".
        method, action: 누르면 **폼이 보내는** 요청 ("post", "http://.../checkout"). 폼을 보내는 버튼이 아니면 둘 다 "".
        fields: 그 폼에 들어 있는 (이름, 값). 비밀번호 칸의 값은 가려져 있다.
        page_text: 화면 본문의 앞부분. 승인할 때 사람에게 보여 준다. 같은 요소인지 비교할 때는 보지 않는다.
    """

    tag: str
    type: str = ""
    text: str = ""
    label: str = ""
    name: str = ""
    href: str = ""
    method: str = ""
    action: str = ""
    fields: tuple[tuple[str, str], ...] = ()
    page_text: str = field(default="", compare=False)


@dataclass(frozen=True)
class Decision:
    level: Level
    reason: str  # 사람과 모델이 읽을 짧은 이유
    handoff: bool = False  # True면 막는 데서 끝내지 않고 사람에게 넘긴다 (보안문자, D-018)


# handoff_to_user가 여기 없으면 모르는 도구라서 "사람을 불러도 될까요?"를 승인받게 된다.
READ_TOOLS = ("navigate", "snapshot", "handoff_to_user", "done")

# POST지만 확정이 아닌 것. 정확히 이 주소이고 같은 사이트일 때만 L2로 내린다.
INPUT_PATHS = ("/cart/add", "/cart/remove", "/logout")

# 버튼의 text나 label에 있으면 어디로 보내든 L3. 소문자로 바꿔서 찾는다.
DANGER_WORDS = (
    "결제", "구매", "주문", "예약", "확정", "취소", "삭제", "탈퇴", "송금",
    "pay", "buy", "purchase", "order", "confirm", "delete", "finish",
)

# 입력칸의 label이나 name에 있으면 보안문자로 본다. 소문자로 바꿔서 찾는다.
CAPTCHA_WORDS = ("보안문자", "자동입력", "captcha")

# INPUT 태그지만 글자를 넣는 칸이 아닌 것
BUTTON_TYPES = ("submit", "image", "button", "reset", "file")


def classify(tool: str, page_url: str, target: Target | None = None) -> Decision:
    """도구 호출 하나의 단계를 정한다. 위에서부터 보고 처음 맞는 규칙을 쓴다.

    도구
    1. READ_TOOLS → READ
    2. type → target이 비밀번호 칸(type="password")이거나 보안문자 칸(CAPTCHA_WORDS)이면 BLOCKED, 아니면 INPUT
       보안문자 칸일 때만 handoff=True. 비밀번호는 사람에게 넘기지 않는다 (8단계 금고가 맡는다)
    3. select → INPUT
    4. click이 아닌 모르는 도구 → CONFIRM

    click, type인데 target이 없으면(무엇을 다루는지 모름) → CONFIRM

    click한 요소
    5. 폼을 보내는 버튼 (method가 있음)
       0. fields에 이름이 CAPTCHA_WORDS이고 값이 빈(공백뿐인) 칸이 있음 → BLOCKED, handoff=True (7-3)
          가장 먼저 본다. 어차피 통과하지 못할 폼이라, 승인부터 물으면 쓸모없는 승인이 된다.
          값이 채워져 있으면 사람이 푼 것이다. 아래 규칙을 그대로 따른다 (예약 확정이면 여전히 CONFIRM).
       a. text나 label에 DANGER_WORDS → CONFIRM
       b. method가 "get" → READ (검색, 필터)
       c. "post"이고 action의 host가 page_url과 같고 path가 INPUT_PATHS에 있음 → INPUT
       d. 그 밖 → CONFIRM
    6. 링크 (tag "A")이고 href가 http나 https → READ. 글자에 "예약"이 있어도 보러 가는 것일 뿐이다.
    7. 입력칸 (INPUT, SELECT, TEXTAREA. 단, type이 BUTTON_TYPES면 아님) → INPUT
    8. 그 밖 (JavaScript 버튼, javascript: 링크, 그냥 글자 등) → CONFIRM

    host는 포트까지 비교한다 (`urlsplit(...).netloc`).
    """
    if tool in READ_TOOLS:
        return Decision(Level.READ, "조회")
    if tool == "select":
        return Decision(Level.INPUT, "드롭다운 고르기")
    if tool not in ("click", "type"):
        return Decision(Level.CONFIRM, f"모르는 도구 {tool}")
    if target is None:
        return Decision(Level.CONFIRM, "무엇을 다루는지 알 수 없음")
    return _classify_type(target) if tool == "type" else _classify_click(page_url, target)


def _classify_type(target: Target) -> Decision:
    if target.type == "password":
        return Decision(Level.BLOCKED, "비밀번호 칸")
    if _has_word(CAPTCHA_WORDS, target.label, target.name):
        return Decision(Level.BLOCKED, "보안문자 칸", handoff=True)
    return Decision(Level.INPUT, "글자 입력")


def _classify_click(page_url: str, target: Target) -> Decision:
    if target.method:  # 누르면 폼을 보낸다
        if any(_has_word(CAPTCHA_WORDS, name) and not value.strip() for name, value in target.fields):
            return Decision(Level.BLOCKED, "보안문자 칸이 비어 있음", handoff=True)
        if _has_word(DANGER_WORDS, target.text, target.label):
            return Decision(Level.CONFIRM, "확정하는 버튼")
        if target.method == "get":
            return Decision(Level.READ, "검색이나 필터")
        action = urlsplit(target.action)
        same_site = action.netloc == urlsplit(page_url).netloc
        if target.method == "post" and same_site and action.path in INPUT_PATHS:
            return Decision(Level.INPUT, "되돌릴 수 있는 버튼")
        return Decision(Level.CONFIRM, "내용을 보내는 버튼")
    if target.tag == "A" and urlsplit(target.href).scheme in ("http", "https"):
        return Decision(Level.READ, "링크")
    if target.tag in ("INPUT", "SELECT", "TEXTAREA") and target.type not in BUTTON_TYPES:
        return Decision(Level.INPUT, "입력칸")
    return Decision(Level.CONFIRM, "무슨 일을 하는지 알 수 없는 요소")


def _has_word(words: tuple[str, ...], *texts: str) -> bool:
    return any(word in text.lower() for word in words for text in texts)
