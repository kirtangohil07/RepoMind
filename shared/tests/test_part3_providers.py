import asyncio
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.ai import http as aihttp
from repomind_common.ai.anthropic_provider import AnthropicChat, normalize_messages
from repomind_common.ai.base import ChatMessage, TransientHTTPError
from repomind_common.ai.embedding_pipeline import embed_texts
from repomind_common.ai.extractive import ExtractiveProvider
from repomind_common.ai.factory import get_embedding_provider, get_llm_provider
from repomind_common.ai.fallback import FallbackChat
from repomind_common.ai.hashing import HashingEmbedder, stem
from repomind_common.ai.openai_provider import OpenAIChat, OpenAIEmbeddings
from repomind_common.config import Settings
from repomind_common.errors import EmbeddingError, IndexingCancelled, LLMError, ProviderNotConfigured


class FakeResp:
    def __init__(self, status=200, data=None, lines=None, headers=None, body=None):
        self.status_code = status
        self.headers = headers or {}
        self._data = data
        self._lines = lines or []
        self.content = body if body is not None else json.dumps(data or {}).encode()
        self.text = self.content.decode()

    def json(self):
        return self._data

    async def aread(self):
        return self.content

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


class _Ctx:
    def __init__(self, resp):
        self.resp = resp

    async def __aenter__(self):
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp

    async def __aexit__(self, *a):
        return False


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, url, json=None, headers=None):
        self.calls.append((url, json, headers))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def stream(self, method, url, json=None, headers=None):
        self.calls.append((url, json, headers))
        return _Ctx(self.responses.pop(0))

    async def aclose(self):
        pass


def sse(*events):
    lines = []
    for ev in events:
        if isinstance(ev, tuple):
            lines.append(f"event: {ev[0]}")
            lines.append(f"data: {json.dumps(ev[1])}")
        else:
            lines.append(f"data: {ev if isinstance(ev, str) else json.dumps(ev)}")
        lines.append("")
    return lines


class NoSleep:
    def __enter__(self):
        self.waits = []

        async def fake(s):
            self.waits.append(s)

        self._orig = aihttp.sleep
        aihttp.sleep = fake
        return self

    def __exit__(self, *a):
        aihttp.sleep = self._orig


async def collect(provider, **kw):
    text, usage, finish = "", None, None
    async for ev in provider.stream([ChatMessage("user", "hi")], **kw):
        if ev.type == "delta":
            text += ev.text
        elif ev.type == "usage":
            usage = ev.usage
        elif ev.type == "done":
            finish = ev.finish_reason
    return text, usage, finish


