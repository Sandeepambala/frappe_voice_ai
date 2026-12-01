"""Indian ElevenLabs voices with audio previews, for the Voice Agent voice picker."""
import frappe
import requests

from frappe_voice_ai.calls import provider_headers

CACHE_KEY = "voice_ai_indian_voices"
LIBRARY = "https://api.elevenlabs.io/v1/shared-voices"
QUERIES = (
    {"accent": "indian", "use_cases": "conversational", "page_size": 100},
    {"language": "hi", "use_cases": "conversational", "page_size": 100},
    {"accent": "indian", "category": "professional", "page_size": 100},
)


@frappe.whitelist()
def indian_voices(provider="ElevenLabs", gender=None):
    frappe.only_for(("Accounts Manager", "System Manager"))
    if provider == "Bolna":
        voices = bolna_indian_voices()
    else:
        voices = frappe.cache().get_value(CACHE_KEY)
        if voices is None:
            voices = library_voices()
            frappe.cache().set_value(CACHE_KEY, voices, expires_in_sec=6 * 3600)
    if gender:
        voices = [v for v in voices if (v.get("gender") or "").lower() == gender.lower()]
    return voices


def library_voices():
    if not frappe.conf.voice_ai_api_key:
        frappe.throw("Set voice_ai_api_key in site config to browse ElevenLabs voices.")
    found = {}
    for params in QUERIES:
        try:
            response = requests.get(LIBRARY, params=params, headers=provider_headers(), timeout=(5, 20))
            response.raise_for_status()
            rows = response.json().get("voices") or []
        except (requests.RequestException, ValueError):
            continue
        for row in rows:
            if row.get("preview_url") and row["voice_id"] not in found:
                found[row["voice_id"]] = {
                    "voice_id": row["voice_id"], "name": row.get("name"), "gender": row.get("gender"),
                    "age": row.get("age"), "language": row.get("language"), "accent": row.get("accent"),
                    "description": (row.get("description") or "")[:160], "preview_url": row["preview_url"],
                    "popularity": row.get("cloned_by_count") or 0,
                }
    return sorted(found.values(), key=lambda v: -v["popularity"])


INDIAN_WORDS = ("indian", "hindi", "india", "gujarati", "tamil", "telugu", "marathi", "bengali", "kannada")


def bolna_indian_voices():
    from frappe_voice_ai.bolna import api

    voices = frappe.cache().get_value("voice_ai_bolna_indian_voices")
    if voices is None:
        voices = []
        for v in api("GET", "/me/voices").get("data") or []:
            accent = (v.get("accent") or "").strip()
            if v.get("provider") != "elevenlabs" or not any(w in f"{accent} {v.get('name')}".lower()
                                                             for w in INDIAN_WORDS):
                continue
            gender = "female" if "female" in accent.lower() else "male" if "male" in accent.lower() else ""
            voices.append({"voice_id": v["voice_id"], "name": (v.get("name") or "").strip(), "gender": gender,
                           "language": v.get("language_code"), "accent": accent, "description": "",
                           "preview_url": None})
        frappe.cache().set_value("voice_ai_bolna_indian_voices", voices, expires_in_sec=6 * 3600)
    return voices


@frappe.whitelist()
def preview(voice_id):
    """Preview clip for one voice, looked up in the ElevenLabs voice library."""
    frappe.only_for(("Accounts Manager", "System Manager"))
    key = f"voice_ai_preview:{voice_id}"
    url = frappe.cache().get_value(key)
    if url is None:
        try:
            response = requests.get(LIBRARY, params={"search": voice_id, "page_size": 5},
                                    headers=provider_headers(), timeout=(5, 15))
            rows = response.json().get("voices") or [] if response.ok else []
        except (requests.RequestException, ValueError):
            rows = []
        url = next((r.get("preview_url") for r in rows if r.get("voice_id") == voice_id), "") or ""
        frappe.cache().set_value(key, url, expires_in_sec=24 * 3600)
    return url
