"""Per-client DNS compatibility for public gateways; retain TLS host verification."""

import asyncio
import ipaddress
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend
from httpcore._backends.sync import SyncBackend


def dns_failure(error):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, socket.gaierror):
            return True
        error = error.__cause__ or error.__context__
    return False


def parse_host_dns(platform, raw):
    def servers(values):
        result = []
        for value in values:
            try:
                ip = ipaddress.ip_address(value)
            except ValueError:
                continue
            if (
                ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_unspecified
                or "%" in value
            ):
                continue
            value = str(ip)
            if value not in result:
                result.append(value)
            if len(result) == 2:
                return result
        return []

    if platform == "linux":
        result = servers(
            line.split()[1]
            for line in raw.splitlines()
            if len(line.split()) >= 2 and line.split()[0] == "nameserver"
        )
        if result:
            return result
    elif platform == "darwin":
        blocks = raw.split("DNS configuration (for scoped queries)", 1)[0].split(
            "resolver #"
        )
        for block in blocks[1:]:
            values, rejected = [], False
            for line in block.splitlines():
                key, sep, value = line.strip().partition(" : ")
                if not sep:
                    continue
                if (
                    key in ("domain", "search domain")
                    or (
                        key == "flags"
                        and ("Supplemental" in value or "Scoped" in value)
                    )
                    or (key == "options" and "mdns" in value)
                ):
                    rejected = True
                if key.startswith("nameserver["):
                    values.append(value.strip())
            result = servers(values)
            if not rejected and result:
                return result
    raise httpcore.ConnectError("Gateway host DNS lacks two default servers")


def host_dns_servers(timeout):
    try:
        if sys.platform == "darwin":
            raw = subprocess.run(
                ["/usr/sbin/scutil", "--dns"],
                capture_output=True,
                check=True,
                timeout=min(timeout, 3),
            ).stdout
        elif sys.platform.startswith("linux"):
            raw = Path("/etc/resolv.conf").read_bytes()
        else:
            raise httpcore.ConnectError("Gateway host DNS discovery unsupported")
        if len(raw) > 65536:
            raise httpcore.ConnectError("Gateway host DNS configuration too large")
        return parse_host_dns(
            "linux" if sys.platform.startswith("linux") else sys.platform, raw.decode()
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise httpcore.ConnectError("Gateway host DNS discovery failed") from None


def public_answers(rows):
    result = []
    for row in rows:
        ip = ipaddress.ip_address(str(row))
        if not ip.is_global or ip.is_multicast:
            raise httpcore.ConnectError("Gateway DNS fallback address rejected")
        result.append(str(ip))
    if not result:
        raise httpcore.ConnectError("Gateway DNS fallback empty")
    return sorted(set(result))


def addresses(host, port, timeout):
    if (
        port != 443
        or not host.lower().endswith(".volceapi.com")
        or any(c in host for c in " \t\r\n%:/\\")
    ):
        raise httpcore.ConnectError("Gateway DNS fallback scope rejected")
    import dns.resolver

    deadline = time.monotonic() + min(timeout if timeout is not None else 10, 10)

    def remaining():
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise httpcore.ConnectError("Gateway DNS fallback deadline")
        return budget

    resolver = (
        dns.resolver.Resolver()
    )  # Existing host DNS configuration, no fixed servers.
    resolver.lifetime = min(remaining(), 5)
    try:
        rows = list(resolver.resolve(host, "A"))
    except dns.exception.DNSException:
        servers = host_dns_servers(remaining())
        answers = []
        for index, server in enumerate(servers):
            configured = dns.resolver.Resolver(configure=False)
            configured.nameservers = [server]
            configured.lifetime = remaining() / (len(servers) - index)
            try:
                answers.append(public_answers(configured.resolve(host, "A")))
            except dns.exception.DNSException:
                # One configured resolver may still cache a negative answer for
                # a newly provisioned endpoint. Try the other within the budget.
                continue
        remaining()
        if not answers:
            raise httpcore.ConnectError("Gateway host DNS lookup failed") from None
        if any(answer != answers[0] for answer in answers[1:]):
            raise httpcore.ConnectError("Gateway host DNS answers disagree")
        return answers[0]
    return public_answers(rows)


class GatewaySyncBackend(SyncBackend):
    def connect_tcp(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ):
        options = dict(
            timeout=timeout, local_address=local_address, socket_options=socket_options
        )
        try:
            return super().connect_tcp(host, port, **options)
        except httpcore.ConnectError as error:
            if not dns_failure(error):
                raise
        # Connect to one validated answer; httpcore still negotiates TLS using
        # the original request hostname for SNI and certificate verification.
        return super().connect_tcp(addresses(host, port, timeout)[0], port, **options)


class GatewayAsyncBackend(AutoBackend):
    async def connect_tcp(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ):
        options = dict(
            timeout=timeout, local_address=local_address, socket_options=socket_options
        )
        try:
            return await super().connect_tcp(host, port, **options)
        except httpcore.ConnectError as error:
            if not dns_failure(error):
                raise
        rows = await asyncio.to_thread(addresses, host, port, timeout)
        return await super().connect_tcp(rows[0], port, **options)


def transport():
    value = httpx.HTTPTransport(trust_env=False)
    value._pool._network_backend = GatewaySyncBackend()
    return value


def async_transport():
    value = httpx.AsyncHTTPTransport(trust_env=False)
    value._pool._network_backend = GatewayAsyncBackend()
    return value
