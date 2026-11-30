<template>
	<div class="mx-auto max-w-5xl px-6 py-8">
		<UiPageHeader
			title="Trade accounts"
			subtitle="Businesses that buy at trade prices: their accounts, applications and rates."
		/>

		<TabButtons v-model="tab" class="mt-6" :options="tabs" />

		<div class="mt-4">
			<template v-if="tab === 'accounts'">
				<p
					v-if="accounts.data && !accounts.data.enabled"
					class="rounded-lg bg-surface-amber-1 p-3 text-p-sm text-ink-amber-8"
				>
					Choose the trade customer group in
					<router-link to="/settings" class="underline">Settings</router-link>
					to have trade accounts.
				</p>
				<template v-else>
					<UiFilterBar v-model="search" search-placeholder="Search trade accounts">
						<template #trailing>{{ totalLabel }}</template>
					</UiFilterBar>
					<UiDataTable
						class="mt-4"
						:columns="columns"
						:rows="accounts.data?.accounts || []"
						row-key="name"
						:loading="!accounts.fetched"
						clickable
						@row-click="(row) => router.push(`/customers/${encodeURIComponent(row.name)}`)"
					>
						<template #cell-customer_name="{ row }">
							<span class="font-medium text-ink-gray-8">{{ row.customer_name }}</span>
						</template>
						<template #cell-allow_on_account="{ row }">{{ row.allow_on_account ? 'Yes' : 'No' }}</template>
						<template #cell-own_rates="{ row }">{{ row.own_rates || '-' }}</template>
						<template #empty>
							<UiEmptyState
								:icon="LucideBriefcase"
								title="No trade accounts yet"
								message="Approve an application, or make a customer a trade customer on their page."
							/>
						</template>
					</UiDataTable>
					<UiPagination v-model:start="start" class="mt-4" :limit="PAGE_SIZE" :total="total" />
				</template>
			</template>

			<TradeApplicationList v-else-if="tab === 'applications'" />

			<div v-else class="space-y-4">
				<div class="rounded-lg border border-outline-gray-1 p-4">
					<TabButtons v-if="tierOptions.length > 1" v-model="tier" class="mb-4" :options="tierOptions" />
					<PricingRates
						v-if="tier"
						scope="trade"
						:tier="tier"
						:title="tierOptions.length > 1 ? `${tier} rates` : 'Trade rates'"
						description="What every trade account in this tier gets: percent off, a set price or no discount for an Item Group or a product, with quantity breaks. A customer's own rates are on their page; a product's Maximum discount is the most any rate gives."
					/>
				</div>
				<div class="rounded-lg border border-outline-gray-1 p-4">
					<h2 class="text-base font-medium text-ink-gray-8">Tiers</h2>
					<p class="mt-1 text-p-sm text-ink-gray-5">
						Each tier is a Customer Group with its own rates and Payment Terms, e.g. Trade and Distributor.
						Approved applications join the first; move an account to another tier on its customer page.
					</p>
					<div class="mt-3 divide-y divide-outline-gray-1">
						<div
							v-for="row in tierRows"
							:key="row.name"
							class="flex flex-wrap items-center gap-3 py-2"
						>
							<div class="min-w-40 flex-1">
								<div class="font-medium text-ink-gray-8">{{ row.name }}</div>
								<div class="text-p-xs text-ink-gray-5">
									{{ row.accounts }} {{ row.accounts === 1 ? 'account' : 'accounts' }}
									<template v-if="row.joins"> · applications join this tier</template>
								</div>
							</div>
							<UiPicker
								:model-value="row.payment_terms || ''"
								class="w-64"
								placeholder="Payment terms"
								:options="[{ label: 'No payment terms', value: '' }, ...termsOptions]"
								@update:model-value="(value) => setTerms(row.name, value)"
							/>
							<Button
								v-if="!row.joins"
								variant="ghost"
								theme="red"
								:aria-label="`Remove the ${row.name} tier`"
								@click="removeTier(row.name)"
							>
								<template #icon><LucideTrash2 class="size-4" /></template>
							</Button>
						</div>
					</div>
					<div class="mt-3 flex flex-wrap items-end gap-2">
						<FormControl
							v-model="newTier"
							label="New tier"
							placeholder="Distributor"
							description="A Customer Group of this name is made if there's none."
							class="w-64"
						/>
						<Button :disabled="!newTier.trim()" :loading="adding" @click="addTier">Add tier</Button>
					</div>
				</div>
			</div>
		</div>
	</div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Button, FormControl, TabButtons, call, createResource, dialog, toast } from 'frappe-ui'
