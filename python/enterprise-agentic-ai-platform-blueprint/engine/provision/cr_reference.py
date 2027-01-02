"""Read existing CR parents through production CloudControl for Terraform plans."""

from copy import copy
import json
import os
from pathlib import Path
import re
import sys

import volcenginesdkcore as core

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.provision.cloud import Cloud, TIMEOUT, cloud_call, request_id
from engine.errors import Blocked, emit_diagnostic, require

TYPES = {
    "registry": "Volcengine::CR::Registry",
    "namespace": "Volcengine::CR::NameSpace",
}
READ_PATH = "/GetResource/2025-06-01/cloudcontrol/post/application_json/"


def _object(value):
    return value if isinstance(value, dict) else {}


def resolve(query, env):
    kind = _object(query).get("kind")
    require(isinstance(kind, str) and kind in TYPES, "CR_REFERENCE_TYPE_INVALID")
    required = {"kind", "region", "registry"} | (
        {"namespace"} if kind == "namespace" else set()
    )
    require(
        isinstance(query, dict)
        and required <= set(query) <= required | {"expected_account_id"},
        "CR_REFERENCE_FIELDS",
    )
    region, registry = query["region"], query["registry"]
    name = registry if kind == "registry" else query["namespace"]
    require(
        isinstance(region, str)
        and len(region) <= 63
        and re.fullmatch(r"[a-z]{2}-[a-z0-9]+(?:-[a-z0-9]+)*", region)
        and isinstance(registry, str)
        and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,89}", registry)
        and isinstance(name, str)
        and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,89}", name),
        "CR_REFERENCE_FORMAT",
    )
    expected = query.get("expected_account_id")
    if expected is None:
        expected = env.get("AGENT_INFRA_CR_EXPECTED_ACCOUNT_ID")
    require(
        expected is None
        or isinstance(expected, str)
        and re.fullmatch(r"[0-9]{5,20}", expected),
        "CR_REFERENCE_ACCOUNT_FORMAT",
    )
    cloud = Cloud({"region": region}, expected, env)
    if expected is not None:
        cloud.account()
    config = copy(cloud.api.configuration)
    config.host = f"cloudcontrol.{region}.volcengineapi.com"
    api = core.ApiClient(config)
    identifier = registry if kind == "registry" else f"{registry}|{name}"
    result, http, headers = cloud_call(
        "CR_PROD_GET_RESOURCE",
        api.call_api,
        READ_PATH,
        "POST",
        {},
        [],
        {"Accept": "application/json", "Content-Type": "application/json"},
        body={"TypeName": TYPES[kind], "Identifier": identifier, "RegionID": region},
        response_type="object",
        auth_settings=["volcengineSign"],
        _return_http_data_only=False,
        **TIMEOUT,
    )
    response = _object(result)
    desc = _object(_object(response.get("Result", response)).get("ResourceDescription"))
    props = desc.get("Properties")
    if isinstance(props, str):
        try:
            props = json.loads(props)
        except ValueError:
            props = None
    props = _object(props)
    if (
        http != 200
        or desc.get("Identifier") != identifier
        or props.get("Name") != name
        or (kind == "namespace" and props.get("Registry") != registry)
    ):
        emit_diagnostic(
            "cr_reference_mismatch",
            resource_type=TYPES[kind],
            http=http,
            request_id=request_id(headers),
        )
        raise Blocked("CR_PROD_GET_RESOURCE_MISMATCH")
    if kind == "registry" and _object(props.get("Status")).get("Phase") != "Running":
        emit_diagnostic(
            "cr_reference_not_running",
            resource_type=TYPES[kind],
            http=http,
            request_id=request_id(headers),
        )
        raise Blocked("CR_REFERENCE_REGISTRY_NOT_READY")
    return {"name": name}


def main():
    try:
        print(json.dumps(resolve(json.load(sys.stdin), os.environ)))
    except Blocked as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("CR_REFERENCE_READ_FAILED")


if __name__ == "__main__":
    main()
