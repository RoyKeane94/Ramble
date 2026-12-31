import logging

from .tools import (
    ToolError,
    as_tool_result,
    blog_allowed,
    call_tool,
    crm_allowed,
    tool_definitions,
    webhook_allowed,
)

logger = logging.getLogger(__name__)

SERVER_NAME = "ramble"
SERVER_VERSION = "1.0.0"
LATEST_PROTOCOL = "2025-06-18"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "Ramble is a camera roll for speech. Each take has a stable id and an updated timestamp. "
    "Use search_takes for questions about what the user said. "
    "Use list_recent_takes for a daily or weekly digest. "
    "Use get_take for full text. "
    "Use update_take to file a take into an album or star it. "
    "Use create_album when you need a new album. "
    "Pass updated_since when you only want what changed."
)
WEBHOOK_INSTRUCTIONS = (
    " You can register a take-ready webhook with save_take_ready_webhook so Ramble POSTs "
    "{event: take.ready, take_id} when a take first becomes ready; then call get_take. "
    "Use get_take_ready_webhook_status / clear_take_ready_webhook to check or remove it."
)
CRM_INSTRUCTIONS = (
    " You also have Ramble CRM tools (superuser only; same data as /crm/). "
    "Start with get_crm_schema for field names and allowed values. "
    "Read: list_crm_contacts (dashboard filters + paging), get_crm_contact. "
    "Write: create_crm_contact, update_crm_contact (fields; append_notes), "
    "bulk_update_crm_contacts (ids, slugs, or filters + source; dry_run), delete_crm_contact, "
    "bulk_delete_crm_contacts, log_crm_call, log_crm_email, bulk_log_crm_emails. "
    "list_crm_contacts: filter by source and contact id range. "
    "Types: list_crm_contact_types, create_crm_contact_type, or contact_type_label on create/update. "
    "Contacts support starred, phone, stage, last contacted, follow-up, do_not_contact, notes, source, "
    "and outreach email drafts (draft/approved; tracking_url auto-embedded). "
    "Use follow_up_due_by on list for the daily due list."
)
BLOG_INSTRUCTIONS = (
    " You can manage blog posts on the Ramble site: "
    "list_blog_drafts (draft, published, or all), get_blog_draft, create_blog_draft, "
    "update_blog_draft, publish_blog_post, unpublish_blog_post, delete_blog_post "
    "(superuser only). New posts start as drafts; publishing requires body text. "
    "Bodies use blank lines between paragraphs, "
    "'## Subheading' / '### Smaller subheading' lines, '- ' bullets, '1. ' numbered lists, "
    "'Q: question' / 'A: answer' FAQ items, **bold**, and [label](url) links, with no HTML. "
    "Put the direct answer to the search question in the first paragraph, use a Q&A section for "
    "common questions, and set a meta_description of about 150 characters (max 155)."
)


class MethodNotFound(Exception):
    pass


def handle_payload(user, payload, auth_method="oauth", surface="claude"):
    if isinstance(payload, list):
        return [
            item
            for item in (
                handle_message(
                    user, entry, auth_method=auth_method, surface=surface
                )
                for entry in payload
            )
            if item is not None
        ]
    return handle_message(user, payload, auth_method=auth_method, surface=surface)


def handle_message(user, message, auth_method="oauth", surface="claude"):
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid request.")
    if message.get("jsonrpc") != "2.0":
        return _error(message.get("id"), -32600, "jsonrpc must be 2.0.")

    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}
    is_notification = "id" not in message

    if not method:
        return None if is_notification else _error(msg_id, -32600, "Missing method.")

    try:
        result = _dispatch(
            user,
            method,
            params if isinstance(params, dict) else {},
            auth_method=auth_method,
            surface=surface,
        )
    except MethodNotFound:
        if is_notification:
            return None
        return _error(msg_id, -32601, f"Method not found: {method}")
    except ToolError as exc:
        if is_notification:
            return None
        if method == "tools/call":
            return _ok(msg_id, as_tool_result(str(exc), is_error=True))
        return _error(msg_id, -32602, str(exc))
    except TypeError as exc:
        if is_notification:
            return None
        if method == "tools/call":
            return _ok(msg_id, as_tool_result(str(exc), is_error=True))
        return _error(msg_id, -32602, str(exc))
    except Exception:
        logger.exception("MCP %s failed for %s", method, user.email)
        if is_notification:
            return None
        return _error(msg_id, -32603, "Internal error.")

    if is_notification:
        return None
    return _ok(msg_id, result)


def _dispatch(user, method, params, auth_method="oauth", surface="claude"):
    if method == "initialize":
        requested = params.get("protocolVersion") or LATEST_PROTOCOL
        version = requested if requested in SUPPORTED_PROTOCOLS else LATEST_PROTOCOL
        instructions = INSTRUCTIONS
        if webhook_allowed(surface):
            instructions += WEBHOOK_INSTRUCTIONS
        if crm_allowed(user, auth_method=auth_method, surface=surface):
            instructions += CRM_INSTRUCTIONS
        if blog_allowed(user, auth_method=auth_method, surface=surface):
            instructions += BLOG_INSTRUCTIONS
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": "ramble-grok" if surface == "grok" else SERVER_NAME,
                "version": SERVER_VERSION,
            },
            "instructions": instructions,
        }
    if method in {"notifications/initialized", "notifications/cancelled"}:
        return {}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {
            "tools": tool_definitions(
                user, auth_method=auth_method, surface=surface
            )
        }
    if method == "tools/call":
        name = params.get("name")
        if not name:
            raise ToolError("Tool name is required.")
        logger.info(
            "mcp tool=%s user=%s auth=%s surface=%s",
            name,
            user.email,
            auth_method,
            surface,
        )
        data = call_tool(
            user,
            name,
            params.get("arguments") or {},
            auth_method=auth_method,
            surface=surface,
        )
        return as_tool_result(data)
    raise MethodNotFound(method)


def _ok(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code, message):
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": code, "message": message},
    }
