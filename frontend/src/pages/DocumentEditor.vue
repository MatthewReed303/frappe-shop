<template>
	<div class="mx-auto max-w-6xl px-6 py-8">
		<UiPageHeader :title="title" back-to="/documents" back-label="Sales documents">
			<template #badges>
				<UiStatusBadge v-if="doc.status" :label="doc.status" />
			</template>
			<template #actions>
				<Button v-if="doc.name" @click="downloadPdf">
					<template #prefix><LucideDownload class="size-4" /></template>
					Download PDF
				</Button>
				<template v-if="editable">
					<Button v-if="doc.name" theme="red" variant="ghost" @click="removeDraft">Delete</Button>
					<Button :loading="busy === 'save'" @click="save()">Save draft</Button>
					<Button variant="solid" :loading="busy === 'send'" @click="send">
						{{ doc.name ? 'Send' : 'Save and send' }}
					</Button>
				</template>
				<template v-else-if="doc.name">
					<Button v-if="doc.can_send" variant="solid" :loading="busy === 'send'" @click="send">Send</Button>
					<Button v-if="doc.link" @click="copyLink">Copy customer link</Button>
					<Button v-if="canAllowPayNow" @click="allowPayNow">Let them pay online</Button>
					<Button v-if="canMakeOrder" @click="make('order')">Make order</Button>
					<Button v-if="canMakeOrder" variant="solid" @click="make('invoice')">Make invoice</Button>
					<Button :link="deskUrl">Open in Desk</Button>
				</template>
			</template>
		</UiPageHeader>
		<p v-if="doc.accepted_on" class="mt-2 text-p-base text-ink-gray-7">
			The customer accepted this on {{ formatDateTime(doc.accepted_on) }}.
		</p>
		<div v-if="doc.made.length" class="mt-2 flex flex-wrap gap-3 text-p-base text-ink-gray-7">
			<span>Made from it:</span>
			<a
				v-for="made in doc.made"
				:key="made.name"
				:href="`/app/${made.doctype.toLowerCase().replace(' ', '-')}/${made.name}`"
				class="font-medium text-ink-gray-8 hover:underline"
			>
				{{ made.doctype }} {{ made.name }}
			</a>
		</div>

		<div class="mt-6 grid gap-6 lg:grid-cols-3">
			<div class="space-y-6 lg:col-span-2">
				<div class="rounded-lg border border-outline-gray-1 p-4">
					<h2 class="text-base font-medium text-ink-gray-8">Customer</h2>
					<div class="mt-3 grid gap-3 sm:grid-cols-2">
						<UiPicker
							v-model="doc.customer"
							label="Customer"
							:search="searchCustomers"
							:selected-label="doc.customer_name"
							:disabled="!editable"
							placeholder="Search customers"
							@picked="pickCustomer"
						/>
						<FormControl
							v-model="doc.contact_email"
							type="email"
							label="Email"
							description="Where the link is sent"
							:disabled="!editable"
						/>
						<UiPicker
							v-if="addresses.length"
							v-model="doc.address"
							class="sm:col-span-2"
							label="Address"
							description="Sets the tax and where an invoice's goods go."
							:options="addresses"
							:disabled="!editable"
						/>
					</div>
				</div>

				<div class="overflow-hidden rounded-lg border border-outline-gray-1">
					<table class="w-full text-base">
						<thead>
							<tr class="border-b border-outline-gray-1 text-left text-sm text-ink-gray-5">
								<th class="px-3 py-2 font-normal">Item</th>
								<th class="w-20 px-3 py-2 text-right font-normal">Qty</th>
								<th class="w-32 px-3 py-2 text-right font-normal">Price</th>
								<th class="w-24 px-3 py-2 text-right font-normal">Discount</th>
								<th class="w-28 px-3 py-2 text-right font-normal">Amount</th>
								<th v-if="editable" class="w-8" />
							</tr>
						</thead>
						<tbody>
							<tr
								v-for="(line, index) in doc.lines"
								:key="line.key"
								class="border-b border-outline-gray-1 align-top last:border-b-0"
							>
								<td class="px-3 py-2">
									<template v-if="line.custom">
										<FormControl
											v-model="line.item_name"
											type="text"
											placeholder="What it is, e.g. Set-up and testing"
											:disabled="!editable"
										/>
									</template>
									<UiPicker
										v-else-if="!line.item_code"
										v-model="line.item_code"
										:search="searchProducts"
										placeholder="Search products"
										@picked="(option) => pickProduct(line, option)"
									/>
									<div v-else class="text-ink-gray-8">{{ line.item_name }}</div>
									<div
										v-if="stockNote(index)"
										class="mt-1 text-sm"
										:class="details.made_to_order ? 'text-ink-gray-5' : 'text-ink-amber-3'"
									>
										{{ stockNote(index) }}
									</div>
									<FormControl
										v-if="line.custom || line.show_note || line.description"
										v-model="line.description"
										class="mt-2"
										type="textarea"
										:rows="2"
										:placeholder="line.custom ? 'Description' : 'Note for this line'"
										:disabled="!editable"
									/>
									<button
										v-else-if="editable && line.item_code"
										class="mt-1 text-sm text-ink-gray-5 hover:text-ink-gray-8"
										@click="line.show_note = true"
									>
										Add a note
									</button>
								</td>
								<td class="px-3 py-2">
									<FormControl
										v-model.number="line.qty"
										type="number"
										min="1"
										class="text-right"
										:disabled="!editable"
									/>
								</td>
								<td class="px-3 py-2 text-right">
									<FormControl
										:model-value="line.rate ?? priced(index)?.rate ?? ''"
										type="number"
										min="0"
										:disabled="!editable"
										@update:model-value="(value) => setRate(line, value)"
									/>
									<div
										v-if="!line.custom && priced(index)"
										class="mt-1 text-sm text-ink-gray-5"
									>
										List {{ priced(index).formatted_list_price }}
									</div>
									<button
										v-if="editable && !line.custom && line.rate != null"
										class="mt-1 text-sm text-ink-gray-5 hover:text-ink-gray-8"
										@click="useCustomerPrice(line)"
									>
										Use their price
									</button>
								</td>
								<td class="px-3 py-2 text-right">
									<FormControl
										v-if="!line.custom"
										:model-value="line.discount_percentage ?? priced(index)?.discount_percentage ?? ''"
										type="number"
										min="0"
										max="100"
										:disabled="!editable"
										@update:model-value="(value) => setDiscount(line, value)"
									/>
								</td>
								<td class="px-3 py-2 text-right text-ink-gray-8">
									{{ priced(index)?.formatted_amount || '-' }}
								</td>
								<td v-if="editable" class="py-2 pr-2 text-right">
									<Button variant="ghost" @click="doc.lines.splice(index, 1)">
										<template #icon><LucideX class="size-4" /></template>
									</Button>
								</td>
							</tr>
						</tbody>
					</table>
					<div v-if="editable" class="flex gap-2 border-t border-outline-gray-1 p-3">
						<Button @click="addLine(false)">
							<template #prefix><LucidePlus class="size-4" /></template>
							Add product
						</Button>
						<Button v-if="options.custom_line_item" @click="addLine(true)">
							<template #prefix><LucidePlus class="size-4" /></template>
							Add custom line
						</Button>
						<template v-else>
							<span class="self-center text-sm text-ink-gray-5">
								For lines that aren't products (set-up, labour, freight), make the item they use:
							</span>
							<NewServiceItem suggestion="Custom line" @created="useCustomItem" />
						</template>
					</div>
				</div>

				<div class="rounded-lg border border-outline-gray-1 p-4">
					<h2 class="text-base font-medium text-ink-gray-8">For the customer</h2>
					<div class="mt-3 grid gap-3 sm:grid-cols-2">
						<FormControl
							v-model="details.note"
							class="sm:col-span-2"
							type="textarea"
							:rows="3"
							label="Note"
							description="Shown on the page they open."
							:disabled="!editable"
						/>
						<FormControl
							v-model="details.lead_time"
							type="text"
							label="Lead time"
							placeholder="e.g. 3 weeks after payment"
							:disabled="!editable"
						/>
						<FormControl
							v-model="details.customer_reference"
							type="text"
							label="Their reference or PO"
							:disabled="!editable"
						/>
						<FormControl
							v-if="isInvoice"
							v-model="details.due_date"
							type="date"
							label="Due date"
							:disabled="!editable"
						/>
						<FormControl
							v-else
							v-model="details.valid_till"
							type="date"
							label="Valid until"
							:disabled="!editable"
						/>
						<FormControl
							v-model.number="details.discount_percentage"
							type="number"
							min="0"
							max="100"
							label="Discount on the whole document (%)"
							:disabled="!editable"
						/>
						<UiPicker
							v-if="options.terms_templates.length"
							v-model="details.terms_template"
							label="Terms"
							description="ERPNext Terms and Conditions"
							empty-label="None"
							:options="options.terms_templates"
							:disabled="!editable"
						/>
					</div>
				</div>
			</div>

			<div class="space-y-6">
				<div class="rounded-lg border border-outline-gray-1 p-4">
					<h2 class="text-base font-medium text-ink-gray-8">Total</h2>
					<div class="mt-3 space-y-1 text-base">
						<div
							v-for="row in preview?.summary || []"
							:key="row.label"
							class="flex justify-between text-ink-gray-7"
						>
							<span>{{ row.label }}</span>
							<span>{{ row.amount }}</span>
						</div>
						<div class="flex justify-between border-t border-outline-gray-1 pt-2 font-semibold text-ink-gray-9">
							<span>Total</span>
							<span>{{ preview?.total || '-' }}</span>
						</div>
						<p v-if="!isInvoice || details.pay_now" class="pt-1 text-sm text-ink-gray-5">
							Shipping, duties and payment fees are added at checkout for what the customer chooses.
						</p>
						<p v-else-if="shipping.chosen" class="pt-1 text-sm text-ink-gray-5">
							With the shipping chosen and its duties. After changing the lines, choose the shipping again.
						</p>
					</div>
				</div>

				<div class="space-y-4 rounded-lg border border-outline-gray-1 p-4">
					<Switch
						v-model="details.pay_now"
						label="Customer can pay online"
						:description="
							isInvoice
								? 'Their link goes to checkout, where they choose shipping and how to pay. Off: they pay by bank transfer.'
								: 'Their link goes to checkout, where they choose shipping and how to pay. Off: they can only accept or decline.'
						"
						:disabled="!editable"
					/>
					<Switch
						v-model="details.made_to_order"
						label="Made to order"
						description="It can be paid for with none in stock."
						:disabled="!editable"
					/>
				</div>

				<div v-if="isInvoice && !details.pay_now" class="rounded-lg border border-outline-gray-1 p-4">
					<h2 class="text-base font-medium text-ink-gray-8">Shipping</h2>
					<p class="mt-1 text-sm text-ink-gray-6">
						They pay by bank transfer, so the shipping goes on the invoice now.
					</p>
					<p v-if="!doc.name" class="mt-3 text-sm text-ink-gray-6">Save the draft to choose its shipping.</p>
					<template v-else-if="editable">
						<Button class="mt-3" :loading="busy === 'shipping'" @click="loadShipping">
							{{ shipping.options.length ? 'Check the prices again' : 'Show shipping options' }}
						</Button>
						<div v-if="shipping.loaded" class="mt-3 space-y-2">
							<label class="flex items-center gap-2 text-base text-ink-gray-8">
								<input v-model="shipping.chosen" type="radio" value="" @change="chooseShipping" />
								No shipping (nothing to send, or sent another way)
							</label>
							<label
								v-for="option in shipping.options"
								:key="option.id"
								class="flex items-center gap-2 text-base text-ink-gray-8"
							>
								<input v-model="shipping.chosen" type="radio" :value="option.id" @change="chooseShipping" />
								<span class="flex-1">{{ option.label }}</span>
								<span class="text-ink-gray-7">{{ option.amount }}</span>
							</label>
							<p v-for="message in shipping.messages" :key="message" class="text-sm text-ink-amber-3">
								{{ message }}
							</p>
						</div>
						<p v-else-if="shipping.chosen" class="mt-2 text-sm text-ink-gray-7">A shipping service is chosen.</p>
					</template>
				</div>

				<div v-if="doc.link" class="rounded-lg border border-outline-gray-1 p-4 text-sm text-ink-gray-7">
					<div class="font-medium text-ink-gray-8">Customer link</div>
					<a :href="doc.link" target="_blank" class="mt-1 block break-all hover:underline">
						{{ doc.link }}
					</a>
				</div>
			</div>
		</div>
	</div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Button, FormControl, Switch, call, toast } from 'frappe-ui'

