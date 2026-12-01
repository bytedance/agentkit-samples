"""Direct HTTP requests to the sandbox's v1 file API."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from _common import positive_int_env, redact


class SandboxFileClient:
    def __init__(self, endpoint: str) -> None:
        self.endpoint = urlsplit(endpoint)
        if (
            self.endpoint.scheme not in {"http", "https"}
            or not self.endpoint.hostname
            or self.endpoint.username
            or self.endpoint.password
            or self.endpoint.fragment
        ):
            raise ValueError(
                "Endpoint must be an HTTP(S) URL without userinfo or fragment"
            )
        self.timeout = positive_int_env("AGENTKIT_FILE_HTTP_TIMEOUT_SECONDS", 60)

    def url(self, operation: str, query: dict | None = None) -> str:
        parameters = parse_qsl(self.endpoint.query, keep_blank_values=True)
        parameters.extend((query or {}).items())
        return urlunsplit(
            (
                self.endpoint.scheme,
                self.endpoint.netloc,
                f"/v1/file/{operation}",
                urlencode(parameters),
                "",
            )
        )

    def request(self, method: str, operation: str, *, query=None, **kwargs):
        try:
            response = requests.request(
                method,
                self.url(operation, query),
                timeout=self.timeout,
                allow_redirects=False,
                **kwargs,
            )
        except requests.RequestException:
            raise RuntimeError(f"file/{operation}: network request failed") from None
        if not 200 <= response.status_code < 300:
            status = response.status_code
            try:
                payload = response.json()
                message = (
                    payload.get("message", "") if isinstance(payload, dict) else ""
                )
            except ValueError:
                message = ""
            response.close()
            raise RuntimeError(
                f"file/{operation}: HTTP {status} {redact(message)}".rstrip()
            )
        return response

    def json_response(self, response, operation: str) -> dict:
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError(f"file/{operation}: response is not JSON") from None
        finally:
            response.close()
        if not isinstance(payload, dict) or payload.get("success") is not True:
            message = payload.get("message", "") if isinstance(payload, dict) else ""
            raise RuntimeError(
                f"file/{operation}: {redact(message) or 'operation failed'}"
            )
        data = payload.get("data")
        if isinstance(data, dict) and data.get("success") is False:
            raise RuntimeError(f"file/{operation}: operation failed")
        return payload

    def post(self, operation: str, body: dict) -> dict:
        return self.json_response(self.request("POST", operation, json=body), operation)

    def upload(self, local_file: Path, remote_path: str) -> dict:
        with local_file.open("rb") as stream:
            response = self.request(
                "POST",
                "upload",
                data={"path": remote_path},
                files={"file": (local_file.name, stream, "application/octet-stream")},
            )
        return self.json_response(response, "upload")

    def download(self, remote_path: str, destination: Path, *, overwrite=False) -> dict:
        if destination.exists() and not overwrite:
            raise FileExistsError(f"{destination} already exists; pass --overwrite")
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=destination.name + ".", dir=destination.parent
        )
        digest = hashlib.sha256()
        size = 0
        try:
            with os.fdopen(descriptor, "wb") as stream:
                with self.request(
                    "GET", "download", query={"path": remote_path}, stream=True
                ) as response:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        stream.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            os.replace(temporary, destination)
        except requests.RequestException:
            raise RuntimeError("file/download: transfer interrupted") from None
        finally:
            Path(temporary).unlink(missing_ok=True)
        return {
            "remote_path": remote_path,
            "local_file": str(destination),
            "bytes_downloaded": size,
            "sha256": digest.hexdigest(),
        }
