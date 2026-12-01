import hashlib
import hmac
import re
from datetime import timedelta

import frappe
import requests
from frappe.utils import get_datetime, now_datetime, nowdate

CALL = "Voice Reminder Call"
SETTINGS = "Voice AI Settings"
ACTIVE = ("Scheduled", "Starting", "Calling", "Needs Review")
CLIENT_ROLES = ("Accounts User", "Accounts Manager", "System Manager")


@frappe.whitelist(methods=["POST"])
def schedule(sales_invoice, scheduled_at, permission_to_call=None, voice_agent=None):
    frappe.only_for(CLIENT_ROLES)
    invoice = frappe.get_doc("Sales Invoice", sales_invoice, for_update=True)
    invoice.check_permission("write")
    if str(permission_to_call) != "1":
        frappe.throw("Confirm that this customer can receive a recorded reminder call.")
    date = get_datetime(scheduled_at)
    if date < now_datetime() - timedelta(minutes=1):
        frappe.throw("Choose a current or future time.")
    settings = frappe.get_single(SETTINGS)
    if not settings.enabled or not in_calling_window(settings, date):
        frappe.throw("Choose a time within the enabled calling window.")
    phone = billing_phone(invoice)
    reason = skip_reason(invoice, phone)
    if reason:
        frappe.throw(reason)
    if frappe.db.exists(CALL, {"sales_invoice": invoice.name, "status": ["in", ACTIVE], "is_test": 0}):
        frappe.throw("This invoice already has an active voice reminder.")
    voice_agent = voice_agent or settings.default_voice_agent
    if voice_agent and not frappe.db.get_value("Voice Agent", voice_agent, "enabled"):
        frappe.throw("Choose an enabled Voice Agent.")
    return frappe.get_doc({
        "doctype": CALL,
        "sales_invoice": invoice.name,
        "phone": phone,
        "scheduled_at": date,
        "status": "Scheduled",
        "voice_agent": voice_agent,
        "follow_up_user": frappe.session.user,
    }).insert(ignore_permissions=True).name


@frappe.whitelist(methods=["POST"])
def cancel(call_name):
    frappe.only_for(CLIENT_ROLES)
    call = frappe.get_doc(CALL, call_name, for_update=True)
    frappe.get_doc("Sales Invoice", call.sales_invoice).check_permission("write")
    if call.status != "Scheduled":
        frappe.throw("Only scheduled reminders can be cancelled.")
    call.db_set({"status": "Skipped", "status_detail": "Cancelled by finance."})


def dispatch():
    if not frappe.db.get_single_value(SETTINGS, "enabled"):
        return
    mark_stale_calls()
    due = frappe.get_all(
        CALL, filters={"status": "Scheduled", "scheduled_at": ["<=", now_datetime()]},
        pluck="name", order_by="scheduled_at asc", limit=30,
    )
    for name in due:
        frappe.enqueue(start, name=name, job_id=f"voice-reminder-{name}", deduplicate=True)


def start(name):
    call = frappe.get_doc(CALL, name, for_update=True)
    if call.status != "Scheduled":
        return
    settings = frappe.get_single(SETTINGS)
    if not settings.enabled:
        return
    now = now_datetime()
    if get_datetime(call.scheduled_at).date() < now.date():
        call.db_set({"status": "Skipped", "status_detail": "The scheduled calling day passed."})
        return
    if not in_calling_window(settings, now):
        return
    invoice = frappe.get_doc("Sales Invoice", call.sales_invoice)
    reason = skip_reason(invoice, call.phone)
    if reason:
        call.db_set({"status": "Skipped", "status_detail": reason})
        return
    agent = frappe.get_doc("Voice Agent", call.voice_agent) if call.voice_agent else None
    if agent and not agent.enabled:
        call.db_set({"status": "Skipped", "status_detail": "The Voice Agent is disabled."})
        return
    provider = (agent.provider if agent else settings.provider) or "ElevenLabs"
    if provider == "Bolna":
        from frappe_voice_ai import bolna

        agent_id = agent.provider_agent_id if agent else settings.bolna_agent_id
        configured = bolna.configured(settings) and agent_id
    else:
        agent_id = agent.provider_agent_id if agent else settings.agent_id
        phone_id = (agent.phone_number_id if agent else None) or settings.agent_phone_number_id
        configured = all((frappe.conf.voice_ai_api_key, frappe.conf.voice_ai_tool_secret, agent_id, phone_id))
    if not configured:
        call.db_set({"status": "Failed", "provider": provider,
                     "status_detail": "Voice AI configuration is incomplete (agent sync, API key or phone number)."})
        return

    call.db_set({"status": "Starting", "agent_id": agent_id, "provider": provider})
    # Persist the claim before making an external request that can time out after acceptance.
    frappe.db.commit()
    if provider == "Bolna":
        status, detail, conversation_id = bolna.start_call(call, settings, agent)
    else:
        status, detail, conversation_id = start_provider_call(call, settings, agent)
    call = frappe.get_doc(CALL, name, for_update=True)
    if call.status == "Starting":
        call.db_set({"status": status, "status_detail": detail, "conversation_id": conversation_id})


def start_provider_call(call, settings, agent=None):
    from frappe_voice_ai.elevenlabs import outbound_payload

    try:
        response = requests.post(
            f"{provider_url()}/sip-trunk/outbound-call",
            headers=provider_headers(),
            json=outbound_payload(call, agent, settings),
            timeout=(5, 20),
            allow_redirects=False,
        )
        if response.status_code in (400, 401, 403, 404, 422, 429):
            return "Failed", f"Provider rejected the call ({response.status_code}).", None
        if response.status_code != 200:
            return "Needs Review", "Provider acceptance is unknown.", None
        result = response.json()
    except (requests.RequestException, ValueError):
        return "Needs Review", "Provider acceptance is unknown.", None
    if not isinstance(result, dict):
        return "Needs Review", "Provider response was unexpected.", None
    if result.get("success") and result.get("conversation_id"):
        return "Calling", "", result["conversation_id"]
    if result.get("success") is False:
        return "Failed", "Provider declined the call.", None
    return "Needs Review", "Provider acceptance is unknown.", None


