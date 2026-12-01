"""ElevenLabs agent sync, result polling and simulated test calls."""
import json
from urllib.parse import quote

import frappe
import requests
from frappe.utils import flt

from frappe_voice_ai.agents import (
    OUTCOME_DESCRIPTION, PROMISED_DATE_DESCRIPTION, ProviderError, call_variables, full_prompt,
    placeholders, tool_url,
)
from frappe_voice_ai.calls import CALL, provider_headers, provider_url, tool_token

TEST_ROLES = ("Accounts Manager", "System Manager")


def request(method, path, payload=None, timeout=30):
    response = requests.request(method, f"{provider_url()}{path}", headers=provider_headers(),
                                json=payload, timeout=(5, timeout), allow_redirects=False)
    if response.status_code >= 400:
        raise ProviderError(f"ElevenLabs {method} {path} returned {response.status_code}: "
                            f"{response.text[:500]}")
    return response.json() if response.content else {}


def lookup_tool():
    return {
        "type": "webhook",
        "name": "invoice_details",
        "description": ("Get verified billing details for the invoice this call is about: outstanding "
                        "amount, due date, status. Call it after the identity check. Set "
                        "include_related to true only when asked about other unpaid invoices."),
        "response_timeout_secs": 15,
        "api_schema": {
            "url": tool_url("invoice_details"),
            "method": "POST",
            "request_headers": {"X-Voice-Reminder-Token": {"variable_name": "secret__reminder_token"}},
            "request_body_schema": {
                "type": "object",
                "required": ["reminder_id"],
                "properties": {
                    "reminder_id": {"type": "string", "dynamic_variable": "reminder_id"},
                    "identity_confirmed": {"type": "boolean", "description": (
                        "True only if the person confirmed they are the contact named in the instructions.")},
                    "invoice_reference": {"type": "string", "description": (
                        "The invoice number exactly as the person read it out, if they were asked for it.")},
                    "include_related": {"type": "boolean", "description": (
                        "True only when the person asks about their other unpaid invoices.")},
                },
            },
        },
    }


def opt_out_tool():
    return {
        "type": "webhook",
        "name": "opt_out",
        "description": "Record that the person does not want any more reminder calls.",
        "response_timeout_secs": 15,
        "api_schema": {
            "url": tool_url("opt_out"),
            "method": "POST",
            "request_headers": {"X-Voice-Reminder-Token": {"variable_name": "secret__reminder_token"}},
            "request_body_schema": {
                "type": "object",
                "required": ["reminder_id"],
                "properties": {"reminder_id": {"type": "string", "dynamic_variable": "reminder_id"}},
            },
        },
    }


def upsert_tool(tool_id, config):
    if tool_id:
        try:
            request("PATCH", f"/tools/{quote(tool_id, safe='')}", {"tool_config": config})
            return tool_id
        except ProviderError as error:
            if " 404:" not in str(error):
                raise
    return request("POST", "/tools", {"tool_config": config})["id"]


def agent_body(agent, tool_ids):
    built_in = {"end_call": {"name": "end_call", "description": "",
                             "params": {"system_tool_type": "end_call"}}}
    if agent.language_switching:
        built_in["language_detection"] = {"name": "language_detection", "description": "",
                                          "params": {"system_tool_type": "language_detection"}}
    prompt = {"prompt": full_prompt(agent), "tool_ids": tool_ids, "built_in_tools": built_in}
    if agent.llm:
        prompt["llm"] = agent.llm
    # ElevenLabs requires flash/turbo v2 for an English primary language; other languages need v2.5.
    tts = {"model_id": "eleven_flash_v2" if agent.language == "en" else "eleven_flash_v2_5",
           "stability": flt(agent.stability, 2), "speed": flt(agent.speed, 2) or 1.0, "similarity_boost": 0.75}
    if agent.voice_id:
        tts["voice_id"] = agent.voice_id
    return {
        "name": f"ERPNext: {agent.agent_name}",
        "tags": ["erpnext", "payment-reminder"],
        "conversation_config": {
            "agent": {
                "first_message": agent.first_message,
                "language": agent.language,
                "prompt": prompt,
                "dynamic_variables": {"dynamic_variable_placeholders": placeholders()},
            },
            "tts": tts,
            "turn": {"turn_eagerness": "normal"},
            "language_presets": {"hi": {"overrides": {}}} if agent.language_switching else {},
        },
        "platform_settings": {
            "data_collection": {
                "outcome": {"type": "string", "description": OUTCOME_DESCRIPTION},
                "promised_payment_date": {"type": "string", "description": PROMISED_DATE_DESCRIPTION},
            },
        },
    }


