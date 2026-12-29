<script setup>
import { formatCurrency, formatDate } from "@/utils"

defineProps({ rows: { type: Array, required: true }, number: { type: String, default: "" }, supplier: { type: String, default: "" } })
</script>

<template>
	<div class="cp-banner cp-stock-shortage cp-duplicate-invoice" role="alert">
		<strong>Supplier invoice no {{ number }} is already used for {{ supplier || "this supplier" }}</strong>
		<ul style="margin: 6px 0 0; padding-left: 18px">
			<li v-for="row in rows" :key="row.name">
				<RouterLink :to="`/invoices/${encodeURIComponent(row.name)}`" target="_blank">{{ row.name }}</RouterLink>
				· {{ row.company }} · {{ formatDate(row.posting_date) }} · {{ row.status }}
				<template v-if="row.grand_total !== null"> · {{ formatCurrency(row.grand_total, row.currency) }}</template>
				<b v-if="row.same_amount"> (same amount)</b>
			</li>
		</ul>
	</div>
</template>
