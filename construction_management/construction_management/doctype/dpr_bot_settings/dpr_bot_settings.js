// Copyright (c) 2026, Construction Management
// License: MIT

frappe.ui.form.on("DPR Bot Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Test AI Connection"), () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save the settings first."));
				return;
			}
			frappe.call({
				method: "construction_management.dpr_bot.conversation.test_connection",
				freeze: true,
				freeze_message: __("Asking the AI model..."),
				callback: ({ message }) => {
					if (!message) return;
					frappe.msgprint({
						title: message.ok ? __("AI connection works") : __("AI connection failed"),
						indicator: message.ok ? "green" : "red",
						message: frappe.utils.escape_html(message.detail),
					});
				},
			});
		});
	},
});
