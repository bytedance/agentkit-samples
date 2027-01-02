"""S04 validation service for AgentKit Runtime."""

import asyncio
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import jwt
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from volcengine.Credentials import Credentials
from volcengine.auth.SignerV4 import SignerV4
from volcengine.base.Request import Request

from agent import DOCUMENT_ID, FAQ_PATH, KnowledgeAccess
from hosted_logic import Probe
from oidc_app import identity_endpoint, verified_id_claims
from openviking_client import OpenViking


BOOT = uuid4().hex
REGION = "cn-beijing"
HOST = f"api-knowledgebase.mlp.{REGION}.volces.com"


class Identity:
    def __init__(self, issuer, discovery, client_id):
        self.issuer = identity_endpoint(issuer)
        self.discovery = identity_endpoint(discovery, urlsplit(issuer).netloc)
        self.client_id = client_id

    async def __call__(self, token):
        return await asyncio.to_thread(self.verify, token)

    def verify(self, token):
        try:
            # Gate malformed input before reaching the Identity service.
            if not re.fullmatch(
                r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", token
            ):
                return None
            with httpx.Client(
                timeout=5, follow_redirects=False, trust_env=False
            ) as http:
                meta = http.get(self.discovery).raise_for_status().json()
                if meta["issuer"] != self.issuer:
                    raise RuntimeError("identity_discovery_mismatch")
                jwks = http.get(
                    identity_endpoint(meta["jwks_uri"], urlsplit(self.issuer).netloc)
                )
                jwks.raise_for_status()
            return verified_id_claims(token, self.issuer, self.client_id, jwks.json())[
                "sub"
            ]
        except (ValueError, jwt.PyJWTError):
            return None


class Store:
    async def connect(self):
        env = os.environ
        url = urlsplit("//" + env["DATABASE_POSTGRESQL_HOST"])
        if (
            not url.hostname
            or url.username
            or url.password
            or url.path
            or url.query
            or url.fragment
        ):
            raise ValueError("invalid_postgres_host")
        return await asyncpg.connect(
            host=url.hostname,
            port=url.port or int(env.get("DATABASE_POSTGRESQL_PORT", "5432")),
            user=env["DATABASE_POSTGRESQL_USER"],
            database=env["DATABASE_POSTGRESQL_DATABASE"],
            password=env["DATABASE_POSTGRESQL_PASSWORD"],
            ssl=ssl.create_default_context(),
            timeout=5,
            command_timeout=5,
        )

    async def insert(self, owner, marker):
        session_id = uuid4()
        conn = await self.connect()
        try:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(409044044)")
                await conn.execute("""CREATE TABLE IF NOT EXISTS s04_runtime_probe_v1 (
                    session_id uuid PRIMARY KEY, owner_key text NOT NULL, marker text NOT NULL,
                    written_at timestamptz NOT NULL DEFAULT now())""")
                await conn.execute(
                    "INSERT INTO s04_runtime_probe_v1 (session_id, owner_key, marker) VALUES ($1,$2,$3)",
                    session_id,
                    owner,
                    marker,
                )
        finally:
            await conn.close(timeout=2)
        return session_id

    async def read(self, owner, session_id):
        conn = await self.connect()
        try:
            return await conn.fetchval(
                "SELECT marker FROM s04_runtime_probe_v1 WHERE session_id = $1 AND owner_key = $2",
                session_id,
                owner,
            )
        finally:
            await conn.close(timeout=2)


def deployment_document_ids():
    scope = os.environ.get("S04_VIKING_DOC_IDS")
    if scope is None:
        return None
    ids = json.loads(scope)
    if (
        not isinstance(ids, list)
        or not 0 < len(ids) <= 20
        or any(
            not isinstance(value, str) or not DOCUMENT_ID.fullmatch(value)
            for value in ids
        )
    ):
        raise ValueError("invalid_viking_document_scope")
    return ids


def viking_body(question, collection, project, document_ids=None):
    body = {
        "name": collection,
        "project": project,
        "query": question,
        "limit": 3,
        "pre_processing": {
            "need_instruction": False,
            "rewrite": False,
            "return_token_usage": True,
        },
        "post_processing": {"rerank_switch": False},
    }
    ids = deployment_document_ids() if document_ids is None else document_ids
    if ids is not None:
        if not ids:
            raise ValueError("invalid_viking_document_scope")
        body["query_param"] = {
            "doc_filter": {"op": "must", "field": "doc_id", "conds": ids}
        }
    return body


def viking_result(reply):
    if (
        not isinstance(reply, dict)
        or reply.get("code") != 0
        or not isinstance(reply.get("data"), dict)
    ):
        raise ValueError("viking_response_error")
    data = reply["data"]
    count = data.get("count")
    rows = data.get("result_list", [])
    if (
        type(count) is not int
        or count < 0
        or not isinstance(rows, list)
        or len(rows) != count
    ):
        raise ValueError("viking_response_invalid")
    if count == 0:
        return None, reply.get("request_id")
    doc = rows[0].get("doc_info") if isinstance(rows[0], dict) else None
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("doc_id"), str)
        or not doc["doc_id"]
    ):
        raise ValueError("viking_document_invalid")
    return doc["doc_id"], reply.get("request_id")


