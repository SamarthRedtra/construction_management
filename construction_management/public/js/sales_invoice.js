/**
 * Sales Invoice client script extensions for Construction Management
 * 
 * BOQ dimension fields (bill_no, boq_item) are on the child table (items).
 */

frappe.ui.form.on('Sales Invoice', {
	onload: function (frm) {
		// Setup cascading dimension filters for child table
		if (typeof construction_management !== 'undefined' && construction_management.dimension_utils) {
			construction_management.dimension_utils.setup_accounting_dimension_filters(frm);
			construction_management.dimension_utils.setup_child_table_dimension_filters(frm, 'items');
		}
	},
	custom_is_advanced: function (frm) {
		if (frm.doc.custom_is_advanced) {
			if (cint(frm.doc.custom_is_advance_release)) {
				frm.set_value("custom_is_advance_release", 0);
			}
			frm.set_df_property("custom_advanced_percentage", "reqd", 1);
			frm.set_df_property("project", "reqd", 1);
			calculate_advance_amount(frm);
		} else {
			frm.set_df_property("project", "reqd", 0);
			frm.set_df_property("custom_advanced_percentage", "reqd", 0);
		}
	},

	custom_is_advance_release: function (frm) {
		if (frm.doc.docstatus !== 0) {
			return;
		}
		if (frm.doc.custom_is_advance_release) {
			if (cint(frm.doc.custom_is_advanced)) {
				frm.set_value("custom_is_advanced", 0);
			}
			frm.set_df_property("project", "reqd", 1);
			fill_advance_release_from_project(frm);
		}
	},

	project: function (frm) {
		if (frm.doc.custom_is_advanced) {
			calculate_advance_amount(frm);
		}
		if (frm.doc.custom_is_advance_release) {
			fill_advance_release_from_project(frm);
		}
	},

	custom_advanced_percentage: function (frm) {
		if (frm.doc.custom_is_advanced) {
			calculate_advance_amount(frm);
		}
	},

	custom_skip_advance_deduction: function (frm) {
		if (frm.doc.docstatus !== 0) {
			return;
		}
		if (cint(frm.doc.custom_skip_advance_deduction)) {
			strip_advance_rows_on_form(frm);
			frappe.show_alert({
				message: __('Advance deduction skipped for this invoice'),
				indicator: 'blue',
			});
			frm.refresh();
			return;
		}
		if (!frm.is_new() && frm.doc.project) {
			recalculate_si_deductions(frm);
		}
	},

	custom_skip_retention_deduction: function (frm) {
		if (frm.doc.docstatus !== 0) {
			return;
		}
		if (cint(frm.doc.custom_skip_retention_deduction)) {
			strip_retention_rows_on_form(frm);
			frappe.show_alert({
				message: __('Retention deduction skipped for this invoice'),
				indicator: 'blue',
			});
			frm.refresh();
			return;
		}
		if (!frm.is_new() && frm.doc.project) {
			recalculate_si_deductions(frm);
		}
	},

	custom_retention_after_discount: function (frm) {
		// Client-only recalc. Do not call recalculate_si_deductions here —
		// that reloads from DB and clears this unsaved checkbox.
		if (frm.doc.docstatus !== 0 || !frm.doc.project) {
			return;
		}
		recalculate_deductions(frm);
	},

	custom_advance_after_discount: function (frm) {
		if (frm.doc.docstatus !== 0 || !frm.doc.project) {
			return;
		}
		recalculate_deductions(frm);
	},

	discount_amount: function (frm) {
		if (
			frm.doc.docstatus !== 0
			|| !(
				cint(frm.doc.custom_retention_after_discount)
				|| cint(frm.doc.custom_advance_after_discount)
			)
		) {
			return;
		}
		recalculate_deductions(frm);
	},

	additional_discount_percentage: function (frm) {
		if (
			frm.doc.docstatus !== 0
			|| !(
				cint(frm.doc.custom_retention_after_discount)
				|| cint(frm.doc.custom_advance_after_discount)
			)
		) {
			return;
		}
		recalculate_deductions(frm);
	},

	refresh: function (frm) {
		render_source_sales_orders(frm);
		if (frm.doc.docstatus === 1 && !cint(frm.doc.is_return) &&
			flt(frm.doc.outstanding_amount) > 0 && flt(frm.doc.outstanding_amount) <= 0.99) {
			frm.add_custom_button(__('Write off small balance'), () => {
				frappe.confirm(
					__('Write off the remaining {0} on {1} by creating and submitting a Journal Entry?', [
						format_currency(frm.doc.outstanding_amount, frm.doc.currency), frm.doc.name,
					]),
					() => frappe.call({
						method: 'construction_management.api.sales_invoice_write_off.create_small_balance_write_off',
						args: { invoice: frm.doc.name }, freeze: true,
						callback(r) {
							if (!r.message) return;
							frappe.show_alert({ message: __('Write-off Journal Entry {0} created', [r.message.journal_entry]), indicator: 'green' });
							frm.reload_doc();
						},
					}),
				);
			}, __('Create'));
		}
		// Re-setup on refresh to ensure filters are applied after form loads
		if (typeof construction_management !== 'undefined' && construction_management.dimension_utils) {
			construction_management.dimension_utils.setup_accounting_dimension_filters(frm);
			construction_management.dimension_utils.setup_child_table_dimension_filters(frm, 'items');
		}

		if (frm.doc.docstatus === 0) {
			const open_boq_picker = (directBoq) => {
				if (!_ensure_project_for_boq_service(frm)) {
					return;
				}
				open_boq_service_picker(frm, { directBoq: !!directBoq });
			};
			const add_boq_menu = __('Add BOQ');
			frm.add_custom_button(__('Add BOQ Service'), () => open_boq_picker(false), add_boq_menu);
			frm.add_custom_button(__('Add BOQ Service (without SO)'), () => open_boq_picker(true), add_boq_menu);
			if (cint(frm.doc.is_return)) {
				frm.add_custom_button(__('Credit BOQ Service'), () => open_boq_service_picker(frm, { directBoq: true, creditMode: true }), add_boq_menu);
			}
		}

		const skip_advance = cint(frm.doc.custom_skip_advance_deduction);
		const is_advance_release = cint(frm.doc.custom_is_advance_release);
		if (frm.doc.docstatus === 0 && frm.doc.project && !is_advance_release) {
			frm.add_custom_button(__('Pull Retention'), () => {
				recalculate_si_deductions(frm);
			}, __('Get Deductions'));

			if (!skip_advance) {
				frm.add_custom_button(__('Pull Advance Deduction'), () => {
					recalculate_si_deductions(frm);
				}, __('Get Deductions'));
			}

			if (!frm.is_new() && (frm.doc.items || []).some((r) => r.boq_item)) {
				frm.add_custom_button(__('Recalculate Retention & Advance'), () => {
					recalculate_si_deductions(frm);
				}, __('Actions'));
			}
		}

		construction_management.deduction_summary.render(frm);

		if (!frm.is_new()) {
			frm.add_custom_button(
				__('BOQ Progress Excel'),
				function () {
					frappe.call({
						method:
							'construction_management.api.so_boq_progress_excel.export_sales_invoice_boq_progress_excel',
						args: { sales_invoice: frm.doc.name },
						freeze: true,
						freeze_message: __('Exporting Excel...'),
						callback: function (r) {
							if (r.message) {
								window.open(r.message);
								frappe.show_alert({
									message: __('Excel exported'),
									indicator: 'green',
								});
							}
						},
					});
				},
				__('Print')
			);
		}

		// Soft alert when DPR/actual cost exceeds BOQ estimate
		cm_check_boq_estimate_overruns(frm);

		// Render reversal JV summary widget for submitted invoices
		if (frm.doc.docstatus === 1) {
			cm_render_si_jv_summary(frm);
		}
	}
});