import LucideDownload from '~icons/lucide/download'
import LucidePlus from '~icons/lucide/plus'
import LucideX from '~icons/lucide/x'

import NewServiceItem from '@/components/NewServiceItem.vue'
import UiPageHeader from '@/components/UiPageHeader.vue'
import UiPicker, { type PickerOption } from '@/components/UiPicker.vue'
import UiStatusBadge from '@/components/UiStatusBadge.vue'
import { formatDateTime } from '@/utils/format'

const props = defineProps<{ kind?: string; doctype?: string; name?: string }>()
const router = useRouter()
const API = 'shop.api.sales_documents.'
const DOCTYPES: Record<string, string> = { quotation: 'Quotation', 'sales-invoice': 'Sales Invoice' }

interface Line {
	key: number
	item_code: string
	item_name: string
	description: string
	qty: number
	rate: number | null
	discount_percentage: number | null
	custom: boolean
	show_note?: boolean
}

let nextKey = 1
const doc = reactive({
	kind: props.kind || 'Quote',
	doctype: props.doctype ? DOCTYPES[props.doctype] : '',
	name: props.name || '',
	status: '',
	editable: true,
	can_send: false,
	customer: '',
	customer_name: '',
	contact_email: '',
	address: '',
	lines: [] as Line[],
	link: null as string | null,
	accepted_on: null as string | null,
	made: [] as { doctype: string; name: string }[],
})
const details = reactive({
	note: '',
	lead_time: '',
	customer_reference: '',
	pay_now: true,
	made_to_order: false,
	valid_till: '',
	due_date: '',
	terms_template: '',
	discount_percentage: 0,
})
const options = reactive({ custom_line_item: '', terms_templates: [] as string[], quote_valid_days: 30 })
const addresses = ref<PickerOption[]>([])
const shipping = reactive({ loaded: false, options: [] as { id: string; label: string; amount: string }[], messages: [] as string[], chosen: '' })
const preview = ref<any>(null)
const busy = ref('')

