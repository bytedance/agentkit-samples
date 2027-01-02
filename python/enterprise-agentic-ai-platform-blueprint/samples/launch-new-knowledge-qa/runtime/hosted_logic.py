"""Application gate and session probe; dependencies are injected by the Runtime."""

from hashlib import sha256
import json
import re
from uuid import UUID, uuid4

from agent import answer_for_topic, answer_offline


class Probe:
    def __init__(
        self,
        identity,
        allowed_subject,
        store,
        retrieve,
        faq,
        tracer,
        boot,
        issuer="",
        access=None,
        openviking=None,
    ):
        self.identity = identity
        self.allowed_subject = allowed_subject
        self.store = store
        self.retrieve = retrieve
        self.faq = faq
        self.tracer = tracer
        self.boot = boot
        self.issuer = issuer
        self.access = access
        self.openviking = openviking

    async def run(self, payload, token):
        with self.tracer.start_as_current_span(
            "s04.auth", record_exception=False, set_status_on_exception=False
        ) as span:
            subject = await self.identity(token) if token else None
            allowed = subject is not None and (
                subject == self.allowed_subject
                or (self.access is not None and subject in self.access.subject_roles)
            )
            span.set_attribute("s04.auth.decision", "allow" if allowed else "deny")
        if subject is None:
            return 401, {"error": "unauthorized"}
        if not allowed:
            return 403, {"error": "forbidden"}
        owner = sha256(
            json.dumps([self.issuer, subject], separators=(",", ":")).encode()
        ).hexdigest()
        if not isinstance(payload, dict):
            return 400, {"error": "invalid_request"}
        op = payload.get("op")
        if isinstance(op, str) and op in {"remember", "recall", "memory_status"}:
            return 403, {"error": "memory_not_enabled"}
        if payload.keys() == {"op", "session_id"} and payload["op"] == "read":
            try:
                session_id = UUID(payload["session_id"])
            except (ValueError, TypeError, AttributeError):
                return 400, {"error": "invalid_session_id"}
            with self.tracer.start_as_current_span(
                "s04.session.read",
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                marker = await self.store.read(owner, session_id)
                span.set_attribute("s04.session.found", marker is not None)
            if marker is None:
                return 404, {"error": "session_not_found"}
            return 200, {
                "session_id": str(session_id),
                "marker": marker,
                "boot": self.boot,
            }
        if payload.keys() != {"op", "input"} or payload["op"] != "create":
            return 400, {"error": "invalid_request"}
        question = payload["input"]
        if not isinstance(question, str) or not 0 < len(question.strip()) <= 1000:
            return 400, {"error": "invalid_input"}
        scope = self.access.visible(subject) if self.access is not None else None
        answer = answer_offline(self.faq, question, scope)
        if answer["source"] is None:
            return 200, {"output": answer}
        with self.tracer.start_as_current_span(
            "s04.knowledge.retrieve",
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            if self.openviking is not None:
                span.set_attribute("s04.knowledge.backend", "openviking")
                topic = answer["source"]["id"]
                hit, receipt = await self.openviking(
                    "faq", question, topic, self.faq[topic]
                )
                if receipt:
                    span.set_attribute("s04.openviking.receipt", receipt)
                span.set_attribute("s04.knowledge.empty", hit is None)
                evidence = {
                    "knowledge_backend": "openviking",
                    "openviking_receipt": receipt,
                }
                if hit is None:
                    return 200, {"output": answer_for_topic(self.faq, ""), **evidence}
                answer["answer"] = hit["answer"]
                answer["source"]["uri"] = hit["uri"]
            elif scope is None:
                doc, receipt = await self.retrieve(question)
                expected_doc = answer["source"]["id"].replace("-", "_")
            else:
                ids = [document["id"] for document in scope.values()]
                doc, receipt = await self.retrieve(question, ids)
                if doc is not None and doc not in ids:
                    return 200, {"output": answer_for_topic(self.faq, "")}
                expected_doc = answer["source"]["document_id"]
            if self.openviking is None:
                if not isinstance(receipt, str) or not re.fullmatch(
                    r"[A-Za-z0-9_-]{1,128}", receipt
                ):
                    return 502, {"error": "retrieval_unverified"}
                span.set_attribute("s04.viking.receipt", receipt)
                span.set_attribute("s04.knowledge.empty", doc is None)
                evidence = {"viking_receipt": receipt}
                if doc is None:
                    return 200, {"output": answer_for_topic(self.faq, ""), **evidence}
                if doc != expected_doc:
                    return 502, {"error": "retrieval_unverified"}
        marker = uuid4().hex
        with self.tracer.start_as_current_span(
            "s04.session.write", record_exception=False, set_status_on_exception=False
        ):
            session_id = await self.store.insert(owner, marker)
        return 200, {
            "output": answer,
            "session_id": str(session_id),
            "marker": marker,
            "boot": self.boot,
            **evidence,
        }
