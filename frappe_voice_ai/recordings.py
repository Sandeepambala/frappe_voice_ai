from urllib.parse import quote, urlsplit

import frappe
import requests
from frappe.utils.file_manager import save_file

from frappe_voice_ai.calls import CALL, provider_headers, provider_url

MAX_BYTES = 20 * 1024 * 1024
MAX_ATTEMPTS = 5


def dispatch():
    pending = frappe.get_all(
        CALL, filters={"status": "Completed", "recording": ["is", "not set"],
                       "conversation_id": ["is", "set"], "recording_attempts": ["<", MAX_ATTEMPTS]},
        pluck="name", order_by="modified asc", limit=15,
    )
    for name in pending:
        frappe.enqueue(fetch, name=name, job_id=f"voice-recording-{name}", deduplicate=True)


def fetch(name):
    call = frappe.get_doc(CALL, name, for_update=True)
    if call.recording or call.status != "Completed" or not call.conversation_id:
        return
    try:
        audio, extension = download(call.conversation_id, call.provider)
        limit = int(frappe.conf.max_file_size or 10 * 1024 * 1024)
        if len(audio) > limit:
            raise ValueError("The recording exceeds the site's attachment size limit.")
    except (requests.RequestException, ValueError) as error:
        detail = str(error) if isinstance(error, ValueError) else "Provider audio is unavailable."
        call.db_set({"recording_attempts": call.recording_attempts + 1, "recording_error": detail})
        return

    attachment = save_file(
        f"voice-reminder-{call.name}.{extension}", audio, CALL, call.name,
        is_private=1, df="recording",
    )
    call.db_set({"recording": attachment.file_url, "recording_error": ""})


def download(conversation_id, provider=None):
    identifier = quote(conversation_id, safe="")
    if provider == "Bolna":
        from frappe_voice_ai.bolna import BASE, headers

        content = download_audio(f"{BASE}/recordings/call/{identifier}", headers(), allow_s3=True)
    else:
        content = download_audio(f"{provider_url()}/conversations/{identifier}/audio", provider_headers())
    if content.startswith(b"RIFF") and content[8:12] == b"WAVE":
        return bytes(content), "wav"
    if content.startswith(b"ID3") or (len(content) >= 3 and content[0] == 255
                                     and content[1] & 224 == 224):
        return bytes(content), "mp3"
    raise ValueError("Provider returned an unsupported audio format.")


def download_audio(url, headers, allow_s3=False):
    with requests.get(url, headers=headers, timeout=(5, 30), stream=True,
                      allow_redirects=False) as response:
        if allow_s3 and response.is_redirect:
            location = response.headers.get("Location", "")
            target = urlsplit(location)
            if (target.scheme != "https" or not target.hostname
                    or not target.hostname.endswith(".amazonaws.com")
                    or target.username or target.password or target.port not in (None, 443)):
                raise ValueError("Bolna returned an unsupported recording host.")
            return download_audio(location, {})
        if response.status_code != 200:
            raise ValueError(f"Recording unavailable (HTTP {response.status_code}).")
        content = bytearray()
        for chunk in response.iter_content(65536):
            if len(content) + len(chunk) > MAX_BYTES:
                raise ValueError("Provider recording exceeds the download limit.")
            content.extend(chunk)
        return content
