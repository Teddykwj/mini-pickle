# Mini Pickle

웹 작업을 대신 수행하는 브라우저 에이전트. 학습 목적의 개인 포트폴리오 프로젝트.
목표: 승인 없이 위험한 행동을 하지 않고, 결과를 검증해서 보고하며, 비밀번호를 AI 모델에 노출하지 않는 에이전트.

진행 계획은 `docs/ROADMAP.md`를 따른다. 작업을 시작하기 전에 현재 단계를 확인할 것.

## 나에 대해
- 에이전트 개발은 처음이다. ROADMAP 순서대로 공부하면서 진행한다.
- Python에는 익숙하다. tool use, Playwright, MCP, Agent SDK는 처음이다.
- 설명은 한국어로, 실행 순서대로 단계별 중간 결과를 보여 주는 방식을 선호한다.

## 작업 규칙 (중요)
- 연습용 스크립트는 따로 만들지 않는다. 단계마다 mini-pickle의 실제 부품을 만들면서 배운다.
- ROADMAP에서 ✍️ 표시된 부분과 `agent/`, `mcp_servers/` 폴더의 핵심 로직(함수 몸통)은 내가 직접 작성한다.
  - 이 영역에서는 코드를 대신 쓰지 말고 개념 설명, 힌트, 리뷰만 해 줘.
  - 내가 "직접 써 줘"라고 명시하면 그때만 작성한다.
- 뼈대(파일, 함수 시그니처, docstring, 실패하는 테스트)는 나와 의논해서 정한다.
  - 선택지와 장단점을 먼저 보여 주고, 내가 정하면 그때 뼈대를 작성한다. 함수 몸통은 `raise NotImplementedError`로 비워 둔다.
- 🤖 표시된 부분(`sites/`, `ui/`, `bench/runner.py`, `bench/report.py`, Docker, 트레이싱 설정, 테스트 초안)은 작성해도 된다.
- 코드를 쓰기 전에 무엇을 왜 하는지 3줄 이내로 먼저 설명한다.
- 새 개념이 나오면 `docs/learning-notes.md`에 한 단락으로 정리해 줘.
- 설계 결정을 함께 내리면 `docs/decisions.md`에 양식대로 한 건 추가해 줘.
- 단계를 마칠 때는 ROADMAP의 "단계 마무리 체크리스트"를 같이 점검해 줘. 단, 회고의 "면접에서 설명한다면"은 내가 직접 쓴다.
- 리뷰 요청 시: 버그, 무한 루프, 비용 낭비, 보안(비밀값 노출) 순으로 본다.

## 기술 스택
- Python 3.11+, uv
- LLM: anthropic SDK (Claude API). 개발 중에는 `.env`의 `MODEL_DEV`(Haiku 계열), 평가 때만 `MODEL_EVAL`(Sonnet 계열)
- 브라우저: Playwright (Python), 관찰은 aria snapshot 우선
- 도구 연결: MCP (Python `mcp` SDK, FastMCP)
- 프레임워크: Claude Agent SDK (6단계부터, v2)
- 트레이싱: Langfuse
- 데모 사이트: FastAPI + Jinja + SQLite
- 금고: cryptography(Fernet) + keyring(macOS 키체인)
- 테스트: pytest
- 배포: Docker, docker compose

## 폴더 구조
```
agent/v1/       직접 구현한 에이전트 (✍️): llm.py(1단계), loop.py·tools.py(2단계), browser.py(3단계), browser_tools.py·run.py·tracing.py(🤖)(4단계)
agent/v2/       Agent SDK 기반 에이전트 (✍️)
agent/guard/    권한 정책 (✍️)
agent/vault/    자격증명 금고 (✍️)
agent/verifier.py
mcp_servers/    브라우저·금고 MCP 서버 (✍️)
sites/market/   데모 쇼핑몰 (🤖)
sites/table/    데모 예약 사이트 (🤖)
bench/          과제 YAML(✍️), runner·report(🤖)
ui/             채팅·승인 UI (🤖)
tests/          pytest
docs/           ROADMAP, learning-notes, decisions, failures, results, assets/(스크린샷)
```

## 보안
- `.env`의 API 키는 읽거나 출력하지 않는다.
- 실제 상용 사이트(네이버, 쿠팡, 코레일 등)를 대상으로 하는 코드는 작성하지 않는다. 대상은 `sites/`의 데모 사이트와 자동화 연습용 사이트(saucedemo 등)뿐이다.
- 보안문자를 자동으로 푸는 코드는 작성하지 않는다. 항상 사람에게 넘긴다.
- 비밀값은 로그, 트레이스, LLM 입력 어디에도 평문으로 남기지 않는다.

## 진행 상황
- [x] 0 환경 준비
- [x] 1 LLM 모듈 (Claude API 기초)
- [x] 2 에이전트 루프 (Tool use)
- [x] 3 브라우저 모듈 (Playwright 기초)
- [ ] 4 v1 에이전트 조립 + 트레이싱
- [ ] 5 데모 사이트
- [ ] 6 MCP 서버 + Agent SDK(v2)
- [ ] 7 Guard
- [ ] 8 금고 + Redactor
- [ ] 9 검증기 + 벤치 + 실험
- [ ] 10 Docker + UI + 마무리
- [ ] 11 (선택) Web Bot Auth
