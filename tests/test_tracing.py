"""agent/v1/tracing.py 테스트. 진짜 Langfuse SDK를 쓰되, 보낼 기록을 메모리에 받아서 외부로 나가지 않는다."""

import json
import uuid

import pytest
from opentelemetry import trace as otel
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent.v1.llm import LLM
from agent.v1.redact import MASK, mask_secrets
from agent.v1.run import run_task
from agent.v1.tracing import Tracer, make_client
from tests.fakes import MODEL, FakeBrowser, FakeClient, make_message, tool_use

SECRET = "super-secret-1"


@pytest.fixture
def traced():
    exporter = InMemorySpanExporter()
    client = make_client(
        [SECRET],
        public_key=f"pk-test-{uuid.uuid4()}",  # SDK가 키마다 클라이언트를 재사용하므로 매번 다르게
        secret_key="sk-test",
        base_url="http://127.0.0.1:9",
        span_exporter=exporter,
    )

    def spans() -> list:
        client.flush()
        return sorted(exporter.get_finished_spans(), key=lambda span: span.start_time)

    yield Tracer(client), spans
    client.shutdown()


def make_llm(*responses) -> LLM:
    return LLM(model=MODEL, client=FakeClient(*responses))


def click_then_done(summary="담았어요"):
    return (
        make_message(tool_use("toolu_1", "click", ref="e5"), stop_reason="tool_use"),
        make_message(tool_use("toolu_2", "done", success=True, summary=summary), stop_reason="tool_use"),
    )


def run(llm, tracer, browser=None, task="담아 줘"):
    browser = browser or FakeBrowser(url="https://www.saucedemo.com/")
    return run_task(llm, browser, task, log=lambda line: None, tracer=tracer)


def test_trace_is_a_tree_of_llm_and_tool_calls(traced):
    tracer, spans = traced
    result = run(make_llm(*click_then_done()), tracer)
    assert result.stop == "done"

    root, *children = spans()
    assert [span.name for span in children] == ["llm", "click", "llm", "done"]
    assert all(span.parent.span_id == root.context.span_id for span in children)
    output = json.loads(root.attributes["langfuse.observation.output"])
    assert output["report"] == {"success": True, "summary": "담았어요"}


def test_generation_records_tokens_and_cost(traced):
    tracer, spans = traced
    llm = make_llm(make_message(input_tokens=12_000, output_tokens=300))
    run(llm, tracer)
    attributes = next(span for span in spans() if span.name == "llm").attributes
    assert json.loads(attributes["langfuse.observation.usage_details"]) == {"input": 12_000, "output": 300}
    cost = json.loads(attributes["langfuse.observation.cost_details"])["total"]
    assert cost == pytest.approx(llm.total_cost)
    assert llm.total_usage.input_tokens == 12_000  # 원래 LLM의 누적도 그대로


def test_sdk_own_spans_are_not_exported(traced):
    """Anthropic SDK가 남기는 기록까지 보내면 같은 호출이 두 번 잡혀 비용이 두 배가 된다 (실제로 겪음)."""
    tracer, spans = traced
    with tracer.task("과제"):
        with otel.get_tracer("anthropic").start_as_current_span(
            "anthropic.messages.create", attributes={"gen_ai.request.model": MODEL}
        ):
            pass
    assert [span.name for span in spans()] == ["mini-pickle v1"]


def test_secrets_never_leave_in_any_span(traced):
    tracer, spans = traced
    browser = FakeBrowser(url="https://www.saucedemo.com/")
    browser.screen = f"비밀번호는 {SECRET}"
    run(make_llm(*click_then_done(summary=f"{SECRET} 봤어요")), tracer, browser, task=f"{SECRET}로 해 줘")
    exported = json.dumps([dict(span.attributes) for span in spans()], ensure_ascii=False, default=str)
    assert SECRET not in exported
    assert MASK in exported


def test_tool_error_is_marked(traced):
    tracer, spans = traced
    blocked = make_message(tool_use("toolu_1", "navigate", url="https://evil.test/"), stop_reason="tool_use")
    run(make_llm(blocked, make_message()), tracer)
    navigate = next(span for span in spans() if span.name == "navigate")
    assert navigate.attributes["langfuse.observation.level"] == "ERROR"


def test_llm_failure_is_recorded_and_raised(traced):
    tracer, spans = traced
    with pytest.raises(ConnectionError):
        run(make_llm(ConnectionError("끊김")), tracer)
    assert {span.attributes["langfuse.observation.level"] for span in spans()} == {"ERROR"}


def test_unreachable_server_does_not_break_task(traced):
    """fixture의 서버 주소는 아무도 듣지 않는 포트다. 주소를 못 얻어도 과제는 성공한다."""
    tracer, _ = traced
    assert run(make_llm(*click_then_done()), tracer).stop == "done"
    assert tracer.trace_url() is None


def test_disabled_without_keys(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    tracer = Tracer.from_env()
    llm = make_llm()
    assert tracer.client is None
    assert tracer.llm(llm) is llm  # 감싸지 않는다


def test_mask_secrets_reaches_nested_values():
    data = {"a": [f"x{SECRET}y", {"b": SECRET}], "n": 1}
    assert mask_secrets(data, [SECRET, ""]) == {"a": [f"x{MASK}y", {"b": MASK}], "n": 1}
