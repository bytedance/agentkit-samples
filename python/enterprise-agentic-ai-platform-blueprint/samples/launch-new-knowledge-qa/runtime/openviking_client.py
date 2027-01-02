"""S04 single employee access to the hosted Beijing OpenViking data plane."""

import re
import unicodedata

import httpx
from volcengine.Credentials import Credentials
from volcengine.auth.SignerV4 import SignerV4
from volcengine.base.Request import Request


BASE = "https://api.vikingdb.cn-beijing.volces.com/openviking/api/v1"
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
RECEIPT = re.compile(r"[A-Za-z0-9_.-]{1,128}")
SEGMENT = r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}"
RESOURCE = re.compile(r"viking://resources/s04-[a-z0-9-]+(?:/" + SEGMENT + r")*")


def require(condition, code):
    if not condition:
        raise ValueError(code)


def descendant(uri, directory):
    return (
        isinstance(uri, str)
        and uri.startswith(directory + "/")
        and all(
            0 < len(part) <= 255
            and part not in {".", ".."}
            and all(
                ch not in "\\%?#" and not unicodedata.category(ch).startswith("C")
                for ch in part
            )
            for part in uri[len(directory) + 1 :].split("/")
        )
    )


def safe_receipt(value):
    return value if isinstance(value, str) and RECEIPT.fullmatch(value) else None


def valid_direct_key(value):
    return (
        isinstance(value, str)
        and not value.startswith("{")
        and re.fullmatch(r"[\x21-\x7e]{12,1024}", value) is not None
    )


def read_key(http, secret_name, version_id):
    from veadk.auth.veauth.utils import get_credential_from_vefaas_iam

    cred = get_credential_from_vefaas_iam()
    require(cred.session_token, "openviking_role_token_missing")
    host = "kms.cn-beijing.volcengineapi.com"
    request = Request()
    request.set_schema("https")
    request.set_method("GET")
    request.set_host(host)
    request.set_path("/")
    request.set_headers({"Host": host})
    request.set_query(
        {
            "Action": "GetSecretValue",
            "Version": "2021-02-18",
            "SecretName": secret_name,
            "VersionID": version_id,
        }
    )
    credentials = Credentials(
        cred.access_key_id,
        cred.secret_access_key,
        "kms",
        "cn-beijing",
        cred.session_token,
    )
    SignerV4.sign(request, credentials)
    payload = (
        http.get(request.build(), headers=request.headers).raise_for_status().json()
    )
    result = payload.get("Result") or {}
    value = result.get("SecretValue")
    require(result.get("VersionID") == version_id, "openviking_secret_version_invalid")
    # A JSON value is either the retired wrapping format or a misconfigured Secret.
    require(valid_direct_key(value), "openviking_secret_key_invalid")
    return value


def setting(env, name, pattern):
    value = env.get("S04_OPENVIKING_" + name, "")
    require(re.fullmatch(pattern, value), "invalid_openviking_" + name.lower())
    return value