function cm_check_boq_estimate_overruns(frm) {
	const boq_items = [...new Set(
		(frm.doc.items || []).map((r) => r.boq_item).filter(Boolean)
	)];
	if (!boq_items.length) {
		return;
	}

	frappe.call({
		method: 'construction_management.api.project_estimate.get_boq_estimate_overruns',
		args: {
			sales_invoice: frm.doc.name || null,
			boq_items: JSON.stringify(boq_items),
		},
		callback(r) {
			if (!r.message || !r.message.has_overruns) {
				return;
			}
			const count = r.message.count;
			const msg = __('Cost exceeds estimate for {0} BOQ item(s). Click for details.', [count]);
			frm.dashboard.clear_headline();
			frm.dashboard.set_headline_alert(
				`<a href="#" class="cm-estimate-overrun-link text-danger">${frappe.utils.escape_html(msg)}</a>`,
				'orange'
			);
			frm.dashboard.wrapper
				.find('.cm-estimate-overrun-link')
				.off('click')
				.on('click', (e) => {
					e.preventDefault();
					cm_show_estimate_overrun_dialog(r.message.overruns || []);
				});
		},
	});
}

function cm_show_estimate_overrun_dialog(overruns) {
	const currency = frappe.boot.sysdefaults.currency || 'INR';
	let rows = '';
	(overruns || []).forEach((o) => {
		rows += `<tr>
			<td>${frappe.utils.escape_html(o.label || o.boq_item)}
				<br><small class="text-muted">${frappe.utils.escape_html(o.boq_item)}</small></td>
			<td class="text-right">${format_currency(o.estimated, currency)}</td>
			<td class="text-right">${format_currency(o.actual, currency)}</td>
			<td class="text-right text-danger"><b>${format_currency(o.exceed, currency)}</b></td>
			<td class="text-right">${flt(o.percent_over).toFixed(1)}%</td>
		</tr>`;
	});

	const html = `
		<div class="cm-estimate-overrun-dialog">
			<p>${__('Actual cost to date exceeds the BOQ estimated cost for the items below.')}</p>
			<table class="table table-bordered table-condensed">
				<thead>
					<tr>
						<th>${__('BOQ Item')}</th>
						<th class="text-right">${__('Estimated')}</th>
						<th class="text-right">${__('Actual')}</th>
						<th class="text-right">${__('Exceeds By')}</th>
						<th class="text-right">${__('% Over')}</th>
					</tr>
				</thead>
				<tbody>${rows}</tbody>
			</table>
		</div>`;

	frappe.msgprint({
		title: __('Estimate Overrun'),
		indicator: 'orange',
		message: html,
	});
}

function strip_advance_rows_on_form(frm) {
	const rows = (frm.doc.items || []).filter((row) => row.item_code === 'ADVANCE-DEDUCTION');
	rows.forEach((row) => {
		frappe.model.clear_doc(row.doctype, row.name);
	});
	frm.doc.items = (frm.doc.items || []).filter((row) => row.item_code !== 'ADVANCE-DEDUCTION');
	frm.refresh_field('items');
	if (construction_management.deduction_summary) {
		construction_management.deduction_summary.render(frm);
	}
}

function strip_retention_rows_on_form(frm) {
	const rows = (frm.doc.items || []).filter((row) => row.item_code === 'RETENTION-DEDUCTION');
	rows.forEach((row) => {
		frappe.model.clear_doc(row.doctype, row.name);
	});
	frm.doc.items = (frm.doc.items || []).filter((row) => row.item_code !== 'RETENTION-DEDUCTION');
	frm.refresh_field('items');
	if (construction_management.deduction_summary) {
		construction_management.deduction_summary.render(frm);
	}
}
function _ensure_project_for_boq_service(frm) {
	if (frm.doc.project) {
		return true;
	}
	frappe.msgprint(__('Please select a Project before adding a BOQ service.'));
	return false;
}