import { useRoute, useRouter } from 'vue-router'

import LucideBriefcase from '~icons/lucide/briefcase'
import LucideTrash2 from '~icons/lucide/trash-2'

import PricingRates from '@/components/PricingRates.vue'
import TradeApplicationList from '@/components/TradeApplicationList.vue'
import UiDataTable from '@/components/UiDataTable.vue'
import UiEmptyState from '@/components/UiEmptyState.vue'
import UiFilterBar from '@/components/UiFilterBar.vue'
import UiPageHeader from '@/components/UiPageHeader.vue'
import UiPicker from '@/components/UiPicker.vue'
import UiPagination from '@/components/UiPagination.vue'

const PAGE_SIZE = 20
const TABS = ['accounts', 'applications', 'rates']

const route = useRoute()
const router = useRouter()

const tabs = [
	{ label: 'Accounts', value: 'accounts' },
	{ label: 'Applications', value: 'applications' },
	{ label: 'Trade rates', value: 'rates' },
]
const tab = ref(TABS.includes(String(route.query.tab)) ? String(route.query.tab) : 'accounts')
watch(tab, (value) => router.replace({ query: { ...route.query, tab: value } }))

const search = ref('')
const start = ref(0)
const accounts = createResource({
	url: 'shop.api.trade.get_trade_accounts',
	makeParams: () => ({ search: search.value || undefined, start: start.value, limit: PAGE_SIZE }),
	auto: true,
	onError: () => toast.error('Could not load trade accounts'),
})
watch(search, () => {
	start.value = 0
	accounts.reload()
})
watch(start, () => accounts.reload())

const total = computed(() => accounts.data?.total || 0)
const totalLabel = computed(() => `${total.value} ${total.value === 1 ? 'account' : 'accounts'}`)

interface Tier {
	name: string
	payment_terms: string | null
	accounts: number
	joins: boolean
}

const trade = createResource({
	url: 'shop.api.trade.get_trade',
	auto: true,
	onSuccess: (data: { tiers: Tier[] }) => {
		if (!data.tiers.some((row) => row.name === tier.value)) tier.value = data.tiers[0]?.name || ''
	},
})
const tierRows = computed<Tier[]>(() => trade.data?.tiers || [])
const tierOptions = computed(() => tierRows.value.map((row) => ({ label: row.name, value: row.name })))
const termsOptions = computed(() =>
	(trade.data?.payment_terms_templates || []).map((name: string) => ({ label: name, value: name })),
)
const tier = ref('')
const newTier = ref('')
const adding = ref(false)

async function addTier() {
	adding.value = true
	try {
		trade.setData(await call('shop.api.trade.add_tier', { name: newTier.value.trim() }))
		tier.value = newTier.value.trim()
		newTier.value = ''
		toast.success('Tier added')
	} catch (error) {
		toast.error((error as { messages?: string[] }).messages?.[0] || 'Could not add the tier')
	} finally {
		adding.value = false
	}
}

async function setTerms(name: string, paymentTerms: string | null) {
	try {
		trade.setData(await call('shop.api.trade.set_tier_terms', { tier: name, payment_terms: paymentTerms || null }))
		toast.success('Payment terms saved')
	} catch (error) {
		toast.error((error as { messages?: string[] }).messages?.[0] || 'Could not save the payment terms')
	}
}

function removeTier(name: string) {
	dialog.confirm({
		title: 'Remove tier',
		message: `Stop ${name} being a trade tier? Its rates stay on its Customer Group in Desk.`,
		theme: 'red',
		confirmLabel: 'Remove',
		onConfirm: async () => {
			try {
				const data = (await call('shop.api.trade.remove_tier', { tier: name })) as { tiers: Tier[] }
				trade.setData(data)
				if (tier.value === name) tier.value = data.tiers[0]?.name || ''
				toast.success('Tier removed')
			} catch (error) {
				toast.error((error as { messages?: string[] }).messages?.[0] || 'Could not remove the tier')
			}
		},
	})
}

const columns = computed(() => [
	{ key: 'customer_name', label: 'Customer' },
	...(tierRows.value.length > 1 ? [{ key: 'customer_group', label: 'Tier' }] : []),
	{ key: 'payment_terms', label: 'Payment terms' },
	{ key: 'allow_on_account', label: 'On account' },
	{ key: 'formatted_credit_limit', label: 'Credit limit', align: 'right' as const },
	{ key: 'formatted_outstanding', label: 'Owing', align: 'right' as const },
	{ key: 'own_rates', label: 'Own rates', align: 'right' as const },
])
</script>