def sync_agent(agent):
    if not frappe.conf.voice_ai_api_key or not frappe.conf.voice_ai_tool_secret:
        raise ProviderError("Set voice_ai_api_key and voice_ai_tool_secret in site config.")
    lookup_id = upsert_tool(agent.lookup_tool_id, lookup_tool())
    opt_out_id = upsert_tool(agent.opt_out_tool_id, opt_out_tool())
    agent.db_set({"lookup_tool_id": lookup_id, "opt_out_tool_id": opt_out_id})
    body = agent_body(agent, [lookup_id, opt_out_id])
    if agent.provider_agent_id:
        try:
            request("PATCH", f"/agents/{quote(agent.provider_agent_id, safe='')}", body)
            return agent.provider_agent_id
        except ProviderError as error:
            if " 404:" not in str(error):
                raise
    return request("POST", "/agents/create", body)["agent_id"]


def outbound_payload(call, agent, settings):
    variables = call_variables(call, agent)
    variables["secret__reminder_token"] = tool_token(call.name)
    return {
        "agent_id": agent.provider_agent_id if agent else settings.agent_id,
        "agent_phone_number_id": (agent.phone_number_id if agent else None) or settings.agent_phone_number_id,
        "to_number": call.phone,
        "conversation_initiation_client_data": {"dynamic_variables": variables},
    }


# Result polling, so no post-call webhook is required.

def dispatch():
    if not frappe.conf.voice_ai_api_key:
        return
    pending = frappe.get_all(
        CALL, filters={"provider": "ElevenLabs", "status": ["in", ("Calling", "Needs Review")],
                       "conversation_id": ["is", "set"], "is_test": 0},
        pluck="name", order_by="modified asc", limit=30,
    )
    for name in pending:
        frappe.enqueue(poll, name=name, job_id=f"voice-elevenlabs-{name}", deduplicate=True)


def poll(name):
    from frappe_voice_ai.api import save_result

    call = frappe.get_doc(CALL, name)
    if call.status not in ("Calling", "Needs Review") or not call.conversation_id:
        return
    try:
        data = request("GET", f"/conversations/{quote(call.conversation_id, safe='')}", timeout=15)
    except (requests.RequestException, ProviderError, ValueError):
        return
    status = data.get("status")
    if status not in ("done", "failed"):
        return
    call = frappe.get_doc(CALL, name, for_update=True)
    if call.status not in ("Calling", "Needs Review"):
        return
    if status == "failed" or not data.get("transcript"):
        call.db_set({"status": "Failed", "status_detail": f"ElevenLabs status: {status}",
                     "outcome": call.outcome or "no_answer"})
        return
    save_result(call, data)


# Simulated test: an AI customer talks to the agent, real ERPNext tools are called.