function open_boq_service_picker(frm, options = {}) {
	const directBoq = !!options.directBoq;
	const creditMode = !!options.creditMode || cint(frm.doc.is_return);
	const d = new frappe.ui.Dialog({
		title: creditMode
			? __('Credit BOQ Service')
			: (directBoq
				? __('Add BOQ Service (without Sales Order)')
				: __('Add Project BOQ Service')),
		fields: [
			{ fieldname: 'billing_hint', fieldtype: 'HTML' },
			{
				fieldname: 'boq_item', label: __('BOQ Service'), fieldtype: 'Link',
				options: 'BOQ Item', reqd: 1,
				description: __('Only BOQ services with a linked Item for this project are available.'),
			},
			{ fieldname: 'description', label: __('Description'), fieldtype: 'Small Text', read_only: 1 },
			{ fieldtype: 'Column Break' },
			{ fieldname: 'linked_item', label: __('Linked Item'), fieldtype: 'Link', options: 'Item', read_only: 1 },
			{ fieldname: 'boq_total_qty', label: __('BOQ Total Qty'), fieldtype: 'Float' },
			{ fieldname: 'billed_qty', label: __('Billed / Ordered Qty'), fieldtype: 'Float', read_only: 1 },
			{ fieldname: 'balance_qty', label: __('Available Qty'), fieldtype: 'Float', read_only: 1 },
			{ fieldname: 'qty', label: __('Invoice Qty'), fieldtype: 'Float', reqd: 1, default: 1 },
			{ fieldname: 'rate', label: __('Rate'), fieldtype: 'Currency' },
			{ fieldname: 'qty_hint', fieldtype: 'HTML' },
		],
		primary_action_label: creditMode ? __('Add Credit Line') : __('Add Service'),
		primary_action(values) {
			_add_boq_service_from_dialog(frm, d, values);
		},
	});

	d._direct_boq = directBoq;
	d._credit_mode = creditMode;
	d._frm = frm;

	d.set_query('boq_item', () => ({
		filters: { project: frm.doc.project, linked_item: ['!=', ''] },
	}));

	const refresh_balance_and_hint = () => _refresh_boq_service_dialog_balance(d);

	const reload_boq_details = () => {
		const boqItem = d.get_value('boq_item');
		if (!boqItem) {
			_render_boq_billing_hint(d, null);
			return;
		}
		_load_boq_service_details(frm, d, boqItem).then(() => {
			const details = d._boq_service_details;
			if (!details) return;
			const defaultQty = d._credit_mode
				? (flt(details.creditable_qty) > 0 ? -1 : -1)
				: (details.balance_qty > 0 ? details.balance_qty : 1);
			d.set_value('qty', defaultQty).then(refresh_balance_and_hint);
		});
	};

	d.fields_dict.boq_item.df.onchange = reload_boq_details;
	d.fields_dict.boq_total_qty.df.onchange = refresh_balance_and_hint;
	d.fields_dict.qty.df.onchange = refresh_balance_and_hint;

	d.show();
	_render_boq_qty_hint(d, null);
	_render_boq_billing_hint(d, null);
	if (directBoq) {
		d.fields_dict.billing_hint.$wrapper.html(`
			<div class="text-muted small" style="margin:0 0 8px;">
				${__('This line bills from the project BOQ only and will not link to a Sales Order.')}
			</div>
		`);
	}
}

function _boq_service_links_sales_order(d) {
	return !d._direct_boq;
}

function _boq_dialog_allows_negative_qty(d, frm) {
	if (d._credit_mode) {
		return true;
	}
	const details = d._boq_service_details || {};
	if (d._direct_boq && cint(details.allow_negative_boq_invoice_qty)) {
		return true;
	}
	return false;
}

function _boq_dialog_is_credit_qty(d, frm, invoice_qty) {
	return flt(invoice_qty) < 0 && _boq_dialog_allows_negative_qty(d, frm);
}

function _load_boq_service_details(frm, d, boqItem) {
	return frappe.call({
		method: 'construction_management.api.boq_invoice.get_project_boq_service_details',
		args: {
			project: frm.doc.project,
			boq_item: boqItem,
			sales_order: frm.doc.custom_sales_order || null,
			link_sales_order: _boq_service_links_sales_order(d) ? 1 : 0,
		},
	}).then((r) => {
		const details = r.message;
		if (!details) return null;
		d._boq_service_details = details;
		d._boq_service_baseline = {
			total_qty: flt(details.total_qty),
			rate: flt(details.rate),
		};
		const locked = !!details.boq_locked;
		d.set_df_property('boq_total_qty', 'read_only', locked ? 1 : 0);
		d.set_df_property('rate', 'read_only', locked ? 1 : 0);
		return Promise.all([
			d.set_value('description', details.description),
			d.set_value('linked_item', details.item_code),
			d.set_value('boq_total_qty', details.total_qty),
			d.set_value('billed_qty', details.billed_qty),
			d.set_value('balance_qty', details.balance_qty),
			d.set_value('rate', details.rate),
		]).then(() => {
			_refresh_boq_service_dialog_balance(d);
			_render_boq_billing_hint(d, details);
			return details;
		});
	});
}

function _render_boq_billing_hint(d, details) {
	const $wrap = d.fields_dict.billing_hint.$wrapper;
	$wrap.empty();
	if (!details) {
		return;
	}
	if (d._direct_boq && details.has_open_sales_order) {
		const orders = (details.open_sales_orders || []).join(', ');
		$wrap.html(`
			<div class="alert alert-warning" style="margin:8px 0 0;">
				${__('Unbilled Sales Order(s) exist for this BOQ: {0}. You will be asked to confirm before adding without a link.', [orders])}
			</div>
		`);
		return;
	}
	if (!d._direct_boq && details.sales_order) {
		$wrap.html(`
			<div class="text-muted small" style="margin:4px 0 8px;">
				${__('Will link to Sales Order {0}.', [details.sales_order])}
			</div>
		`);
		return;
	}
	if (!d._direct_boq && details.has_open_sales_order) {
		$wrap.html(`
			<div class="text-muted small" style="margin:4px 0 8px;">
				${__('No matching open Sales Order line was found; this row will be added without a Sales Order link.')}
			</div>
		`);
	}
}

