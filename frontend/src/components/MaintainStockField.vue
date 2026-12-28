<script setup>
defineProps({ modelValue: { type: [Number, Boolean], default: 0 } })
defineEmits(["update:modelValue"])
</script>

<template>
	<div class="cp-field">
		<span>Maintain stock?</span>
		<label class="cp-maintain-stock"><input type="checkbox" :checked="!!modelValue" @change="$emit('update:modelValue', $event.target.checked ? 1 : 0)" /> Yes, keep a quantity in the warehouse</label>
		<small class="cp-hint">{{ modelValue ? "On: counted in the warehouse. No Asset record and no depreciation." : "Off: fixed asset with an Asset record and depreciation. No warehouse quantity." }}</small>
	</div>
</template>

<style scoped>
.cp-maintain-stock { align-items: center; cursor: pointer; display: flex; gap: 8px; min-height: 36px; }
</style>