class OpenViking:
    def __init__(self, env, http=None, key_reader=read_key):
        self.collection = setting(env, "COLLECTION_ID", r"ov-[a-z0-9-]{4,63}")
        self.space = setting(env, "SPACE_ID", ID)
        self.user = setting(env, "USER_ID", ID)
        self.agent = setting(env, "AGENT_ID", ID)
        self.knowledge = setting(env, "KNOWLEDGE_URI", RESOURCE)
        self.memory = f"viking://user/{self.user}/memories"
        self.secret = setting(env, "KEY_SECRET_NAME", r"[A-Za-z0-9/_+=.@-]{2,128}")
        self.version = setting(
            env, "KEY_VERSION_ID", r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
        )
        self.http = (
            http
            if http is not None
            else httpx.Client(
                timeout=httpx.Timeout(12, connect=5),
                trust_env=False,
                follow_redirects=False,
            )
        )
        self.key_reader = key_reader

    def _headers(self):
        key = self.key_reader(self.http, self.secret, self.version)
        return {"Authorization": "Bearer " + key, "X-OpenViking-Agent": self.agent}

    def _call(self, headers, method, path, body=None):
        response = self.http.request(method, BASE + path, headers=headers, json=body)
        response.raise_for_status()
        payload = response.json()
        require(
            isinstance(payload, dict)
            and payload.get("status") == "ok"
            and isinstance(payload.get("result"), dict),
            "openviking_response_invalid",
        )
        result = payload["result"]
        receipt = next(
            (
                valid
                for name in (
                    "x-request-id",
                    "x-volc-request-id",
                    "x-tt-logid",
                    "request-id",
                )
                if (valid := safe_receipt(response.headers.get(name))) is not None
            ),
            None,
        )
        return result, receipt

    def _find(self, query, context, directory):
        kind = {"resource": "resources", "memory": "memories"}[context]
        result, receipt = self._call(
            self._headers(),
            "POST",
            "/search/find",
            {
                "query": query,
                "target_uri": directory,
                "context_type": context,
                "limit": 5,
                "level": 2,
                "read_content": True,
            },
        )
        rows = result.get(kind)
        require(isinstance(rows, list) and len(rows) <= 5, "openviking_results_invalid")
        for row in rows:
            require(
                isinstance(row, dict)
                and row.get("context_type") == context
                and descendant(row.get("uri"), directory),
                "openviking_result_scope_mismatch",
            )
        return rows, receipt

    def faq(self, question, topic, entry):
        rows, receipt = self._find(question, "resource", self.knowledge)
        marker = f"条目 ID：`{topic}`"
        for row in rows:
            content = row.get("content")
            if (
                isinstance(content, str)
                and marker in content
                and entry["source"] in content
            ):
                answer = next(
                    (
                        line.strip()
                        for line in content.splitlines()
                        if line.strip() == entry["answer"]
                    ),
                    None,
                )
                if answer:
                    return {"answer": answer, "uri": row["uri"]}, receipt
        return None, receipt

    def remember(self, text):
        headers = self._headers()
        session, created = self._call(
            headers,
            "POST",
            "/sessions",
            {
                "auto_commit_policy": None,
                "memory_policy": {
                    "self": {"enabled": True},
                    "peer": {"enabled": False},
                    "memory_types": ["preferences"],
                },
            },
        )
        sid = session.get("session_id")
        require(
            isinstance(sid, str)
            and ID.fullmatch(sid)
            and session.get("uri") == f"viking://user/{self.user}/sessions/{sid}"
            and isinstance(session.get("user"), dict)
            and session["user"].get("user_id") == self.user
            and session["user"].get("account_id") == self.space
            and "auto_commit_policy" in session
            and session["auto_commit_policy"] is None,
            "openviking_session_owner_mismatch",
        )
        path = f"/sessions/{sid}"
        _, appended = self._call(
            headers, "POST", path + "/messages", {"role": "user", "content": text}
        )
        commit, submitted = self._call(
            headers, "POST", path + "/commit", {"keep_recent_count": 0}
        )
        task = commit.get("task_id")
        require(
            commit.get("status") == "accepted"
            and commit.get("session_id") == sid
            and commit.get("archived") is True
            and isinstance(task, str)
            and ID.fullmatch(task),
            "openviking_commit_not_accepted",
        )
        return {
            "status": "accepted",
            "task_id": task,
            "session_id": sid,
            "openviking_receipts": {
                "session": created,
                "message": appended,
                "commit": submitted,
            },
            "openviking_commit_trace": safe_receipt(commit.get("trace_id")),
        }

    def task(self, task_id):
        require(
            isinstance(task_id, str) and ID.fullmatch(task_id),
            "openviking_task_id_invalid",
        )
        result, receipt = self._call(self._headers(), "GET", f"/tasks/{task_id}")
        status = result.get("status")
        require(
            result.get("task_id") == task_id
            and result.get("task_type") == "session_commit"
            and status in {"pending", "running", "completed", "failed"},
            "openviking_task_invalid",
        )
        output = {"status": status, "task_id": task_id, "openviking_receipt": receipt}
        if status == "completed":
            data = result.get("result") or {}
            counts = data.get("memories_extracted")
            require(
                isinstance(counts, dict)
                and all(type(n) is int and n >= 0 for n in counts.values()),
                "openviking_extraction_invalid",
            )
            output["memories_extracted"] = sum(counts.values())
        return output

    def recall(self, text):
        rows, receipt = self._find(text, "memory", self.memory)
        hits = [
            {"uri": row["uri"], "content": row["content"][:4000]}
            for row in rows
            if isinstance(row.get("content"), str) and row["content"].strip()
        ]
        return {"memories": hits, "openviking_receipt": receipt}