const isInvoice = computed(() => doc.kind === 'Invoice')
const editable = computed(() => doc.editable)
const title = computed(() => (doc.name ? `${doc.kind} ${doc.name}` : `New ${doc.kind.toLowerCase()}`))
const deskUrl = computed(() => `/app/${(doc.doctype || '').toLowerCase().replace(' ', '-')}/${doc.name}`)
const canAllowPayNow = computed(
	() => !isInvoice.value && !details.pay_now && ['Sent', 'Accepted', 'Expired'].includes(doc.status),
)
const canMakeOrder = computed(() => !isInvoice.value && ['Sent', 'Accepted'].includes(doc.status))

const blankDetails = { ...details }

onMounted(async () => {
	Object.assign(options, await call(API + 'editor_options'))
	await open()
})

// the same editor shows the next document (an invoice made from a quote): it starts again
watch(
	() => [props.kind, props.doctype, props.name],
	() => {
		if (props.name !== doc.name || !props.name) open()
	},
)

async function open() {
	Object.assign(doc, {
		kind: props.kind || 'Quote',
		doctype: props.doctype ? DOCTYPES[props.doctype] : '',
		name: props.name || '',
		status: '',
		editable: true,
		can_send: false,
		customer: '',
		customer_name: '',
		contact_email: '',
		address: '',
		lines: [],
		link: null,
		accepted_on: null,
		made: [],
	})
	Object.assign(details, blankDetails)
	preview.value = null
	addresses.value = []
	Object.assign(shipping, { loaded: false, options: [], messages: [], chosen: '' })
	if (doc.name) await load()
	else {
		const valid = new Date()
		valid.setDate(valid.getDate() + options.quote_valid_days)
		details.valid_till = valid.toISOString().slice(0, 10)
		addLine(false)
	}
}

