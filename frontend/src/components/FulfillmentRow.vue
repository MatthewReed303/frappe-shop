<template>
	<div class="grid grid-cols-[8rem_minmax(0,1fr)] items-baseline gap-3 py-1.5">
		<dt class="text-sm text-ink-gray-5">{{ label }}</dt>
		<dd class="min-w-0 text-base text-ink-gray-8"><slot /></dd>
	</div>
</template>

<script setup lang="ts">
defineProps<{ label: string }>()
</script>
