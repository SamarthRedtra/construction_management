<script setup>
import { computed, onMounted, ref } from "vue"
import { useRouter } from "vue-router"
import { call, request } from "@/api"
import { toast, toastError } from "@/toast"
import { DOCTYPES, VAT_LABELS, canPrintOrder, docStatusLabel, formatCurrency, formatDate, formatNumber, isOverdue, session } from "@/utils"
import ActivityPanel from "@/components/ActivityPanel.vue"
import ConnectionsPanel from "@/components/ConnectionsPanel.vue"
import EmailDialog from "@/components/EmailDialog.vue"
import Modal from "@/components/Modal.vue"
import PaymentDialog from "@/components/PaymentDialog.vue"
import PoPdcDialog from "@/components/PoPdcDialog.vue"
import PrintDialog from "@/components/PrintDialog.vue"
import UpdateItemsDialog from "@/components/UpdateItemsDialog.vue"
import PageHeader from "@/components/PageHeader.vue"
import StatusPill from "@/components/StatusPill.vue"
import { useTransferStock } from "@/transferStock"

const props = defineProps({ kind: { type: String, required: true }, docname: { type: String, required: true } })
const router = useRouter()
const config = computed(() => DOCTYPES[props.kind])
const ctx = computed(() => session.context)
const doc = ref(null)
const { balances: transferBalances, loading: transferStockLoading, error: transferStockError,
	requested: transferRequested, refresh: refreshTransferStock, state: transferStockState, shortage: transferShortage } = useTransferStock(
	computed(() => props.kind === "transfers" ? doc.value?.from_warehouse || doc.value?.items?.[0]?.s_warehouse : ""),
	computed(() => props.kind === "transfers" && doc.value?.docstatus === 0 ? doc.value.items || [] : []),
)
const error = ref("")
const busy = ref(false)
const emailOpen = ref(false)
const printOpen = ref(false)
const updateOpen = ref(false)
const confirmOpen = ref(false)
const paymentOpen = ref(false)
const writeOffOpen = ref(false)
const poPdcOpen = ref(false)
const activity = ref(null)
const connections = ref(null)

const status = computed(() => (!doc.value ? "" : props.kind === "invoices" && isOverdue(doc.value) ? "Overdue" : docStatusLabel(doc.value)))
const isDraft = computed(() => doc.value?.docstatus === 0)
// POs raised outside the workspace (no catalog/BOQ control) are read-only here and handled in Desk
// invoices have no controlled flag: everything about them is handled here
const isControlled = computed(() => props.kind === "invoices" || Boolean(doc.value?.controlled_procurement) || (props.kind === "receipts" && Boolean(doc.value?.custom_purchase_order)))
const deskUrl = computed(() => `/app/${config.value.doctype.toLowerCase().replace(/ /g, "-")}/${encodeURIComponent(props.docname)}`)
const poPriceGuidance = computed(() => (props.kind === "orders" ? doc.value?.po_price_submit_guidance : null) || null)
const submitBlockedByPrice = computed(() => Boolean(poPriceGuidance.value?.blocked && poPriceGuidance.value?.submit_action === "wait_approval"))
const canSubmit = computed(() => isDraft.value && !submitBlockedByPrice.value
	&& (props.kind !== "orders" || poPriceGuidance.value?.submit_action !== "add_reasons")
	&& (props.kind === "transfers" ? ctx.value.can_transfer : ctx.value.can_purchase))
const submitButtonLabel = computed(() => {
	if (busy.value) return "Submitting…"
	if (poPriceGuidance.value?.submit_action === "send_for_ceo") return "Submit for CEO approval"
	if (poPriceGuidance.value?.submit_action === "wait_approval") return "Awaiting CEO approval"
	return "Submit"
})
const manualLpo = computed(() => props.kind === "orders" && doc.value?.custom_lpo_type === "Manual")
const approvalStatus = computed(() => doc.value?.custom_lpo_approval_status || "Draft")
const canEditDraft = computed(() => props.kind === "orders" && isControlled.value && isDraft.value && ctx.value.can_purchase

	&& (doc.value?.custom_lpo_type !== "Manual" || !["Pending Accounts", "Pending CEO"].includes(doc.value?.custom_po_price_status))
	&& !["Pending Accounts", "Pending CEO"].includes(approvalStatus.value) && (approvalStatus.value !== "Needs Correction" || doc.value?.owner === ctx.value.user || ctx.value.can_override_lpo))
const canRequestApproval = computed(() => manualLpo.value && isDraft.value && ctx.value.can_purchase && ["Draft", "Needs Correction"].includes(approvalStatus.value)
	&& (approvalStatus.value !== "Needs Correction" || doc.value?.owner === ctx.value.user || ctx.value.can_override_lpo))
