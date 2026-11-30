"""调用 UpdateRuntime 更新运行时描述或标签，再用 GetRuntime 回读。"""

from __future__ import annotations

from _common import (
    event,
    json_object,
    parser,
    poll_template,
    resolve_template_id,
    run,
    save_state,
    string_map,
    validate_template,
)
from _config import activate_control, load_config
from _http_client import RuntimeTemplateHttpClient


def main() -> None:
    config = load_config()
    args_parser = parser(
        "更新 Runtime 的 Description/Tags",
        resource=True,
        mutation=True,
    )
    description = args_parser.add_mutually_exclusive_group()
    description.add_argument("--description", help="替换描述")
    description.add_argument(
        "--clear-description", action="store_true", help="清空描述"
    )
    meta = args_parser.add_mutually_exclusive_group()
    meta.add_argument("--meta", type=json_object, help="整体替换字符串元数据 JSON 对象")
    meta.add_argument("--clear-meta", action="store_true", help="清空元数据")
    args = args_parser.parse_args()
    activate_control(config, require_credentials=not args.dry_run)

    template_id = resolve_template_id(args.runtime_template_id, dry_run=args.dry_run)
    body = {
        "RuntimeId": template_id,
    }
    if args.description is not None or args.clear_description:
        body["Description"] = "" if args.clear_description else args.description
    if args.meta is not None or args.clear_meta:
        metadata = {} if args.clear_meta else string_map(args.meta, "Meta")
        body["Tags"] = [{"Key": key, "Value": value} for key, value in metadata.items()]
    if len(body) == 1:
        raise RuntimeError(
            "pass --description, --clear-description, --meta, or --clear-meta"
        )

    action = "UpdateRuntime"
    event(
        action,
        "dry-run" if args.dry_run else "request",
        body,
        json_output=args.json_output,
    )
    if args.dry_run:
        return
    client = RuntimeTemplateHttpClient()
    accepted = client.call(action, body)
    if accepted.get("RuntimeId") != template_id:
        raise RuntimeError("UpdateRuntime returned an unexpected RuntimeId")
    if args.wait:
        response = poll_template(client, template_id, wanted="Ready")
    else:
        response = validate_template(
            client.call("GetRuntime", {"RuntimeId": template_id})
        )
    save_state(response)
    event(
        action,
        "response",
        body,
        response=response,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    run(main)
