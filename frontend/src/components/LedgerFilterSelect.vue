<script setup>
import { computed, ref, watch } from "vue"
import { request } from "@/api"
import { toastError } from "@/toast"
import { debounce } from "@/utils"
import { useFloatingPanel } from "@/floating"

const props = defineProps({
	// String in single mode; array of values when `multiple` is set.
	modelValue: { type: [String, Array], default: "" },
	field: { type: String, required: true },
	label: { type: String, required: true },
	receipt: { type: String, default: "" },
	multiple: { type: Boolean, default: false },
})
const emit = defineEmits(["update:modelValue"])
const query = ref(props.multiple ? "" : props.modelValue)
const options = ref([])
const open = ref(false)
const loading = ref(false)
const anchor = ref(null)
const input = ref(null)
const highlighted = ref(0)
// value -> label for chips, so selected entries keep their readable name.
const labels = ref({})
const { style: panelStyle, place } = useFloatingPanel(anchor, open)
let searchId = 0

const selected = computed(() => (props.multiple ? (Array.isArray(props.modelValue) ? props.modelValue : []) : []))

const search = debounce(async (id, term) => {
	try {
		const rows = await request("construction_management.api.procurement_insights.get_stock_ledger_options",
			{ field: props.field, search: term, receipt: props.receipt }, "GET")
		if (id !== searchId || !open.value) return
		options.value = rows || []
		highlighted.value = 0
		place()
	} catch (error) {
		if (id === searchId) { options.value = []; toastError(error) }
	} finally {
		if (id === searchId) loading.value = false
	}
}, 200)

function queueSearch() {
	const id = ++searchId
	loading.value = true
	options.value = []
	search(id, query.value)
}

function onFocus() {
	open.value = true
	queueSearch()
}

function onInput() {
	open.value = true
	if (!props.multiple) emit("update:modelValue", "")
	queueSearch()
}

function isSelected(option) {
	return props.multiple && selected.value.includes(option.value)
}

function select(option) {
	if (props.multiple) {
		labels.value[option.value] = option.label || option.value
		emit("update:modelValue", isSelected(option)
			? selected.value.filter((value) => value !== option.value)
			: [...selected.value, option.value])
		// Keep the list open so several entries can be picked in a row.
		if (query.value) { query.value = ""; queueSearch() }
		input.value?.focus()
		return
	}
	query.value = option.value
	open.value = false
	emit("update:modelValue", option.value)
}

function remove(value) {
	emit("update:modelValue", selected.value.filter((entry) => entry !== value))
}

function onBlur() {
	setTimeout(() => {
		open.value = false
		query.value = props.multiple ? "" : props.modelValue || ""
	}, 150)
}

function onKey(event) {
	if (props.multiple && event.key === "Backspace" && !query.value && selected.value.length) {
		remove(selected.value[selected.value.length - 1])
		return
	}
	if (!open.value || !options.value.length) return
	if (event.key === "ArrowDown") highlighted.value = Math.min(highlighted.value + 1, options.value.length - 1)
	else if (event.key === "ArrowUp") highlighted.value = Math.max(highlighted.value - 1, 0)
	else if (event.key === "Enter") select(options.value[highlighted.value])
	else return
	event.preventDefault()
}

watch(() => props.modelValue, (value) => {
	if (props.multiple) { if (open.value) place(); return }
	if (value || !open.value) query.value = value || ""
})
</script>

<template>
	<label class="cp-field">
		<span>{{ label }}</span>
		<div ref="anchor" class="cp-combo" :class="{ 'cp-multi': multiple }">
			<div v-if="multiple" class="cp-input cp-multi-box" @mousedown.self.prevent="input?.focus()">
				<span v-for="value in selected" :key="value" class="cp-chip" :title="value">
					<span class="cp-chip-label">{{ labels[value] || value }}</span>
					<button type="button" :aria-label="`Remove ${labels[value] || value}`" @mousedown.prevent @click.stop.prevent="remove(value)">×</button>
				</span>
				<input ref="input" v-model="query" class="cp-multi-input" :placeholder="selected.length ? '' : `Search ${label.toLowerCase()}…`" autocomplete="off"
					@focus="onFocus" @input="onInput" @blur="onBlur" @keydown="onKey" />
			</div>
			<input v-else ref="input" v-model="query" class="cp-input" :placeholder="`Search ${label.toLowerCase()}…`" autocomplete="off"
				@focus="onFocus" @input="onInput" @blur="onBlur" @keydown="onKey" />
			<svg viewBox="0 0 24 24" class="cp-combo-caret"><path d="m7 10 5 5 5-5" /></svg>
			<Teleport to="body">
				<div v-if="open" class="cp-options cp-floating" :style="panelStyle">
					<button v-for="(option, index) in options" :key="option.value" type="button"
						:class="{ highlighted: index === highlighted, selected: isSelected(option) }" :aria-pressed="multiple ? String(isSelected(option)) : undefined" @mousedown.prevent="select(option)">
						<span class="cp-option-row">
							<input v-if="multiple" type="checkbox" class="cp-option-check" :checked="isSelected(option)" tabindex="-1" aria-hidden="true" />
							<span class="cp-option-text">
								<strong>{{ option.label || option.value }}</strong>
								<small v-if="option.label && option.label !== option.value">{{ option.value }}</small>
							</span>
						</span>
					</button>
					<span v-if="!loading && !options.length" class="cp-hint">No matching {{ label.toLowerCase() }} values</span>
					<span v-else-if="loading" class="cp-hint">Searching…</span>
				</div>
			</Teleport>
		</div>
	</label>
</template>
