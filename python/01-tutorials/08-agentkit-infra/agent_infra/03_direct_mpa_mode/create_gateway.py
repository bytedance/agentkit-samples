"""一次性准备 Direct MPA 专属 IM 网关，使用 agent_infra/config.yaml 中的云账号。

python create_gateway.py --dry-run
python create_gateway.py                          # 配置未指定网关时，新建专属网关并开通 IM
python create_gateway.py --exclusive-gateway-id g-...  # 为已有网关开通 IM
python create_gateway.py --vpc-id vpc-...         # 指定新网关使用的网络
python create_gateway.py --private-only           # 仅开启私网入口，默认同时开启公私网
命令行和 config.yaml 的 mpa.exclusive_gateway_id 都可指定已有网关，命令行优先。
新建网关时如未指定 VPC，优先复用已有子网，条件相同时按 VPC ID 选择。
新建成功后可将输出的网关 ID 填入 mpa.exclusive_gateway_id 或传给 run.py。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from ipaddress import IPv4Network
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mpa_client import (  # noqa: E402
    StateLock,
    VolcServiceClient,
    matches_ingress,
    private_only_enabled,
)
from common.clients import HarnessInfraError  # noqa: E402
from common.config import _control_config, _read_yaml, _string  # noqa: E402
from common.state import _write_state, run, wait_until  # noqa: E402


def list_rows(call, action, collection, total_key, **filters):
    rows = []
    page = 1
    while True:
        result = call(action, {**filters, "PageNumber": page, "PageSize": 100})
        batch = result[collection] or []
        rows.extend(batch)
        if len(rows) >= result[total_key]:
            return rows
        if not batch:
            raise RuntimeError(f"{action} 分页提前结束")
        page += 1


def im_status(client, gateway_id):
    try:
        return client.call_agentkit(
            "GetIMChannelGatewayStatus", {"GatewayInstanceId": gateway_id}
        )
    except HarnessInfraError as exc:
        if (
            exc.status_code == 404
            and exc.code == "ResourceNotFound"
            and "the IM Gateway for GatewayId " in str(exc)
        ):
            return {"Status": "ABSENT"}
        raise


def usable_network(row, region, *, private_only=False):
    subnets = [s.get("SubnetId") for s in row.get("Subnets") or []]
    return (
        row.get("Type") == "Exclusive"
        and row.get("Status") == "Running"
        and row.get("Region", region) == region
        and "RuntimeGateway" in row["GatewayInstanceTypes"]
        and matches_ingress(row, private_only)
        and row.get("VpcId")
        and 1 <= len(subnets) <= 5
        and all(subnets)
        and len(set(subnets)) == len(subnets)
    )


def find_gateway(client, gateway_id, *, private_only=False):
    rows = list_rows(
        client.call_agentkit,
        "ListGatewayInstances",
        "GatewayInstances",
        "Total",
        GatewayInstanceIds=[gateway_id],
        GatewayInstanceTypes=["RuntimeGateway"],
        Status="Running",
    )
    for row in rows:
        if row["GatewayInstanceId"] == gateway_id and usable_network(
            row, client.control.region, private_only=private_only
        ):
            return row
    mode = "仅私网" if private_only else "公私网同时开启"
    raise RuntimeError(
        f"{gateway_id} 不存在或未满足 Direct MPA 的网关与网络条件（{mode}）"
    )


def subnet_plan(vpc_cidr, subnets, zones):
    by_zone = {}
    for row in sorted(subnets, key=lambda s: s["SubnetId"]):
        zone = row["ZoneId"]
        if (
            zone in zones
            and row["Status"] == "Available"
            and row.get("AvailableIpAddressCount", 0) > 0
        ):
            by_zone.setdefault(zone, {"zone": zone, "id": row["SubnetId"]})
    plan = list(by_zone.values())[:2]
    if len(plan) == 2:
        return plan
    block = IPv4Network(vpc_cidr)
    if block.prefixlen > 24:
        return []
    used = [IPv4Network(s["CidrBlock"]) for s in subnets if s.get("CidrBlock")]
    free = (
        net
        for net in block.subnets(new_prefix=24)
        if not any(net.overlaps(s) for s in used)
    )
    for zone, net in zip((z for z in zones if z not in by_zone), free):
        plan.append({"zone": zone, "cidr": str(net)})
        if len(plan) == 2:
            return plan
    return []


def choose_network(client, requested_vpc):
    zones = sorted(
        set(client.call_agentkit("GetAvailabilityZones", {})["AvailabilityZones"])
    )
    if len(zones) < 2:
        raise RuntimeError("专属网关需要两个可用区")

    def vpc_call(action, params):
        return client.call("vpc", action, params)

    filters = {"ProjectName": client.control.project_name or "default"}
    if requested_vpc:
        filters["VpcIds.1"] = requested_vpc
    vpcs = list_rows(vpc_call, "DescribeVpcs", "Vpcs", "TotalCount", **filters)
    candidates = []
    for row in sorted(vpcs, key=lambda vpc: vpc["VpcId"]):
        vid = row["VpcId"]
        if row["Status"] != "Available" or (requested_vpc and vid != requested_vpc):
            continue
        subnets = list_rows(
            vpc_call, "DescribeSubnets", "Subnets", "TotalCount", VpcId=vid
        )
        plan = subnet_plan(row["CidrBlock"], subnets, zones)
        if plan:
            existing_subnets = sum("id" in subnet for subnet in plan)
            candidates.append((existing_subnets, vid, plan))
            if existing_subnets == len(plan):
                break
    if candidates:
        _, vid, plan = max(candidates, key=lambda candidate: candidate[0])
        return {"vpc_id": vid, "subnets": plan}
    if requested_vpc:
        raise RuntimeError(f"{requested_vpc} 不可用或没有足够的子网空间")
    cidr = "10.0.0.0/16"
    return {"vpc_cidr": cidr, "subnets": subnet_plan(cidr, [], zones)}


def wait_network(client, collection, field, item_id):
    def fetch():
        result = client.call("vpc", f"Describe{collection}", {f"{field}s.1": item_id})
        rows = result[collection] or []
        return next((r for r in rows if r[field] == item_id), {})

    wait_until(
        fetch,
        lambda r: r.get("Status") == "Available",
        lambda r: r.get("Status")
        if r.get("Status") in {"Failed", "Deleting"}
        else None,
        description=f"等待 {item_id} 可用",
    )


def create_gateway(client, requested_vpc, plan, checkpoint):
    name = plan["name"]
    private_only = plan.get("private_only", False)
    project = client.control.project_name or "default"
    if requested_vpc and plan.get("vpc_id") != requested_vpc:
        raise RuntimeError("指定的 VPC 与上次网关创建计划不符")
    if not plan.get("vpc_id"):
        plan["vpc_id"] = client.call(
            "vpc",
            "CreateVpc",
            {
                "VpcName": name,
                "CidrBlock": plan["vpc_cidr"],
                "ClientToken": name,
                "ProjectName": project,
            },
        )["VpcId"]
        _write_state(checkpoint, plan)
    vid = plan["vpc_id"]
    wait_network(client, "Vpcs", "VpcId", vid)
    for index, subnet in enumerate(plan["subnets"], 1):
        if "id" not in subnet:
            subnet_name = f"{name}-{index}"
            subnet["id"] = client.call(
                "vpc",
                "CreateSubnet",
                {
                    "VpcId": vid,
                    "ZoneId": subnet["zone"],
                    "CidrBlock": subnet["cidr"],
                    "SubnetName": subnet_name,
                    "ClientToken": subnet_name,
                },
            )["SubnetId"]
            _write_state(checkpoint, plan)
        wait_network(client, "Subnets", "SubnetId", subnet["id"])

    subnet_ids = [s["id"] for s in plan["subnets"]]
    request = {
        "GatewayInstanceName": name,
        "ProjectName": project,
        "InstanceSpecCode": "gateway_small_x1",
        "GatewayInstanceTypes": ["RuntimeGateway"],
        "EnablePublicNetwork": not private_only,
        "EnablePrivateNetwork": True,
        "VpcId": vid,
        "ZoneIds": [s["zone"] for s in plan["subnets"]],
        "SubnetIds": subnet_ids,
    }
    if not plan.get("gateway_id"):
        # 创建接口没有 ClientToken，响应丢失时按本轮唯一名称找回实例。
        rows = list_rows(
            client.call_agentkit,
            "ListGatewayInstances",
            "GatewayInstances",
            "Total",
            GatewayInstanceName=name,
        )
        matches = [r for r in rows if r["GatewayInstanceName"] == name]
        if len(matches) > 1:
            raise RuntimeError(f"找到多个同名网关 {name}")
        created = (
            matches[0]
            if matches
            else client.call_agentkit(
                "CreateGatewayInstance", request, preserve_project=True
            )
        )
        plan["gateway_id"] = created["GatewayInstanceId"]
        _write_state(checkpoint, plan)
    gid = plan["gateway_id"]
    row = wait_until(
        lambda: client.call_agentkit("GetGatewayInstance", {"GatewayInstanceId": gid})[
            "GatewayInstance"
        ],
        lambda r: r["Status"] == "Running",
        lambda r: r["Status"]
        if r["Status"] not in {"Creating", "Updating", "Running"}
        else None,
        description=f"等待网关 {gid}",
    )
    if (
        not usable_network(row, client.control.region, private_only=private_only)
        or row["GatewayInstanceName"] != name
        or row["ProjectName"] != project
        or row["VpcId"] != vid
        or sorted(s["SubnetId"] for s in row["Subnets"]) != sorted(subnet_ids)
    ):
        raise RuntimeError(f"网关 {gid} 网络或归属与创建计划不符")
    return row


def prepare(
    client, requested_gateway, requested_vpc, checkpoint, *, private_only=False
):
    plan = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    if plan and plan.get("private_only", False) != private_only:
        raise RuntimeError("入口模式与上次网关创建计划不符，请使用原参数续跑")
    target = requested_gateway or plan.get("target")
    if target and not plan.get("name"):
        row = find_gateway(client, target, private_only=private_only)
    else:
        if not plan:
            plan = choose_network(client, requested_vpc)
            plan["name"] = f"mpa-im-{uuid.uuid4().hex[:16]}"
            plan["private_only"] = private_only
            _write_state(checkpoint, plan)
        row = create_gateway(client, requested_vpc, plan, checkpoint)
    gid = row["GatewayInstanceId"]
    status = im_status(client, gid)
    if status["Status"] == "ABSENT" and not plan.get("im_id"):
        result = client.call_agentkit(
            "CreateIMChannelGateway",
            {
                "GatewayInstanceId": gid,
                "AccessType": "auto",
                "AuthenticationType": "key-auth",
            },
            preserve_project=True,
        )
        plan.update(target=gid, im_id=result["IMGatewayId"], private_only=private_only)
        _write_state(checkpoint, plan)
    if status["Status"] != "RUNNING" or not status.get("IMGatewayId"):
        status = wait_until(
            lambda: im_status(client, gid),
            lambda r: r["Status"] == "RUNNING" and bool(r.get("IMGatewayId")),
            lambda r: r["Status"]
            if r["Status"] not in {"ABSENT", "CREATING", "RUNNING"}
            else None,
            description=f"等待 {gid} 开通 IM",
        )
    checkpoint.unlink(missing_ok=True)
    return {
        "GatewayInstanceId": gid,
        "IMGatewayId": status["IMGatewayId"],
        "VpcId": row["VpcId"],
        "SubnetIds": [s["SubnetId"] for s in row["Subnets"]],
    }


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--exclusive-gateway-id",
        help="指定入口模式匹配的已有 Runtime 网关，仅按需开通 IM",
    )
    parser.add_argument(
        "--private-only", action="store_true", help="仅开启私网入口，默认同时开启公私网"
    )
    parser.add_argument("--vpc-id", help="指定新网关使用的 VPC")
    parser.add_argument("--dry-run", action="store_true", help="只显示步骤")
    args = parser.parse_args()
    if args.dry_run:
        if args.private_only:
            print("仅私网入口，不开启公网，不修改已有网关的网络配置。")
        print(
            "命令行或配置指定网关 ID 时，检查该网关并按需开通 IM。\n"
            "未指定时，选用或创建 VPC 和子网，新建专属网关并开通 IM。两种方式都等待 IM 达到 RUNNING。"
        )
        return
    raw = _read_yaml()
    section = raw.get("mpa") or {}
    private_only = private_only_enabled(section, args.private_only)
    client = VolcServiceClient(_control_config(raw, require_credentials=True))
    region = client.control.region
    client.SERVICE_DEFAULTS = {
        **client.SERVICE_DEFAULTS,
        "vpc": ("GET", f"vpc.{region}.volcengineapi.com", "2020-04-01", False),
    }
    gid = args.exclusive_gateway_id or _string(
        section.get("exclusive_gateway_id"),
        "mpa.exclusive_gateway_id",
        allow_empty=True,
    )
    account = client.call("sts", "GetCallerIdentity")["AccountId"]
    scope = json.dumps([account, client.agentkit.scope, gid])
    checkpoint = (
        ROOT
        / ".local"
        / "gateway-setup"
        / (hashlib.sha256(scope.encode()).hexdigest()[:20] + ".json")
    )
    with StateLock(checkpoint.with_suffix(".lock")):
        result = prepare(
            client, gid, args.vpc_id, checkpoint, private_only=private_only
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    run(main)