class OpenAIChatTests(unittest.IsolatedAsyncioTestCase):
    def make(self, responses, **kw):
        client = FakeClient(responses)
        return OpenAIChat(api_key="sk-test", model=kw.pop("model", "gpt-4o-mini"), client_factory=lambda: client, **kw), client

    def test_payloads(self):
        p, _ = self.make([])
        body = p.build_payload([ChatMessage("user", "q")], "SYS", 700, 0.1, True)
        self.assertEqual(body["messages"][0], {"role": "system", "content": "SYS"})
        self.assertEqual((body["max_tokens"], body["temperature"]), (700, 0.1))
        self.assertTrue(body["stream"] and body["stream_options"]["include_usage"])
        self.assertEqual(body["response_format"], {"type": "json_object"})
        r, _ = self.make([], model="gpt-5-mini")
        rb = r.build_payload([ChatMessage("user", "q")], "", 700, 0.1, False)
        self.assertIn("max_completion_tokens", rb)
        self.assertNotIn("temperature", rb)
        self.assertNotIn("max_tokens", rb)

    async def test_streaming_text_usage_finish(self):
        lines = sse({"choices": [{"delta": {"content": "Hel"}}]},
                    {"choices": [{"delta": {"content": "lo"}, "finish_reason": "stop"}]},
                    {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 2}}, "[DONE]")
        p, client = self.make([FakeResp(lines=lines)])
        text, usage, finish = await collect(p)
        self.assertEqual((text, finish), ("Hello", "stop"))
        self.assertEqual((usage.input_tokens, usage.output_tokens), (11, 2))
        self.assertEqual(client.calls[0][2]["Authorization"], "Bearer sk-test")
        self.assertTrue(client.calls[0][0].endswith("/chat/completions"))

    async def test_retries_rate_limit_honouring_retry_after(self):
        ok = FakeResp(lines=sse({"choices": [{"delta": {"content": "ok"}}]}, "[DONE]"))
        p, client = self.make([FakeResp(429, {"error": {"message": "slow down"}}, headers={"retry-after": "3"}), ok])
        with NoSleep() as ns:
            text, _, _ = await collect(p)
        self.assertEqual(text, "ok")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(ns.waits, [3.0])

    async def test_auth_error_is_not_retried_and_redacts_secrets(self):
        body = {"error": {"message": "Incorrect API key provided: sk-abcdefghijklmnopqrstuvwx"}}
        p, client = self.make([FakeResp(401, body)])
        with NoSleep():
            with self.assertRaises(LLMError) as ctx:
                await collect(p)
        self.assertEqual(len(client.calls), 1)
        self.assertIn("check the API key", ctx.exception.message)
        self.assertNotIn("sk-abcdefghijklmnop", ctx.exception.message)
        self.assertEqual(ctx.exception.details["status"], 401)

    async def test_gives_up_after_retries(self):
        p, client = self.make([FakeResp(503, {"error": "down"})] * 4)
        with NoSleep():
            with self.assertRaises(LLMError):
                await collect(p)
        self.assertEqual(len(client.calls), 4)

    async def test_network_error_retried_before_first_byte_but_not_after(self):
        ok = FakeResp(lines=sse({"choices": [{"delta": {"content": "x"}}]}, "[DONE]"))
        p, client = self.make([TransientHTTPError("reset"), ok])
        with NoSleep():
            self.assertEqual((await collect(p))[0], "x")

        class Dying(FakeResp):
            async def aiter_lines(self):
                yield 'data: {"choices":[{"delta":{"content":"par"}}]}'
                yield ""
                raise TransientHTTPError("connection reset mid-stream")

        p2, c2 = self.make([Dying(), FakeResp(lines=sse("[DONE]"))])
        got = ""
        with NoSleep():
            with self.assertRaises(LLMError):
                async for ev in p2.stream([ChatMessage("user", "q")]):
                    got += ev.text
        self.assertEqual(got, "par")
        self.assertEqual(len(c2.calls), 1)  # no retry once output started

    async def test_missing_key_and_local_without_key(self):
        p = OpenAIChat(api_key="", model="m")
        with self.assertRaises(ProviderNotConfigured):
            await collect(p)
        lines = sse({"choices": [{"delta": {"content": "hi"}}]}, "[DONE]")
        client = FakeClient([FakeResp(lines=lines)])
        local = OpenAIChat(api_key="", model="llama3.1", base_url="http://localhost:11434/v1", name="local",
                           requires_key=False, client_factory=lambda: client)
        self.assertEqual((await collect(local))[0], "hi")
        self.assertNotIn("Authorization", client.calls[0][2])
        self.assertEqual(client.calls[0][0], "http://localhost:11434/v1/chat/completions")

    async def test_complete_helper_aggregates(self):
        p, _ = self.make([FakeResp(lines=sse({"choices": [{"delta": {"content": "a"}}]},
                                             {"choices": [{"delta": {"content": "b"}, "finish_reason": "length"}]},
                                             {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}, "[DONE]"))])
        c = await p.complete([ChatMessage("user", "q")])
        self.assertEqual((c.text, c.finish_reason, c.usage.output_tokens), ("ab", "length", 2))


