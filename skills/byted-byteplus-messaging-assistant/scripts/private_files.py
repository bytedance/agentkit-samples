"""Owner-only local artifacts and confirmation previews."""

import html
import json
import os
from pathlib import Path

from contracts import MessagingError, credential_free_result


def write_private(path, data):
    path = Path(path)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return str(path)


def write_preview(store, record, title, details):
    path = store.preview_path(record["token"])
    rows = "".join("<section><h2>" + html.escape(str(label)) + "</h2><pre>" +
                   html.escape(value if isinstance(value, str) else json.dumps(
                       credential_free_result(value), ensure_ascii=False, indent=2)) + "</pre></section>"
                   for label, value in details.items())
    document = ('<!doctype html><html lang="en"><meta charset="utf-8">'
                '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
                '<title>' + html.escape(title) + '</title><style>body{font:16px system-ui;max-width:900px;'
                'margin:40px auto;padding:0 24px;line-height:1.6}pre{white-space:pre-wrap;overflow-wrap:anywhere;'
                'padding:16px;background:#f3f5f9;border-radius:8px}h2{font-size:17px}</style><h1>' +
                html.escape(title) + '</h1><p>Review this private preview before confirming. '
                'A submitted request is not proof of approval, execution, or delivery.</p>' + rows + '</html>')
    try:
        write_private(path, document.encode())
    except OSError as exc:
        store.cancel(record["token"])
        raise MessagingError("preview_unavailable", "The private preview could not be created.") from exc
    return str(path)