function _refresh_boq_service_dialog_balance(d) {
	const details = d._boq_service_details;
	const frm = d._frm;
	if (!details) {
		_render_boq_qty_hint(d, null);
		return;
	}
	const billed = flt(details.billed_qty);
	const total = flt(d.get_value('boq_total_qty'));
	const invoice_qty = flt(d.get_value('qty'));
	const balance = Math.max(0, total - billed);
	d.set_value('balance_qty', balance);

	if (d._credit_mode && invoice_qty > 0) {
		_render_boq_qty_hint(d, {
			overage: 0,
			balance: flt(details.creditable_qty),
			invoice_qty,
			credit_hint: true,
		});
		return;
	}
	if (frm && _boq_dialog_is_credit_qty(d, frm, invoice_qty)) {
		const credit_qty = Math.abs(invoice_qty);
		const max_credit = flt(details.creditable_qty);
		if (credit_qty > max_credit + 1e-6) {
			_render_boq_qty_hint(d, {
				overage: credit_qty - max_credit,
				balance: max_credit,
				invoice_qty,
				credit_exceeds: true,
			});
		} else {
			_render_boq_qty_hint(d, {
				credit_hint: true,
				info_only: true,
				direct_negative: !!(d._direct_boq && !d._credit_mode),
			});
		}
		return;
	}

	const overage = invoice_qty - balance;
	if (invoice_qty > 0 && overage > 0 && !cint(details.allow_overbilling)) {
		_render_boq_qty_hint(d, {
			overage,
			balance,
			invoice_qty,
			suggested_total: billed + invoice_qty,
			boq_locked: !!details.boq_locked,
		});
	} else if (details.boq_locked) {
		_render_boq_qty_hint(d, { boq_locked: true, info_only: true });
	} else if (d._direct_boq && !d._credit_mode && cint(details.allow_negative_boq_invoice_qty)) {
		_render_boq_qty_hint(d, { direct_negative_hint: true, info_only: true });
	} else {
		_render_boq_qty_hint(d, null);
	}
}

function _render_boq_qty_hint(d, hint) {
	const $wrap = d.fields_dict.qty_hint.$wrapper;
	$wrap.empty();
	if (!hint) {
		return;
	}
	if (hint.direct_negative_hint && hint.info_only) {
		$wrap.html(`
			<div class="text-muted small" style="margin:8px 0 0;">
				${__('Negative qty reduces billed BOQ progress (company setting enabled).')}
			</div>
		`);
		return;
	}
	if (hint.credit_hint && hint.info_only) {
		const msg = hint.direct_negative
			? __('Negative qty reduces billed BOQ progress (company setting enabled).')
			: __('Credit reduces billed BOQ progress. Use negative invoice qty (Sales Return requires negative qty on all work lines).');
		$wrap.html(`
			<div class="text-muted small" style="margin:8px 0 0;">
				${msg}
			</div>
		`);
		return;
	}
	if (hint.credit_exceeds) {
		$wrap.html(`
			<div class="alert alert-danger" style="margin:8px 0 0;">
				${__('Credit qty ({0}) exceeds billed qty ({1}) for this BOQ service.', [Math.abs(hint.invoice_qty), hint.balance])}
			</div>
		`);
		return;
	}
	if (hint.credit_hint) {
		$wrap.html(`
			<div class="alert alert-warning" style="margin:8px 0 0;">
				${__('Enter a negative Invoice Qty to credit billed progress (e.g. -1).')}
			</div>
		`);
		return;
	}
	if (hint.info_only && hint.boq_locked) {
		$wrap.html(`
			<div class="alert alert-warning" style="margin:8px 0 0;">
				${__('Parent Project BOQ is locked. BOQ Total Qty and Rate cannot be changed here.')}
			</div>
		`);
		return;
	}
	if (hint.boq_locked) {
		$wrap.html(`
			<div class="alert alert-danger" style="margin:8px 0 0;">
				${__('Invoice Qty exceeds available qty ({0}) by {1}. Parent Project BOQ is locked, so BOQ Total Qty cannot be increased here.',
					[hint.balance, hint.overage])}
			</div>
		`);
		return;
	}
	const suggested = flt(hint.suggested_total);
	$wrap.html(`
		<div class="alert alert-warning" style="margin:8px 0 0;">
			<p style="margin:0 0 8px;">
				${__('Invoice Qty ({0}) exceeds available qty ({1}) by {2}.',
					[hint.invoice_qty, hint.balance, hint.overage])}
			</p>
			<p style="margin:0 0 8px;">
				${__('Suggested BOQ Total Qty to cover this invoice: {0}', [suggested])}
			</p>
			<button type="button" class="btn btn-xs btn-primary cm-apply-suggested-boq-qty">
				${__('Use suggested BOQ qty')}
			</button>
		</div>
	`);
	$wrap.find('.cm-apply-suggested-boq-qty').on('click', () => {
		d.set_value('boq_total_qty', suggested).then(() => _refresh_boq_service_dialog_balance(d));
	});
}

