# Frappe Voice AI

Schedule conversational payment reminders from an ERPNext Sales Invoice. ElevenLabs handles the conversation and dials through a Plivo SIP trunk. ERPNext stores each reminder, the extracted result, a transcript, and a private audio attachment. The app creates an invoice-linked ToDo when finance needs to follow up.

## Build the agent in ERPNext

The agent can be defined entirely in ERPNext. The provider supplies only the voice, the AI model and telephony.

1. Create a **Voice Agent**: choose the provider (ElevenLabs or Bolna), write the first message and instructions, and choose how the agent verifies the person before sharing amounts. You can use the variables `{{customer_name}}`, `{{contact_name}}`, `{{company}}`, `{{invoice_reference}}` and `{{today}}`. ERPNext adds rules for verification, invoice lookup, opt-out, language switching and speaking style.
2. Click **Choose Voice** to browse Indian ElevenLabs voices with previews. Set stability, expressiveness, speed and the interruption threshold under **Speaking Style**.
3. Click **Sync to Provider**. ERPNext creates or updates the provider agent, its invoice lookup and opt-out tools, and the `outcome` and `promised_payment_date` extraction fields. No provider dashboard setup is needed.
4. Optionally create a **Voice Reminder Rule**: days after the due date, minimum outstanding, company, customer group, maximum calls and days between calls. The hourly job schedules calls inside the calling window.
5. On a submitted Sales Invoice, use **Voice AI → Test with Simulated Customer** (ElevenLabs only) to run a simulated conversation without placing a phone call. The test calls the real invoice lookup tool.

ERPNext fetches ElevenLabs and Bolna call results by polling their APIs, so a post-call webhook is optional. Bolna trial accounts can only call numbers verified in the Bolna dashboard.

## Install

From the bench root, install the app package and register it with the bench.

```bash
env/bin/python -m pip install -e apps/frappe_voice_ai
rg -qx frappe_voice_ai sites/apps.txt || printf '\nfrappe_voice_ai\n' >> sites/apps.txt
bench --site YOUR_SITE install-app frappe_voice_ai
bench build --app frappe_voice_ai
```

Set the following keys in the target site's configuration. Use an HTTPS provider origin for the deployment region and independently generated secrets for tool authorization and webhook verification.

| Key | Value |
| --- | --- |
| `voice_ai_api_key` | ElevenLabs API key with outbound calling and conversation audio access |
| `voice_ai_webhook_secret` | ElevenLabs HMAC signing secret |
| `voice_ai_tool_secret` | Random secret of at least 32 bytes generated for this site |
| `voice_ai_api_base` | Optional regional provider origin, with no path. The default is `https://api.elevenlabs.io`. |

In **Voice AI Settings**, supply the agent ID, imported SIP phone number ID, and permitted calling window in the ERPNext site timezone. Enable calls after configuration. Ensure the Frappe scheduler and workers are running.

## Configure ElevenLabs

