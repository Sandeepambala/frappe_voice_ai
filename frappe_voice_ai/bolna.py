from urllib.parse import quote

import frappe
import requests
from frappe.utils import cint, flt

from frappe_voice_ai.calls import CALL, normalize_phone

BASE = "https://api.bolna.ai"
FAILURES = {"no-answer", "busy", "failed", "canceled", "cancelled", "balance-low", "stopped", "error"}


def headers():
    return {"Authorization": f"Bearer {frappe.conf.voice_ai_bolna_api_key}"}


def configured(settings):
    return all((frappe.conf.voice_ai_bolna_api_key, frappe.conf.voice_ai_bolna_tool_secret))


DEFAULT_VOICE = "liBv03CuNp2fhJiJcKtc"  # Nainsi, Indian English, ElevenLabs via Bolna
CATEGORY = "Payment Reminder"


def api(method, path, payload=None):
    from frappe_voice_ai.agents import ProviderError

    response = requests.request(method, f"{BASE}{path}", headers=headers(), json=payload,
                                timeout=(5, 30), allow_redirects=False)
    if response.status_code >= 400:
        raise ProviderError(f"Bolna {method} {path} returned {response.status_code}: {response.text[:500]}")
    return response.json() if response.content else {}


def synthesizer(agent):
    from frappe_voice_ai.agents import ProviderError

    wanted = agent.voice_id or DEFAULT_VOICE
    voices = api("GET", "/me/voices").get("data") or []
    voice = next((v for v in voices if wanted in (v.get("voice_id"), v.get("name"))), None)
    if not voice:
        raise ProviderError(f"Voice {wanted} is not in your Bolna voice list.")
    agent.db_set("voice_name", (voice.get("name") or "").strip())
    config = {"voice": voice["name"], "voice_id": voice["voice_id"], "model": voice["model"]}
    if voice["provider"] == "elevenlabs":
        # Bolna maps "temperature" to ElevenLabs stability.
        config.update({"temperature": flt(agent.stability, 2), "style": flt(agent.style, 2),
                       "speed": flt(agent.speed, 2) or 1.0, "similarity_boost": 0.75,
                       "model": "eleven_turbo_v2_5"})
    if voice["provider"] in ("sarvam", "polly"):
        config["language"] = voice.get("language_code") or agent.language
    return {"provider": voice["provider"], "provider_config": config, "stream": True,
            "buffer_size": 250, "audio_format": "wav"}


def tools():
    from frappe_voice_ai.agents import tool_url

    secret = {"X-Bolna-Tool-Secret": frappe.conf.voice_ai_bolna_tool_secret,
              "Content-Type": "application/json"}
    lookup = {
        "name": "invoice_details",
        "description": ("Get verified billing details for the invoice this call is about: outstanding amount, "
                        "due date, status. Call it after the identity check."),
        "parameters": {"type": "object", "properties": {
            "identity_confirmed": {"type": "boolean", "description":
                                   "true only if the person confirmed they are the contact named in the instructions"},
            "invoice_reference": {"type": "string", "description":
                                  "The invoice number as the person read it out, or an empty string"},
            "include_related": {"type": "boolean", "description":
                                "true only when the person asks about their other unpaid invoices"},
        }, "required": ["identity_confirmed", "invoice_reference", "include_related"]},
    }
    opt_out = {"name": "opt_out", "description": "Record that the person does not want any more reminder calls.",
               "parameters": {"type": "object", "properties": {}, "required": []}}
    return {
        "tools": [lookup, opt_out],
        "tools_params": {
            "invoice_details": {"method": "POST", "url": tool_url("invoice_details"), "api_token": None,
                                "headers": secret, "param": {
                                    "reminder_id": "%(reminder_id)s",
                                    "identity_confirmed": "%(identity_confirmed)s",
                                    "invoice_reference": "%(invoice_reference)s",
                                    "include_related": "%(include_related)s"}},
            "opt_out": {"method": "POST", "url": tool_url("opt_out"), "api_token": None, "headers": secret,
                        "param": {"reminder_id": "%(reminder_id)s"}},
        },
    }


