import re

import frappe
from frappe.model.document import Document

KNOWN = {"customer_name", "contact_name", "company", "invoice_reference", "today", "reminder_id"}
UNVERIFIED_ONLY = {"outstanding", "currency", "due_date", "days_overdue"}


class VoiceAgent(Document):
    def validate(self):
        allowed = KNOWN | (UNVERIFIED_ONLY if self.verification == "No Verification" else set())
        used = set(re.findall(r"{{\s*(\w+)\s*}}", f"{self.first_message} {self.system_prompt}"))
        unknown = sorted(used - allowed)
        if unknown:
            frappe.throw(f"Unknown or unavailable variables: {', '.join(unknown)}. "
                         "Amounts are only available as variables with No Verification.")
        self.language = (self.language or "en").strip().lower()
