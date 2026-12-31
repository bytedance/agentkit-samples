"""Read the Runtime role's model key before VeADK imports its config."""

import json
import sys

try:
    from runtime_model_key import ModelKeyUnavailable, configure_model_key
except ModuleNotFoundError:
    from engine.runtime_model_key import ModelKeyUnavailable, configure_model_key


class AuthenticationProbe:
    """The pinned AgentKit envelope remains authenticated by the Gateway."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        headers = dict(scope.get("headers", []))
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or scope.get("path") != "/invoke"
            or headers.get(b"x-agentinfra-probe") != b"authentication-v1"
        ):
            return await self.app(scope, receive, send)
        raw = bytearray()
        status = 200
        while True:
            message = await receive()
            raw.extend(message.get("body", b""))
            if len(raw) > 4096:
                status = 413
                break
            if not message.get("more_body"):
                break
        try:
            if status == 200 and json.loads(raw) != {
                "agentinfra_probe": "authentication-v1"
            }:
                status = 400
        except (ValueError, UnicodeError):
            status = 400
        body = json.dumps(
            {
                "agentinfra_probe": "authentication-v1",
                "status": "ok" if status == 200 else "invalid",
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


try:
    from runtime_model_key import ModelKeyUnavailable, configure_model_key
except ModuleNotFoundError as exc:
    if exc.name != "runtime_model_key":
        raise
    from engine.runtime_model_key import ModelKeyUnavailable, configure_model_key


def main() -> None:
    try:
        receipt = configure_model_key()
    except ModelKeyUnavailable as exc:
        print(json.dumps(exc.receipt()), file=sys.stderr, flush=True)
        sys.exit("S01 model credential unavailable (" + exc.code + ")")
    print(json.dumps(dict(receipt, event="model-key-ready")), flush=True)
    import agent

    agent.agent_server_app.app.add_middleware(AuthenticationProbe)
    agent.agent_server_app.run(host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