async function load() {
	loading = true
	try {
		const data = await call(API + 'get_document', { doctype: doc.doctype, name: doc.name })
		Object.assign(doc, {
			kind: data.kind,
			status: data.status,
			editable: data.editable,
			can_send: data.can_send,
			customer: data.customer,
			customer_name: data.customer_name,
			contact_email: data.contact_email || '',
			address: data.address || '',
			link: data.link,
			accepted_on: data.accepted_on,
			made: data.made,
			lines: data.lines.map((line: any) => ({
				key: nextKey++,
				item_code: line.item_code,
				item_name: line.item_name,
				description: line.description || '',
				qty: line.qty,
				rate: line.rate,
				discount_percentage: null,
				custom: line.custom,
			})),
		})
		Object.assign(details, { ...data.details, pay_now: !!data.details.pay_now, made_to_order: !!data.details.made_to_order })
		preview.value = data.preview
		shipping.chosen = data.shipping || ''
		if (doc.customer) await loadCustomer(doc.customer, false)
	} catch {
		toast.error('Could not load the document')
	} finally {
		await nextTick()
		loading = false
	}
}

function addLine(custom: boolean) {
	doc.lines.push({
		key: nextKey++,
		item_code: custom ? options.custom_line_item : '',
		item_name: '',
		description: '',
		qty: 1,
		rate: custom ? 0 : null,
		discount_percentage: null,
		custom,
	})
}