const canStageApprove = computed(() => manualLpo.value && isDraft.value && ((approvalStatus.value === "Pending Accounts" && ctx.value.can_approve_lpo_accounts) || (approvalStatus.value === "Pending CEO" && ctx.value.can_approve_lpo_ceo)))
const canEditStockDraft = computed(() => ["receipts", "transfers"].includes(props.kind) && isControlled.value && isDraft.value && (props.kind === "receipts" ? ctx.value.can_purchase : ctx.value.can_transfer))
const canManageDocument = computed(() => props.kind === "transfers" ? ctx.value.can_transfer : ctx.value.can_purchase)
const canDeleteDocument = computed(() => ["orders", "receipts", "transfers"].includes(props.kind) && isControlled.value && doc.value?.can_delete && canManageDocument.value && (isDraft.value || doc.value?.docstatus === 2))
const canCancelDocument = computed(() => isControlled.value && doc.value?.docstatus === 1 && doc.value?.can_cancel && canManageDocument.value)
const canAmendDocument = computed(() => isControlled.value && doc.value?.docstatus === 2 && doc.value?.can_amend && canManageDocument.value)
const canReceive = computed(() => props.kind === "orders" && ctx.value.can_purchase && doc.value?.docstatus === 1
	&& (doc.value?.custom_lpo_type === "Open" || doc.value?.custom_is_provisional_po || (doc.value.per_received || 0) < 100)
	&& !["Closed", "On Hold"].includes(doc.value.status))
const canUpdateItems = computed(() => props.kind === "orders" && doc.value?.docstatus === 1 && !["Pending Accounts", "Pending CEO"].includes(doc.value?.custom_po_price_status) && ctx.value.can_purchase && !["Closed", "Completed", "Delivered"].includes(doc.value.status))
const canInvoice = computed(() => ["orders", "receipts"].includes(props.kind) && doc.value?.docstatus === 1 && ctx.value.can_purchase
	&& (doc.value.per_billed || 0) < 100 && !doc.value.is_return && !["Closed", "On Hold"].includes(doc.value.status))
const canPay = computed(() => props.kind === "invoices" && doc.value?.docstatus === 1 && Number(doc.value.outstanding_amount) > 0 && ctx.value.can_purchase)
const canWriteOffSmallBalance = computed(() => props.kind === "invoices" && canPay.value && Boolean(doc.value?.small_balance_write_off?.eligible))
const writeOffAmount = computed(() => doc.value?.small_balance_write_off?.amount ?? doc.value?.outstanding_amount ?? 0)
const canCreatePoPdc = computed(() => props.kind === "orders" && doc.value?.docstatus === 1 && !["Closed", "On Hold"].includes(doc.value?.status) && ctx.value.can_purchase && ctx.value.can_create_pdc)
const canDuplicate = computed(() => props.kind === "orders" && ctx.value.can_purchase && doc.value?.docstatus !== undefined)
const canPrint = computed(() => props.kind !== "orders" || canPrintOrder(doc.value))
const canEmail = computed(() => props.kind !== "transfers" && doc.value?.docstatus !== 2 && doc.value?.can_email && ctx.value.can_purchase && canPrint.value)
const partyName = computed(() => doc.value?.supplier_name || doc.value?.supplier || "")

const lpoTypeLabel = computed(() => {
	if (props.kind !== "orders" || !doc.value) return ""
	return doc.value.custom_lpo_type || (doc.value.custom_is_provisional_po ? "Open" : "Standard")
})

const summary = computed(() => {
	const d = doc.value
	if (!d) return []
	const cards = []
	if (d.supplier) cards.push({ label: "Supplier", value: partyName.value })
	if (props.kind === "transfers") {
		cards.push({ label: "From warehouse", value: d.from_warehouse || "—", hint: d.source_project || "General warehouse" })
		cards.push({ label: "To warehouse", value: d.to_warehouse || "—", hint: d.target_project || "General warehouse" })
	} else cards.push({ label: "Project", value: d.project || "—", hint: [d.bill_no, d.boq_item].filter(Boolean).join(" · ") })
	if (props.kind === "orders") {
		const lpoType = d.custom_lpo_type || (d.custom_is_provisional_po ? "Open" : "Standard")
		cards.push({
			label: "LPO type",
			value: lpoType,
			strong: true,
			hint: d.custom_lpo_approval_status && d.custom_lpo_approval_status !== "Draft" ? d.custom_lpo_approval_status : "",
		})
		cards.push({ label: "Value", value: formatCurrency(d.grand_total, d.currency), strong: true, hint: d.schedule_date ? `Required by ${formatDate(d.schedule_date)}` : "" })
		cards.push({ label: "Received", value: `${Math.round(d.per_received || 0)}%`, strong: true, hint: `Billed ${Math.round(d.per_billed || 0)}%` })
	} else if (props.kind === "invoices") {
		cards.push({ label: "Invoice value", value: formatCurrency(d.grand_total, d.currency), strong: true, hint: d.custom_supplier_invoice_no ? `Supplier inv ${d.custom_supplier_invoice_no}` : "" })
		cards.push({ label: "Outstanding", value: formatCurrency(d.outstanding_amount, d.currency), strong: true, hint: d.due_date ? `Due ${formatDate(d.due_date)}` : "" })
	} else if (props.kind === "receipts") {
		cards.push({ label: "Received on", value: formatDate(d.posting_date), hint: d.custom_purchase_order ? `Against ${d.custom_purchase_order}` : "" })
		cards.push({ label: "Value received", value: formatCurrency(d.grand_total, d.currency), strong: true })
	} else {
		cards.push({ label: "Posting", value: `${formatDate(d.posting_date)} ${time(d.posting_time)}`.trim() })
		cards.push({ label: "Total value", value: formatCurrency(d.total_outgoing_value || d.value_difference), strong: true })
	}
	return cards
})

