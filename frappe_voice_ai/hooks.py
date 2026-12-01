app_name = "frappe_voice_ai"
app_title = "Frappe Voice AI"
app_publisher = "Frappe Voice AI contributors"
app_description = "Conversational payment reminders for ERPNext"
app_email = "support@example.com"
app_license = "MIT"
required_apps = ["erpnext"]

doctype_js = {"Sales Invoice": "public/js/sales_invoice.js"}

scheduler_events = {
    "cron": {"* * * * *": ["frappe_voice_ai.calls.dispatch", "frappe_voice_ai.recordings.dispatch",
                          "frappe_voice_ai.bolna.dispatch", "frappe_voice_ai.elevenlabs.dispatch"]},
    "hourly": ["frappe_voice_ai.calls.run_rules"],
}

permission_query_conditions = {"Voice Reminder Call": "frappe_voice_ai.calls.call_query"}
has_permission = {"Voice Reminder Call": "frappe_voice_ai.calls.can_read_call"}