def viking(question, document_ids=None):
    from veadk.auth.veauth.utils import get_credential_from_vefaas_iam

    env = os.environ
    if env.get("DATABASE_VIKING_REGION", REGION) != REGION:
        raise ValueError("viking_region_mismatch")
    credential = get_credential_from_vefaas_iam()
    if not credential.session_token:
        raise RuntimeError("runtime_role_token_missing")
    r = Request()
    r.set_schema("https")
    r.set_method("POST")
    r.set_host(HOST)
    r.set_path("/api/knowledge/collection/search_knowledge")
    r.set_headers({"Host": HOST, "Content-Type": "application/json"})
    r.set_query({})
    r.set_body(
        json.dumps(
            viking_body(
                question,
                env["DATABASE_VIKING_COLLECTION"],
                env["DATABASE_VIKING_PROJECT"],
                document_ids,
            )
        )
    )
    SignerV4.sign(
        r,
        Credentials(
            credential.access_key_id,
            credential.secret_access_key,
            "air",
            REGION,
            credential.session_token,
        ),
    )
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as http:
        reply = (
            http.post(f"https://{HOST}{r.path}", headers=r.headers, content=r.body)
            .raise_for_status()
            .json()
        )
    return viking_result(reply)


@lru_cache(maxsize=1)
def tracer():
    # Local health and anonymous smoke checks can run without cloud credentials.
    expect_platform_trace = os.environ.get("S04_EXPECT_PLATFORM_TRACE") == "true"
    service = os.environ.get("OTEL_SERVICE_NAME") or os.environ.get(
        "OBSERVABILITY_OPENTELEMETRY_APMPLUS_SERVICE_NAME"
    )
    if expect_platform_trace and (not service or not service.strip()):
        # Validate the Runtime injection before SDK initialization; local SDK
        # configuration files must not silently satisfy the hosted contract.
        raise RuntimeError("apmplus_injection_missing")
    provider = TracerProvider()
    if expect_platform_trace:
        from veadk.tracing.telemetry.exporters.apmplus_exporter import (
            APMPlusExporter,
            APMPlusExporterConfig,
        )

        config = APMPlusExporterConfig(service_name=service)
        if not config.app_key:
            raise RuntimeError("apmplus_injection_missing")
        if not APMPlusExporter(config=config).register(provider):
            raise RuntimeError("apmplus_registration_failed")
    return provider.get_tracer("s04-runtime-validation")


@lru_cache(maxsize=1)
def probe():
    identity = Identity(
        os.environ["S04_OIDC_ISSUER"],
        os.environ["S04_OIDC_DISCOVERY"],
        os.environ["S04_OIDC_CLIENT"],
    )
    faq = json.loads(FAQ_PATH.read_text(encoding="utf-8"))
    access = None
    policy_path = os.environ.get("S04_KNOWLEDGE_ACCESS_POLICY_FILE")
    policy = os.environ.get("S04_KNOWLEDGE_ACCESS_POLICY")
    if policy_path is not None and policy is not None:
        raise ValueError("conflicting_knowledge_access_policy")
    if policy_path is not None:
        policy = Path(policy_path).read_text(encoding="utf-8")
    backend = os.environ.get("S04_KNOWLEDGE_BACKEND", "viking")
    openviking = None
    if backend == "openviking":
        if policy is not None or "S04_VIKING_DOC_IDS" in os.environ:
            raise ValueError("conflicting_knowledge_backend")
        client = OpenViking(os.environ)

        async def openviking(method, *args):
            return await asyncio.to_thread(getattr(client, method), *args)
    elif backend != "viking" or any(
        key.startswith("S04_OPENVIKING_") for key in os.environ
    ):
        raise ValueError("invalid_knowledge_backend")
    if policy is not None:
        config = json.loads(policy)
        access = KnowledgeAccess(config, faq, deployment_document_ids())

    async def retrieve(question, document_ids=None):
        return await asyncio.to_thread(viking, question, document_ids)

    return Probe(
        identity,
        os.environ["S04_ALLOWED_SUBJECT"],
        Store(),
        retrieve,
        faq,
        tracer(),
        BOOT,
        identity.issuer,
        access=access,
        openviking=openviking,
    )


def reply(status, body):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def invoke(request):
    authorization = request.headers.getlist("authorization")
    if len(authorization) != 1 or not 0 < len(authorization[0]) <= 24583:
        return reply(401, {"error": "unauthorized"})
    scheme, _, token = authorization[0].partition(" ")
    if scheme.lower() != "bearer" or not token:
        return reply(401, {"error": "unauthorized"})
    try:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return reply(415, {"error": "json_required"})
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 8192:
                return reply(413, {"error": "body_too_large"})
            raw.extend(chunk)
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        return reply(400, {"error": "invalid_json"})
    try:
        context = TraceContextTextMapPropagator().extract(
            {"traceparent": request.headers.get("traceparent", "")}
        )
        with tracer().start_as_current_span(
            "s04.invoke",
            context=context,
            kind=trace.SpanKind.SERVER,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                status, body = await probe().run(payload, token)
            except Exception:
                status, body = 503, {"error": "dependency_unavailable"}
            span.set_attribute("http.response.status_code", status)
            if status >= 500:
                span.set_status(trace.Status(trace.StatusCode.ERROR))
            ctx = span.get_span_context()
            if ctx.is_valid:
                body["trace_id"] = f"{ctx.trace_id:032x}"
        return reply(status, body)
    except Exception:
        return reply(503, {"error": "trace_unavailable"})


async def health(_request):
    return reply(200, {"status": "healthy"})


app = Starlette(
    routes=[
        Route("/ping", health),
        Route("/health", health),
        Route("/readiness", health),
        Route("/liveness", health),
        Route("/invoke", invoke, methods=["POST"]),
    ]
)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False, log_config=None)