1. Follow the [Plivo integration guide](https://docs.plivo.com/docs/voice-agents/sip-trunking/integration-guides/elevenlabs) to import an outbound-capable Plivo number in ElevenLabs and associate it with the agent. For Indian numbers, use the account setup described in [Plivo’s India guide](https://www.plivo.com/docs/voice-agents/sip-trunking/deploy/calling-in-india).
2. Enable call audio retention. Configure an HMAC post-call webhook at `https://YOUR_SITE/api/method/frappe_voice_ai.api.post_call`. Select transcript and call initiation failure events. The Frappe worker fetches audio through the conversations API.
3. In the agent, configure the following server tools. Both endpoints use HTTPS POST with JSON. Bind the request header `X-Voice-Reminder-Token` to the secret dynamic variable `secret__reminder_token`. Bind the body field `reminder_id` to the dynamic variable of the same name. Frappe returns the tool result under `message`.

| Tool | Path | Additional body fields |
| --- | --- | --- |
| Invoice lookup | `/api/method/frappe_voice_ai.api.invoice_details` | `invoice_reference` is the exact number supplied by the recipient. Set `include_related` to true only when asked about other unpaid invoices. |
| Opt out | `/api/method/frappe_voice_ai.api.opt_out` | None |

4. Set up the following ElevenLabs data collection fields as strings. Extract only what the recipient confirmed.

| Field | Extraction |
| --- | --- |
| `outcome` | One of `promised_to_pay`, `disputed`, `callback_requested`, `paid_claimed`, `opted_out`, `wrong_person`, `no_commitment`, or `no_answer` |
| `promised_payment_date` | Confirmed payment date in YYYY-MM-DD when the outcome is `promised_to_pay`. Leave empty otherwise. |

### Agent instructions

> Introduce yourself as the company's automated payment reminder assistant and disclose recording at the start. Ask the recipient to read their invoice reference from their copy, then verify it with the invoice lookup tool. Share billing details only after verification succeeds. If verification fails or the recipient cannot provide the reference, offer a follow-up with finance. If asked about related open invoices, use the invoice lookup tool with include_related enabled. Use only the billing facts returned by the tool. Confirm any payment commitment as a calendar date and never ask for payment credentials. If the recipient requests that calls stop, use the opt-out tool immediately and end the call. For a dispute, a reported payment, or a callback request, confirm that you will pass it to finance.

## Run a reminder

On a submitted Sales Invoice with an outstanding balance, set a billing Contact linked to the Customer and give it an international phone number. Select **Voice AI → Schedule Voice Reminder**, confirm permission to place a recorded call, and choose a call time in the site timezone. The app checks the invoice balance, current billing number, and opt-outs before dialing. Open **Voice AI → Call History** to see the result and play or download the private recording from the call log.

A call marked **Needs Review** had an uncertain or missing provider response. Check its provider conversation before redialing. The app skips reminders once their scheduled calendar day has passed. A provider recording that remains unavailable after five checks shows its last error on the call log.

## Use Bolna

Bolna can supply the agent and a managed caller number. You can also [connect an existing Plivo account](https://www.bolna.ai/integrations) to Bolna. The ERPNext integration uses Bolna's API in either case.

1. In the [Bolna dashboard](https://platform.bolna.ai), open **Developers → API Keys** and create an API key. Create an agent and copy its ID from its settings or URL. Confirm an outbound caller number is available for your destination. For a managed number, use Bolna's phone number setup and complete any required activation.
2. Set `voice_ai_bolna_api_key` in the ERPNext site's configuration. Generate a separate random secret of at least 32 bytes and store it as `voice_ai_bolna_tool_secret`.
3. In **Voice AI Settings**, select **Bolna**, enter the agent ID, and optionally enter the caller number in international format. A blank number uses the Bolna default. Enable calls after agent setup.
4. In Bolna, use the payment reminder prompt above and add the Invoice lookup and Opt out endpoints as [custom HTTP tools](https://github.com/bolna-ai/skills/tree/main/setup-tools). Set the HTTP method to POST and supply the tool secret in `X-Bolna-Tool-Secret`. Set the request body property `reminder_id` from the outbound context `{reminder_id}`. Keep it out of the LLM's tool arguments. The invoice reference should come from what the customer says. The tool returns its data under `message`.
5. In the agent's **Extractions** tab, enable **Call Summary**, create a category named `Payment Reminder`, and create the `outcome` and `promised_payment_date` fields described above. Use predefined options for the outcome and YYYY-MM-DD text for the date. Enable call recording.
6. Optionally configure the agent's execution webhook at `https://YOUR_SITE/api/method/frappe_voice_ai.bolna.webhook`. Set a separate random `voice_ai_bolna_webhook_secret` in the site configuration and send it in the `X-Bolna-Webhook-Secret` header. ERPNext fetches the final result over the authenticated Bolna API. The scheduler also checks for completion when a webhook is delayed or unavailable.

[Bolna API quickstart](https://www.bolna.ai/docs/quickstarts/api) · [Execution result fields](https://www.bolna.ai/docs/post-call/execution-payload)