// item descriptions are Text Editor HTML; show them as plain text
function plainText(html) {
	const div = document.createElement("div")
	div.innerHTML = html || ""
	return (div.textContent || "").replace(/\s+/g, " ").trim()
}

function poEditLineTo(lineNo) {
	const name = doc.value?.name
	if (!name) return "/purchase-orders"
	return { path: `/purchase-orders/${encodeURIComponent(name)}/edit`, query: { line: String(lineNo) } }
}

function catalogItemTo(itemCode) {
	return { path: "/catalog", query: itemCode ? { q: itemCode } : {} }
}

function poPriceRequestTo() {
	const name = doc.value?.name
	if (!name) return "/catalog/prices"
	return { path: "/catalog/prices", query: { request: name } }
}

function time(value) {
	return value ? String(value).slice(0, 5) : ""
}

// key/value facts shown in the Details card; empty values are dropped
const details = computed(() => {
	const d = doc.value
	if (!d) return []
	const common = [["Company", d.company], ["Currency", d.currency && d.currency !== ctx.value.currency ? d.currency : ""], ["Created by", d.owner_name], ["Created on", formatDate(d.creation)]]
	let rows = []
	if (props.kind === "orders") {
		rows = [
			["LPO type", d.custom_lpo_type],
			["Approval", d.custom_lpo_approval_status], ["Amended from", d.amended_from],
			["Order date", formatDate(d.transaction_date)], ["Required by", formatDate(d.schedule_date)],
			["Deliver to", d.set_warehouse], ["Supplier quotation", d.items?.find((row) => row.supplier_quotation)?.supplier_quotation],
			["Material request", [...new Set((d.items || []).map((row) => row.material_request).filter(Boolean))].join(", ")],
			["Payment terms", d.payment_terms_template], ["Tax template", d.taxes_and_charges], ["Bill No / BOQ", [d.bill_no, d.boq_item].filter(Boolean).join(" · ")],
			["Supplier address", d.address_display ? d.address_display.replace(/<br\s*\/?>/g, ", ").replace(/,\s*$/, "") : ""],
		]
	} else if (props.kind === "invoices") {
		rows = [
			["Supplier invoice no", d.custom_supplier_invoice_no], ["Supplier invoice date", formatDate(d.bill_date)],
			["Posting date", formatDate(d.posting_date)], ["Due date", formatDate(d.due_date)],
			["Against", [...new Set((d.items || []).flatMap((row) => [row.purchase_order, row.purchase_receipt]).filter(Boolean))].join(", ")],
			["Payable account", d.credit_to], ["Tax template", d.taxes_and_charges], ["Bill No / BOQ", [d.bill_no, d.boq_item].filter(Boolean).join(" · ")],
			["Remarks", d.remarks && d.remarks !== "No Remarks" ? d.remarks : ""],
		]
	} else if (props.kind === "receipts") {
		rows = [
			["Amended from", d.amended_from],
			["Posting", `${formatDate(d.posting_date)} ${time(d.posting_time)}`.trim()], ["Warehouse", d.set_warehouse],
			["Supplier delivery note", d.supplier_delivery_note], ["Against PO", [...new Set((d.items || []).map((row) => row.purchase_order).filter(Boolean))].join(", ")],
			["Bill No / BOQ", [d.bill_no, d.boq_item].filter(Boolean).join(" · ")], ["Transporter", d.transporter_name], ["Vehicle", d.lr_no],
		]
	} else {
		rows = [
			["Amended from", d.amended_from],
			["Posting", `${formatDate(d.posting_date)} ${time(d.posting_time)}`.trim()], ["Entry type", d.stock_entry_type],
			["From warehouse", d.from_warehouse], ["To warehouse", d.to_warehouse],
			["Bill No / BOQ", [d.bill_no, d.boq_item].filter(Boolean).join(" · ")], ["Remarks", d.remarks],
		]
	}
	return [...rows, ...common].filter(([, value]) => value)
})

