"""Confirmed BytePlus account initialization followed by official product purchase."""

import json
from urllib.parse import urlsplit

from contracts import MessagingError, public_result, validate_action
from messaging import digest
from private_files import write_preview


ACTION = "ActivateSmsProductInOneStep"
PRODUCTS = {"sms": "sms_intl", "whatsapp": "Whatsapp_SMS"}


class ServiceOnboarding:
    """Distinguish first activation from an additional product using current inventory."""

    def __init__(self, messaging):
        self.messaging = messaging
        self.client = messaging.client
        self.config = messaging.config
        self.store = messaging.store

    def _plan(self, response, channel):
        state = self.messaging._service_state(response, channel)
        if state["account_status"] not in ("activation_required", "available"):
            raise MessagingError("service_not_actionable", "The account state does not allow service activation.")
        rows = response["result"]["list"]
        if not rows or any(
            not isinstance(row, dict) or not isinstance(row.get("product"), str) or not row["product"]
            or type(row.get("status")) is not int or row["status"] not in (0, 1, 2, 3, 4, 5)
            for row in rows
        ) or len({row["product"] for row in rows}) != len(rows):
            raise MessagingError("service_state_unknown", "The product inventory is incomplete or ambiguous.")
        # Match the frontend overlay; a nonzero product status does not establish sending readiness.
        first = all(row["status"] == 0 for row in rows)
        if response["result"]["isNewAccount"] and not first:
            raise MessagingError("service_state_unknown", "A new account has inconsistent product state.")
        if first:
            candidates = [row for row in rows if row["product"] in PRODUCTS.values()]
            if not candidates or any(type(row.get("isAllowed")) is not bool for row in candidates):
                raise MessagingError("service_state_unknown", "Product activation permissions are incomplete.")
            selected = next((row for row in candidates if row["product"] == PRODUCTS.get(channel)), None)
            if not any(row["isAllowed"] for row in candidates) or (
                channel is not None and (selected is None or not selected["isAllowed"])
            ):
                raise MessagingError("service_not_actionable", "The requested service is not allowed for this account.")
            # The overseas handler accepts the global first-activation button's empty array.
            params, flow, destination = {"product": []}, "first_activation", "all"
        else:
            if channel is None:
                raise MessagingError("channel_required", "Choose SMS or WhatsApp when adding another service.")
            selected = next((row for row in rows if row["product"] == PRODUCTS[channel]), None)
            if selected is None or type(selected.get("isAllowed")) is not bool:
                raise MessagingError("service_state_unknown", "The requested product or its permission is missing.")
            if (not selected["isAllowed"] or selected["status"] not in (0, 5)
                    or selected.get("userStatus") == 2):
                raise MessagingError("service_not_actionable", "Only an allowed, unopened or unsubscribed product can be activated.")
            params = {"product": [PRODUCTS[channel]]}
            flow, destination = "additional_service", channel
        urls = self.config.get("common_buy_urls", {})
        url = urls.get(destination) if isinstance(urls, dict) else None
        parsed = urlsplit(url) if isinstance(url, str) else None
        if (parsed is None or parsed.scheme != "https" or parsed.netloc != "console.byteplus.com"
                or not parsed.path.startswith("/common-buy/") or parsed.query or parsed.fragment):
            raise MessagingError("runtime_invalid", "The official purchase URL is missing or invalid.")
        validate_action(self.config, ACTION, params)
        return {"flow": flow, "channel": channel, "params": params, "purchase_url": url}, state

    def status(self, channel=None):
        result = {"completed": False, "console_url": self.config["onboarding_console_url"],
                  "document_url": self.config["onboarding_document"]}
        try:
            response = self.client.call("ListAllSmsProduct", {}, read_only=True)
            state = self.messaging._service_state(response, channel)
        except MessagingError as exc:
            if exc.code != "api_binding_unverified":
                raise
            return {**result, "status": "verification_unavailable",
                    "verification_error": exc.as_dict()["error"],
                    "next_step": "Restore the declared API binding, then query service status again."}
        result.update(status=state["status"], completed=state["available"], verification=state)
        if state["available"]:
            return {**result, "next_step": "The requested service is available. Check its resources before sending."}
        try:
            plan, _ = self._plan(response, channel)
            result["activation"] = {key: value for key, value in plan.items() if key != "purchase_url"}
            result["next_step"] = "Run service-activation-preview, obtain confirmation, then service-activation-submit."
        except MessagingError as exc:
            result["activation"] = {"status": "unavailable", "error": exc.as_dict()["error"]}
            result["next_step"] = "Resolve the reported account/product state or select a channel, then check again."
        return result

    def _prepare(self, channel):
        identity, scope = self.messaging._scope()
        response = self.client.call("ListAllSmsProduct", {}, read_only=True)
        plan, state = self._plan(response, channel)
        request_hash = digest({"action": ACTION, "params": plan["params"]})
        # Bind activation state, versions and destination, without unrelated account configuration.
        snapshot = {key: response["result"][key] for key in ("isNewAccount", "status")}
        snapshot["products"] = sorted(
            [{key: row.get(key) for key in ("product", "status", "userStatus", "isAllowed")}
             for row in response["result"]["list"]], key=lambda row: row["product"])
        view_hash = digest({"plan": plan, "snapshot": snapshot,
                            "version": self.config["action_versions"][ACTION],
                            "status_version": self.config["action_versions"]["ListAllSmsProduct"]})
        return identity, scope, request_hash, view_hash, plan, state

    def preview(self, channel=None):
        identity, scope, request_hash, view_hash, plan, state = self._prepare(channel)
        summary = {"action": ACTION, "account_id": identity["account_id"], **plan}
        record = self.store.save(scope, request_hash, view_hash, summary, exclusive_action=ACTION)
        if record["state"] == "accepted":
            return {"status": "already_submitted", "confirmation": record["token"],
                    "result": json.loads(record["result"])}
        path = write_preview(self.store, record, "Activate BytePlus Messaging", {
            "Account": identity["account_id"], "Flow": plan["flow"],
            "Request": plan["params"], "Purchase page after acknowledgement": plan["purchase_url"],
            "Current state": state,
            "Next step": "The API initializes the account. Complete the purchase on the official page, then verify service status.",
        })
        submit_arguments = ["service-activation-submit", "--confirmation", record["token"]]
        if channel is not None:
            submit_arguments.extend(("--channel", channel))
        return {"status": "awaiting_confirmation", "confirmation": record["token"],
                "summary": {key: value for key, value in summary.items() if key != "purchase_url"},
                "private_preview_file": path, "submit_arguments": submit_arguments}

    def submit(self, channel, confirmation):
        _, scope = self.messaging._scope()
        stored = self.store.status(confirmation, scope)
        summary = stored["summary"]
        if summary.get("action") != ACTION or summary.get("channel") != channel:
            raise MessagingError("preview_changed", "The operation or selected channel differs from the preview.")
        request_hash = digest({"action": ACTION, "params": summary["params"]})
        record = self.store.get(confirmation, scope, request_hash)
        if record["state"] == "accepted":
            return json.loads(record["result"])
        # Stop unresolved and cancelled confirmations before querying or changing the activation flow.
        if record["state"] in ("pending", "unknown"):
            raise MessagingError("submission_outcome_unknown", "Check the original activation before another attempt.",
                                 outcome_unknown=True)
        if record["state"] != "prepared":
            raise MessagingError("confirmation_not_active", "This confirmation has been cancelled or completed.")
        _, current_scope, current_hash, view_hash, plan, _ = self._prepare(channel)
        if current_hash != request_hash or current_scope != scope:
            raise MessagingError("preview_changed", "The activation flow has changed. Create a new preview.")
        prior = self.store.reserve(confirmation, scope, request_hash, view_hash, exclusive_action=ACTION)
        if prior is not None:
            return prior
        request_id = None
        try:
            response = self.client.call(ACTION, plan["params"])
            value, request_id = response["result"], response["request_id"]
            if not isinstance(request_id, str) or not request_id:
                raise MessagingError("submission_outcome_unknown", "The activation acknowledgement has no Request ID.",
                                     outcome_unknown=True)
            # Overseas calls return an empty Result; validate order failures when a list is present.
            if value is None or value == "":
                orders = []
            elif isinstance(value, dict) and (value == {} or value.get("list") is None):
                if value and "list" not in value:
                    raise ValueError("invalid activation result")
                orders = []
            elif isinstance(value, dict) and isinstance(value.get("list"), list):
                orders = value["list"]
            else:
                raise ValueError("invalid activation result")
            if any(not isinstance(order, dict) or type(order.get("orderStatus")) is not int
                   or order["orderStatus"] not in (1, 2) for order in orders):
                raise ValueError("invalid activation orders")
            failed = [order for order in orders if order["orderStatus"] == 2]
            result = {"status": "activation_failed" if failed else "purchase_required",
                      "completed": False, "action": ACTION, "flow": plan["flow"],
                      "channel": channel, "request_id": request_id, "result": public_result(value)}
            if failed:
                result.update(failed_orders=public_result(failed),
                              next_step="Review the reported order failures. Do not navigate to the purchase page.")
            else:
                result.update(purchase_url=plan["purchase_url"],
                              next_step="Open the official purchase page, complete the purchase, then run service-status.")
        except MessagingError as exc:
            self.store.finish(confirmation, "unknown" if exc.outcome_unknown else "rejected", exc.as_dict())
            raise
        except Exception as exc:
            self.store.finish(confirmation, "unknown", {"status": "unknown", "request_id": request_id})
            raise MessagingError("submission_outcome_unknown", "The activation outcome is unknown. Check its original Request ID.",
                                 request_id=request_id, outcome_unknown=True) from exc
        self.store.finish(confirmation, "accepted", result)
        return result
