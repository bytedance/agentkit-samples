"""同页勾选国内及国际短信，确认整个选择集合后先签协议再开通，逐商品核实结果。"""

import hashlib
import hmac
import json
from collections import OrderedDict

import service_onboarding


def normalize_products(products):
    """normalize_products 只接受两个已支持商品的显式选择，不推断或补全客户选择。"""
    if (not isinstance(products, list) or len(products) > 2
            or any(not isinstance(product, str) or product not in service_onboarding.SUPPORTED_PRODUCTS
                   for product in products) or len(set(products)) != len(products)):
        raise service_onboarding.ServiceOnboardingError("请选择国内短信或国际及港澳台短信", "unsupported_product")
    return [product for product in service_onboarding.SUPPORTED_PRODUCTS if product in products]


def snapshots(client, products, *, scope=None):
    """snapshots 从同一次账号响应解释各商品，避免总览混合不同时间或账号的状态。"""
    response = client.call(service_onboarding.READ_ACTION, {}, use_cli=False, expected_credential_scope=scope)
    return [service_onboarding.status(client, product=product, scope=scope, response=response)
            for product in products]


def preview(client, products, *, scope):
    """preview 绑定选择集合、原账号和逐商品状态；选项改变后必须重新确认。"""
    selected = normalize_products(products)
    if not selected:
        return None
    views = snapshots(client, selected, scope=scope)
    for view in views:
        client.observation.emit("path", phase="selection_status", product=view["product"]["product"], status=view["status"])
        if not view["can_submit"]:
            raise service_onboarding.ServiceOnboardingError("所选商品当前不能提交，请刷新状态", view["status"])
    protocols = OrderedDict()
    for view in views:
        for protocol in view["protocols"]:
            protocols[protocol["document_id"]] = protocol
    value = {"products": views, "protocols": list(protocols.values())}
    encoded = json.dumps({"scope": scope, "preview": value}, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode()
    return {**value, "digest": hashlib.sha256(encoded).hexdigest()}


def _results(client, current, scope, order, progress):
    rows = []
    orders = (order or {}).get("result", {}).get("list", [])
    orders = orders if isinstance(orders, list) else []
    for initial in current["products"]:
        product = initial["product"]["product"]
        stage = progress[product]
        request_id = stage.get("request_id")
        activation = initial["status"] != "protocol_confirmation_required"
        # 未尝试的商品，以及只签协议但未开通的商品，不继承其他商品的未知结果。
        not_submitted = stage["phase"] == "not_submitted" or (
            stage["phase"] == "protocol_confirmed" and activation
        )
        latest, query_error = None, None
        if not not_submitted:
            try:
                latest, query_error = service_onboarding._verify(client, scope, request_id, product=product)
            except service_onboarding.ServiceOnboardingError as error:
                query_error = {"code": error.code}
        status = "not_submitted" if not_submitted else (latest or {}).get("status", "submission_outcome_unknown")
        available = (latest or {}).get("available") is True
        matching = [item for item in orders if isinstance(item, dict) and item.get("product") == product]
        failure = stage.get("failure")
        error_code = None
        message = None
        if available or not_submitted:
            pass
        elif failure is not None:
            error_code = failure.code
            message = str(failure)
            status = "submission_outcome_unknown" if failure.outcome_unknown else "service_onboarding_failed"
        elif order and stage["phase"] == "activation" and (
            len(matching) != 1 or type(matching[0].get("orderStatus")) is not int or matching[0]["orderStatus"] != 1
        ):
            explicit_failure = (len(matching) == 1 and type(matching[0].get("orderStatus")) is int
                                and matching[0]["orderStatus"] == 2)
            status = "service_onboarding_failed" if explicit_failure else "submission_outcome_unknown"
            error_code = "service_activation_failed"
            message = matching[0].get("orderDetail") if explicit_failure else None
        elif status in ("activation_required", "reopening_required", "protocol_confirmation_required"):
            status = "activation_pending" if stage["phase"] == "activation" else "protocol_confirmation_pending"
        client.observation.emit("path", phase="product_result", product=product, status=status, error_code=error_code)
        unknown = status not in (
            "available", "activation_pending", "protocol_confirmation_pending", "service_onboarding_failed",
            "not_submitted", "product_not_allowed", "product_forced_closed", "account_disabled", "arrears_closed", "expired_closed",
        )
        rows.append({"product": product, "status": status, "available": available,
                     "verified": available, "requestId": request_id, "code": error_code,
                     "message": message, "outcomeUnknown": unknown, "verification_error": query_error})
    request_id = (order or {}).get("request_id") or next(
        (row["requestId"] for row in rows if row["outcomeUnknown"] and row["requestId"]), None,
    ) or next((row["requestId"] for row in reversed(rows) if row["requestId"]), None)
    return {"products": rows, "available": all(row["available"] for row in rows),
            "outcomeUnknown": any(row["outcomeUnknown"] for row in rows), "requestId": request_id}


def _failure(error):
    response = error.response or {}
    details = response.get("error") or {}
    if not response:
        return error
    rejected = details.get("request_sent") is False or details.get("code") in (
        "1001", "1023", "1024", "InvalidActionOrVersion", "InvalidAction", "InvalidVersion",
    )
    return service_onboarding.ServiceOnboardingError(
        details.get("message") or str(error), details.get("code", error.code),
        request_id=response.get("request_id"), outcome_unknown=not rejected,
    )


def submit(client, selected, digest, *, scope):
    """submit 在任何写入前核对整个集合；全部签署成功后只开通需要开通的所选商品。"""
    with client.observation.span("products_submit") as outcome:
        current = preview(client, selected, scope=scope)
        if current is None or not hmac.compare_digest(digest, current["digest"]):
            raise service_onboarding.ServiceOnboardingError("账号、商品或协议清单已变化，请重新确认", "digest_mismatch")
        reservations = []
        try:
            # 在发起任何写入前占用全部商品，失败仅释放本次已占用的记录。
            for view in current["products"]:
                path = service_onboarding._reservation_path(scope, view["product"]["product"])
                service_onboarding._reserve(path)
                reservations.append(path)
        except Exception:
            for path in reservations:
                path.unlink(missing_ok=True)
            raise
        order = None
        progress = {view["product"]["product"]: {"phase": "not_submitted"} for view in current["products"]}
        attempted = []
        try:
            for view, path in zip(current["products"], reservations):
                product = view["product"]["product"]
                attempted = [product]
                progress[product]["phase"] = "protocol_confirmation"
                agreement = service_onboarding.confirm_protocols(
                    client, view, scope, path, release_on_failure=False,
                )
                progress[product].update({"phase": "protocol_confirmed", "request_id": agreement.get("request_id")})
            activate = [view["product"]["product"] for view in current["products"]
                        if view["status"] != "protocol_confirmation_required"]
            client.observation.emit("path", phase="activation_selection", products=activate)
            attempted = activate
            if activate:
                for product in activate:
                    progress[product].update({"phase": "activation", "request_id": None})
                order = client.call(service_onboarding.ACTIVATION_ACTION, {"product": activate},
                                    use_cli=False, expected_credential_scope=scope)
                for product in activate:
                    progress[product]["request_id"] = order.get("request_id")
                if order.get("success") is not True:
                    raise service_onboarding.ServiceOnboardingError("开通请求失败，请按原请求核实", response=order)
        except service_onboarding.ServiceOnboardingError as error:
            failure = _failure(error)
            for product in attempted:
                progress[product].update({"failure": failure, "request_id": failure.request_id})
        except Exception:
            # 写入异常只标记实际尝试商品，其他商品明确未提交。
            failure = service_onboarding.ServiceOnboardingError(
                "请求结果待核实，请查询原请求", "submission_outcome_unknown", outcome_unknown=True,
            )
            for product in attempted:
                progress[product]["failure"] = failure
        result = _results(client, current, scope, order, progress)
        # 组合层是这些记录唯一释放方，helper 不提前释放；每条只清理一次。
        for row, path in zip(result["products"], reservations):
            keep = row["outcomeUnknown"] or row["status"] in ("activation_pending", "protocol_confirmation_pending")
            client.observation.emit("path", phase="reservation_result", product=row["product"], retained=keep)
            if not keep:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    client.observation.emit("path", phase="reservation_cleanup", product=row["product"],
                                            error_code="local_confirmation_unavailable")
        outcome["result_class"] = "available" if result["available"] else (
            "unknown" if result["outcomeUnknown"] else "incomplete"
        )
        return result
