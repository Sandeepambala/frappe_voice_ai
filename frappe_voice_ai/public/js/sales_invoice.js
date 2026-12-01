frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		if (!frm.doc.name || frm.is_new()) return;
		const roles = ["Accounts User", "Accounts Manager", "System Manager"];
		if (!roles.some((role) => frappe.user.has_role(role))) return;

		frm.add_custom_button(__("Call History"), () => {
			frappe.set_route("List", "Voice Reminder Call", { sales_invoice: frm.doc.name });
		}, __("Voice AI"));

		if (frm.doc.docstatus !== 1 || frm.doc.is_return || frm.doc.outstanding_amount <= 0) return;
		const agentField = {
			fieldname: "voice_agent", fieldtype: "Link", options: "Voice Agent", label: __("Voice Agent"),
			get_query: () => ({ filters: { enabled: 1 } }),
		};

		frm.add_custom_button(__("Schedule Voice Reminder"), async () => {
			const fallback = await frappe.db.get_single_value("Voice AI Settings", "default_voice_agent");
			const dialog = new frappe.ui.Dialog({
				title: __("Schedule Voice Reminder"),
				fields: [
					{ ...agentField, default: fallback },
					{ fieldname: "scheduled_at", fieldtype: "Datetime", label: __("Call Time"), reqd: 1 },
					{
						fieldname: "permission_to_call", fieldtype: "Check", reqd: 1,
						label: __("Customer can receive a recorded reminder call"),
					},
				],
				primary_action_label: __("Schedule"),
				async primary_action(values) {
					const result = await frappe.call({
						method: "frappe_voice_ai.calls.schedule",
						args: { sales_invoice: frm.doc.name, ...values },
						freeze: true,
					});
					dialog.hide();
					frappe.set_route("Form", "Voice Reminder Call", result.message);
				},
			});
			dialog.show();
		}, __("Voice AI"));

		if (!["Accounts Manager", "System Manager"].some((role) => frappe.user.has_role(role))) return;
		frm.add_custom_button(__("Test with Simulated Customer"), () => {
			const dialog = new frappe.ui.Dialog({
				title: __("Test with Simulated Customer"),
				fields: [
					{ ...agentField, reqd: 1, get_query: () => ({ filters: { enabled: 1, provider: "ElevenLabs" } }) },
					{
						fieldname: "customer_behaviour", fieldtype: "Small Text", label: __("How the customer behaves"),
						default: "Confirm who you are. Ask how much is due. Say cash is tight and promise to pay next Friday.",
					},
					{
						fieldname: "note", fieldtype: "HTML",
						options: `<p class="text-muted small">${__("No phone call is made. An AI plays the customer and the agent uses the real invoice lookup. The result appears in a test call log in about a minute.")}</p>`,
					},
				],
				primary_action_label: __("Run Test"),
				async primary_action(values) {
					const result = await frappe.call({
						method: "frappe_voice_ai.elevenlabs.simulate",
						args: { sales_invoice: frm.doc.name, ...values },
						freeze: true,
					});
					dialog.hide();
					frappe.set_route("Form", "Voice Reminder Call", result.message);
				},
			});
			dialog.show();
		}, __("Voice AI"));
	},
});