def normalize_phone(value):
    number = re.sub(r"[\s().-]", "", value or "")
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", number):
        frappe.throw("Use an international phone number beginning with + and country code.")
    return number


def billing_phone(invoice):
    if not invoice.contact_person:
        frappe.throw("Set the billing Contact on the invoice.")
    contact = frappe.get_doc("Contact", invoice.contact_person)
    if not any(link.link_doctype == "Customer" and link.link_name == invoice.customer
               for link in contact.links):
        frappe.throw("The billing Contact must be linked to the invoiced Customer.")
    return normalize_phone(contact.mobile_no or contact.phone)


def skip_reason(invoice, phone):
    if invoice.docstatus != 1 or invoice.is_return or invoice.outstanding_amount <= 0:
        return "The invoice has no collectible outstanding balance."
    if frappe.db.exists("Voice Reminder Opt Out", {"phone": phone}):
        return "This number has opted out of reminder calls."
    try:
        if billing_phone(invoice) != phone:
            return "The billing contact number changed."
    except frappe.ValidationError:
        frappe.clear_messages()
        return "The billing contact is no longer eligible."


def in_calling_window(settings, date):
    from frappe.utils import get_time

    return get_time(settings.calling_start) <= date.time() < get_time(settings.calling_end)


def run_rules():
    """Create reminder calls for overdue invoices that match an enabled Voice Reminder Rule."""
    settings = frappe.get_single(SETTINGS)
    if not settings.enabled:
        return
    for rule in frappe.get_all("Voice Reminder Rule", filters={"enabled": 1, "consent_confirmed": 1},
                               pluck="name"):
        rule = frappe.get_doc("Voice Reminder Rule", rule)
        if frappe.db.get_value("Voice Agent", rule.voice_agent, "enabled"):
            apply_rule(rule, settings)


def apply_rule(rule, settings):
    from frappe.utils import add_days, cint, flt, getdate

    today = getdate(nowdate())
    filters = {"docstatus": 1, "is_return": 0, "outstanding_amount": [">", flt(rule.min_outstanding)],
               "due_date": ["<=", add_days(today, -cint(rule.days_after_due))],
               "contact_person": ["is", "set"]}
    if rule.company:
        filters["company"] = rule.company
    if rule.customer_group:
        filters["customer_group"] = rule.customer_group
    when = next_call_time(settings)
    for name in frappe.get_all("Sales Invoice", filters=filters, pluck="name", order_by="due_date asc",
                               limit=200):
        previous = frappe.get_all(CALL, filters={"sales_invoice": name, "is_test": 0},
                                  fields=["status", "scheduled_at"], order_by="scheduled_at desc")
        if any(row.status in ACTIVE for row in previous):
            continue
        if len(previous) >= cint(rule.max_calls):
            continue
        if previous and getdate(previous[0].scheduled_at) > add_days(today, -cint(rule.days_between_calls)):
            continue
        invoice = frappe.get_doc("Sales Invoice", name)
        try:
            phone = billing_phone(invoice)
        except frappe.ValidationError:
            frappe.clear_messages()
            continue
        if skip_reason(invoice, phone):
            continue
        frappe.get_doc({
            "doctype": CALL, "sales_invoice": name, "phone": phone, "scheduled_at": when,
            "status": "Scheduled", "voice_agent": rule.voice_agent, "voice_reminder_rule": rule.name,
            "follow_up_user": rule.follow_up_user,
        }).insert(ignore_permissions=True)


def next_call_time(settings):
    from frappe.utils import add_days, combine_datetime, get_time

    now = now_datetime()
    if in_calling_window(settings, now):
        return now
    start = combine_datetime(now.date(), get_time(settings.calling_start))
    return start if now < start else combine_datetime(add_days(now.date(), 1), get_time(settings.calling_start))


def mark_stale_calls():
    cutoff = now_datetime() - timedelta(hours=1)
    table = frappe.qb.DocType(CALL)
    (frappe.qb.update(table)
        .set(table.status, "Needs Review")
        .set(table.status_detail, "Awaiting a provider result. Check the provider before redialing.")
        .where(table.status.isin(["Starting", "Calling"]) & (table.modified < cutoff) & (table.is_test == 0))
        .run())


def tool_token(name):
    secret = frappe.conf.voice_ai_tool_secret or ""
    return hmac.new(secret.encode(), f"voice-reminder:{name}".encode(), hashlib.sha256).hexdigest()


def provider_url():
    return (frappe.conf.voice_ai_api_base or "https://api.elevenlabs.io").rstrip("/") + "/v1/convai"


def provider_headers():
    return {"xi-api-key": frappe.conf.voice_ai_api_key}


def can_read_call(doc, user=None, permission_type=None):
    return frappe.has_permission("Sales Invoice", "read", doc.sales_invoice, user=user)


def call_query(user=None):
    from frappe.desk.reportview import build_match_conditions

    if not frappe.has_permission("Sales Invoice", "read", user=user):
        return "1=0"
    match = build_match_conditions("Sales Invoice", user=user)
    condition = f" AND ({match})" if match else ""
    return (
        "`tabVoice Reminder Call`.`sales_invoice` IN "
        f"(SELECT `tabSales Invoice`.`name` FROM `tabSales Invoice` WHERE 1=1 {condition})"
    )
