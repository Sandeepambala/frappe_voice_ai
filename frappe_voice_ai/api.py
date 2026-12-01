import hashlib
import hmac
import json
import time
from datetime import date

import frappe

from frappe_voice_ai.calls import CALL, tool_token

OUTCOMES = {"promised_to_pay", "disputed", "callback_requested", "paid_claimed",
            "opted_out", "wrong_person", "no_commitment", "no_answer"}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def invoice_details(reminder_id, invoice_reference=None, include_related=False, identity_confirmed=False):
    call = authorized_call(reminder_id)
    invoice = frappe.get_doc("Sales Invoice", call.sales_invoice)
    if not call.contact_verified:
        if (call.verification_attempts or 0) >= 3:
            return {"verified": False, "reason": "Too many attempts. Offer a call back from finance."}
        if not verify(call, invoice, invoice_reference, identity_confirmed):
            call.db_set("verification_attempts", (call.verification_attempts or 0) + 1)
            return {"verified": False}
        call.db_set("contact_verified", 1)
    result = {
        "verified": True,
        "customer_name": invoice.customer_name,
        "company": invoice.company,
        "invoice_reference": invoice.name,
        "invoice_date": invoice.posting_date,
        "due_date": invoice.due_date,
        "currency": invoice.currency,
        "invoice_total": invoice.grand_total,
        "outstanding": invoice.outstanding_amount,
        "invoice_status": invoice.status,
    }
    if truthy(include_related):
        result["related_open_invoices"] = frappe.get_all(
            "Sales Invoice",
            filters={
                "customer": invoice.customer, "company": invoice.company, "currency": invoice.currency,
                "docstatus": 1, "is_return": 0, "outstanding_amount": [">", 0],
                "name": ["!=", invoice.name],
            },
            fields=["due_date", "outstanding_amount", "currency"],
            order_by="due_date asc, name asc",
            limit=5,
        )
    return result


def verify(call, invoice, invoice_reference, identity_confirmed):
    mode = (frappe.db.get_value("Voice Agent", call.voice_agent, "verification")
            if call.voice_agent else None) or "Read Invoice Reference"
    if mode == "No Verification":
        return True
    if mode == "Confirm Contact Name" and truthy(identity_confirmed):
        return True
    return isinstance(invoice_reference, str) and same_reference(invoice_reference, invoice.name)


def same_reference(spoken, actual):
    """Match a reference read over the phone: ignore case, spaces and dashes, or accept the
    final number group (e.g. "00123" for ACC-SINV-2026-00123)."""
    import re

    spoken_key = re.sub(r"[^a-z0-9]", "", spoken.lower())
    if spoken_key and spoken_key == re.sub(r"[^a-z0-9]", "", actual.lower()):
        return True
    groups = re.findall(r"\d+", actual)
    return bool(groups) and len(groups[-1]) >= 3 and spoken_key.lstrip("0") == groups[-1].lstrip("0") != ""


def truthy(value):
    return value is True or str(value).lower() in ("1", "true")


@frappe.whitelist(allow_guest=True, methods=["POST"])
def opt_out(reminder_id):
    call = authorized_call(reminder_id)
    if call.is_test:
        call.db_set("outcome", "opted_out")
        return {"opted_out": True}
    if not frappe.db.exists("Voice Reminder Opt Out", call.phone):
        frappe.get_doc({"doctype": "Voice Reminder Opt Out", "phone": call.phone}).insert(
            ignore_permissions=True, ignore_if_duplicate=True,
        )
    call.db_set("outcome", "opted_out")
    return {"opted_out": True}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def post_call():
    body = frappe.request.get_data()
    signature = frappe.request.headers.get("ElevenLabs-Signature", "")
    verify_signature(body, signature)
    event = json.loads(body)
    kind = event.get("type")
    if kind not in ("post_call_transcription", "call_initiation_failure"):
        return {"received": True}

    data = event["data"]
    conversation = data.get("conversation_id")
    variables = (data.get("conversation_initiation_client_data") or {}).get("dynamic_variables") or {}
    name = frappe.db.get_value(CALL, {"conversation_id": conversation}) if conversation else None
    name = name or variables.get("reminder_id")
    if not name or not frappe.db.exists(CALL, name):
        return {"received": True}

    call = frappe.get_doc(CALL, name, for_update=True)
    if call.provider == "Bolna" or not call.agent_id or call.agent_id != data.get("agent_id"):
        return {"received": True}
    if call.conversation_id and call.conversation_id != conversation:
        return {"received": True}
    if kind == "call_initiation_failure":
        if call.status not in ("Completed", "Skipped"):
            call.db_set({"status": "Failed", "status_detail": "Provider could not connect the call.",
                         "conversation_id": conversation or call.conversation_id})
    elif call.status in ("Starting", "Calling", "Needs Review", "Failed"):
        save_result(call, data)
    return {"received": True}


