"""Account-scoped resource choices for the private Messaging forms."""

from contracts import MessagingError


def resource_rows(response, key):
    result = response["result"]
    rows = result.get(key) if isinstance(result, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise MessagingError("invalid_resource_list", "The resource list is incomplete. Refresh it before choosing.",
                             request_id=response["request_id"])
    return rows


def choices(rows, value_key, name_key):
    options = {}
    for row in rows:
        value = row.get(value_key)
        if not isinstance(value, str) or not value:
            raise MessagingError("invalid_resource_list", "A resource has no valid identifier. Refresh the list.")
        name = row.get(name_key)
        label = name if isinstance(name, str) and name else value
        option = {"value": value, "label": label, "identifier": value}
        if value in options and options[value] != option:
            raise MessagingError("ambiguous_resource", "A resource has conflicting names. Narrow the search.")
        options[value] = option
    return list(options.values())


class FormResources:
    def __init__(self, messaging, kind):
        self.messaging = messaging
        self.client = messaging.client
        self.kind = kind

    def query(self, params):
        if not isinstance(params, dict) or set(params) - {"resource", "subAccount", "search"}:
            raise MessagingError("invalid_resource_query", "Choose a supported resource list.")
        resource = params.get("resource")
        allowed = {"groups"}
        if self.kind in {"batch-send", "sms-send"}:
            allowed.add("templates")
        if self.kind in {"whatsapp-template-create", "whatsapp-template-edit"}:
            allowed.update(("wabas", "languages"))
        if resource not in allowed:
            raise MessagingError("invalid_resource_query", "This resource list is not used by the current form.")
        fields = {"resource"}
        if resource in {"groups", "templates"}:
            fields.add("search")
        if resource in {"templates", "wabas"}:
            fields.add("subAccount")
        if set(params) - fields:
            raise MessagingError("invalid_resource_query", "This resource list does not support the supplied filters.")
        search = params.get("search", "")
        if not isinstance(search, str) or len(search) > 200:
            raise MessagingError("invalid_resource_query", "Search with a name of at most 200 characters.")
        group = params.get("subAccount")
        if resource in {"templates", "wabas"} and (not isinstance(group, str) or not group):
            raise MessagingError("message_group_required", "Choose a message group first.")
        identity, _ = self.messaging._scope()
        if resource == "groups":
            result = self.groups(search)
        elif resource == "wabas":
            from whatsapp_form import wabas
            result = {"options": wabas(self.client, group), "complete": True}
        elif resource == "languages":
            from whatsapp_form import languages
            result = {"options": languages(self.client), "complete": True}
        else:
            result = self.templates(group, search)
        return {**result, "account_id": identity["account_id"]}

    def groups(self, search):
        # Match the domestic form's bounded pagination; never present a partial inventory as complete.
        rows = []
        for page in range(1, 101):
            params = {"pageIndex": page, "pageSize": 100}
            if search:
                params["subAccountName"] = search
            response = self.client.call("GetSubAccountListForAgent", params, read_only=True)
            result = response["result"]
            total = result.get("total") if isinstance(result, dict) else None
            if type(total) is not int or total < 0:
                raise MessagingError("invalid_resource_list", "Message-group pagination is incomplete.",
                                     request_id=response["request_id"])
            if total == 0 and result.get("list") is None:
                items = []
            else:
                items = resource_rows(response, "list")
            rows.extend(items)
            if len(rows) >= total:
                return {"options": choices(rows, "subAccountId", "subAccountName"), "complete": True,
                        "empty_message": ("No message groups match this name. Try another name."
                                          if search else
                                          "No sending workspace is available in this account. Create a message group in the BytePlus console, then reopen this list.")}
            if not items:
                break
        raise MessagingError("resource_query_incomplete", "There are more message groups than this form can load. Search by name.")

    def templates(self, group, search):
        params = {"subAccount": group, "area": "overseas", "category": "SMS"}
        if search:
            params["name"] = search
        response = self.client.call("GetChannelTemplateList", params, read_only=True)
        rows = resource_rows(response, "list")
        channels = {"I18N_OTP", "I18N_MKT"} if self.kind == "sms-send" else {"I18N_MKT"}
        available = [row for row in rows if row.get("category") == "SMS"
                     and type(row.get("status")) is int and row["status"] == 3
                     and row.get("isOrder") is False and row.get("channelType") in channels]
        empty = ("No approved international SMS templates match this message group." if self.kind == "sms-send" else
                 "No approved international marketing SMS templates match this message group.")
        options = choices(available, "templateId", "name")
        for option in options:
            contents = [row.get("content") for row in available if row["templateId"] == option["value"]]
            if any(not isinstance(content, str) or not content for content in contents) or \
                    any(content != contents[0] for content in contents):
                raise MessagingError("ambiguous_resource", "A template has missing or conflicting content.")
            option["content"] = contents[0]
        return {"options": options, "complete": len(rows) < 1000,
                "empty_message": empty,
                "note": "The template query reached its limit. Search by name to narrow the results." if len(rows) >= 1000 else ""}
