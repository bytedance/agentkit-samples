#!/usr/bin/env python3
"""English CLI for BytePlus Messaging; private inputs remain local."""

import argparse
import json
import logging
import shutil
import subprocess
import sys

from batch import Batch, read_recipients
from client import BytePlusClient
from confirmation import ConfirmationStore, default_state_directory
from contracts import ACTIONS, MessagingError, load_runtime
from forms import FORMS, FormDisplay, PrivateForm, run_form
from messaging import Messaging, read_json
from operations import MUTATIONS, Operations
from onboarding import ServiceOnboarding


def parser():
    root = argparse.ArgumentParser(description="BytePlus Messaging: resource queries, templates, SMS tasks, and analytics")
    root.add_argument("--profile", help="Use the customer's selected bp profile; otherwise let the official SDK read its active configuration")
    root.add_argument("--credential-source", choices=("cli", "env"), default="cli")
    root.add_argument("--platform", help="Current host product name, or unknown when unavailable")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("runtime-info", help="Inspect package API bindings without network access")
    commands.add_parser("auth-status", help="Verify the current account and principal through STS")
    commands.add_parser("auth-login", help="Start official bp device login; requires an explicit profile")
    for name in ("service-status", "service-onboarding"):
        command = commands.add_parser(name, help="Check service activation or prepare its official console flow")
        command.add_argument("--channel", choices=("sms", "whatsapp"), help="Omit to check both channels separately")
    for name in ("service-activation-preview", "service-activation-submit"):
        command = commands.add_parser(name, help="Confirm account activation before continuing on the official purchase page")
        command.add_argument("--channel", choices=("sms", "whatsapp"),
                             help="Required when adding a product; first activation uses the Messaging purchase page")
        if name == "service-activation-submit":
            command.add_argument("--confirmation", required=True)
    query = commands.add_parser("api-read", help="Call a declared read action using its native parameters")
    query.add_argument("--action", required=True, choices=tuple(
        name for name, spec in ACTIONS.items() if spec.read_only and name != "TemplateUploadDemo"))
    query.add_argument("--params-file")
    query.add_argument("--private-output", help="Save credential-free business data in a new owner-only JSON file")
    statistics = commands.add_parser("statistics", help="Query native channel metrics for an explicit scope")
    statistics.add_argument("--channel", choices=("sms", "whatsapp"), required=True)
    statistics.add_argument("--params-file", required=True)
    for name in ("sms-preview", "sms-submit"):
        command = commands.add_parser(name, help="Privately preview or submit one confirmed international SMS")
        command.add_argument("--request-file", required=True)
        if name == "sms-submit":
            command.add_argument("--confirmation", required=True)
    for name in ("operation-preview", "operation-submit"):
        command = commands.add_parser(name, help="Privately preview or submit a supported template or batch task operation")
        command.add_argument("--action", choices=tuple(MUTATIONS), required=True)
        command.add_argument("--params-file", required=True)
        if name == "operation-submit":
            command.add_argument("--confirmation", required=True)
    for name in ("batch-preview", "batch-submit"):
        command = commands.add_parser(name, help="Prepare or confirm an immediate/scheduled SMS batch without exposing its recipient list")
        command.add_argument("--request-file", required=True)
        command.add_argument("--recipients-file", required=True)
        if name == "batch-submit":
            command.add_argument("--confirmation", required=True)
    example = commands.add_parser("batch-template", help="Download the current server CSV example privately")
    example.add_argument("--sub-account", required=True)
    example.add_argument("--template-id", required=True)
    example.add_argument("--output", required=True)
    form = commands.add_parser("form", help="Open a private form for a customer-confirmed operation")
    form.add_argument("--kind", choices=tuple(FORMS), required=True)
    form.add_argument("--prefill-file")
    form.add_argument("--display", choices=("host", "browser"), default="host")
    form.add_argument("--locale", default="en", help="Page language: en (default) or zh-CN; other values use Chinese")
    for name in ("cancel", "confirmation-status"):
        command = commands.add_parser(name, help="Cancel a local preview or inspect its persisted operation outcome")
        command.add_argument("--confirmation", required=True)
    return root