const hasTotals = computed(() => props.kind !== "transfers" && doc.value)

async function onPaid() {
	paymentOpen.value = false
	await load()
	if (canWriteOffSmallBalance.value) writeOffOpen.value = true
	activity.value?.load()
	connections.value?.load()
}

function openWriteOffFromPayment() {
	paymentOpen.value = false
	writeOffOpen.value = true
}

async function confirmWriteOff() {
	busy.value = true
	try {
		const result = await request(
			"construction_management.api.sales_invoice_write_off.create_small_balance_purchase_write_off",
			{ invoice: props.docname },
			"POST",
		)
		writeOffOpen.value = false
		toast(`Write-off Journal Entry ${result.journal_entry} created`)
		await load()
		activity.value?.load()
		connections.value?.load()
	} catch (requestError) {
		toastError(requestError)
	} finally {
		busy.value = false
	}
}

async function load() {
	try {
		doc.value = await call("get_controlled_document", { doctype: config.value.doctype, name: props.docname })
	} catch (requestError) {
		error.value = requestError.message
	}
}

async function submit() {
	confirmOpen.value = false
	busy.value = true
	try {
		if (props.kind === "transfers") await refreshTransferStock()
		const result = await call("submit_document", { doctype: config.value.doctype, name: props.docname })
		if (result?.docstatus === 0 && result?.price_approval_status === "Pending CEO") {
			toast(`${props.docname} sent to CEO for price approval. It submits automatically once approved.`)
		} else if (result?.docstatus === 0 && doc.value?.po_price_submit_guidance?.blocked) {
			toast(doc.value.po_price_submit_guidance.message || `${props.docname} could not be submitted yet.`)
		} else {
			toast(`${props.docname} submitted`)
		}
		await load()
		activity.value?.load()
		connections.value?.load()
	} catch (requestError) {
		toastError(requestError)
	} finally {
		busy.value = false
	}
}

async function orderAction(method, args = {}) {
	busy.value = true
	try {
		const result = await call(method, { name: props.docname, ...args })
		toast(`${props.docname}: ${method.replaceAll("_", " ")}`)
		if (method.startsWith("amend_")) {
			const editKinds = ["orders", "receipts", "transfers"]
			const suffix = editKinds.includes(props.kind) ? "/edit" : ""
			window.location.href = `/procurement${config.value.path}/${encodeURIComponent(result.name)}${suffix}`
			return
		}
		await load()
		activity.value?.load()
		connections.value?.load()
	} catch (requestError) {
		toastError(requestError)
	} finally {
		busy.value = false
	}
}

function rejectApproval() {
	const comment = window.prompt("Reason for rejecting this Manual LPO")
	if (comment?.trim()) orderAction("reject_lpo", { comment: comment.trim() })
}

async function deleteDocument() {
	const label = config.value.single
	const draftNote = props.kind === "orders" && isDraft.value
		? " Its price-proposal history will be retained for audit."
		: ""
	const prompt = isDraft.value
		? `Delete this draft ${label}?${draftNote}`
		: `Delete this cancelled ${label}? Only unlinked documents can be deleted.`
	if (!window.confirm(prompt)) return
	busy.value = true
	try {
		const method = { orders: "delete_purchase_order", receipts: "delete_purchase_receipt", transfers: "delete_material_transfer" }[props.kind]
		await call(method, { name: props.docname })
		toast(`${props.docname} deleted`)
		await router.replace(config.value.path)
	} catch (requestError) {
		toastError(requestError)
	} finally {
		busy.value = false
	}
}

function documentAction(action) {
	const methods = {
		orders: { cancel: "cancel_purchase_order", amend: "amend_purchase_order" },
		receipts: { cancel: "cancel_purchase_receipt", amend: "amend_purchase_receipt" },
		invoices: { cancel: "cancel_purchase_invoice", amend: "amend_purchase_invoice" },
		transfers: { cancel: "cancel_material_transfer", amend: "amend_material_transfer" },
	}
	if (action === "cancel" && !window.confirm(`Cancel this ${config.value.single}? ERPNext may block cancellation when linked documents exist.`)) return
	orderAction(methods[props.kind][action])
}

function onEmailSent() {
	emailOpen.value = false
	activity.value?.load()
}

onMounted(load)
</script>