class AnthropicTests(unittest.IsolatedAsyncioTestCase):
    def test_normalize_messages(self):
        out = normalize_messages([ChatMessage("assistant", "orphan"), ChatMessage("user", "a"), ChatMessage("user", "b"),
                                  ChatMessage("assistant", " "), ChatMessage("assistant", "c")])
        self.assertEqual(out, [{"role": "user", "content": "a\n\nb"}, {"role": "assistant", "content": "c"}])

    async def test_stream_events(self):
        lines = sse(("message_start", {"message": {"usage": {"input_tokens": 25}}}),
                    ("content_block_delta", {"delta": {"type": "text_delta", "text": "Hel"}}),
                    ("content_block_delta", {"delta": {"type": "text_delta", "text": "lo"}}),
                    ("message_delta", {"delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}}),
                    ("message_stop", {}))
        client = FakeClient([FakeResp(lines=lines)])
        p = AnthropicChat(api_key="k", model="claude-sonnet-4-5", client_factory=lambda: client)
        text, usage, finish = await collect(p, system="SYS")
        self.assertEqual((text, finish, usage.input_tokens, usage.output_tokens), ("Hello", "end_turn", 25, 7))
        url, body, headers = client.calls[0]
        self.assertTrue(url.endswith("/v1/messages"))
        self.assertEqual(headers["x-api-key"], "k")
        self.assertEqual(body["system"], "SYS")
        self.assertEqual(body["messages"], [{"role": "user", "content": "hi"}])
        self.assertNotIn("temperature", body)  # current Claude models reject sampling parameters

    async def test_refusal_stop_reason_raises(self):
        lines = sse(("message_start", {"message": {"usage": {"input_tokens": 5}}}),
                    ("message_delta", {"delta": {"stop_reason": "refusal"}, "usage": {"output_tokens": 0}}),
                    ("message_stop", {}))
        p = AnthropicChat(api_key="k", model="m", client_factory=lambda: FakeClient([FakeResp(lines=lines)]))
        with self.assertRaises(LLMError) as ctx:
            await collect(p)
        self.assertIn("declined", ctx.exception.message)

    async def test_error_event_and_missing_key(self):
        client = FakeClient([FakeResp(lines=sse(("error", {"error": {"type": "overloaded_error", "message": "Overloaded"}})))])
        p = AnthropicChat(api_key="k", model="m", client_factory=lambda: client)
        with self.assertRaises(LLMError) as ctx:
            await collect(p)
        self.assertIn("Overloaded", ctx.exception.message)
        with self.assertRaises(ProviderNotConfigured):
            await collect(AnthropicChat(api_key="", model="m"))


class EmbeddingProviderTests(unittest.IsolatedAsyncioTestCase):
    def make(self, responses, model="text-embedding-3-small", dim=4):
        client = FakeClient(responses)
        return OpenAIEmbeddings(api_key="k", model=model, dim=dim, client_factory=lambda: client), client

    async def test_order_and_dimensions_param(self):
        data = {"data": [{"index": 1, "embedding": [0, 1, 0, 0]}, {"index": 0, "embedding": [1, 0, 0, 0]}]}
        p, client = self.make([FakeResp(data=data)])
        vecs = await p.embed(["a", "b"])
        self.assertEqual(vecs, [[1, 0, 0, 0], [0, 1, 0, 0]])
        self.assertEqual(client.calls[0][1]["dimensions"], 4)
        self.assertEqual(client.calls[0][1]["input"], ["a", "b"])
        p2, c2 = self.make([FakeResp(data={"data": [{"index": 0, "embedding": [1, 0, 0, 0]}]})], model="nomic-embed-text")
        await p2.embed(["a"])
        self.assertNotIn("dimensions", c2.calls[0][1])

    async def test_dimension_mismatch_is_fatal_with_actionable_message(self):
        p, _ = self.make([FakeResp(data={"data": [{"index": 0, "embedding": [0.1] * 7}]})])
        with self.assertRaises(EmbeddingError) as ctx:
            await p.embed(["a"])
        self.assertTrue(ctx.exception.fatal)
        self.assertIn("EMBEDDING_DIM=7", ctx.exception.message)

    async def test_count_mismatch_and_empty_and_missing_key(self):
        p, _ = self.make([FakeResp(data={"data": []})])
        with self.assertRaises(EmbeddingError):
            await p.embed(["a"])
        self.assertEqual(await p.embed([]), [])
        with self.assertRaises(ProviderNotConfigured):
            await OpenAIEmbeddings(api_key="", model="m", dim=4).embed(["x"])


class HashingEmbedderTests(unittest.IsolatedAsyncioTestCase):
    async def test_deterministic_normalised_and_dimensioned(self):
        e = HashingEmbedder(128)
        a, b = await e.embed(["def authenticate_user(): pass", "def authenticate_user(): pass"])
        self.assertEqual(a, b)
        self.assertEqual(len(a), 128)
        self.assertAlmostEqual(sum(x * x for x in a), 1.0, places=6)
        self.assertEqual((await e.embed([""]))[0], [0.0] * 128)

    async def test_ranks_relevant_code_first(self):
        e = HashingEmbedder(384)
        docs = ["def authenticate_user(name, password):\n    return check_password(name, password)",
                "def render_button(label):\n    return '<button>' + label",
                "class DatabaseConnection:\n    def connect(self, url): pass"]
        d = await e.embed(docs)
        q = await e.embed(["How does authentication work?", "where is the database connection created", "render a button"])
        dot = lambda x, y: sum(i * j for i, j in zip(x, y))
        for qi, expected in enumerate([0, 2, 1]):
            scores = [dot(q[qi], x) for x in d]
            self.assertEqual(scores.index(max(scores)), expected, scores)

    def test_stemming_links_word_forms(self):
        self.assertEqual(stem("authentication"), stem("authenticate"))
        self.assertEqual(stem("db"), "db")


class FactoryTests(unittest.TestCase):
    def settings(self, **env):
        keys = ["AI_PROVIDER", "LLM_PROVIDER", "EMBEDDING_PROVIDER", "LLM_MODEL", "EMBEDDING_MODEL", "EMBEDDING_DIM",
                "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "LLM_FALLBACK_MODELS", "REASONING_MODEL"]
        old = {k: os.environ.pop(k, None) for k in keys}
        os.environ.update(env)
        try:
            return Settings()
        finally:
            for k in keys:
                os.environ.pop(k, None)
                if old[k] is not None:
                    os.environ[k] = old[k]

    def test_defaults_work_offline(self):
        s = self.settings()
        self.assertEqual(get_embedding_provider(s).name, "hash")
        self.assertIsInstance(get_llm_provider(s), ExtractiveProvider)
        self.assertFalse(get_llm_provider(s).generative)

    def test_provider_switching_by_environment(self):
        s = self.settings(LLM_PROVIDER="anthropic", ANTHROPIC_API_KEY="k", EMBEDDING_PROVIDER="openai", OPENAI_API_KEY="o")
        llm = get_llm_provider(s)
        self.assertEqual((llm.name, llm.model), ("anthropic", "claude-opus-5-5"))
        emb = get_embedding_provider(s)
        self.assertEqual((emb.name, emb.model, emb.dim), ("openai", "text-embedding-3-small", 384))
        s2 = self.settings(LLM_PROVIDER="local", EMBEDDING_PROVIDER="local", EMBEDDING_DIM="768")
        self.assertEqual((get_llm_provider(s2).name, get_llm_provider(s2).model), ("local", "qwen2.5-coder:3b"))
        self.assertEqual((get_embedding_provider(s2).model, get_embedding_provider(s2).dim), ("nomic-embed-text", 768))
        s3 = self.settings(AI_PROVIDER="openai", OPENAI_API_KEY="o", LLM_MODEL="gpt-4o")
        self.assertEqual(get_llm_provider(s3).model, "gpt-4o")

    def test_groq_free_tier_provider(self):
        llm = get_llm_provider(self.settings(LLM_PROVIDER="groq", GROQ_API_KEY="gsk_test"))
        self.assertEqual((llm.name, llm.model, llm.base_url),
                         ("groq", "openai/gpt-oss-120b", "https://api.groq.com/openai/v1"))
        body = llm.build_payload([ChatMessage("user", "q")], "SYS", 700, 0.1, False)
        self.assertEqual(body["reasoning_effort"], "low")
        other = get_llm_provider(self.settings(LLM_PROVIDER="groq", GROQ_API_KEY="k", LLM_MODEL="llama-3.3-70b-versatile"))
        self.assertNotIn("reasoning_effort", other.build_payload([ChatMessage("user", "q")], "", 700, 0.1, False))
        with self.assertRaises(ProviderNotConfigured) as ctx:
            get_llm_provider(self.settings(LLM_PROVIDER="groq")).check_configured()
        self.assertIn("GROQ_API_KEY", ctx.exception.message)

    def test_gemini_provider(self):
        llm = get_llm_provider(self.settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="AIza_test"))
        self.assertIsInstance(llm, FallbackChat)
        self.assertEqual((llm.name, llm.model), ("gemini", "gemini-3.8-flash"))
        self.assertEqual([p.model for p in llm.providers],
                         ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"])
        primary, last = llm.providers[0], llm.providers[-1]
        self.assertEqual(primary.base_url, "https://generativelanguage.googleapis.com/v1beta/openai")
        self.assertEqual((primary.max_retries, last.max_retries), (0, None))  # fail fast, except the last one
        body = primary.build_payload([ChatMessage("user", "q")], "SYS", 4096, 0.2, False)
        self.assertEqual((body["reasoning_effort"], body["max_tokens"]), ("low", 4096))
        self.assertEqual(body["messages"][0], {"role": "system", "content": "SYS"})
        with self.assertRaises(ProviderNotConfigured) as ctx:
            get_llm_provider(self.settings(LLM_PROVIDER="gemini")).check_configured()
        self.assertIn("GEMINI_API_KEY", ctx.exception.message)
        # Fallbacks are configurable, can be switched off, and never apply to an explicitly requested model.
        single = get_llm_provider(self.settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="k", LLM_FALLBACK_MODELS=""))
        self.assertIsInstance(single, OpenAIChat)
        review = get_llm_provider(self.settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="k"), model="gemini-3.6-flash")
        self.assertEqual((type(review), review.model), (OpenAIChat, "gemini-3.6-flash"))

    def test_misconfiguration_is_explained(self):
        with self.assertRaises(ProviderNotConfigured) as ctx:
            get_embedding_provider(self.settings(EMBEDDING_PROVIDER="anthropic"))
        self.assertIn("embeddings API", ctx.exception.message)
        with self.assertRaises(ProviderNotConfigured):
            get_llm_provider(self.settings(LLM_PROVIDER="skynet"))
        with self.assertRaises(ProviderNotConfigured):
            get_llm_provider(self.settings(LLM_PROVIDER="openai")).check_configured()


class ScriptedChat:
    """Minimal provider: yields ``deltas`` then raises ``error`` (if any)."""
    name, generative = "fake", True

    def __init__(self, model, deltas=(), error=None):
        self.model, self.deltas, self.error, self.calls = model, list(deltas), error, 0

    def check_configured(self):
        pass

    async def stream(self, messages, **kw):
        from repomind_common.ai.base import StreamEvent
        self.calls += 1
        for d in self.deltas:
            yield StreamEvent("delta", text=d)
        if self.error:
            raise self.error
        yield StreamEvent("done", finish_reason="stop")


async def run_chain(chain):
    events = [ev async for ev in chain.stream([ChatMessage("user", "q")])]
    return "".join(e.text for e in events if e.type == "delta"), [e.text for e in events if e.type == "model"]


class FallbackChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_overloaded_primary_falls_back_and_reports_the_model(self):
        busy = ScriptedChat("big", error=LLMError("gemini: HTTP 503 (high demand)", details={"status": 503}))
        ok = ScriptedChat("small", deltas=["Hi", "!"])
        text, models = await run_chain(FallbackChat([busy, ok]))
        self.assertEqual((text, models, busy.calls, ok.calls), ("Hi!", ["small"], 1, 1))

    async def test_timeouts_and_rate_limits_fall_back(self):
        for err in (LLMError("gemini: connection lost (ReadTimeout)"), LLMError("quota", details={"status": 429})):
            text, _ = await run_chain(FallbackChat([ScriptedChat("a", error=err), ScriptedChat("b", deltas=["ok"])]))
            self.assertEqual(text, "ok")

    async def test_auth_errors_do_not_fall_back(self):
        bad = ScriptedChat("a", error=LLMError("gemini: authentication failed", details={"status": 401}))
        spare = ScriptedChat("b", deltas=["x"])
        with self.assertRaises(LLMError):
            await run_chain(FallbackChat([bad, spare]))
        self.assertEqual(spare.calls, 0)

    async def test_never_switches_models_mid_answer(self):
        broken = ScriptedChat("a", deltas=["half"], error=LLMError("gemini: connection lost (ReadError)"))
        spare = ScriptedChat("b", deltas=["other"])
        with self.assertRaises(LLMError):
            await run_chain(FallbackChat([broken, spare]))
        self.assertEqual(spare.calls, 0)

    async def test_last_model_error_is_raised(self):
        err = LLMError("busy", details={"status": 503})
        with self.assertRaises(LLMError):
            await run_chain(FallbackChat([ScriptedChat("a", error=err), ScriptedChat("b", error=err)]))


class FakeEmbedder:
    dim = 3
    max_batch_size = 4
    name = "fake"

    def __init__(self, poison=(), fatal_on=None, delay=0.0):
        self.calls = []
        self.poison, self.fatal_on, self.delay = set(poison), fatal_on, delay
        self.active = self.peak = 0

    async def embed(self, texts):
        self.calls.append(list(texts))
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            if self.fatal_on and any(self.fatal_on in t for t in texts):
                e = EmbeddingError("bad key")
                e.details = {"status": 401}
                raise e
            if any(t in self.poison for t in texts):
                raise EmbeddingError("input too long")
            return [[float(len(t)), 0.0, 1.0] for t in texts]
        finally:
            self.active -= 1


class EmbeddingPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_batches_and_preserves_order(self):
        e = FakeEmbedder()
        texts = [f"t{'x' * i}" for i in range(10)]
        vecs, stats = await embed_texts(e, texts, batch_size=3, concurrency=3)
        self.assertEqual([v[0] for v in vecs], [float(len(t)) for t in texts])
        self.assertEqual((stats.embedded, stats.failed, stats.batches), (10, 0, 4))
        self.assertTrue(all(len(c) <= 3 for c in e.calls))

    async def test_batch_size_is_capped_by_provider_limit(self):
        e = FakeEmbedder()
        await embed_texts(e, ["a"] * 9, batch_size=100)
        self.assertTrue(all(len(c) <= 4 for c in e.calls))

    async def test_concurrency_is_bounded(self):
        e = FakeEmbedder(delay=0.01)
        await embed_texts(e, ["a"] * 24, batch_size=2, concurrency=2)
        self.assertEqual(e.peak, 2)

    async def test_poison_text_is_isolated(self):
        e = FakeEmbedder(poison={"POISON"})
        texts = ["ok1", "ok2", "POISON", "ok3", "ok4", "ok5", "ok6"]
        vecs, stats = await embed_texts(e, texts, batch_size=4)
        self.assertIsNone(vecs[2])
        self.assertEqual([i for i, v in enumerate(vecs) if v is None], [2])
        self.assertEqual((stats.embedded, stats.failed), (6, 1))
        self.assertGreater(stats.split_retries, 0)
        self.assertIn("input too long", stats.errors[0])

    async def test_fatal_error_aborts(self):
        e = FakeEmbedder(fatal_on="boom")
        with self.assertRaises(EmbeddingError):
            await embed_texts(e, ["a", "boom", "c", "d", "e", "f"], batch_size=2)

    async def test_cancellation(self):
        e = FakeEmbedder()
        state = {"n": 0}

        def cancel():
            state["n"] += 1
            return state["n"] > 2

        with self.assertRaises(IndexingCancelled):
            await embed_texts(e, ["a"] * 40, batch_size=2, concurrency=1, cancel_check=cancel)
        self.assertLess(len(e.calls), 20)

    async def test_progress_clipping_and_empty_text(self):
        e = FakeEmbedder()
        seen = []
        vecs, _ = await embed_texts(e, ["x" * 100, "   "], max_chars=10, on_progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(e.calls[0], ["x" * 10, "empty"])
        self.assertEqual(seen[-1], (2, 2))
        empty_vecs, empty_stats = await embed_texts(e, [])
        self.assertEqual((empty_vecs, empty_stats.total, empty_stats.embedded, empty_stats.batches), ([], 0, 0, 0))


if __name__ == "__main__":
    unittest.main()