function _add_boq_service_from_dialog(frm, d, values) {
	const details = d._boq_service_details;
	if (!details) {
		frappe.msgprint(__('Select a BOQ service first.'));
		return;
	}
	const invoice_qty = flt(values.qty);
	const rate = flt(values.rate);
	const boq_total_qty = flt(values.boq_total_qty);
	const credit_mode = !!d._credit_mode;
	if (frm.doc.custom_payment_certificate || frm.doc.custom_proforma_invoice) {
		if (credit_mode || invoice_qty < 0) {
			frappe.msgprint(__('Negative BOQ qty is not allowed on invoices linked to a Payment Certificate or Proforma.'));
			return;
		}
	}
	if (invoice_qty === 0) {
		frappe.msgprint(__('Invoice quantity cannot be zero.'));
		return;
	}
	if (credit_mode && invoice_qty >= 0) {
		frappe.msgprint(__('Credit requires a negative invoice quantity.'));
		return;
	}
	if (invoice_qty < 0 && !_boq_dialog_allows_negative_qty(d, frm)) {
		frappe.msgprint(__('Enable Allow Negative BOQ Invoice Qty in BOQ Settings or use a Sales Return.'));
		return;
	}
	if (invoice_qty < 0) {
		const max_credit = flt(details.creditable_qty || details.billed_qty);
		if (Math.abs(invoice_qty) > max_credit + 1e-6) {
			frappe.msgprint(__('Credit qty cannot exceed billed qty ({0}).', [max_credit]));
			return;
		}
	}

	const baseline = d._boq_service_baseline || {};
	const qty_changed = Math.abs(boq_total_qty - flt(baseline.total_qty)) > 0.000001;
	const rate_changed = Math.abs(rate - flt(baseline.rate)) > 0.000001;
	const needs_boq_update = (qty_changed || rate_changed) && !details.boq_locked;
	const direct_boq = !!d._direct_boq;

	const append_row = (final_details) => {
		const billed = flt(final_details.billed_qty);
		const total = needs_boq_update ? boq_total_qty : flt(final_details.total_qty);
		const balance = Math.max(0, total - billed);
		if (invoice_qty > 0 && invoice_qty > balance && !cint(final_details.allow_overbilling)) {
			frappe.msgprint(
				__('Invoice quantity cannot exceed the available BOQ quantity ({0}). Increase BOQ Total Qty or use the suggested value.',
					[balance])
			);
			_refresh_boq_service_dialog_balance(d);
			return;
		}

		const link_so = !direct_boq;
		const row = frm.add_child('items');
		frappe.model.set_value(row.doctype, row.name, 'item_code', final_details.item_code).then(() => {
			const row_values = {
				item_name: final_details.description,
				description: final_details.description,
				qty: invoice_qty,
				rate: rate,
				price_list_rate: rate,
				amount: invoice_qty * rate,
				uom: final_details.uom,
				project: frm.doc.project,
				boq_item: final_details.boq_item,
				bill_no: final_details.bill_no,
				sales_order: link_so ? (final_details.sales_order || null) : null,
				so_detail: link_so ? (final_details.so_detail || null) : null,
			};
			if (direct_boq && frappe.meta.has_field('Sales Invoice Item', 'custom_direct_boq_billing')) {
				row_values.custom_direct_boq_billing = 1;
			}
			frappe.model.set_value(row.doctype, row.name, row_values).then(() => {
				// Item Price fetch from item_code can lag; lock the BOQ service rate again.
				frappe.model.set_value(row.doctype, row.name, {
					rate: rate,
					price_list_rate: rate,
					amount: invoice_qty * rate,
				});
				frm.refresh_field('items');
				_si_deduction_debounce(frm);
			});
		});
		d.hide();
	};

	const run_append = () => {
		if (!needs_boq_update) {
			append_row(details);
			return;
		}

		const update_args = { boq_item: details.boq_item };
		if (qty_changed) {
			update_args.total_qty = boq_total_qty;
		}
		if (rate_changed) {
			update_args.rate = rate;
		}

		frappe.call({
			method: 'construction_management.api.boq_tree.update_boq_item_base',
			args: update_args,
			freeze: true,
			freeze_message: __('Updating BOQ Item'),
		}).then(() => _load_boq_service_details(frm, d, details.boq_item)).then((updated) => {
			if (!updated) {
				frappe.msgprint(__('Could not refresh BOQ service details after update.'));
				return;
			}
			append_row(updated);
		});
	};

	if (direct_boq && details.has_open_sales_order) {
		const orders = (details.open_sales_orders || []).join(', ');
		frappe.confirm(
			__('Add this BOQ line without linking Sales Order(s) {0}?', [orders]),
			run_append
		);
		return;
	}
	run_append();
}

/**
 * Renders a summary card of all Unearned Revenue reversal JVs linked to this Sales Invoice
 * in the form's Connections dashboard section.
 */
function cm_render_si_jv_summary(frm) {
	frappe.db.get_list('Journal Entry', {
		filters: { custom_sales_invoice: frm.doc.name, docstatus: 1 },
		fields: ['name', 'posting_date', 'total_debit', 'custom_sales_order', 'user_remark'],
		order_by: 'posting_date asc',
		limit: 50
	}).then(jvs => {
		if (!jvs || jvs.length === 0) return;

		const total_reversed = jvs.reduce((s, j) => s + flt(j.total_debit), 0);
		const currency = frm.doc.currency || frappe.boot.sysdefaults.currency;
		const fmt = (v) => format_currency(v, currency, 2);

		let rows_html = jvs.map(jv => {
			const so_link = jv.custom_sales_order
				? `<a href="${frappe.utils.get_form_link('Sales Order', jv.custom_sales_order)}">${jv.custom_sales_order}</a>`
				: '—';
			const link = frappe.utils.get_form_link('Journal Entry', jv.name);
			return `
				<tr>
					<td style="padding:5px 8px;"><a href="${link}">${jv.name}</a></td>
					<td style="padding:5px 8px;">${frappe.datetime.str_to_user(jv.posting_date)}</td>
					<td style="padding:5px 8px;text-align:right;">${fmt(jv.total_debit)}</td>
					<td style="padding:5px 8px;">${so_link}</td>
				</tr>`;
		}).join('');

		const html = `
			<div class="cm-jv-summary" style="margin-bottom:12px;border:1px solid #e0e0e0;border-radius:6px;overflow:hidden;font-size:12px;">
				<div style="background:#f0fff4;padding:8px 12px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid #e0e0e0;">
					<strong>📗 Unearned Revenue Recognized</strong>
					<span style="color:#555;">
						${jvs.length} Reversal JV(s) &nbsp;|&nbsp;
						Total Recognized: <b>${fmt(total_reversed)}</b>
					</span>
				</div>
				<table style="width:100%;border-collapse:collapse;">
					<thead style="background:#fafafa;border-bottom:1px solid #eee;">
						<tr>
							<th style="padding:5px 8px;text-align:left;font-weight:500;">Journal Entry</th>
							<th style="padding:5px 8px;text-align:left;font-weight:500;">Date</th>
							<th style="padding:5px 8px;text-align:right;font-weight:500;">Amount Recognized</th>
							<th style="padding:5px 8px;text-align:left;font-weight:500;">Sales Order</th>
						</tr>
					</thead>
					<tbody>${rows_html}</tbody>
				</table>
			</div>`;

		// Remove old widget and inject at top of Connections section body
		const $conn = frm.dashboard.links_area.body;
		$conn.find('.cm-jv-summary').remove();
		$conn.prepend(html);
		frm.dashboard.links_area.show();
		frm.dashboard.show();
	});
}


frappe.ui.form.on('Sales Invoice Item', {
	items_add: function (frm, cdt, cdn) {
		_si_deduction_debounce(frm);
		construction_management.deduction_summary.render(frm);
	},

	items_remove: function (frm, cdt, cdn) {
		_si_deduction_debounce(frm);
		construction_management.deduction_summary.render(frm);
	},

	qty: function (frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (_is_deduction_item(row)) return;
		_si_deduction_debounce(frm);
	},

	rate: function (frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (_is_deduction_item(row)) return;
		_si_deduction_debounce(frm);
	},

	amount: function (frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (_is_deduction_item(row)) {
			construction_management.deduction_summary.render(frm);
			return;
		}
		_si_deduction_debounce(frm);
	},

	item_code: function (frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row && row.custom_include_in_deductions) _si_deduction_debounce(frm);
	},

	custom_include_in_deductions: function (frm, cdt, cdn) {
		_si_deduction_debounce(frm);
	}
});

