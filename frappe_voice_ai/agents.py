"""Voice Agents defined in ERPNext and pushed to the voice provider."""
import frappe
from frappe.utils import date_diff, get_url, now_datetime, nowdate

AGENT = "Voice Agent"
MANAGER_ROLES = ("Accounts Manager", "System Manager")

OUTCOME_DESCRIPTION = (
    "The call result. One of promised_to_pay, disputed, callback_requested, paid_claimed, "
    "opted_out, wrong_person, no_commitment, no_answer. Use only what the recipient confirmed."
)
PROMISED_DATE_DESCRIPTION = (
    "The payment date the recipient confirmed, in YYYY-MM-DD, only when the outcome is "
    "promised_to_pay. Leave empty otherwise."
)

VERIFICATION_RULES = {
    "Confirm Contact Name": (
        "Before sharing any amount or date, confirm you are speaking with {{contact_name}}. "
        "Once they confirm, call the invoice_details tool with identity_confirmed set to true. "
        "If they say you have the wrong person, apologise, do not share any billing details, and end the call."
    ),
    "Read Invoice Reference": (
        "Before sharing any amount or date, ask them to read the invoice number from their copy and "
        "call the invoice_details tool with what they said as invoice_reference. If it does not verify, "
        "offer a follow-up from finance and share no billing details."
    ),
    "No Verification": (
        "The invoice details are: outstanding {{currency}} {{outstanding}}, due on {{due_date}}, "
        "{{days_overdue}} days overdue. You can still call invoice_details for other open invoices."
    ),
}

MANAGED_RULES = """

## Rules managed by ERPNext
- {verification}
- Use only billing facts returned by the invoice_details tool or given above. Never guess amounts or dates.
- If asked about other unpaid invoices, call invoice_details with include_related set to true.
- If the person asks you to stop calling, call the opt_out tool, confirm politely and end the call.
- Today is {{{{today}}}}. Always confirm a payment promise as a specific calendar date.
- End the call politely once the outcome is clear.

## How to speak
- This is a phone call. Keep every reply to one or two short sentences and ask one question at a time.
- If the person starts talking, stop and respond to what they just said. Never repeat a long sentence you were cut off in.
- Sound warm and human. Briefly acknowledge what they say ("I understand", "No problem", "Thank you for telling me") before your next question.
- Say amounts the way people say them in India, for example "forty-seven thousand seven hundred ninety rupees". Say dates as "the eleventh of December".{language}"""

LANGUAGE_RULE = """
- Start in English. If the person replies in Hindi or Hinglish, or asks for Hindi, switch to natural, conversational Hindi (Hinglish is fine) and stay in it. Switch back if they speak English."""


def full_prompt(agent):
    return agent.system_prompt.strip() + MANAGED_RULES.format(
        verification=VERIFICATION_RULES[agent.verification],
        language=LANGUAGE_RULE if agent.language_switching else "")


def call_variables(call, agent=None):
    """Dynamic variables sent to the provider for one call."""
    invoice = frappe.get_doc("Sales Invoice", call.sales_invoice)
    contact_name = ""
    if invoice.contact_person:
        contact_name = frappe.db.get_value("Contact", invoice.contact_person, "full_name") or ""
    variables = {
        "reminder_id": call.name,
        "customer_name": invoice.customer_name or invoice.customer,
        "contact_name": contact_name or invoice.customer_name or "the accounts team",
        "company": invoice.company,
        "invoice_reference": invoice.name,
        "today": nowdate(),
    }
    if agent and agent.verification == "No Verification":
        variables.update({
            "outstanding": f"{invoice.outstanding_amount:.2f}",
            "currency": invoice.currency,
            "due_date": str(invoice.due_date),
            "days_overdue": str(max(date_diff(nowdate(), invoice.due_date), 0)),
        })
    return variables


def placeholders():
    """Sample values ElevenLabs needs for variables used in the prompt and first message."""
    return {
        "reminder_id": "test", "customer_name": "Sample Customer", "contact_name": "Sample Contact",
        "company": "Sample Company", "invoice_reference": "SINV-0001", "today": nowdate(),
        "outstanding": "1000.00", "currency": "INR", "due_date": nowdate(), "days_overdue": "0",
    }


@frappe.whitelist(methods=["POST"])
def sync(name):
    frappe.only_for(MANAGER_ROLES)
    agent = frappe.get_doc(AGENT, name)
    agent.check_permission("write")
    import requests

    from frappe_voice_ai import bolna, elevenlabs

    module = bolna if agent.provider == "Bolna" else elevenlabs
    try:
        provider_id = module.sync_agent(agent)
    except (requests.RequestException, ProviderError) as error:
        agent.db_set({"sync_error": str(error)[:1000]})
        frappe.db.commit()
        frappe.throw(f"Sync failed: {error}")
    agent.db_set({"provider_agent_id": provider_id, "synced_on": now_datetime(), "sync_error": ""})
    return provider_id


class ProviderError(Exception):
    pass


def tool_url(method):
    return get_url(f"/api/method/frappe_voice_ai.api.{method}")
