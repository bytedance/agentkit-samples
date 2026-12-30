#!/usr/bin/env python3
"""AgentKit Knowledge and Mem0 tool commands for a mixed-cloud Skill."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    import requests


class ConfigError(RuntimeError):
    """Raised when required runtime configuration is missing."""


@dataclass(frozen=True)
class KnowledgeConfig:
    collection: str
    project: str


@dataclass(frozen=True)
class Mem0Config:
    endpoint: str
    api_key: str


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def _require_env(name: str) -> str:
    value = _env(name)
    if not value:
        raise ConfigError(f"{name} environment variable is not set")
    return value


def _knowledge_config() -> KnowledgeConfig:
    return KnowledgeConfig(
        collection=_require_env("DATABASE_VIKING_COLLECTION"),
        project=_env("DATABASE_VIKING_PROJECT") or "default",
    )


def _mem0_config() -> Mem0Config:
    endpoint = _require_env("DATABASE_MEM0_BASE_URL").rstrip("/")
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigError("DATABASE_MEM0_BASE_URL must be an http(s) URL")
    return Mem0Config(endpoint=endpoint, api_key=_require_env("DATABASE_MEM0_API_KEY"))


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _json_dump(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _entry_to_dict(entry: Any) -> dict[str, Any]:
    if isinstance(entry, dict):
        content = entry.get("content") or entry.get("text") or entry.get("memory") or ""
        metadata = entry.get("metadata") or {}
        score = entry.get("score") or entry.get("similarity") or entry.get("distance")
        return {"content": str(content), "metadata": metadata, "score": score}

    content = (
        getattr(entry, "content", None)
        or getattr(entry, "text", None)
        or getattr(entry, "memory", None)
        or str(entry)
    )
    metadata = getattr(entry, "metadata", {}) or {}
    score = (
        getattr(entry, "score", None)
        or getattr(entry, "similarity", None)
        or getattr(entry, "distance", None)
    )
    return {"content": str(content), "metadata": metadata, "score": score}


def search_knowledge(query: str, top_k: int) -> dict[str, Any]:
    """Search the AgentKit Viking knowledge base through VeADK."""
    config = _knowledge_config()
    try:
        from veadk.knowledgebase import KnowledgeBase
    except Exception as exc:  # pragma: no cover - depends on sandbox image
        raise RuntimeError("install veadk-python before using search_knowledge") from exc

    knowledgebase = KnowledgeBase(backend="viking", index=config.collection)

    if hasattr(knowledgebase, "search"):
        raw_results = knowledgebase.search(query=query, top_k=top_k)
    elif hasattr(knowledgebase, "backend") and hasattr(knowledgebase.backend, "search"):
        raw_results = knowledgebase.backend.search(query=query, top_k=top_k)
    else:  # pragma: no cover - protects against SDK API drift
        raise RuntimeError("veadk KnowledgeBase does not expose a search method")

    results = [_entry_to_dict(item) for item in (raw_results or [])]
    return {
        "tool": "search_knowledge",
        "collection": config.collection,
        "project": config.project,
        "query": query,
        "top_k": top_k,
        "results": results,
    }


def _mem0_headers(config: Mem0Config) -> dict[str, str]:
    return {
        "Authorization": f"Token {config.api_key}",
        "Content-Type": "application/json",
    }


def _raise_for_mem0(response: "requests.Response") -> None:
    import requests

    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        body = ""
        try:
            body = response.text[:500]
        except Exception:
            body = ""
        raise RuntimeError(f"Mem0 request failed: HTTP {response.status_code} {body}") from exc


def save_memory(content: str, user_id: str, session_id: str | None, async_mode: bool) -> dict[str, Any]:
    """Save a durable fact to AgentKit Mem0."""
    config = _mem0_config()
    import requests

    payload: dict[str, Any] = {
        "messages": [{"role": "user", "content": content}],
        "user_id": user_id,
        "output_format": "v1.1",
        "async_mode": async_mode,
        "version": "v2",
    }
    if session_id:
        payload["run_id"] = session_id

    response = requests.post(
        f"{config.endpoint}/v1/memories/",
        headers=_mem0_headers(config),
        json=payload,
        timeout=30,
    )
    _raise_for_mem0(response)
    return {
        "tool": "save_memory",
        "user_id": user_id,
        "session_id": session_id,
        "async_mode": async_mode,
        "response": response.json(),
    }


def search_memory(query: str, user_id: str, top_k: int) -> dict[str, Any]:
    """Search relevant facts from AgentKit Mem0."""
    config = _mem0_config()
    import requests

    response = requests.post(
        f"{config.endpoint}/v1/search/",
        headers=_mem0_headers(config),
        json={
            "query": query,
            "user_id": user_id,
            "output_format": "v1.1",
            "top_k": top_k,
        },
        timeout=30,
    )
    _raise_for_mem0(response)
    payload = response.json()
    raw_results = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(raw_results, list):
        raise RuntimeError("Invalid Mem0 search response: expected a list or an object with a results list")
    results = [_entry_to_dict(item) for item in raw_results]
    return {
        "tool": "search_memory",
        "user_id": user_id,
        "query": query,
        "top_k": top_k,
        "results": results,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AgentKit Knowledge and Mem0 tool commands for mixed-cloud Skills Sandbox."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    knowledge = subparsers.add_parser("search-knowledge", help="Search AgentKit Viking knowledge")
    knowledge.add_argument("--query", required=True, help="Search query")
    knowledge.add_argument("--top-k", type=_positive_int, default=5, help="Maximum result count")

    save = subparsers.add_parser("save-memory", help="Save a fact to AgentKit Mem0")
    save.add_argument("--content", required=True, help="Fact or message to save")
    save.add_argument("--user-id", required=True, help="Stable business user ID")
    save.add_argument("--session-id", help="Optional source session ID")
    save.add_argument(
        "--sync",
        action="store_true",
        help="Disable Mem0 async_mode and wait for synchronous extraction",
    )

    memory = subparsers.add_parser("search-memory", help="Search AgentKit Mem0")
    memory.add_argument("--query", required=True, help="Search query")
    memory.add_argument("--user-id", required=True, help="Stable business user ID")
    memory.add_argument("--top-k", type=_positive_int, default=5, help="Maximum result count")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "search-knowledge":
            _json_dump(search_knowledge(query=args.query, top_k=args.top_k))
        elif args.command == "save-memory":
            _json_dump(
                save_memory(
                    content=args.content,
                    user_id=args.user_id,
                    session_id=args.session_id,
                    async_mode=not args.sync,
                )
            )
        elif args.command == "search-memory":
            _json_dump(search_memory(query=args.query, user_id=args.user_id, top_k=args.top_k))
        else:  # pragma: no cover - argparse prevents this
            parser.error(f"unknown command: {args.command}")
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