async function useCustomItem(item: string) {
	try {
		options.custom_line_item = await call(API + 'use_custom_line_item', { item })
		addLine(true)
	} catch (error: any) {
		toast.error(error.messages?.[0] || 'Could not use the item')
	}
}

async function searchCustomers(query: string) {
	return call(API + 'search_customers', { query })
}

async function searchProducts(query: string) {
	return call(API + 'search_products', { query })
}

function pickCustomer(option: PickerOption) {
	doc.customer_name = option.label
	loadCustomer(option.value, true)
}

async function loadCustomer(customer: string, fill: boolean) {
	const data = await call(API + 'customer_details', { customer })
	addresses.value = data.addresses
	if (fill) {
		doc.contact_email = data.email || doc.contact_email
		doc.address = addresses.value[0]?.value || ''
	}
}

function pickProduct(line: Line, option: PickerOption) {
	line.item_name = option.label
}

function setRate(line: Line, value: string | number) {
	line.rate = value === '' || value == null ? null : Number(value)
	line.discount_percentage = null
}

function setDiscount(line: Line, value: string | number) {
	line.discount_percentage = value === '' || value == null ? null : Number(value)
	line.rate = null
}

function useCustomerPrice(line: Line) {
	line.rate = null
	line.discount_percentage = null
}

// the lines priced, in the order of the lines that are filled in
function priced(index: number) {
	const filled = doc.lines.slice(0, index + 1).filter(isFilled)
	return isFilled(doc.lines[index]) ? preview.value?.lines?.[filled.length - 1] : null
}

function isFilled(line?: Line) {
	return !!line && !!line.item_code && Number(line.qty) > 0 && (!line.custom || !!line.item_name)
}

function stockNote(index: number) {
	const line = priced(index)
	if (!line || line.custom || line.in_stock == null || line.in_stock >= line.qty) return ''
	return details.made_to_order
		? `${line.in_stock} in stock: made to order`
		: `Only ${line.in_stock} in stock. Turn on Made to order to sell more.`
}

function payload() {
	return {
		kind: doc.kind,
		customer: doc.customer,
		lines: doc.lines.filter(isFilled).map((line) => ({
			item_code: line.item_code,
			item_name: line.item_name,
			description: line.description,
			qty: line.qty,
			rate: line.rate,
			discount_percentage: line.discount_percentage,
		})),
		details: {
			...details,
			pay_now: details.pay_now ? 1 : 0,
			made_to_order: details.made_to_order ? 1 : 0,
			address: doc.address,
			contact_email: doc.contact_email,
			valid_till: details.valid_till || undefined,
			due_date: details.due_date || undefined,
		},
	}
}

