<template>
	<Dialog
		v-model="show"
		:options="{
			title: editRow ? 'Edit coupon' : 'New coupon',
			actions: [{ label: editRow ? 'Save' : 'Create', variant: 'solid', onClick: save }],
		}"
	>
		<div class="space-y-4">
			<div class="grid grid-cols-2 gap-4">
				<FormControl
					v-model="form.coupon_code"
					label="Code"
					placeholder="SUMMER20"
					required
					description="Codes are saved in uppercase"
				/>
				<FormControl v-model="form.coupon_name" label="Name" placeholder="Summer sale" />
			</div>
			<FormControl
				v-model="form.applies_to"
				type="select"
				label="Applies to"
				:options="scopeOptions"
				:description="scopeHint"
			/>
			<MultiSelect
				v-if="form.applies_to === 'Item Groups'"
				v-model="form.item_groups"
				label="Item Groups"
				:options="groupOptions"
				placeholder="Choose Item Groups"
			/>
			<div v-if="form.applies_to === 'Products'" class="space-y-2">
				<UiPicker
					v-model="picked"
					label="Products"
					description="Search by product name or item code. A product with options includes all of them."
					:search="findProducts"
					placeholder="Add a product"
				/>
				<div v-if="form.items.length" class="flex flex-wrap gap-1.5">
					<Badge v-for="item in form.items" :key="item.value" variant="subtle" size="lg">
						{{ item.label }}
						<template #suffix>
							<button type="button" :aria-label="`Remove ${item.label}`" @click="removeProduct(item.value)">
								<LucideX class="size-3" />
							</button>
						</template>
					</Badge>
				</div>
			</div>
			<FormControl
				v-model="form.who"
				type="select"
				label="Who can use it"
				:options="whoOptions"
				:description="form.who === 'Customer' ? 'Only this customer, signed in to their account, can use the code.' : 'Anyone with the code (retail customers, unless trade accounts may use coupons).'"
			/>
			<UiPicker
				v-if="form.who === 'Customer'"
				v-model="form.customer"
				label="Customer"
				:search="findCustomers"
				:selected-label="form.customer_name"
				placeholder="Search customers"
				@picked="(option) => (form.customer_name = option.label)"
			/>
			<div class="grid grid-cols-2 gap-4">
				<FormControl
					v-model="form.discount_type"
					type="select"
					label="Type"
					:options="form.applies_to === 'Whole order' ? typeOptions : typeOptions.slice(0, 1)"
				/>
				<FormControl
					v-model.number="form.value"
					type="number"
					:label="form.discount_type === 'Percentage' ? 'Percent off' : 'Amount off'"
					required
				/>
			</div>
			<FormControl
				v-model.number="form.min_amt"
				type="number"
				label="Minimum spend"
				:description="
					form.applies_to === 'Whole order'
						? 'Order total before tax needed before the coupon applies'
						: 'Spend on the products the coupon is for, before tax, needed before it applies'
				"
				class="w-48"
			/>
			<div class="grid grid-cols-2 gap-4">
				<FormControl v-model="form.valid_from" type="date" label="Valid from" />
				<FormControl v-model="form.valid_upto" type="date" label="Valid until" />
			</div>
			<FormControl
				v-model.number="form.maximum_use"
				type="number"
				label="Maximum uses"
				description="0 means unlimited"
				class="w-48"
			/>
			<Switch v-model="form.enabled" label="Enabled" class="!w-auto" />
		</div>
	</Dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Badge, Dialog, FormControl, MultiSelect, Switch, call, toast } from 'frappe-ui'

import LucideX from '~icons/lucide/x'

import UiPicker from '@/components/UiPicker.vue'

interface Option {
	label: string
	value: string
}

export interface CouponRow {
	name: string
	coupon_name: string
	coupon_code: string
	used: number
	maximum_use: number
	valid_from: string | null
	valid_upto: string | null
	discount_type: string
	value?: number
	discount_percentage: number
	discount_amount: number
	min_amt: number
	enabled: boolean
	value_label: string
	applies_to: string
	item_groups: string[]
	items: Option[]
	customer?: string | null
	customer_name?: string | null
}

const props = defineProps<{ editRow: CouponRow | null }>()

const show = defineModel<boolean>({ required: true })
const emit = defineEmits<{ saved: [] }>()

