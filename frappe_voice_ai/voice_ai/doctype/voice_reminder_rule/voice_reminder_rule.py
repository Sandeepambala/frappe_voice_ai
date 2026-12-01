import frappe
from frappe.model.document import Document


class VoiceReminderRule(Document):
    def validate(self):
        if self.enabled and not self.consent_confirmed:
            frappe.throw("Confirm that customers in scope agreed to recorded reminder calls before enabling.")
        if self.enabled and not frappe.db.get_value("Voice Agent", self.voice_agent, "provider_agent_id"):
            frappe.throw("Sync the Voice Agent to its provider before enabling this rule.")
