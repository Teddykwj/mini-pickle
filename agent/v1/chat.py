"""개발용 대화 CLI: llm.py를 터미널에서 직접 써 보는 도구.

실행
    uv run python -m agent.v1.chat                      # 스트리밍 켜짐
    uv run python -m agent.v1.chat --no-stream          # 한 번에 받기
    uv run python -m agent.v1.chat --system "해적 말투로"

명령어
    /reset          대화 기록 비우기 (무상태 확인용)
    /system 내용     system 프롬프트 바꾸기. 내용 없이 쓰면 system 없애기
    /quit           종료 (Ctrl+D, Ctrl+C도 종료)

설계 결정 (D-003)
- 대화 기록은 이 파일이 들고 있다. llm.py는 기록을 받아 응답만 돌려준다 (D-002).
- assistant 턴에는 `response.content`(블록 전체)를 넣는다. 2단계에서 tool_use 블록을
  기록에 그대로 남겨야 하므로 지금부터 같은 방식을 쓴다.
- 스트리밍은 기본으로 켜고 `--no-stream`으로 끌 수 있다.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable

import anthropic
from anthropic.types import Message, MessageParam
from dotenv import load_dotenv

from agent.v1.llm import LLM, text_of

HELP = "명령어: /reset 기록 비우기 | /system 내용 system 바꾸기 | /quit 종료"


class Quit(Exception):
    """`/quit`을 입력하면 발생한다. main 루프가 받아서 종료한다."""


def run_turn(
    llm: LLM,
    messages: list[MessageParam],
    user_text: str,
    stream: bool,
    on_text: Callable[[str], None],
) -> Message:
    """대화 한 턴을 처리한다. `messages`를 직접 수정한다 (기록의 주인은 호출하는 쪽).

    1. `messages`에 user 턴을 추가한다.
    2. `stream`이 True면 `llm.stream(messages, on_text)`, False면 `llm.send(messages)`를 부른다.
    3. `messages`에 assistant 턴을 추가한다. content는 `response.content`(블록 전체)다.
    4. 응답을 돌려준다.

    LLM 호출이 예외를 내면, 1에서 추가한 user 턴을 다시 빼서 기록을 호출 전 상태로
    되돌린 뒤 예외를 그대로 다시 낸다. (답이 없는 user 턴이 기록에 남지 않게)
    """
    messages.append({"role": "user", "content": user_text})
    try:
        if stream:
            response = llm.stream(messages, on_text)
        else:
            response = llm.send(messages)
    except BaseException:  # Ctrl+C(KeyboardInterrupt)도 Exception이 아니라서 BaseException으로 받는다
        messages.pop()  # 답 없는 user 턴을 남기지 않는다
        raise

    messages.append({"role": "assistant", "content": response.content})
    return response


def handle_command(line: str, llm: LLM, messages: list[MessageParam]) -> str:
    """'/'로 시작하는 명령을 처리하고, 화면에 보여 줄 안내문을 돌려준다.

    - `/reset`: `messages`를 제자리에서 비운다 (새 리스트를 만들지 않는다).
    - `/system 내용`: `llm.system`을 내용으로 바꾼다. 내용이 없으면 None으로 바꾼다.
    - `/quit`: `Quit`을 발생시킨다.
    - 그 밖의 명령: 아무것도 바꾸지 않고 사용법 안내문을 돌려준다.
    """
    command, _, argument = line.strip().partition(" ")
    argument = argument.strip()

    if command == "/reset":
        messages.clear()
        return "(기록을 비웠어요. 이제 모델은 앞의 대화를 몰라요.)"
    if command == "/system":
        llm.system = argument or None
        if llm.system is None:
            return "(system 프롬프트를 없앴어요.)"
        return f"(system 프롬프트: {llm.system})"
    if command == "/quit":
        raise Quit
    return HELP


def format_stats(turn: int, response: Message, llm: LLM) -> str:
    """턴마다 출력할 한 줄 통계를 만든다.

    형식: `[turn 3] in=152 out=38 | 누적 $0.000035`
    - in/out은 이번 응답의 usage
    - 누적 비용은 `llm.total_cost`, 소수점 아래 6자리
    """
    usage = response.usage
    return (
        f"[turn {turn}] in={usage.input_tokens} out={usage.output_tokens}"
        f" | 누적 ${llm.total_cost:.6f}"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """명령줄 인자를 읽는다.

    돌려주는 값의 속성
    - `.stream` (bool): 기본 True. `--no-stream`을 주면 False.
    - `.system` (str | None): 기본 None. `--system 내용`으로 시작 system 프롬프트를 준다.
    """
    parser = argparse.ArgumentParser(description="mini-pickle 개발용 대화 CLI")
    parser.add_argument(
        "--no-stream",
        dest="stream",
        action="store_false",
        help="스트리밍을 끄고 답을 한 번에 받는다",
    )
    parser.add_argument("--system", default=None, help="시작 system 프롬프트")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """대화 루프.

    1. `.env`를 읽고(`load_dotenv`), `MODEL_DEV` 모델로 LLM을 만든다.
    2. 입력을 받는다. 빈 줄은 무시한다.
    3. '/'로 시작하면 `handle_command`, 아니면 `run_turn` 후 `format_stats`를 출력한다.
    4. `Quit`, Ctrl+D(EOFError), Ctrl+C(KeyboardInterrupt)를 받으면 종료한다.
    5. API 에러가 나면 메시지만 보여 주고 대화를 이어 간다 (프로그램이 죽지 않게).
    """
    args = parse_args(argv)
    load_dotenv()
    model = os.environ.get("MODEL_DEV")
    if not model:
        raise SystemExit(".env에 MODEL_DEV가 없어요. .env.example을 참고해서 채워 주세요.")
    llm = LLM(model=model, system=args.system)
    messages: list[MessageParam] = []
    turn = 0

    print(f"모델: {llm.model} | 스트리밍: {'켬' if args.stream else '끔'}")
    print(HELP)

    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue

        if line.startswith("/"):
            try:
                print(handle_command(line, llm, messages))
            except Quit:
                break
            continue

        try:
            response = run_turn(
                llm,
                messages,
                line,
                stream=args.stream,
                on_text=lambda text: print(text, end="", flush=True),
            )
        except KeyboardInterrupt:
            print("\n(이번 답을 취소했어요.)")
            continue
        except anthropic.APIError as error:
            print(f"\n(API 에러: {error}. 이번 질문은 기록에서 뺐어요.)")
            continue

        if args.stream:
            print()  # 스트리밍으로 찍은 답 뒤에 줄바꿈
        else:
            print(text_of(response))
        turn += 1
        print(format_stats(turn, response, llm))

    usage = llm.total_usage
    print(f"종료합니다. 총 in={usage.input_tokens} out={usage.output_tokens}, ${llm.total_cost:.6f}")


if __name__ == "__main__":
    main()
