// Warns when the supplier's invoice number is already on another Purchase Invoice.
// Rules: construction_management/api/supplier_invoice_check.py
(() => {
	const FIELD = "custom_supplier_invoice_no";
	const esc = (value) => frappe.utils.escape_html(String(value ?? ""));

	async function find_duplicates(frm) {
		const doc = frm.doc;
		if (cint(doc.is_return) || !doc.supplier || !(doc[FIELD] || "").trim()) return [];
		const r = await frappe.call({
			method: "construction_management.api.supplier_invoice_check.get_duplicates",
			type: "GET",
			args: {
				supplier: doc.supplier,
				number: doc[FIELD],
				name: doc.name,
				grand_total: doc.grand_total || 0,
				posting_date: doc.posting_date,
			},
		});
		return r.message || [];
	}

	function row_html(row) {
		const parts = [
			`<a href="/app/purchase-invoice/${encodeURIComponent(row.name)}" target="_blank">${esc(row.name)}</a>`,
			esc(row.company),
			frappe.datetime.str_to_user(row.posting_date),
			esc(__(row.status)),
		];
		if (row.grand_total !== null) parts.push(format_currency(row.grand_total, row.currency));
		return `<li>${parts.join(" · ")}${row.same_amount ? ` <b>(${__("same amount")})</b>` : ""}</li>`;
	}

	function warning_html(frm, rows) {
		return `<p>${__("Supplier Invoice No {0} is already used for {1} in:", [
			`<b>${esc(frm.doc[FIELD])}</b>`,
			`<b>${esc(frm.doc.supplier_name || frm.doc.supplier)}</b>`,
		])}</p><ul>${rows.map(row_html).join("")}</ul>`;
	}

	// popup: true after the user types the number or changes the supplier
	async function check(frm, popup) {
		if (frm.doc.docstatus !== 0) return;
		const key = [frm.doc.name, frm.doc.supplier, frm.doc[FIELD]].join("|");
		const rows = await find_duplicates(frm);
		// The form may have changed while the server was answering.
		if (key !== [frm.doc.name, frm.doc.supplier, frm.doc[FIELD]].join("|")) return;
		if (rows.length) {
			frm.dashboard.set_headline_alert(warning_html(frm, rows), "red", true);
			frm.__duplicate_invoice_warning = true;
			if (popup) {
				frappe.msgprint({
					title: __("Duplicate supplier invoice"),
					indicator: "red",
					message: `${warning_html(frm, rows)}<p>${__("Please check before you continue.")}</p>`,
				});
			}
		} else if (frm.__duplicate_invoice_warning) {
			frm.dashboard.clear_headline();
			frm.__duplicate_invoice_warning = false;
		}
	}

	// The server stops it too (construction_management/api/receipt_billing_check.py)
	async function over_billed(frm) {
		const items = (frm.doc.items || [])
			.filter((row) => row.pr_detail)
			.map(({ pr_detail, qty }) => ({ pr_detail, qty }));
		if (cint(frm.doc.is_return) || !items.length) return false;
		const r = await frappe.call({
			method: "construction_management.api.receipt_billing_check.check",
			args: { items, name: frm.doc.name },
		});
		if (!r.message) return false;
		frappe.msgprint({ title: __("GRN already invoiced"), indicator: "red", message: r.message });
		return true;
	}

	function ask_to_submit(frm, rows) {
		return new Promise((resolve) => {
			let accepted = false;
			frappe.confirm(
				`${warning_html(frm, rows)}<p>${__("Submit this invoice anyway?")}</p>`,
				() => {
					accepted = true;
					resolve(true);
				},
				() => accepted || resolve(false),
				__("Submit anyway"),
				__("Go back")
			);
		});
	}

	frappe.ui.form.on("Purchase Invoice", {
		refresh: (frm) => {
			frm.__duplicate_invoice_warning = false;
			return check(frm, false);
		},
		[FIELD]: (frm) => check(frm, true),
		supplier: (frm) => check(frm, true),
		before_submit: async (frm) => {
			// Not possible at all: say so before asking "Submit anyway"
			if (await over_billed(frm)) {
				frappe.validated = false;
				return;
			}
			const rows = await find_duplicates(frm);
			if (rows.length && !(await ask_to_submit(frm, rows))) frappe.validated = false;
		},
	});
})();
