"""Email collection inspection: EML and MBOX.

Message bodies are treated as untrusted data: lengths and bounded
excerpts are recorded; nothing inside a message is ever acted upon.
"""
from __future__ import annotations

import email
import mailbox
from email import policy

from . import Adapter, AdapterError, FileContext

POLICY = policy.default.clone() if hasattr(policy.default, "clone") else policy.default
MSG_CAP = 500
HEADER_FIELDS = ("From", "To", "Cc", "Subject", "Date", "Message-ID")


def _headers(msg) -> dict:
    out = {}
    for f in HEADER_FIELDS:
        v = msg.get(f)
        if v is not None:
            out[f.lower().replace("-", "_")] = str(v)[:300]
    return out


def _attachments(msg) -> list[dict]:
    atts = []
    try:
        parts = list(msg.walk())
    except Exception:  # noqa: BLE001 - malformed MIME
        return atts
    for part in parts:
        fname = part.get_filename()
        if fname:
            payload = part.get_payload(decode=False)
            size = len(payload) if isinstance(payload, (bytes, str)) else None
            atts.append({"filename": str(fname)[:200],
                         "content_type": (part.get_content_type() or "")[:100],
                         "size_estimate": size})
        if len(atts) >= 100:
            break
    return atts


class EmlAdapter(Adapter):
    id = "eml"
    types = frozenset({"eml"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        try:
            with ctx.open_ro() as f:
                msg = email.message_from_binary_file(f, policy=policy.default)
        except Exception as e:  # noqa: BLE001
            raise AdapterError(f"cannot parse eml: {str(e)[:150]}")
        headers = _headers(msg)
        if not headers:
            issues.append("no_parsable_headers")
        atts = _attachments(msg)
        body_chars = 0
        excerpt = ""
        try:
            body = msg.get_body(preferencelist=("plain", "html"))
            if body is not None:
                content = body.get_content()
                body_chars = len(content)
                excerpt = content[:400]
        except Exception as e:  # noqa: BLE001
            issues.append(f"body_read_failed: {str(e)[:100]}")
        if not headers.get("subject"):
            issues.append("missing_subject")
        return {"headers": headers,
                "attachment_count": len(atts),
                "attachments": atts,
                "body_chars": body_chars,
                "body_excerpt": excerpt.replace("\x00", ""),
                "entity_hints": [], "issues": issues}


class MboxAdapter(Adapter):
    id = "mbox"
    types = frozenset({"mbox"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        messages: list[dict] = []
        total = 0
        bad = 0
        first_date = last_date = None
        try:
            ctx.validate_for_path_use()   # EDD-016 (mailbox needs a path)
            mb = mailbox.mbox(ctx.path)
        except Exception as e:  # noqa: BLE001
            raise AdapterError(f"cannot open mbox: {str(e)[:150]}")
        try:
            for msg in mb:
                total += 1
                if total <= MSG_CAP:
                    try:
                        messages.append(_headers(msg))
                    except Exception:  # noqa: BLE001
                        bad += 1
                    d = msg.get("Date")
                    if d:
                        first_date = first_date or str(d)[:40]
                        last_date = str(d)[:40]
                    if hasattr(msg, "walk"):
                        n = len(_attachments(msg))
                        if n:
                            messages[-1]["attachment_count"] = n
                if total % 10_000 == 0 and total > MSG_CAP:
                    continue  # keep counting without parsing details
        except Exception as e:  # noqa: BLE001
            issues.append(f"mbox_read_stopped: {str(e)[:120]}")
        finally:
            mb.close()
        if total == 0:
            issues.append("no_messages_found")
        if bad:
            issues.append(f"malformed_messages_in_sample: {bad}")
        return {"message_count": total,
                "count_capped": False,
                "first_date": first_date,
                "last_date": last_date,
                "sample_headers": messages[:100],
                "sample_headers_capped_at": MSG_CAP,
                "entity_hints": [], "issues": issues}