let timer: ReturnType<typeof setTimeout> | null = null
let asked = 0
// what loading a document fills in is already priced, with its shipping
let loading = false
watch(
	() => [doc.customer, doc.address, doc.lines, details.discount_percentage],
	() => {
		if (loading || !doc.editable || !doc.customer) return
		if (timer) clearTimeout(timer)
		timer = setTimeout(reprice, 350)
	},
	{ deep: true },
)

async function reprice() {
	const { kind, customer, lines, details: values } = payload()
	if (!lines.length) {
		preview.value = null
		return
	}
	const mine = ++asked
	try {
		const result = await call(API + 'price', { kind, customer, lines, details: values })
		if (mine === asked) preview.value = result
	} catch (error: any) {
		if (mine === asked) toast.error(error.messages?.[0] || 'Could not price the lines')
	}
}

async function save(quiet = false) {
	busy.value = 'save'
	try {
		const saved = await call(API + 'save_document', { ...payload(), name: doc.name || undefined })
		if (!doc.name) {
			doc.name = saved.name
			doc.doctype = saved.doctype
			router.replace(`/documents/${saved.doctype.toLowerCase().replace(' ', '-')}/${saved.name}`)
		}
		if (!quiet) {
			toast.success('Saved')
			await load()
		}
		return true
	} catch (error: any) {
		toast.error(error.messages?.[0] || 'Could not save')
		return false
	} finally {
		busy.value = ''
	}
}

async function send() {
	if (doc.editable && !(await save(true))) return
	busy.value = 'send'
	try {
		await call(API + 'send_document', { doctype: doc.doctype, name: doc.name })
		toast.success(`Sent to ${doc.contact_email}`)
		await load()
	} catch (error: any) {
		toast.error(error.messages?.[0] || 'Could not send')
		await load()
	} finally {
		busy.value = ''
	}
}

async function loadShipping() {
	// the address and lines it is quoted on are the saved draft's
	if (!(await save(true))) return
	busy.value = 'shipping'
	try {
		const data = await call(API + 'shipping_options', { name: doc.name })
		Object.assign(shipping, { loaded: true, options: data.options, messages: data.messages, chosen: data.chosen })
	} catch (error: any) {
		toast.error(error.messages?.[0] || 'Could not get the shipping options')
	} finally {
		busy.value = ''
	}
}

async function chooseShipping() {
	try {
		preview.value = await call(API + 'set_shipping', { name: doc.name, option: shipping.chosen || undefined })
	} catch (error: any) {
		toast.error(error.messages?.[0] || 'Could not choose the shipping')
	}
}

async function downloadPdf() {
	// what was typed since the last save is in the PDF too
	if (doc.editable && !(await save(true))) return
	const query = new URLSearchParams({ doctype: doc.doctype, name: doc.name })
	window.open(`/api/method/shop.api.sales_documents.download_pdf?${query}`, '_blank')
}

async function removeDraft() {
	if (!window.confirm(`Delete ${doc.name}?`)) return
	try {
		await call(API + 'delete_draft', { doctype: doc.doctype, name: doc.name })
		router.push('/documents')
	} catch (error: any) {
		toast.error(error.messages?.[0] || 'Could not delete')
	}
}

async function copyLink() {
	if (!doc.link) return
	await navigator.clipboard.writeText(doc.link)
	toast.success('Link copied')
}

async function allowPayNow() {
	try {
		await call(API + 'allow_pay_now', { name: doc.name })
		toast.success('They can pay online now. The link was emailed again.')
		await load()
	} catch (error: any) {
		toast.error(error.messages?.[0] || 'Could not change it')
	}
}

async function make(what: 'order' | 'invoice') {
	try {
		const made = await call(API + (what === 'order' ? 'make_order' : 'make_invoice'), { name: doc.name })
		if (what === 'invoice') router.push(`/documents/sales-invoice/${made.name}`)
		else {
			toast.success(`Order ${made.name} made`)
			router.push(`/orders/${made.name}`)
		}
	} catch (error: any) {
		toast.error(error.messages?.[0] || `Could not make the ${what}`)
	}
}
</script>