def agent_body(agent):
    from frappe_voice_ai.agents import full_prompt

    prompt = full_prompt(agent) + "\n- Internal reference for tools (never say it aloud): {reminder_id}"
    config = {
        "agent_name": f"ERPNext: {agent.agent_name}",
        "agent_welcome_message": agent.first_message,
        "webhook_url": None,
        "call_summary_enabled": True,
        "tasks": [{
            "task_type": "conversation",
            "toolchain": {"execution": "parallel", "pipelines": [["transcriber", "llm", "synthesizer"]]},
            "tools_config": {
                "llm_agent": {"agent_type": "simple_llm_agent", "agent_flow_type": "streaming",
                              "llm_config": {"provider": "openai", "family": "openai",
                                             "model": agent.llm or "gpt-4.1-mini",
                                             "max_tokens": 150, "temperature": 0.4}},
                "synthesizer": synthesizer(agent),
                "transcriber": {"provider": "deepgram", "model": "nova-3",
                                # nova-3 has no "multi" mode on Bolna; its Hindi model handles Hinglish and English words.
                                "language": "hi" if agent.language_switching else agent.language,
                                "stream": True, "encoding": "linear16", "sampling_rate": 16000,
                                "endpointing": 250},
                "input": {"provider": "plivo", "format": "wav"},
                "output": {"provider": "plivo", "format": "wav"},
                "api_tools": tools(),
            },
            "task_config": {"call_terminate": 300, "hangup_after_silence": 12, "hangup_after_LLMCall": True,
                            "voicemail": True, "optimize_latency": True, "use_fillers": False,
                            "backchanneling": False, "incremental_delay": 100,
                            "number_of_words_for_interruption": max(cint(agent.interrupt_after_words), 1),
                            "interruption_backoff_period": 0},
        }],
    }
    return {"agent_config": config, "agent_prompts": {"task_1": {"system_prompt": prompt}}}


def sync_dispositions(agent_id):
    from frappe_voice_ai.agents import OUTCOME_DESCRIPTION, PROMISED_DATE_DESCRIPTION
    from frappe_voice_ai.api import OUTCOMES

    wanted = {
        "outcome": {"question": OUTCOME_DESCRIPTION, "is_objective": True, "is_subjective": False,
                    "objective_options": [{"value": o, "condition": f"The call outcome was {o.replace('_', ' ')}."}
                                          for o in sorted(OUTCOMES)]},
        "promised_payment_date": {"question": PROMISED_DATE_DESCRIPTION, "is_objective": False,
                                  "is_subjective": True, "subjective_type": "text"},
    }
    existing = api("GET", f"/dispositions/?agent_id={quote(agent_id, safe='')}").get("agent_dispositions") or []
    current = {d.get("name"): d for d in existing if d.get("category") == CATEGORY}
    for name, body in wanted.items():
        body = {"agent_id": agent_id, "name": name, "category": CATEGORY, **body}
        if name in current:
            api("PUT", f"/dispositions/{quote(current[name]['id'], safe='')}", body)
        else:
            api("POST", "/dispositions/", body)


def sync_agent(agent):
    from frappe_voice_ai.agents import ProviderError

    if not frappe.conf.voice_ai_bolna_api_key or not frappe.conf.voice_ai_bolna_tool_secret:
        raise ProviderError("Set voice_ai_bolna_api_key and voice_ai_bolna_tool_secret in site config.")
    body = agent_body(agent)
    agent_id = agent.provider_agent_id
    if agent_id:
        try:
            api("PUT", f"/v2/agent/{quote(agent_id, safe='')}", body)
        except ProviderError as error:
            if " 404:" not in str(error):
                raise
            agent_id = None
    if not agent_id:
        agent_id = api("POST", "/v2/agent", body)["agent_id"]
    sync_dispositions(agent_id)
    return agent_id