const _DEDUCTION_ITEMS = ['RETENTION-DEDUCTION', 'ADVANCE-DEDUCTION', 'PURCHASE-ADVANCE'];

function _is_deduction_item(row) {
	return row && _DEDUCTION_ITEMS.includes(row.item_code);
}

// Debounce to avoid rapid-fire API calls when editing multiple fields
let _si_deduction_timer = null;
function _si_deduction_debounce(frm) {
	if (_si_deduction_timer) clearTimeout(_si_deduction_timer);
	_si_deduction_timer = setTimeout(() => {
		recalculate_deductions(frm);
	}, 800);
}

function recalculate_si_deductions(frm) {
	if (!frm.doc.project) {
		frappe.msgprint(__('Please select a Project first'));
		return;
	}
	if (frm.is_new()) {
		frappe.msgprint(__('Save the Sales Invoice first, then pull retention and advance.'));
		return;
	}
	if (frm.doc.docstatus !== 0) {
		frappe.msgprint(__('Only draft Sales Invoices can recalculate deductions.'));
		return;
	}

	frappe.call({
		method: 'construction_management.api.boq_invoice.recalculate_sales_invoice_boq_deductions',
		args: { sales_invoice: frm.doc.name },
		freeze: true,
		freeze_message: __('Updating deduction lines...'),
		callback(r) {
			if (r.exc) {
				return;
			}
			const msg = r.message || {};
			frappe.show_alert({
				message: __(
					'Retention {0} / Advance {1} updated',
					[
						format_currency(flt(msg.suggested_retention)),
						format_currency(flt(msg.suggested_advance)),
					]
				),
				indicator: 'green',
			});
			frm.reload_doc();
		},
	});
}

function pull_retention(frm) {
	recalculate_si_deductions(frm);
}

function pull_advance_deduction(frm) {
	recalculate_si_deductions(frm);
}

function fill_advance_release_from_project(frm) {
	if (frm.doc.docstatus !== 0 || !frm.doc.project) {
		return;
	}
	if (frm.is_new()) {
		frappe.show_alert({
			message: __('Save the invoice to load leftover advance lines'),
			indicator: 'blue',
		});
		return;
	}
	frappe.call({
		method: 'construction_management.api.advance_release.fill_advance_release_items',
		args: { sales_invoice: frm.doc.name },
		freeze: true,
		callback: (r) => {
			if (r.message && r.message.status === 'ok') {
				frm.reload_doc();
			}
		},
	});
}

function calculate_advance_amount(frm) {
	if (!frm.doc.project || !frm.doc.custom_advanced_percentage || !frm.doc.custom_is_advanced) return;

	frappe.db.get_value('Project BOQ', { project: frm.doc.project }, 'total_estimated_boq_value')
		.then(r => {
			const total_boq_value = r.message ? r.message.total_estimated_boq_value : 0;
			if (!total_boq_value) {
				frappe.show_alert({ message: __('Total BOQ Value not found for project {0}', [frm.doc.project]), indicator: 'orange' });
				return;
			}

			const percentage = frm.doc.custom_advanced_percentage || 0;
			const amount = flt(total_boq_value * percentage / 100, precision('rate', 'items'));

			if (amount > 0) {
				frappe.db.get_value('BOQ Settings', { company: frm.doc.company }, 'default_advance_item')
					.then(res => {
						const advance_item = res.message ? res.message.default_advance_item : null;
						if (advance_item) {
							// Check if item already exists
							let row = (frm.doc.items || []).find(i => i.item_code === advance_item);
							if (!row) {
								frm.clear_table('items');
								row = frm.add_child('items');
							}

							frappe.model.set_value(row.doctype, row.name, 'item_code', advance_item)
								.then(() => {
									frappe.model.set_value(row.doctype, row.name, {
										'qty': 1,
										'rate': amount,
										'amount': amount
									});
									frm.refresh_field('items');
								});
						} else {
							frappe.msgprint(__('Please set "Default Advance Item" in BOQ Settings for company {0}', [frm.doc.company]));
						}
					});
			}
		});
}

