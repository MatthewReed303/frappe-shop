<template>
	<div class="mx-auto max-w-5xl px-6 py-8">
		<UiPageHeader
			title="Sales documents"
			subtitle="Quotes, estimates and invoices you send customers to accept or pay."
		>
			<template #actions>
				<Dropdown :options="newOptions">
					<Button variant="solid">
						<template #prefix><LucidePlus class="size-4" /></template>
						New
					</Button>
				</Dropdown>
			</template>
		</UiPageHeader>

		<UiFilterBar class="mt-6">
			<TabButtons v-model="kind" :options="kindTabs" />
			<FormControl
				v-model="search"
				type="text"
				placeholder="Search by number or customer"
				class="w-64"
			/>
			<template #trailing>{{ totalLabel }}</template>
		</UiFilterBar>

		<UiDataTable
			class="mt-4"
			:columns="columns"
			:rows="documents.data?.documents || []"
			row-key="name"
			:loading="documents.loading"
			clickable
			@row-click="open"
		>
			<template #cell-status="{ row }">
				<UiStatusBadge :label="row.status" />
			</template>
			<template #empty>
				<UiEmptyState
					:icon="LucideFileText"
					title="No documents yet"
					message="Make a quote, estimate or invoice with New."
				/>
			</template>
		</UiDataTable>

		<UiPagination v-model:start="start" class="mt-4" :limit="pageSize" :total="total" />
	</div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Button, Dropdown, FormControl, TabButtons, createResource, toast } from 'frappe-ui'

import LucideFileText from '~icons/lucide/file-text'
import LucidePlus from '~icons/lucide/plus'

import UiDataTable from '@/components/UiDataTable.vue'
import UiEmptyState from '@/components/UiEmptyState.vue'
import UiFilterBar from '@/components/UiFilterBar.vue'
import UiPageHeader from '@/components/UiPageHeader.vue'
import UiPagination from '@/components/UiPagination.vue'
import UiStatusBadge from '@/components/UiStatusBadge.vue'
import { formatDateTime } from '@/utils/format'

const router = useRouter()
const pageSize = 20
const kind = ref('')
const search = ref('')
const start = ref(0)

const kindTabs = [
	{ label: 'All', value: '' },
	{ label: 'Quotes', value: 'Quote' },
	{ label: 'Estimates', value: 'Estimate' },
	{ label: 'Invoices', value: 'Invoice' },
]

const newOptions = [
	{ label: 'Quote', onClick: () => router.push('/documents/new/Quote') },
	{ label: 'Estimate', onClick: () => router.push('/documents/new/Estimate') },
	{ label: 'Invoice', onClick: () => router.push('/documents/new/Invoice') },
]

const documents = createResource({
	url: 'shop.api.sales_documents.get_documents',
	makeParams: () => ({ kind: kind.value, search: search.value, start: start.value, limit: pageSize }),
	auto: true,
	onError: () => toast.error('Could not load the documents'),
})

let timer: ReturnType<typeof setTimeout> | null = null
watch(search, () => {
	if (timer) clearTimeout(timer)
	timer = setTimeout(() => {
		start.value = 0
		documents.reload()
	}, 300)
})
watch(kind, () => {
	start.value = 0
	documents.reload()
})
watch(start, () => documents.reload())

const total = computed(() => documents.data?.total || 0)
const totalLabel = computed(() => `${total.value} ${total.value === 1 ? 'document' : 'documents'}`)

function open(row: { doctype: string; name: string }) {
	router.push(`/documents/${row.doctype.toLowerCase().replace(' ', '-')}/${row.name}`)
}

const columns = [
	{ key: 'name', label: 'Number' },
	{ key: 'kind', label: 'Type' },
	{ key: 'customer_name', label: 'Customer' },
	{ key: 'total', label: 'Total', align: 'right' as const },
	{ key: 'status', label: 'Status' },
	{ key: 'sent_on', label: 'Sent', format: formatDateTime },
]
</script>