def save_result(call, data):
    analysis = data.get("analysis") or {}
    collection = analysis.get("data_collection_results") or {}
    outcome = collected(collection, "outcome")
    if not isinstance(outcome, str) or outcome not in OUTCOMES:
        outcome = "needs_review"
    if call.outcome == "opted_out":
        outcome = call.outcome
    promised = collected(collection, "promised_payment_date")
    promised_date = None
    verified = call.contact_verified or (call.voice_agent and frappe.db.get_value(
        "Voice Agent", call.voice_agent, "verification") == "No Verification")
    if outcome == "promised_to_pay" and verified:
        try:
            promised_date = date.fromisoformat(promised)
        except (TypeError, ValueError):
            outcome = "needs_review"
    elif outcome == "promised_to_pay":
        outcome = "needs_review"

    call.db_set({
        "status": "Completed", "status_detail": "",
        "conversation_id": data.get("conversation_id"),
        "summary": analysis.get("transcript_summary") or "",
        "transcript": "\n".join(
            f"{row['role']}: {row['message']}" if row.get("role") else row["message"]
            for row in data.get("transcript") or [] if row.get("message")
        ),
        "outcome": outcome,
        "promised_payment_date": promised_date,
    })
    if outcome == "opted_out" and not call.is_test and not frappe.db.exists("Voice Reminder Opt Out", call.phone):
        frappe.get_doc({"doctype": "Voice Reminder Opt Out", "phone": call.phone}).insert(
            ignore_permissions=True, ignore_if_duplicate=True,
        )
    if outcome in ("promised_to_pay", "paid_claimed", "disputed", "callback_requested", "needs_review"):
        user = call.follow_up_user or call.owner
        prefix = "[Test] " if call.is_test else ""
        task = frappe.get_doc({
            "doctype": "ToDo", "owner": user,
            "description": f"{prefix}Review voice reminder {call.name}: {outcome.replace('_', ' ')}.",
            "reference_type": "Sales Invoice", "reference_name": call.sales_invoice,
            "allocated_to": user, "date": promised_date or frappe.utils.nowdate(),
        })
        task.insert(ignore_permissions=True)


def collected(collection, key):
    return (collection.get(key) or {}).get("value")


def authorized_call(reminder_id):
    token = frappe.request.headers.get("X-Voice-Reminder-Token", "")
    bolna_token = frappe.request.headers.get("X-Bolna-Tool-Secret", "")
    bolna_secret = frappe.conf.voice_ai_bolna_tool_secret
    is_bolna = bool(bolna_secret and hmac.compare_digest(bolna_token.encode(), bolna_secret.encode()))
    is_elevenlabs = bool(frappe.conf.voice_ai_tool_secret and isinstance(reminder_id, str)
                        and hmac.compare_digest(token.encode(), tool_token(reminder_id).encode()))
    if not isinstance(reminder_id, str) or not (is_bolna or is_elevenlabs):
        frappe.throw("Invalid call authorization.", frappe.PermissionError)
    call = frappe.get_doc(CALL, reminder_id, for_update=True)
    if (call.provider == "Bolna" and not is_bolna) or (call.provider != "Bolna" and not is_elevenlabs):
        frappe.throw("Invalid call authorization.", frappe.PermissionError)
    age = frappe.utils.now_datetime() - frappe.utils.get_datetime(call.modified)
    if call.status not in ("Starting", "Calling") or age.total_seconds() > 3600:
        frappe.throw("Call authorization has expired.", frappe.PermissionError)
    return call


def verify_signature(body, signature):
    secret = frappe.conf.voice_ai_webhook_secret
    try:
        parts = dict(field.strip().split("=", 1) for field in signature.split(","))
        stamp = parts["t"]
        expected = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        if abs(time.time() - int(stamp)) <= 300 and hmac.compare_digest(
            parts["v0"].encode(), expected.encode(),
        ):
            return
    except (AttributeError, KeyError, ValueError):
        pass
    frappe.throw("Invalid provider signature.", frappe.PermissionError)