const typeOptions = [
	{ label: 'Percentage', value: 'Percentage' },
	{ label: 'Amount', value: 'Amount' },
]
const whoOptions = [
	{ label: 'Everyone', value: 'Everyone' },
	{ label: 'One customer', value: 'Customer' },
]
const scopeOptions = [
	{ label: 'Whole order', value: 'Whole order' },
	{ label: 'Some Item Groups', value: 'Item Groups' },
	{ label: 'Some products', value: 'Products' },
]
const scopeHint = computed(() =>
	form.discount_type === 'Amount'
		? 'An amount comes off the whole order.'
		: "Comes off each product's list price, never past its Maximum discount. A product a trade, customer or sale rate already prices lower keeps that price. Shipping and fees are not discounted.",
)
const groupOptions = ref<Option[]>([])
const picked = ref<string | null>(null)

const form = reactive({
	coupon_code: '',
	coupon_name: '',
	discount_type: 'Percentage',
	value: 0,
	min_amt: 0,
	valid_from: '',
	valid_upto: '',
	maximum_use: 0,
	enabled: true,
	applies_to: 'Whole order',
	item_groups: [] as string[],
	items: [] as Option[],
	who: 'Everyone',
	customer: null as string | null,
	customer_name: '',
})

watch(show, (open) => {
	if (open) reset()
	if (open && !groupOptions.value.length) loadGroups()
})
watch(
	() => form.applies_to,
	(scope) => {
		if (scope !== 'Whole order') form.discount_type = 'Percentage'
	},
)
watch(picked, async (item) => {
	if (!item) return
	if (!form.items.some((row) => row.value === item)) {
		const found = (await findProducts(item)).find((option) => option.value === item)
		form.items.push({ value: item, label: found?.label || item })
	}
	picked.value = null
})
async function loadGroups() {
	const result = (await call('shop.api.products.get_item_groups')) as { item_groups: string[] }
	groupOptions.value = result.item_groups.map((name) => ({ label: name, value: name }))
}
async function findProducts(text: string): Promise<Option[]> {
	const result = (await call('shop.api.products.get_products', { search: text, limit: 20 })) as {
		products: { product_name: string; item: string }[]
	}
	return result.products
		.filter((product) => product.item)
		.map((product) => ({ label: product.product_name, value: product.item, description: product.item }))
}
async function findCustomers(text: string): Promise<Option[]> {
	const result = (await call('shop.api.customers.get_customers', { search: text, limit: 20 })) as {
		customers: { name: string; customer_name: string }[]
	}
	return result.customers.map((row) => ({ label: row.customer_name, value: row.name, description: row.name }))
}
function removeProduct(item: string) {
	form.items = form.items.filter((row) => row.value !== item)
}

function reset() {
	const row = props.editRow
	Object.assign(form, {
		coupon_code: row?.coupon_code || '',
		coupon_name: row?.coupon_name || '',
		discount_type: row?.discount_type || 'Percentage',
		value: row?.value || 0,
		min_amt: row?.min_amt || 0,
		valid_from: row?.valid_from || '',
		valid_upto: row?.valid_upto || '',
		maximum_use: row?.maximum_use || 0,
		enabled: row ? !!row.enabled : true,
		applies_to: row?.applies_to || 'Whole order',
		item_groups: [...(row?.item_groups || [])],
		items: [...(row?.items || [])],
		who: row?.customer ? 'Customer' : 'Everyone',
		customer: row?.customer || null,
		customer_name: row?.customer_name || '',
	})
}

async function save() {
	if (!form.coupon_code.trim()) {
		toast.error('Coupon code is required')
		return
	}
	if (form.who === 'Customer' && !form.customer) {
		toast.error('Choose the customer the coupon is for')
		return
	}
	if (!form.value || form.value <= 0) {
		toast.error('Discount value must be greater than zero')
		return
	}
	try {
		await call('shop.api.discounts.save_coupon', {
			payload: {
				name: props.editRow?.name,
				...form,
				items: form.items.map((row) => row.value),
				customer: form.who === 'Customer' ? form.customer : null,
			},
		})
		toast.success(props.editRow ? 'Coupon saved' : 'Coupon created')
		show.value = false
		emit('saved')
	} catch (error) {
		const messages = (error as { messages?: string[] }).messages
		toast.error(messages?.[0] || 'Could not save coupon')
	}
}
</script>