function recalculate_deductions(frm) {
	// Only recalculate if we have a project and the document is in draft
	// Skip if this is an advance invoice or from payment certificate/proforma
	if (!frm.doc.project || frm.doc.docstatus !== 0 ||
		frm.doc.custom_is_advanced || frm.doc.custom_is_advance_release || frm.doc.custom_payment_certificate ||
		frm.doc.custom_proforma_invoice || frm.doc.custom_is_proforma) {
		return;
	}

	if (cint(frm.doc.custom_skip_advance_deduction)) {
		strip_advance_rows_on_form(frm);
	}
	if (cint(frm.doc.custom_skip_retention_deduction)) {
		strip_retention_rows_on_form(frm);
	}

	// Check if any deduction items exist (per-item deductions)
	const has_deductions = (frm.doc.items || []).some(
		i => _DEDUCTION_ITEMS.includes(i.item_code)
	);
	const has_additional_service = (frm.doc.items || []).some(
		i => i.custom_include_in_deductions && !i.boq_item && !_DEDUCTION_ITEMS.includes(i.item_code)
	);
	if (!has_deductions && !has_additional_service) return;

	// Prevent re-entrant calls
	if (frm._recalculating_deductions) return;
	frm._recalculating_deductions = true;

	const headerDiscount = flt(frm.doc.base_discount_amount) || flt(frm.doc.discount_amount);

	// Get retention/advance percentages from server
	frappe.call({
		method: 'construction_management.api.boq_invoice.get_deduction_details',
		args: {
			project: frm.doc.project,
			items: frm.doc.items,
			invoice_name: frm.doc.name,
			after_discount: cint(frm.doc.custom_retention_after_discount),
			advance_after_discount: cint(frm.doc.custom_advance_after_discount),
			discount_amount: headerDiscount,
		},
		callback: function (r) {
			if (!r.message || !r.message.enable_progressive_boq) {
				return;
			}

			const skip_doc_retention = cint(frm.doc.custom_skip_retention_deduction);
			const retention_pct = skip_doc_retention ? 0 : flt(r.message.retention_percentage);
			const skip_doc_advance = cint(frm.doc.custom_skip_advance_deduction);
			const advance_pct = skip_doc_advance ? 0 : flt(r.message.advance_percentage);
			const skipAdvanceSet = new Set(r.message.skip_advance_boq_items || []);
			const hasPerItemDeductions = (frm.doc.items || []).some(
				i => _DEDUCTION_ITEMS.includes(i.item_code) && i.boq_item
			);
			const afterDiscount = cint(frm.doc.custom_retention_after_discount);
			const advanceAfterDiscount = cint(frm.doc.custom_advance_after_discount);
			const discountAmount = headerDiscount;

			// Build a map of boq_item -> BOQ item amount (non-deduction items)
			const boq_amounts = {};
			const creditBoqKeys = new Set();
			(frm.doc.items || []).forEach(item => {
				if (item.boq_item && !_DEDUCTION_ITEMS.includes(item.item_code)) {
					boq_amounts[item.boq_item] = flt(item.amount);
					if (flt(item.qty) < 0) {
						creditBoqKeys.add(item.boq_item);
					}
				}
			});
			const retentionByBoq = afterDiscount && retention_pct > 0
				? allocate_retention_after_discount_client(boq_amounts, retention_pct, discountAmount)
				: {};
			const advanceEligibleAmounts = {};
			Object.keys(boq_amounts).forEach((key) => {
				if (!skipAdvanceSet.has(key) && !creditBoqKeys.has(key)) {
					advanceEligibleAmounts[key] = boq_amounts[key];
				}
			});
			const advanceByBoq = advanceAfterDiscount && advance_pct > 0
				? allocate_retention_after_discount_client(advanceEligibleAmounts, advance_pct, discountAmount)
				: {};

			// Recalculate each per-item deduction row
			let changed = false;
			(frm.doc.items || []).forEach(item => {
				if (!item.boq_item) return;

				const parent_amount = boq_amounts[item.boq_item] || 0;

				if (item.item_code === 'RETENTION-DEDUCTION' && retention_pct > 0) {
					const new_retention = afterDiscount
						? flt(retentionByBoq[item.boq_item] || 0, precision('rate', item))
						: flt(parent_amount * retention_pct / 100, precision('rate', item));
					if (flt(item.rate) !== -new_retention) {
						frappe.model.set_value(item.doctype, item.name, {
							'rate': -new_retention,
							'amount': -new_retention,
							'description': `Retention deduction (${retention_pct}%)`
						});
						changed = true;
					}
				}

				if (item.item_code === 'ADVANCE-DEDUCTION' && advance_pct > 0) {
					if (creditBoqKeys.has(item.boq_item) && !cint(item.custom_service_deduction)) {
						return;
					}
					if (skipAdvanceSet.has(item.boq_item)) {
						if (flt(item.amount) !== 0) {
							frappe.model.set_value(item.doctype, item.name, {
								'rate': 0,
								'amount': 0,
								'qty': 0,
								'description': __('Advance deduction skipped for this BOQ item')
							});
							changed = true;
						}
						return;
					}
					const new_advance = advanceAfterDiscount
						? flt(advanceByBoq[item.boq_item] || 0, precision('rate', item))
						: flt(parent_amount * advance_pct / 100, precision('rate', item));
					if (flt(item.rate) !== -new_advance) {
						frappe.model.set_value(item.doctype, item.name, {
							'rate': -new_advance,
							'amount': -new_advance,
							'description': `Advance deduction (${advance_pct}%)`
						});
						changed = true;
					}
				}
			});

			const advanceRowsToStrip = (frm.doc.items || []).filter(
				(item) => item.item_code === 'ADVANCE-DEDUCTION'
					&& item.boq_item
					&& creditBoqKeys.has(item.boq_item)
					&& !cint(item.custom_service_deduction)
			);
			if (advanceRowsToStrip.length) {
				advanceRowsToStrip.forEach((row) => frappe.model.clear_doc(row.doctype, row.name));
				frm.doc.items = (frm.doc.items || []).filter((row) => !advanceRowsToStrip.includes(row));
				changed = true;
			}

			// Cap per-BOQ advance rows to available advance pool (same as Sales Order).
			const advanceRows = skip_doc_advance ? [] : (frm.doc.items || []).filter(
				(item) => item.item_code === 'ADVANCE-DEDUCTION'
					&& item.boq_item
					&& !cint(item.custom_service_deduction)
					&& !skipAdvanceSet.has(item.boq_item)
					&& !creditBoqKeys.has(item.boq_item)
			);
			const availableAdvance = skip_doc_advance ? 0 : flt(r.message.available_advance);
			const desiredAdvances = advanceRows.map((item) => Math.abs(flt(item.amount)));
			const totalDesired = desiredAdvances.reduce((sum, value) => sum + value, 0);
			if (advanceRows.length && totalDesired > 0) {
				const target = Math.min(availableAdvance, totalDesired);
				const scale = target / totalDesired;
				let running = 0;
				advanceRows.forEach((item, idx) => {
					let amount;
					if (idx === advanceRows.length - 1) {
						amount = flt(target - running, precision('rate', item));
					} else {
						amount = flt(desiredAdvances[idx] * scale, precision('rate', item));
						running += amount;
					}
					if (flt(item.rate) !== -amount) {
						frappe.model.set_value(item.doctype, item.name, {
							rate: -amount,
							amount: -amount,
							qty: 1,
						});
						changed = true;
					}
				});
			}

			if (changed) {
				frm.refresh_field('items');
			}
			if (hasPerItemDeductions) {
				sync_additional_service_deductions(frm, r.message);
			} else if (has_additional_service) {
				sync_global_deductions(frm, r.message);
			}
			frm.refresh_field('items');
			construction_management.deduction_summary.render(frm);
		},
		always: function () {
			frm._recalculating_deductions = false;
		}
	});
}

