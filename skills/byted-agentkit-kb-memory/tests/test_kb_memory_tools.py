from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest import mock

import pytest


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "kb_memory_tools.py"


def load_module():
    spec = importlib.util.spec_from_file_location("kb_memory_tools", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    status_code = 200
    text = "{}"

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_search_memory_posts_expected_payload(monkeypatch):
    module = load_module()
    monkeypatch.setenv("DATABASE_MEM0_BASE_URL", "https://mem0.example.com:443")
    monkeypatch.setenv("DATABASE_MEM0_API_KEY", "secret-key")

    with mock.patch("requests.post", return_value=FakeResponse({"results": [{"memory": "喜欢中文"}]})) as post:
        result = module.search_memory(query="偏好", user_id="user-1", top_k=3)

    assert result["results"][0]["content"] == "喜欢中文"
    post.assert_called_once()
    url = post.call_args.args[0]
    kwargs = post.call_args.kwargs
    assert url == "https://mem0.example.com:443/v1/search/"
    assert kwargs["headers"]["Authorization"] == "Token secret-key"
    assert kwargs["json"] == {
        "query": "偏好",
        "user_id": "user-1",
        "output_format": "v1.1",
        "top_k": 3,
    }


def test_save_memory_posts_expected_payload(monkeypatch):
    module = load_module()
    monkeypatch.setenv("DATABASE_MEM0_BASE_URL", "https://mem0.example.com")
    monkeypatch.setenv("DATABASE_MEM0_API_KEY", "secret-key")

    with mock.patch("requests.post", return_value=FakeResponse({"results": [{"event_id": "evt-1"}]})) as post:
        result = module.save_memory(
            content="用户偏好中文回答。",
            user_id="user-1",
            session_id="session-1",
            async_mode=False,
        )

    assert result["response"]["results"][0]["event_id"] == "evt-1"
    kwargs = post.call_args.kwargs
    assert kwargs["json"]["messages"] == [{"role": "user", "content": "用户偏好中文回答。"}]
    assert kwargs["json"]["user_id"] == "user-1"
    assert kwargs["json"]["run_id"] == "session-1"
    assert kwargs["json"]["async_mode"] is False


def test_missing_mem0_env_raises_config_error(monkeypatch):
    module = load_module()
    monkeypatch.delenv("DATABASE_MEM0_BASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_MEM0_API_KEY", raising=False)

    try:
        module.search_memory(query="q", user_id="u", top_k=1)
    except module.ConfigError as exc:
        assert "DATABASE_MEM0_BASE_URL" in str(exc)
    else:
        raise AssertionError("expected ConfigError")


def test_search_knowledge_uses_veadk_knowledgebase(monkeypatch):
    module = load_module()
    monkeypatch.setenv("DATABASE_VIKING_COLLECTION", "s04_knowledge_qa_pilot")
    monkeypatch.setenv("DATABASE_VIKING_PROJECT", "default")

    class FakeKnowledgeBase:
        def __init__(self, backend, index):
            self.backend_name = backend
            self.index = index

        def search(self, query, top_k):
            assert self.backend_name == "viking"
            assert self.index == "s04_knowledge_qa_pilot"
            assert query == "开户材料"
            assert top_k == 2
            return [{"content": "需要身份证明。", "metadata": {"doc": "faq"}, "score": 0.9}]

    fake_veadk = types.ModuleType("veadk")
    fake_knowledgebase = types.ModuleType("veadk.knowledgebase")
    fake_knowledgebase.KnowledgeBase = FakeKnowledgeBase
    monkeypatch.setitem(sys.modules, "veadk", fake_veadk)
    monkeypatch.setitem(sys.modules, "veadk.knowledgebase", fake_knowledgebase)

    result = module.search_knowledge(query="开户材料", top_k=2)

    assert result["tool"] == "search_knowledge"
    assert result["collection"] == "s04_knowledge_qa_pilot"
    assert result["results"] == [
        {"content": "需要身份证明。", "metadata": {"doc": "faq"}, "score": 0.9}
    ]


@pytest.mark.parametrize("payload", [[{"memory": "喜欢中文"}], {"results": []}])
def test_search_memory_accepts_supported_responses(monkeypatch, capsys, payload):
    module = load_module()
    monkeypatch.setenv("DATABASE_MEM0_BASE_URL", "https://mem0.example.com")
    monkeypatch.setenv("DATABASE_MEM0_API_KEY", "secret-key")

    with mock.patch("requests.post", return_value=FakeResponse(payload)):
        status = module.main(["search-memory", "--query", "q", "--user-id", "u"])

    output = capsys.readouterr()
    assert status == 0
    results = json.loads(output.out)["results"]
    assert [entry["content"] for entry in results] == (
        ["喜欢中文"] if isinstance(payload, list) else []
    )


@pytest.mark.parametrize("payload", [{}, {"results": None}, {"results": {}}, "invalid", None])
def test_search_memory_rejects_invalid_responses(monkeypatch, capsys, payload):
    module = load_module()
    monkeypatch.setenv("DATABASE_MEM0_BASE_URL", "https://mem0.example.com")
    monkeypatch.setenv("DATABASE_MEM0_API_KEY", "secret-key")

    with mock.patch("requests.post", return_value=FakeResponse(payload)):
        status = module.main(["search-memory", "--query", "q", "--user-id", "u"])

    output = capsys.readouterr()
    assert status == 1
    assert output.out == ""
    assert "Invalid Mem0 search response" in output.err