<template>
	<div v-if="error" class="cp-card cp-error-card">
		<strong>Could not open {{ docname }}</strong>
		<p>{{ error }}</p>
		<RouterLink :to="config.path" class="cp-btn">Back to {{ config.title.toLowerCase() }}</RouterLink>
	</div>
	<template v-else-if="doc">
		<PageHeader :title="doc.name" :subtitle="[partyName, doc.project].filter(Boolean).join(' · ')" :breadcrumbs="[{ label: 'Procurement', to: '/dashboard' }, { label: config.title, to: config.path }, { label: doc.name }]">
			<template #actions>
				<StatusPill v-if="doc.custom_is_provisional_po" status="Open PO" title="Provisional / Open PO — receipts may exceed the ordered qty" />
				<StatusPill v-if="kind === 'orders' && lpoTypeLabel" :status="`${lpoTypeLabel} LPO`" :title="`LPO type: ${lpoTypeLabel}`" />
				<StatusPill :status="status" />
				<RouterLink v-if="canEditDraft" :to="`/purchase-orders/${encodeURIComponent(doc.name)}/edit`" class="cp-btn">Edit draft</RouterLink>
				<RouterLink v-if="canEditStockDraft" :to="`${config.path}/${encodeURIComponent(doc.name)}/edit`" class="cp-btn">Edit draft</RouterLink>
				<button v-if="canRequestApproval" class="cp-btn brand" :disabled="busy" @click="orderAction('request_lpo_approval')">Request approval</button>
				<button v-if="canStageApprove" class="cp-btn brand" :disabled="busy" @click="orderAction('approve_lpo')">Approve {{ approvalStatus === 'Pending Accounts' ? 'as Accounts' : 'as CEO' }}</button>
				<button v-if="canStageApprove" class="cp-btn" :disabled="busy" @click="rejectApproval">Reject</button>
				<button v-if="canDeleteDocument" class="cp-btn" :disabled="busy" @click="deleteDocument">{{ isDraft ? "Delete draft" : "Delete" }}</button>
				<button v-if="canCancelDocument" class="cp-btn" :disabled="busy" @click="documentAction('cancel')">Cancel</button>
				<button v-if="canAmendDocument" class="cp-btn" :disabled="busy" @click="documentAction('amend')">Amend</button>
				<RouterLink v-if="kind === 'receipts' && doc.docstatus === 1" :to="{ path: '/stock-ledger', query: { receipt: doc.name } }" class="cp-btn">View stock ledger</RouterLink>
				<RouterLink v-if="canDuplicate" :to="{ path: '/purchase-orders/new', query: { duplicate: doc.name } }" class="cp-btn">Duplicate</RouterLink>
				<button v-if="canPrint" class="cp-btn" @click="printOpen = true">
					<svg viewBox="0 0 24 24"><path d="M7 9V3h10v6M7 17H4v-7h16v7h-3M7 14h10v7H7z" /></svg>Print / PDF
				</button>
				<button v-if="canEmail" class="cp-btn" @click="emailOpen = true">
					<svg viewBox="0 0 24 24"><path d="M4 6h16v12H4zM4 7l8 6 8-6" /></svg>Email
				</button>
				<RouterLink v-if="canReceive" :to="{ path: '/receipts/new', query: { po: doc.name } }" class="cp-btn brand">+ Receive goods</RouterLink>
				<RouterLink v-if="canInvoice" :to="{ path: '/invoices/new', query: kind === 'orders' ? { po: doc.name } : { pr: doc.name } }" class="cp-btn">+ Create invoice</RouterLink>
				<button v-if="canUpdateItems" class="cp-btn" @click="updateOpen = true">Update items</button>
				<button v-if="canWriteOffSmallBalance" class="cp-btn" :disabled="busy" @click="writeOffOpen = true">Write off small balance</button>
				<button v-if="canPay" class="cp-btn brand" @click="paymentOpen = true">Record payment</button>
				<button v-if="canCreatePoPdc" class="cp-btn" @click="poPdcOpen = true">+ Post-dated cheque</button>
				<button v-if="(canSubmit || poPriceGuidance?.submit_action === 'send_for_ceo') && !manualLpo" class="cp-btn brand" :disabled="busy || submitBlockedByPrice" :title="poPriceGuidance?.message || ''" @click="confirmOpen = true">{{ submitButtonLabel }}</button>
				<a v-if="!isControlled" class="cp-btn" :href="deskUrl" target="_blank">Open in Desk ↗</a>
			</template>
		</PageHeader>

		<div v-if="!isControlled" class="cp-banner">Raised outside Controlled Procurement — view, print, email, comment, submit and receive here; edit the draft in Desk.</div>
		<div v-else-if="isDraft" class="cp-banner">{{ ['Pending Accounts', 'Pending CEO'].includes(doc.custom_po_price_status) && manualLpo ? `${doc.custom_po_price_status} Price Approval — this Manual LPO is locked until the buying rates are approved.` : manualLpo ? `Manual LPO — ${approvalStatus}. Accounts and CEO approval are required before submission.` : `Draft — not posted yet. Submit it to ${kind === 'orders' ? 'send the order to the supplier' : kind === 'invoices' ? 'book the payable' : 'post it to stock'}.` }}</div>
		<div v-if="kind === 'orders' && poPriceGuidance?.blocked && poPriceGuidance.title" class="cp-banner cp-warn" role="status">
			<strong>{{ poPriceGuidance.title }}</strong>
			<p style="margin: 8px 0 0">{{ poPriceGuidance.message }}</p>
			<p v-if="poPriceGuidance.last_approved_at" class="cp-muted" style="margin: 8px 0 0">Last CEO price approval: {{ poPriceGuidance.last_approved_by || '—' }} · {{ poPriceGuidance.last_approved_at }}</p>
			<table v-if="poPriceGuidance.pending_lines?.length" class="cp-table compact" style="margin-top: 12px">
				<thead><tr><th>Line</th><th>Item</th><th class="num">Rate</th><th>Why</th></tr></thead>
				<tbody>
					<tr v-for="row in poPriceGuidance.pending_lines" :key="`${row.line_no}-${row.item_code}`">
						<td>
							<RouterLink v-if="canEditDraft" :to="poEditLineTo(row.line_no)" class="cp-link">Line {{ row.line_no }}</RouterLink>
							<span v-else>{{ row.line_no }}</span>
						</td>
						<td>
							<RouterLink :to="catalogItemTo(row.item_code)" class="cp-strong cp-link">{{ row.item_code }}</RouterLink>
							<br /><span class="cp-muted">{{ row.description }}</span>
						</td>
						<td class="num">{{ formatNumber(row.rate) }}</td>
						<td>
							{{ row.detail }}
							<span v-if="row.needs_price_change_reason" class="cp-pill warning" style="margin-top: 4px">Reason required</span>
							<div v-if="canEditDraft && row.needs_price_change_reason" style="margin-top: 6px">
								<RouterLink :to="poEditLineTo(row.line_no)" class="cp-link sm">Add reason on line {{ row.line_no }}</RouterLink>
							</div>
						</td>
					</tr>
				</tbody>
			</table>
			<div class="cp-guidance-links" style="margin-top: 12px; display: flex; flex-wrap: wrap; gap: 12px 16px">
				<RouterLink v-if="canEditDraft" :to="`/purchase-orders/${encodeURIComponent(doc.name)}/edit`" class="cp-link">Edit draft</RouterLink>
				<RouterLink :to="poPriceRequestTo()" class="cp-link">Price request for this PO</RouterLink>
				<RouterLink to="/catalog/prices" class="cp-link">All price requests</RouterLink>
			</div>
		</div>
		<div v-else-if="kind === 'orders' && ['Pending Accounts', 'Pending CEO'].includes(doc.custom_po_price_status)" class="cp-banner">A Consumable or Service rate on this order is still waiting for CEO approval. Catalog item prices are saved when the order is saved. <span v-if="!manualLpo">You may edit the draft; saving replaces this proposal with the latest one.</span> <RouterLink to="/catalog/prices">View price requests</RouterLink></div>
		<div v-if="kind === 'orders' && doc.custom_po_price_history" class="cp-banner"><strong>Price decisions:</strong> <span v-for="(event, index) in JSON.parse(doc.custom_po_price_history || '[]')" :key="index">{{ event.action }} by {{ event.by }} on {{ event.at }}{{ event.comment ? ` — ${event.comment}` : '' }}<br /></span></div>
		<div v-if="kind === 'transfers' && isDraft && doc.items?.some((row) => transferStockState(row.item_code) === 'short')" class="cp-banner cp-stock-shortage" role="status">⚠ Requested transfer quantity exceeds current stock in {{ doc.from_warehouse }}. You can keep this draft, but check stock before submitting.</div>
		<div v-if="doc.previous_revision || doc.next_revision" class="cp-banner">
			Revision chain: <RouterLink v-if="doc.previous_revision" :to="`${config.path}/${encodeURIComponent(doc.previous_revision)}`">← {{ doc.previous_revision }}</RouterLink>
			<span v-if="doc.previous_revision && doc.next_revision"> · </span>
			<RouterLink v-if="doc.next_revision" :to="`${config.path}/${encodeURIComponent(doc.next_revision)}`">{{ doc.next_revision }} →</RouterLink>
		</div>
		<section v-if="manualLpo && doc.approval_history?.length" class="cp-card"><header class="cp-card-head"><h3>Approval history</h3></header><div class="cp-details"><div v-for="(entry, index) in doc.approval_history" :key="index"><dt>{{ entry.action }}</dt><dd>{{ entry.user }} · {{ entry.at }}<br v-if="entry.comment" />{{ entry.comment }}</dd></div></div></section>

		<div class="cp-stats">
			<div v-for="card in summary" :key="card.label" class="cp-stat static">
				<small>{{ card.label }}</small>
				<strong :class="{ plain: !card.strong }">{{ card.value }}</strong>
				<span v-if="card.hint">{{ card.hint }}</span>
			</div>
		</div>

		<section class="cp-card">
			<header class="cp-card-head"><h3>Details</h3></header>
			<dl class="cp-details">
				<div v-for="[label, value] in details" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></div>
			</dl>
		</section>

		<section class="cp-card">
			<header class="cp-card-head"><h3>{{ kind === "receipts" ? "Items received" : "Items" }}</h3><span v-if="kind === 'receipts' && doc.set_warehouse" class="cp-muted">Into {{ doc.set_warehouse }}</span></header>
			<table class="cp-table">
				<thead>
					<tr>
						<th>Description</th>
						<th>Allocation</th>
						<th v-if="kind === 'transfers'">From → To</th>
						<th v-if="kind !== 'transfers'">Warehouse</th>
						<th class="num">Qty</th>
						<th v-if="kind === 'transfers' && isDraft" class="num">Available now</th>
						<th>UOM</th>
						<th class="num">Rate</th>
						<th v-if="kind !== 'transfers'">VAT</th>
						<th class="num">Amount</th>
						<th v-if="kind === 'orders'" class="num">Received</th>
					</tr>
				</thead>
				<tbody>
					<tr v-for="row in doc.items" :key="row.name">
						<td>
							<strong>{{ row.item_name || row.item_code }}</strong>
							<small>{{ row.item_code }}<template v-if="row.controlled_item_type"> · {{ row.controlled_item_type }}</template></small>
							<span v-if="row.controlled_procurement_catalog" class="cp-pill info" style="margin-left: 6px">Controlled</span>
							<small v-if="plainText(row.description) && plainText(row.description) !== row.item_name" class="cp-note">{{ plainText(row.description) }}</small>
						</td>
						<td>{{ row.project || "—" }}<small>{{ [row.bill_no, row.boq_item].filter(Boolean).join(" · ") }}</small></td>
						<td v-if="kind === 'transfers'">{{ row.s_warehouse }} → {{ row.t_warehouse }}</td>
						<td v-if="kind !== 'transfers'">{{ row.warehouse || "—" }}</td>
						<td class="num">{{ formatNumber(row.qty) }}</td>
						<td v-if="kind === 'transfers' && isDraft" class="num">
							<span v-if="transferStockState(row.item_code) === 'enough'" class="cp-pill success">✓ {{ formatNumber(transferBalances[row.item_code]) }} available</span>
							<span v-else-if="transferStockState(row.item_code) === 'short'" class="cp-pill danger" role="status" :title="`${formatNumber(transferRequested[row.item_code])} requested across all lines`">! {{ formatNumber(transferBalances[row.item_code]) }} available · short {{ formatNumber(transferShortage(row.item_code)) }}</span>
							<span v-else class="cp-pill neutral">{{ transferStockLoading ? 'Checking…' : '—' }}</span>
						</td>
						<td>{{ row.uom }}</td>
						<td class="num">{{ formatCurrency(row.rate || row.basic_rate, doc.currency) }}</td>
						<td v-if="kind !== 'transfers'"><span class="cp-pill" :class="row.vat === 'standard' ? 'neutral' : 'info'">{{ doc.taxes_and_charges ? VAT_LABELS[row.vat] : "No tax" }}</span></td>
						<td class="num"><strong>{{ formatCurrency(row.amount, doc.currency) }}</strong></td>
						<td v-if="kind === 'orders'" class="num">{{ formatNumber(row.received_qty) }} / {{ formatNumber(row.qty) }}</td>
					</tr>
				</tbody>
				<tfoot v-if="kind === 'transfers' && isDraft && transferStockError"><tr><td colspan="8" class="cp-warn">Could not preview stock: {{ transferStockError }}</td></tr></tfoot>
				<tfoot v-if="kind !== 'transfers'">
					<tr>
						<td :colspan="7" class="num">Net total</td>
						<td class="num"><strong>{{ formatCurrency(doc.net_total || doc.total, doc.currency) }}</strong></td>
						<td v-if="kind === 'orders'" />
					</tr>
				</tfoot>
			</table>
		</section>

		<div v-if="hasTotals" class="cp-two-col">
			<section class="cp-card">
				<header class="cp-card-head"><h3>Taxes &amp; charges</h3></header>
				<table class="cp-table compact">
					<thead><tr><th>Description</th><th class="num">Rate</th><th class="num">Amount</th></tr></thead>
					<tbody>
						<tr v-for="tax in doc.taxes" :key="tax.name"><td>{{ tax.description || tax.account_head }}</td><td class="num">{{ tax.rate ? `${tax.rate}%` : "—" }}</td><td class="num">{{ formatCurrency(tax.tax_amount, doc.currency) }}</td></tr>
						<tr v-if="!doc.taxes?.length"><td colspan="3" class="cp-empty-row">No taxes applied.</td></tr>
					</tbody>
				</table>
			</section>
			<section class="cp-card">
				<header class="cp-card-head"><h3>Totals</h3></header>
				<dl class="cp-totals">
					<div><dt>Net total</dt><dd>{{ formatCurrency(doc.net_total || doc.total, doc.currency) }}</dd></div>
					<div v-if="doc.discount_amount"><dt>Discount</dt><dd>− {{ formatCurrency(doc.discount_amount, doc.currency) }}</dd></div>
					<div><dt>Taxes &amp; charges</dt><dd>{{ formatCurrency(doc.total_taxes_and_charges, doc.currency) }}</dd></div>
					<div class="grand"><dt>Grand total</dt><dd>{{ formatCurrency(doc.grand_total, doc.currency) }}</dd></div>
					<div v-if="doc.in_words" class="words"><dd>{{ doc.in_words }}</dd></div>
				</dl>
			</section>
		</div>

		<ConnectionsPanel ref="connections" :doctype="config.doctype" :docname="doc.name" />

		<div v-if="doc.attachments?.length">
			<section v-if="doc.attachments?.length" class="cp-card">
				<header class="cp-card-head"><h3>Attachments</h3></header>
				<ul class="cp-files">
					<li v-for="file in doc.attachments" :key="file.name"><a :href="file.file_url" target="_blank" class="cp-link">📎 {{ file.file_name }}</a><small>{{ formatDate(file.creation) }}</small></li>
				</ul>
			</section>
		</div>

		<section v-if="doc.terms" class="cp-card">
			<header class="cp-card-head"><h3>Terms &amp; conditions</h3></header>
			<!-- eslint-disable-next-line vue/no-v-html -- terms are Text Editor HTML stored on the document -->
			<div class="cp-rich cp-terms" v-html="doc.terms" />
		</section>

		<ActivityPanel ref="activity" :doctype="config.doctype" :docname="doc.name" />
		<Modal v-if="confirmOpen" :title="`Submit ${doc.name}?`" @close="confirmOpen = false">
			<p style="margin: 0">
				Submitting posts this {{ config.single.toLowerCase() }} to the {{ kind === "orders" ? "supplier and books" : "stock ledger" }}.
				It can't be edited afterwards, only cancelled{{ kind === "orders" ? " or changed with Update items" : "" }}.
			</p>
			<div class="cp-confirm-summary">
				<span>{{ partyName || doc.project || doc.company }}</span>
				<strong>{{ formatCurrency(doc.grand_total || doc.total_outgoing_value, doc.currency) }}</strong>
			</div>
			<template #footer>
				<button type="button" class="cp-btn" @click="confirmOpen = false">Cancel</button>
				<button type="button" class="cp-btn primary" :disabled="busy" @click="submit">Submit</button>
			</template>
		</Modal>
		<UpdateItemsDialog v-if="updateOpen" :doc="doc" @close="updateOpen = false" @updated="updateOpen = false; load(); activity?.load()" />
		<Modal v-if="writeOffOpen" title="Write off small balance?" @close="writeOffOpen = false">
			<p>
				Create and submit a Journal Entry to write off the remaining
				<strong>{{ formatCurrency(writeOffAmount, doc.currency) }}</strong> on {{ doc.name }}?
			</p>
			<template #footer>
				<button type="button" class="cp-btn" @click="writeOffOpen = false">Cancel</button>
				<button type="button" class="cp-btn brand" :disabled="busy" @click="confirmWriteOff">{{ busy ? "Creating…" : "Write off" }}</button>
			</template>
		</Modal>
		<PaymentDialog
			v-if="paymentOpen"
			:invoice="doc.name"
			@close="paymentOpen = false"
			@paid="onPaid"
			@write-off-instead="openWriteOffFromPayment"
		/>
		<PoPdcDialog v-if="poPdcOpen" :purchase-order="doc.name" @close="poPdcOpen = false" @created="poPdcOpen = false; connections?.load(); activity?.load()" />
		<PrintDialog v-if="printOpen" :doctype="config.doctype" :docname="doc.name" @close="printOpen = false" />
		<EmailDialog v-if="emailOpen" :doctype="config.doctype" :docname="doc.name" @close="emailOpen = false" @sent="onEmailSent" />
	</template>
	<div v-else class="cp-muted">Loading {{ docname }}…</div>
</template>
