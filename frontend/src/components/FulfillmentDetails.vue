<template>
	<div>
		<dl class="mt-3">
			<slot name="rows" />
			<slot name="dates" />
		</dl>
		<slot name="notes" />
		<div class="mt-4 flex flex-wrap items-center gap-2 border-t border-outline-gray-1 pt-4">
			<slot name="actions" />
		</div>
	</div>
</template>
