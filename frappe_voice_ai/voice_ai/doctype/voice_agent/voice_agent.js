frappe.ui.form.on("Voice Agent", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Choose Voice"), () => choose_voice(frm));
		frm.add_custom_button(__("Sync to Provider"), async () => {
			if (frm.is_dirty()) await frm.save();
			await frappe.call({
				method: "frappe_voice_ai.agents.sync",
				args: { name: frm.doc.name },
				freeze: true,
				freeze_message: __("Pushing agent to {0}...", [frm.doc.provider]),
			});
			await frm.reload_doc();
			frappe.show_alert({ message: __("Agent synced"), indicator: "green" });
		});
		if (frm.doc.provider_agent_id && frm.doc.modified > frm.doc.synced_on) {
			frm.dashboard.set_headline(__("Changes saved here are not on the provider yet. Click Sync to Provider."));
		}
	},
});

async function choose_voice(frm) {
	const { message: voices } = await frappe.call({
		method: "frappe_voice_ai.voices.indian_voices",
		args: { provider: frm.doc.provider },
		freeze: true,
		freeze_message: __("Loading Indian voices..."),
	});
	const audio = new Audio();
	const dialog = new frappe.ui.Dialog({
		title: __("Choose an Indian Voice ({0})", [voices.length]),
		size: "large",
		fields: [
			{ fieldname: "search", fieldtype: "Data", label: __("Search name or accent") },
			{ fieldname: "col", fieldtype: "Column Break" },
			{
				fieldname: "gender", fieldtype: "Select", label: __("Gender"),
				options: ["", "female", "male"].join("\n"),
			},
			{ fieldname: "sec", fieldtype: "Section Break" },
			{ fieldname: "list", fieldtype: "HTML" },
		],
	});
	dialog.$wrapper.on("hidden.bs.modal", () => audio.pause());
	const $list = dialog.fields_dict.list.$wrapper;

	const render = () => {
		const search = (dialog.get_value("search") || "").toLowerCase();
		const gender = dialog.get_value("gender");
		const rows = voices.filter((v) =>
			(!gender || v.gender === gender)
			&& (!search || `${v.name} ${v.accent} ${v.language}`.toLowerCase().includes(search)),
		).slice(0, 80);
		$list.html(`<div style="max-height:55vh;overflow:auto">${rows.map((v) => `
			<div class="flex justify-between align-center" style="padding:8px 4px;border-bottom:1px solid var(--border-color)">
				<div style="min-width:0">
					<div class="bold">${frappe.utils.escape_html(v.name)}
						${v.voice_id === frm.doc.voice_id ? `<span class="indicator-pill green">${__("Current")}</span>` : ""}</div>
					<div class="text-muted small">${frappe.utils.escape_html([v.gender, v.age, v.accent, v.language].filter(Boolean).join(" · "))}</div>
				</div>
				<div style="flex-shrink:0">
					<button class="btn btn-xs btn-default" data-play="${v.voice_id}">▶ ${__("Play")}</button>
					<button class="btn btn-xs btn-primary" data-use="${v.voice_id}">${__("Use")}</button>
				</div>
			</div>`).join("") || `<p class="text-muted">${__("No voices match.")}</p>`}</div>`);
	};

	$list.on("click", "[data-play]", async (event) => {
		const id = event.currentTarget.dataset.play;
		const voice = voices.find((v) => v.voice_id === id);
		if (!voice.preview_url) {
			voice.preview_url = (await frappe.call({
				method: "frappe_voice_ai.voices.preview", args: { voice_id: id },
			})).message;
		}
		if (!voice.preview_url) {
			frappe.show_alert({ message: __("No preview for this voice"), indicator: "orange" });
			return;
		}
		audio.src = voice.preview_url;
		audio.play();
	});
	$list.on("click", "[data-use]", async (event) => {
		const voice = voices.find((v) => v.voice_id === event.currentTarget.dataset.use);
		audio.pause();
		dialog.hide();
		await frm.set_value({ voice_id: voice.voice_id, voice_name: voice.name });
		await frm.save();
		frappe.show_alert({ message: __("Voice set to {0}. Click Sync to Provider.", [voice.name]), indicator: "blue" });
	});
	dialog.fields_dict.search.$input.on("input", frappe.utils.debounce(render, 200));
	dialog.fields_dict.gender.$input.on("change", render);
	render();
	dialog.show();
}