function allocate_discount_shares_client(amounts, discount) {
	discount = flt(discount);
	const keys = Object.keys(amounts || {}).filter((key) => flt(amounts[key]) > 0);
	const total = keys.reduce((sum, key) => sum + flt(amounts[key]), 0);
	const shares = {};
	if (discount <= 0 || total <= 0) {
		Object.keys(amounts || {}).forEach((key) => {
			shares[key] = 0;
		});
		return shares;
	}
	let allocated = 0;
	keys.forEach((key, idx) => {
		let share;
		if (idx === keys.length - 1) {
			share = flt(discount - allocated, 2);
		} else {
			share = flt((discount * flt(amounts[key])) / total, 2);
			allocated += share;
		}
		shares[key] = Math.max(0, share);
	});
	Object.keys(amounts || {}).forEach((key) => {
		if (shares[key] === undefined) {
			shares[key] = 0;
		}
	});
	return shares;
}

function allocate_retention_after_discount_client(amounts, retentionPct, discount) {
	const totalWork = Object.keys(amounts || {}).reduce((sum, key) => sum + Math.max(0, flt(amounts[key])), 0);
	const totalRetention = flt(Math.max(0, totalWork - flt(discount)) * flt(retentionPct) / 100, 2);
	return allocate_discount_shares_client(amounts, totalRetention);
}

function sync_additional_service_deductions(frm, details) {
	let serviceTotal = (frm.doc.items || []).reduce((total, item) => {
		if (item.custom_include_in_deductions && !item.boq_item &&
			!item.custom_service_deduction && !_DEDUCTION_ITEMS.includes(item.item_code)) {
			return total + flt(item.amount);
		}
		return total;
	}, 0);
	let advanceServiceBase = serviceTotal;
	if (
		serviceTotal > 0
		&& (
			cint(frm.doc.custom_retention_after_discount)
			|| cint(frm.doc.custom_advance_after_discount)
		)
	) {
		const workAmounts = { __services__: serviceTotal };
		(frm.doc.items || []).forEach((item) => {
			if (item.boq_item && !_DEDUCTION_ITEMS.includes(item.item_code) && !cint(item.custom_service_deduction)) {
				workAmounts[item.boq_item] = flt(workAmounts[item.boq_item]) + flt(item.amount);
			}
		});
		const shares = allocate_discount_shares_client(
			workAmounts,
			flt(frm.doc.base_discount_amount) || flt(frm.doc.discount_amount)
		);
		const serviceShare = flt(shares.__services__ || 0);
		if (cint(frm.doc.custom_retention_after_discount)) {
			serviceTotal = Math.max(0, serviceTotal - serviceShare);
		}
		if (cint(frm.doc.custom_advance_after_discount)) {
			advanceServiceBase = Math.max(0, advanceServiceBase - serviceShare);
		}
	}
	const retention = cint(frm.doc.custom_skip_retention_deduction)
		? 0
		: Math.max(0, flt(serviceTotal) * flt(details.retention_percentage) / 100);
	const boqAdvance = (frm.doc.items || []).reduce((total, item) =>
		total + (item.item_code === 'ADVANCE-DEDUCTION' && item.boq_item && !item.custom_service_deduction
			? Math.abs(flt(item.amount)) : 0), 0);
	let advance = 0;
	if (!cint(frm.doc.custom_skip_advance_deduction)) {
		const remainingPool = Math.max(0, flt(details.suggested_advance) - boqAdvance);
		if (cint(frm.doc.custom_advance_after_discount)) {
			const desired = Math.max(0, flt(advanceServiceBase) * flt(details.advance_percentage) / 100);
			advance = Math.min(desired, remainingPool);
		} else {
			advance = remainingPool;
		}
	}
	sync_deduction_row(frm, 'RETENTION-DEDUCTION', retention,
		__('Retention deduction ({0}%) for additional services', [details.retention_percentage]), true);
	sync_deduction_row(frm, 'ADVANCE-DEDUCTION', advance,
		__('Advance deduction for additional services'), true);
}

function sync_global_deductions(frm, details) {
	sync_deduction_row(
		frm,
		'RETENTION-DEDUCTION',
		cint(frm.doc.custom_skip_retention_deduction) ? 0 : flt(details.suggested_retention),
		__('Retention deduction ({0}%)', [details.retention_percentage]),
		false
	);
	sync_deduction_row(
		frm,
		'ADVANCE-DEDUCTION',
		cint(frm.doc.custom_skip_advance_deduction) ? 0 : flt(details.suggested_advance),
		__('Deduction from advance payment'),
		false
	);
}

function sync_deduction_row(frm, itemCode, amount, description, isServiceDeduction) {
	let rows = (frm.doc.items || []).filter(item => item.item_code === itemCode &&
		Boolean(item.custom_service_deduction) === Boolean(isServiceDeduction));
	if (amount <= 0) {
		rows.forEach(row => frappe.model.clear_doc(row.doctype, row.name));
		frm.doc.items = (frm.doc.items || []).filter(row => !rows.includes(row));
		return;
	}
	let row = rows[0];
	if (!row) row = frm.add_child('items');
	frappe.model.set_value(row.doctype, row.name, {
		item_code: itemCode,
		qty: 1,
		rate: -amount,
		amount: -amount,
		description,
		project: frm.doc.project,
		custom_service_deduction: isServiceDeduction ? 1 : 0,
	});
	rows.slice(1).forEach(extra => frappe.model.clear_doc(extra.doctype, extra.name));
	if (rows.length > 1) frm.doc.items = (frm.doc.items || []).filter(row => !rows.slice(1).includes(row));
}

function render_source_sales_orders(frm) {
	const raw = (frm.doc.custom_source_sales_orders || '').trim();
	if (!raw || !frm.fields_dict.custom_source_sales_orders) {
		return;
	}
	const orders = raw.split(',').map((name) => name.trim()).filter(Boolean);
	if (!orders.length) {
		return;
	}
	const links = orders
		.map((name) => {
			const route = frappe.utils.get_form_link('Sales Order', name);
			return `<a href="${route}">${frappe.utils.escape_html(name)}</a>`;
		})
		.join(', ');
	frm.set_df_property(
		'custom_source_sales_orders',
		'description',
		__('Combined sources (linked on item rows for Connections): {0}', [links]),
	);
}