def start_call(call, settings, agent=None):
    from frappe_voice_ai.agents import call_variables

    from_number = (agent.bolna_from_number if agent else None) or settings.bolna_from_number
    payload = {
        "agent_id": agent.provider_agent_id if agent else settings.bolna_agent_id,
        "recipient_phone_number": call.phone,
        "user_data": call_variables(call, agent),
    }
    if from_number:
        try:
            payload["from_phone_number"] = normalize_phone(from_number)
        except frappe.ValidationError:
            frappe.clear_messages()
            return "Failed", "The Bolna caller number must use international format.", None
    try:
        response = requests.post(f"{BASE}/call", json=payload, headers=headers(),
                                 timeout=(5, 20), allow_redirects=False)
        if response.status_code in (400, 401, 402, 403, 404, 422, 429):
            return "Failed", f"Bolna rejected the call ({response.status_code}): {response.text[:500]}", None
        if response.status_code in (200, 201, 202):
            data = response.json()
            if isinstance(data, dict) and isinstance(data.get("execution_id"), str) and data["execution_id"]:
                return "Calling", "", data["execution_id"]
    except (requests.RequestException, ValueError):
        pass
    return "Needs Review", "Bolna call acceptance is unknown.", None


def dispatch():
    if not frappe.conf.voice_ai_bolna_api_key:
        return
    pending = frappe.get_all(
        CALL, filters={"provider": "Bolna", "status": "Calling", "conversation_id": ["is", "set"]},
        pluck="name", order_by="modified asc", limit=30,
    )
    for name in pending:
        frappe.enqueue(sync, name=name, job_id=f"voice-bolna-{name}", deduplicate=True)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def webhook():
    import hmac

    secret = frappe.conf.voice_ai_bolna_webhook_secret
    token = frappe.request.headers.get("X-Bolna-Webhook-Secret", "")
    if not secret or not hmac.compare_digest(secret.encode(), token.encode()):
        frappe.throw("Invalid Bolna webhook authorization.", frappe.PermissionError)
    payload = frappe.request.get_json(silent=True) or {}
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
        return {"received": True}
    if payload.get("status") not in (FAILURES | {"completed"}):
        return {"received": True}
    name = frappe.db.get_value(CALL, {"provider": "Bolna", "conversation_id": payload["id"]})
    if name:
        frappe.enqueue(sync, name=name, job_id=f"voice-bolna-{name}", deduplicate=True)
    return {"received": True}


def sync(name):
    from frappe_voice_ai.api import save_result

    call = frappe.get_doc(CALL, name)
    if call.status not in ("Calling", "Needs Review") or call.provider != "Bolna" or not call.conversation_id:
        return
    try:
        response = requests.get(f"{BASE}/executions/{quote(call.conversation_id, safe='')}",
                                headers=headers(), timeout=(5, 15), allow_redirects=False)
        if response.status_code != 200:
            return
        data = response.json()
    except (requests.RequestException, ValueError):
        return
    if not isinstance(data, dict) or data.get("id") != call.conversation_id:
        return
    if data.get("agent_id") != call.agent_id:
        return
    status = data.get("status")
    if status not in (FAILURES | {"completed"}):
        return

    call = frappe.get_doc(CALL, name, for_update=True)
    if call.status not in ("Calling", "Needs Review"):
        return
    no_conversation = not data.get("transcript") and not data.get("conversation_duration")
    if status in FAILURES or no_conversation:
        outcome = call.outcome or ("no_answer" if status in ("no-answer", "busy", "completed") else "failed")
        call.db_set({"status": "Failed", "status_detail": f"Bolna status: {status}", "outcome": outcome})
        return
    save_result(call, result_payload(data))


def result_payload(data):
    groups = data.get("extracted_data") or {}
    fields = groups.get("Payment Reminder") or {}
    outcome = extracted(fields, "outcome")
    promised_date = extracted(fields, "promised_payment_date")
    summary = data.get("summary") or extracted(groups.get("General") or {}, "Call Summary")
    transcript = data.get("transcript")
    return {
        "conversation_id": data["id"],
        "transcript": [{"message": transcript}] if isinstance(transcript, str) else [],
        "analysis": {
            "transcript_summary": summary if isinstance(summary, str) else "",
            "data_collection_results": {
                "outcome": {"value": outcome},
                "promised_payment_date": {"value": promised_date},
            },
        },
    }


def extracted(fields, key):
    field = fields.get(key) or {}
    if field.get("status") in ("skipped", "failed"):
        return None
    for value in (field.get("objective"), field.get("subjective")):
        if isinstance(value, str) and value.strip():
            return value.strip()
