/**
 * Journal Entry client script extensions for Construction Management
 * 
 * BOQ dimension fields (bill_no, boq_item) are on the child table (accounts).
 */

frappe.ui.form.on('Journal Entry', {
	onload: function (frm) {
		// Setup cascading dimension filters for child table (accounts, not items)
		if (typeof construction_management !== 'undefined' && construction_management.dimension_utils) {
			construction_management.dimension_utils.setup_accounting_dimension_filters(frm);
			construction_management.dimension_utils.setup_child_table_dimension_filters(frm, 'accounts');
		}
	},

	refresh: function (frm) {
		// Re-setup on refresh to ensure filters are applied after form loads
		if (typeof construction_management !== 'undefined' && construction_management.dimension_utils) {
			construction_management.dimension_utils.setup_accounting_dimension_filters(frm);
			construction_management.dimension_utils.setup_child_table_dimension_filters(frm, 'accounts');
		}
		unlock_reversal_reference_fields(frm);
	}
});

// ERPNext locks every field of a draft Reverse Journal Entry except the posting date and remark
// (erpnext.journal_entry.lock_reversal_entry). Accounts still need to enter the bank reference
// of the reversal, so Reference Number and Reference Date stay editable. This script loads after
// ERPNext's, so its refresh runs after the lock.
function unlock_reversal_reference_fields(frm) {
	if (!frm.doc.reversal_of || frm.doc.docstatus !== 0) return;
	['cheque_no', 'cheque_date'].forEach((fieldname) => {
		if (frm.fields_dict[fieldname]) frm.set_df_property(fieldname, 'read_only', 0);
	});
}
