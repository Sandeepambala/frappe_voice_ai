frappe.ui.form.on("Voice Reminder Call", {
	refresh(frm) {
		const player = frm.fields_dict.recording_player.$wrapper.empty();
		if (frm.doc.recording?.startsWith("/private/files/")) {
			const audio = document.createElement("audio");
			audio.controls = true;
			audio.preload = "none";
			audio.src = frm.doc.recording;
			player.append(audio);
		}
		if (frm.doc.is_test && frm.doc.status === "Calling") {
			frm.dashboard.set_headline(__("Simulation running. This page refreshes on its own."));
			setTimeout(() => frm.doc.status === "Calling" && frm.reload_doc(), 8000);
		}
		if (frm.doc.status !== "Scheduled") return;
		frm.add_custom_button(__("Cancel Reminder"), () => {
			frappe.confirm(__("Cancel this scheduled reminder?"), async () => {
				await frappe.call({
					method: "frappe_voice_ai.calls.cancel",
					args: { call_name: frm.doc.name },
					freeze: true,
				});
				await frm.reload_doc();
			});
		});
	},
});
