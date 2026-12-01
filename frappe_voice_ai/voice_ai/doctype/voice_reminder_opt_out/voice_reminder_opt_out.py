from frappe.model.document import Document

from frappe_voice_ai.calls import normalize_phone


class VoiceReminderOptOut(Document):
    def before_validate(self):
        self.phone = normalize_phone(self.phone)
