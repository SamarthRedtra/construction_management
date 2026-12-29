// "My Layout" on the General Ledger reports: each user saves their own columns.
// Server side: construction_management/overrides/report_layout.py
(() => {
	const REPORTS = ["General Ledger", "Advanced General Ledger"];
	const METHOD = "construction_management.overrides.report_layout.";
	const GROUP = __("My Layout");

	// The ledger has "bill_no" twice with the same data; the first one is kept.
	const unique = (columns) => columns.filter((c, i) => columns.findIndex((o) => o.fieldname === c.fieldname) === i);
	const by_name = (columns) => Object.fromEntries(unique(columns).map((c) => [c.fieldname, c]));

	// Columns on the screen now, in the order and width the user gave them.
	function shown_columns(report) {
		const names = by_name(report.columns);
		return unique(
			report.datatable.datamanager
				.getColumns(true)
				.filter((col) => names[col.id])
				.map((col) => ({ ...names[col.id], width: Math.round(col.width) || names[col.id].width }))
		);
	}

	// Columns the report itself hides (and not the user) are left alone.
	const choosable = (report) => unique(report.columns).filter((c) => !c.hidden || c.hidden_by_layout);

	async function save(report, columns) {
		const shown = by_name(columns);
		await frappe.xcall(METHOD + "save_layout", {
			report: report.report_name,
			columns: columns.map((c) => ({
				fieldname: c.fieldname,
				label: c.label,
				fieldtype: c.fieldtype,
				options: c.options,
				width: c.width,
				doctype: c.link_field ? c.doctype : undefined,
				link_field: c.link_field ? { fieldname: c.link_field.fieldname || c.link_field } : undefined,
			})),
			// A column the user added is simply dropped when it is not shown.
			hidden: choosable(report)
				.filter((c) => !shown[c.fieldname] && !c.link_field)
				.map((c) => c.fieldname),
		});
		await report.refresh();
		frappe.show_alert({ message: __("Your layout is saved"), indicator: "green" });
	}

	function has_data(report) {
		if (report.datatable && report.columns?.length && report.data?.length) return true;
		frappe.msgprint(__("Run the report first, then set your columns."));
		return false;
	}

	function choose_columns(report) {
		if (!has_data(report)) return;
		const shown = shown_columns(report);
		const names = by_name(shown);
		const all = shown.concat(choosable(report).filter((c) => !names[c.fieldname]));
		const dialog = new frappe.ui.Dialog({
			title: __("Choose Columns"),
			fields: [
				{
					fieldname: "columns",
					fieldtype: "MultiCheck",
					columns: 2,
					sort_options: false,
					options: all.map((c) => ({
						label: c.label,
						value: c.fieldname,
						checked: Boolean(names[c.fieldname]),
					})),
				},
				{
					fieldname: "help",
					fieldtype: "HTML",
					options: `<p class="text-muted small">${__(
						"To show a field from the linked document, use Menu > Add Column first. To change the order, drag the column headings, then use Save Current View."
					)}</p>`,
				},
			],
			primary_action_label: __("Save"),
			primary_action: () => {
				const picked = dialog.fields_dict.columns.get_checked_options();
				if (!picked.length) {
					frappe.msgprint(__("Select at least one column."));
					return;
				}
				dialog.hide();
				return save(
					report,
					all.filter((c) => picked.includes(c.fieldname))
				);
			},
		});
		dialog.show();
	}

	function add_buttons(report) {
		if (!REPORTS.includes(report.report_name)) return;
		report.page.add_inner_button(
			__("Save Current View"),
			() => has_data(report) && save(report, shown_columns(report)),
			GROUP
		);
		report.page.add_inner_button(__("Choose Columns"), () => choose_columns(report), GROUP);
		report.page.add_inner_button(
			__("Reset to Standard"),
			() =>
				frappe.confirm(__("Remove your saved layout and show the standard columns?"), async () => {
					await frappe.xcall(METHOD + "reset_layout", { report: report.report_name });
					await report.refresh();
				}),
			GROUP
		);
	}

	function extend(settings) {
		if (!settings || settings.__my_layout) return settings;
		const onload = settings.onload;
		settings.__my_layout = true;
		settings.onload = function (report) {
			add_buttons(report);
			return onload && onload.apply(this, arguments);
		};
		return settings;
	}

	// The report's own script is loaded when it is first opened, so extend it at that moment.
	frappe.provide("frappe.query_reports");
	for (const name of REPORTS) {
		let settings = extend(frappe.query_reports[name]);
		Object.defineProperty(frappe.query_reports, name, {
			configurable: true,
			enumerable: true,
			get: () => settings,
			set: (value) => (settings = extend(value)),
		});
	}
})();