def run(args, config, *, client=None, store=None):
    if args.command == "runtime-info":
        return {"environment": config["environment"], "product": "BytePlus Messaging", "language": "en",
                "credential_tool": "bp", "console_url": config["console_url"],
                "actions": {name: {"configured": bool(config["action_versions"].get(name)),
                                   "version": config["action_versions"].get(name), "method": spec.method,
                                   "read_only": spec.read_only} for name, spec in ACTIONS.items()},
                "verification": "Configuration and offline tests are not proof of live API registration or validation."}
    if args.command == "auth-login":
        if not args.profile or args.credential_source != "cli":
            raise MessagingError("profile_required", "Select the BytePlus profile for this login explicitly.")
        executable = shutil.which("bp")
        if not executable:
            raise MessagingError("bp_missing", "Install the official CLI: npm install -g @byteplus/cli, then resume this task.")
        completed = subprocess.run(
            [executable, "login", "--profile", args.profile, "--region", config["login_region"],
             "--endpoint-url", config["signin_endpoint"], "--no-browser"], check=False)
        if completed.returncode:
            raise MessagingError("login_incomplete", "BytePlus login is incomplete. Check or cancel the device-code flow.")
        return {"status": "login_finished", "next_step": "auth-status"}
    store = store or ConfirmationStore(default_state_directory(config["environment"]))
    if args.command == "cancel":
        return store.cancel(args.confirmation)
    client = client or BytePlusClient(config, profile=args.profile, credential_source=args.credential_source,
                                      platform=args.platform)
    if args.command == "auth-status":
        return {"identity": client.identity(), "credential_source": args.credential_source}
    messaging = Messaging(client, store)
    if args.command == "confirmation-status":
        _, scope = messaging._scope()
        return store.status(args.confirmation, scope)
    if args.command == "service-status":
        return messaging.service_status(args.channel)
    if args.command == "service-onboarding":
        return messaging.onboarding(args.channel)
    if args.command == "service-activation-preview":
        return ServiceOnboarding(messaging).preview(args.channel)
    if args.command == "service-activation-submit":
        return ServiceOnboarding(messaging).submit(args.channel, args.confirmation)
    if args.command == "api-read":
        params = read_json(args.params_file) if args.params_file else {}
        return messaging.query(args.action, params, private_output=getattr(args, "private_output", None))
    if args.command == "statistics":
        return messaging.statistics(args.channel, read_json(args.params_file))
    if args.command == "sms-preview":
        return messaging.sms_preview(read_json(args.request_file))
    if args.command == "sms-submit":
        return messaging.sms_submit(read_json(args.request_file), args.confirmation)
    if args.command in {"operation-preview", "operation-submit"}:
        service, params = Operations(messaging), read_json(args.params_file)
        return service.preview(args.action, params) if args.command == "operation-preview" else service.submit(
            args.action, params, args.confirmation)
    if args.command in {"batch-preview", "batch-submit"}:
        service, request, data = Batch(messaging), read_json(args.request_file), read_recipients(args.recipients_file)
        return service.preview(request, data) if args.command == "batch-preview" else service.submit(
            request, data, args.confirmation)
    if args.command == "batch-template":
        return Batch(messaging).template_file(args.sub_account, args.template_id, args.output)
    if args.command == "form":
        prefill = read_json(args.prefill_file) if args.prefill_file else {}
        return run_form(PrivateForm(messaging, args.kind, prefill, locale=args.locale),
                        display=FormDisplay(args.display))
    raise MessagingError("unsupported_command", "This command is not supported.")


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        args = parser().parse_args(argv)
        result = run(args, load_runtime())
        print(json.dumps({"success": True, "result": result}, ensure_ascii=False))
        return 0
    except MessagingError as exc:
        print(json.dumps(exc.as_dict(), ensure_ascii=False))
        return 2
    except (OSError, ValueError, TypeError) as exc:
        # Never echo raw files, input JSON, credentials, or provider exception text.
        print(json.dumps({"success": False, "error": {"code": "local_input_error",
                          "message": "The local input or runtime configuration is invalid.", "type": type(exc).__name__}}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