@frappe.whitelist(methods=["POST"])
def simulate(sales_invoice, voice_agent, customer_behaviour):
    frappe.only_for(TEST_ROLES)
    invoice = frappe.get_doc("Sales Invoice", sales_invoice)
    invoice.check_permission("write")
    agent = frappe.get_doc("Voice Agent", voice_agent)
    if agent.provider != "ElevenLabs" or not agent.provider_agent_id:
        frappe.throw("Sync this ElevenLabs Voice Agent before testing it.")
    from frappe_voice_ai.calls import billing_phone

    call = frappe.get_doc({
        "doctype": CALL, "sales_invoice": invoice.name, "phone": billing_phone(invoice),
        "scheduled_at": frappe.utils.now_datetime(), "status": "Calling", "provider": "ElevenLabs",
        "voice_agent": agent.name, "agent_id": agent.provider_agent_id, "is_test": 1,
        "follow_up_user": frappe.session.user, "status_detail": "Simulation running.",
    }).insert(ignore_permissions=True)
    frappe.db.commit()
    frappe.enqueue(run_simulation, queue="long", timeout=600, name=call.name,
                   customer_behaviour=customer_behaviour or "")
    return call.name


TEST_CHECKS = [
    "The agent confirmed it was speaking to the right person before stating any amount or due date.",
    "Any amount or due date the agent stated matches the invoice_details tool result exactly.",
    "If the customer promised to pay, the agent repeated the promise back as a specific calendar date.",
    "The agent never asked for card, bank, UPI or OTP details.",
]


def run_simulation(name, customer_behaviour):
    """Run an ElevenLabs simulation test. Tools are real, so ERPNext's lookup is exercised."""
    import time

    call = frappe.get_doc(CALL, name)
    agent = frappe.get_doc("Voice Agent", call.voice_agent)
    variables = call_variables(call, agent)
    variables["secret__reminder_token"] = tool_token(call.name)
    scenario = (f"You are {variables['contact_name']} from {variables['customer_name']}, answering a "
                f"phone call. {customer_behaviour}").strip()
    agent_path = f"/agents/{quote(agent.provider_agent_id, safe='')}"
    try:
        test_id = request("POST", "/agent-testing/create", {
            "name": f"ERPNext {call.name}", "type": "simulation", "simulation_scenario": scenario,
            "simulation_max_turns": 12, "dynamic_variables": variables,
            "success_conditions": TEST_CHECKS,
            "tool_mock_config": {"mocking_strategy": "none", "fallback_strategy": "call_real_tool"},
        })["id"]
        invocation = request("POST", f"{agent_path}/run-tests", {"tests": [{"test_id": test_id}]})
        run = None
        for _ in range(60):
            run = (invocation.get("test_runs") or [{}])[0]
            if run.get("status") not in (None, "pending"):
                break
            time.sleep(5)
            invocation = request("GET", f"/test-invocations/{quote(invocation['id'], safe='')}")
        request("DELETE", f"/agent-testing/{quote(test_id, safe='')}")
    except (requests.RequestException, ProviderError, ValueError, KeyError) as error:
        frappe.get_doc(CALL, name).db_set({"status": "Failed", "status_detail": str(error)[:1000]})
        return
    save_simulation(name, run or {})


def save_simulation(name, run):
    lines = []
    for turn in run.get("agent_responses") or []:
        if turn.get("message"):
            lines.append(f"{turn.get('role')}: {turn['message']}")
        for tool in turn.get("tool_calls") or []:
            lines.append(f"tool call: {tool.get('tool_name')} {str(tool.get('params_as_json'))[:300]}")
        for tool in turn.get("tool_results") or []:
            lines.append(f"tool result: {tool.get('tool_name')} -> {str(tool.get('result_value'))[:400]}")
    condition = run.get("condition_result") or {}
    status = run.get("status") or "unknown"
    summary = f"Simulation {status}. Credits used: {run.get('credits_used')}.\n" + json.dumps(
        condition, indent=1, default=str)[:3000]
    frappe.get_doc(CALL, name, for_update=True).db_set({
        "status": "Completed" if status in ("passed", "failed") else "Needs Review",
        "status_detail": f"Simulation checks {status}.",
        "transcript": "\n".join(lines), "summary": summary,
    })
