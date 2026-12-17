<template>
	<div class="mt-4 space-y-3 rounded border border-outline-gray-1 p-3">
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div class="min-w-0 text-sm">
				<div class="text-ink-gray-5">Courier</div>
				<div class="text-base text-ink-gray-8">
					<template v-if="courier.booked">
						{{ [courier.provider, courier.service].filter(Boolean).join(': ') }}
						<span v-if="courier.formatted_amount" class="text-ink-gray-5">
							&middot; {{ courier.formatted_amount }}
						</span>
					</template>
					<template v-else>Not booked yet</template>
				</div>
			</div>
			<div class="flex flex-wrap gap-2">
				<Button v-if="courier.can_book && open" variant="solid" @click="openBooking">
					Book courier
				</Button>
				<Button v-if="courier.can_print_label && !courier.labels" variant="solid" :loading="printing" @click="confirmPrint">
					<template #prefix><LucidePrinter class="size-3.5" /></template>
					Print label
				</Button>
				<Button v-if="courier.labels && courier.printer_label" variant="solid" @click="openPrinterLabel()">
					<template #prefix><LucidePrinter class="size-3.5" /></template>
					Print label ({{ courier.printer_label }})
				</Button>
				<Button v-if="courier.labels" variant="subtle" @click="openLabels()">
					<template #prefix><LucideFileText class="size-3.5" /></template>
					{{ courier.printer_label ? 'Original label' : 'Open label' }}
				</Button>
				<Button v-if="canBookPickup" variant="solid" @click="openPickup">
					<template #prefix><LucideTruck class="size-3.5" /></template>
					Book pickup
				</Button>
			</div>
		</div>

		<dl class="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-2">
			<div v-if="courier.chosen">
				<dt class="text-ink-gray-5">Customer chose</dt>
				<dd class="text-ink-gray-8">
					{{ courier.chosen.label }}
					<span v-if="courier.chosen.formatted_amount" class="text-ink-gray-5">
						&middot; paid {{ courier.chosen.formatted_amount }}
					</span>
				</dd>
			</div>
			<div v-if="courier.parcels?.length">
				<dt class="text-ink-gray-5">Parcel</dt>
				<dd class="text-ink-gray-8">
					<div v-for="(parcel, index) in courier.parcels" :key="index">{{ parcelLine(parcel) }}</div>
				</dd>
			</div>
			<div v-if="courier.pickup?.booked_for">
				<dt class="text-ink-gray-5">Pickup</dt>
				<dd class="text-ink-gray-8">
					{{ pickupLine }}
				</dd>
			</div>
			<div v-if="courier.record">
				<dt class="text-ink-gray-5">Shipment</dt>
				<dd>
					<a
						:href="courier.record.url"
						target="_blank"
						class="inline-flex items-center gap-1 text-ink-gray-8 underline hover:text-ink-gray-9"
					>
						{{ courier.record.label }}
						<LucideExternalLink class="size-3.5" />
					</a>
				</dd>
			</div>
		</dl>

		<p v-if="nextStep && open" class="rounded bg-surface-gray-2 px-3 py-2 text-p-sm text-ink-gray-7">
			<span class="font-medium text-ink-gray-8">Next:</span> {{ nextStep }}
		</p>

		<Dialog
			v-model="booking"
			:options="{
				title: 'Book courier',
				size: 'xl',
				actions: [
					{
						label: chosen && !stale ? `Book ${chosen.service} for ${chosen.formatted_amount}` : 'Book',
						variant: 'solid',
						disabled: !chosen || stale,
						loading: saving,
						onClick: confirmBook,
					},
				],
			}"
		>
			<template #body-content>
				<div class="space-y-5">
					<section v-if="courier.parcels_editable" class="space-y-2">
						<h4 class="text-base font-medium text-ink-gray-8">1. Parcel</h4>
						<p class="text-p-sm text-ink-gray-6">
							The packed box as it goes to the courier. Change the size and weight to the real ones,
							then update the prices.
						</p>
						<div
							v-for="(parcel, index) in parcels"
							:key="index"
							class="grid grid-cols-[repeat(5,minmax(0,1fr))_auto] items-end gap-2"
						>
							<FormControl v-model.number="parcel.length" type="number" label="Length (cm)" @input="stale = true" />
							<FormControl v-model.number="parcel.width" type="number" label="Width (cm)" @input="stale = true" />
							<FormControl v-model.number="parcel.height" type="number" label="Height (cm)" @input="stale = true" />
							<FormControl v-model.number="parcel.weight" type="number" label="Weight (kg)" @input="stale = true" />
							<FormControl v-model.number="parcel.count" type="number" label="Boxes" @input="stale = true" />
							<Button
								variant="ghost"
								aria-label="Remove parcel"
								:disabled="parcels.length < 2"
								@click="removeParcel(index)"
							>
								<template #icon><LucideTrash2 class="size-4" /></template>
							</Button>
						</div>
						<div class="flex flex-wrap gap-2">
							<Button @click="addParcel">Add parcel</Button>
							<Button :variant="stale ? 'solid' : 'subtle'" :loading="services.loading" @click="loadServices(true)">
								Update prices
							</Button>
						</div>
					</section>
					<p v-else-if="courier.parcels?.length" class="text-p-sm text-ink-gray-6">
						Parcel: {{ courier.parcels.map(parcelLine).join(', ') }}. Its Shipment is submitted, so change
						it there.
					</p>

					<section class="space-y-2">
						<h4 class="text-base font-medium text-ink-gray-8">
							{{ courier.parcels_editable ? '2. Service' : 'Service' }}
						</h4>
						<div v-if="services.loading" class="flex justify-center py-8"><Spinner class="size-5" /></div>
						<p v-else-if="services.error" class="text-p-sm text-ink-red-8">
							{{ errorMessage(services.error, 'Could not get the courier services') }}
						</p>
						<p v-else-if="stale" class="text-p-sm text-ink-gray-6">
							The parcel changed. Update the prices to see what each service costs for it.
						</p>
						<p v-else-if="!rows.length" class="text-p-sm text-ink-gray-6">
							No courier offers a service for this parcel. Check its address, weight and size.
						</p>
						<div v-else class="space-y-2">
							<label
								v-for="row in rows"
								:key="row.id"
								class="flex cursor-pointer items-center gap-3 rounded border p-3"
								:class="row.id === chosenId ? 'border-outline-gray-4 bg-surface-gray-1' : 'border-outline-gray-1'"
							>
								<input v-model="chosenId" type="radio" name="courier-service" :value="row.id" />
								<div class="min-w-0 flex-1">
									<div class="text-base text-ink-gray-8">{{ row.service }}</div>
									<div class="text-sm text-ink-gray-5">
										{{ [row.provider, row.carrier].filter(Boolean).join(' · ') }}
										<span v-if="row.preferred" class="ml-1 text-ink-green-7">
											Customer's choice<template v-if="courier.chosen?.formatted_amount">
												&middot; paid {{ courier.chosen.formatted_amount }}</template
											>
										</span>
									</div>
								</div>
								<div class="text-base font-medium text-ink-gray-8">{{ row.formatted_amount }}</div>
							</label>
						</div>
					</section>
					<p class="text-p-sm text-ink-gray-5">
						Booking is free. The courier charges when you print the label, the next step.
					</p>
				</div>
			</template>
		</Dialog>

		<Dialog
			v-model="pickupOpen"
			:options="{
				title: 'Book pickup',
				actions: [{ label: 'Book pickup', variant: 'solid', loading: saving, onClick: confirmPickup }],
			}"
		>
			<template #body-content>
				<div class="space-y-3">
					<p class="text-p-sm text-ink-gray-6">
						{{ courier.provider || 'The courier' }} collects the labelled parcel from your pickup address in
						this window.
					</p>
					<FormControl v-model="pickup.date" type="select" label="Day" :options="dayOptions" />
					<div class="grid grid-cols-2 gap-3">
						<FormControl v-model="pickup.from" type="select" label="Ready from" :options="timeOptions" />
						<FormControl v-model="pickup.to" type="select" label="Until" :options="timeOptions" />
					</div>
					<p v-if="courier.pickup?.time_zone" class="text-p-sm text-ink-gray-5">
						Times are {{ courier.pickup.time_zone }}.
					</p>
					<FormControl
						v-model="pickup.instructions"
						type="textarea"
						label="Instructions for the driver"
						placeholder="Optional, e.g. at the workshop door"
					/>
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { Button, Dialog, FormControl, Spinner, call, createResource, dialog, toast } from 'frappe-ui'

import LucideExternalLink from '~icons/lucide/external-link'
import LucideFileText from '~icons/lucide/file-text'
import LucidePrinter from '~icons/lucide/printer'
import LucideTruck from '~icons/lucide/truck'
import LucideTrash2 from '~icons/lucide/trash-2'

export interface Parcel {
	length: number
	width: number
	height: number
	weight: number
	count: number
}

export interface Courier {
	booked: boolean
	provider: string | null
	service: string | null
	amount: number | null
	formatted_amount?: string
	labels: number
	can_book: boolean
	can_print_label: boolean
	chosen?: { label: string; amount: number; formatted_amount?: string } | null
	parcels?: Parcel[]
	parcels_editable?: boolean
	record?: { label: string; url: string } | null
	printer_label?: string | null
	pickup?: {
		can_book: boolean
		booked_for: string | null
		job_number: string | null
		unconfirmed: boolean
		date: string
		from: string
		to: string
		time_zone?: string
	} | null
}

interface CourierService {
	id: string
	provider: string
	carrier: string
	service: string
	amount: number
	formatted_amount: string
	preferred: boolean
}

const props = defineProps<{ fulfillment: string; courier: Courier; open: boolean }>()
const emit = defineEmits<{ changed: [] }>()

const booking = ref(false)
const saving = ref(false)
const printing = ref(false)
const pickupOpen = ref(false)
const pickup = ref({ date: '', from: '', to: '', instructions: '' })
const chosenId = ref('')
const parcels = ref<Parcel[]>([])
// the parcel was changed since the prices were fetched
const stale = ref(false)

const services = createResource({
	url: 'shop.api.fulfillment.get_courier_services',
	onSuccess: (data: CourierService[]) => {
		stale.value = false
		chosenId.value = (data.find((row) => row.id === chosenId.value) || data.find((row) => row.preferred) || data[0])?.id || ''
	},
})
const rows = computed<CourierService[]>(() => services.data || [])
const chosen = computed(() => rows.value.find((row) => row.id === chosenId.value) || null)

const nextStep = computed(() => {
	if (props.courier.can_book)
		return 'Book courier: check the packed box\'s size and weight, choose the service and book it. Booking is free.'
	if (props.courier.can_print_label && !props.courier.labels)
		return 'Print label: the courier charges for the label now. Print it and stick it on the parcel.'
	const shipped = 'The order shows as shipped when the courier scans it.'
	if (props.courier.pickup?.booked_for && !props.courier.pickup.unconfirmed)
		return `Have the parcel ready for the pickup: ${pickupLine.value}. ${shipped}`
	if (props.courier.labels && props.courier.pickup)
		return `Hand the parcel to the courier: drop it off, or press Book pickup to have it collected. ${shipped}`
	if (props.courier.labels) return `Hand the parcel to the courier. ${shipped}`
	return ''
})

const canBookPickup = computed(
	() => props.open && !!props.courier.pickup?.can_book && !props.courier.pickup.job_number,
)

function day(value: string) {
	return new Date(`${value}T00:00:00`).toLocaleDateString(undefined, {
		weekday: 'short',
		day: 'numeric',
		month: 'short',
	})
}

// "09:00" shown as 9:00 am
function clock(value: string) {
	const [hours, minutes] = value.split(':').map(Number)
	return `${hours % 12 || 12}:${String(minutes).padStart(2, '0')} ${hours < 12 ? 'am' : 'pm'}`
}

function isoDate(date: Date) {
	return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

// the next ten weekdays, and the booked or suggested day
const dayOptions = computed(() => {
	const options: { label: string; value: string }[] = []
	const today = new Date()
	for (let offset = 0; options.length < 10 && offset < 21; offset++) {
		const date = new Date(today.getFullYear(), today.getMonth(), today.getDate() + offset)
		if (date.getDay() === 0 || date.getDay() === 6) continue
		const value = isoDate(date)
		const prefix = offset === 0 ? 'Today, ' : offset === 1 ? 'Tomorrow, ' : ''
		options.push({ label: `${prefix}${day(value)}`, value })
	}
	if (pickup.value.date && !options.some((option) => option.value === pickup.value.date))
		options.unshift({ label: day(pickup.value.date), value: pickup.value.date })
	return options
})

// every half hour from 7 am to 7 pm
const timeOptions = computed(() => {
	const options: { label: string; value: string }[] = []
	for (let minutes = 7 * 60; minutes <= 19 * 60; minutes += 30) {
		const value = `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
		options.push({ label: clock(value), value })
	}
	for (const chosen of [pickup.value.from, pickup.value.to])
		if (chosen && !options.some((option) => option.value === chosen)) options.push({ label: clock(chosen), value: chosen })
	return options.sort((a, b) => a.value.localeCompare(b.value))
})

const pickupLine = computed(() => {
	const booked = props.courier.pickup
	if (!booked?.booked_for) return ''
	if (booked.unconfirmed) return `${day(booked.booked_for)}: the booking got no answer, so check it with the courier`
	const hours = booked.booked_for === booked.date ? `, ${clock(booked.from)} to ${clock(booked.to)}` : ''
	return `${day(booked.booked_for)}${hours}${booked.job_number ? ` · job ${booked.job_number}` : ''}`
})

function errorMessage(error: unknown, fallback: string) {
	const messages = (error as { messages?: string[] } | null)?.messages
	return messages?.[0] || fallback
}

function round(value: number) {
	return Math.round((Number(value) || 0) * 1000) / 1000
}

function parcelLine(parcel: Parcel) {
	const size = `${round(parcel.length)} × ${round(parcel.width)} × ${round(parcel.height)} cm, ${round(parcel.weight)} kg`
	return parcel.count > 1 ? `${parcel.count} × ${size}` : size
}

function addParcel() {
	const last = parcels.value[parcels.value.length - 1]
	parcels.value.push(last ? { ...last, count: 1 } : { length: 0, width: 0, height: 0, weight: 0, count: 1 })
	stale.value = true
}

function removeParcel(index: number) {
	parcels.value.splice(index, 1)
	stale.value = true
}

function parcelsReady() {
	return parcels.value.every((row) => row.length > 0 && row.width > 0 && row.height > 0 && row.weight > 0)
}

function loadServices(withParcels = false) {
	if (withParcels && !parcelsReady()) {
		toast.error('Give each parcel its length, width, height and weight')
		return
	}
	// a refusal shows in the dialog from services.error
	services
		.submit({
			fulfillment: props.fulfillment,
			...(withParcels && props.courier.parcels_editable ? { parcels: parcels.value } : {}),
		})
		?.catch?.(() => {})
}

function openBooking() {
	chosenId.value = ''
	parcels.value = (props.courier.parcels || []).map((row) => ({ ...row }))
	stale.value = false
	booking.value = true
	loadServices()
}

function confirmBook() {
	if (!chosen.value || stale.value) return
	const service = chosen.value
	const parcelText = props.courier.parcels_editable
		? parcels.value.map(parcelLine).join(', ')
		: (props.courier.parcels || []).map(parcelLine).join(', ')
	dialog.confirm({
		title: 'Book courier',
		message: `Book ${service.service} for ${service.formatted_amount}? Parcel: ${parcelText}. Booking is free; the courier charges when you print the label.`,
		confirmLabel: 'Book',
		onConfirm: book,
	})
}

async function book() {
	if (!chosen.value) return
	saving.value = true
	try {
		await call('shop.api.fulfillment.book_courier', {
			fulfillment: props.fulfillment,
			service_id: chosen.value.id,
			...(props.courier.parcels_editable ? { parcels: parcels.value } : {}),
		})
		booking.value = false
		toast.success(`Booked with ${chosen.value.service}. Next: print the label.`)
		emit('changed')
	} catch (error) {
		toast.error(errorMessage(error, 'Could not book the courier'))
	} finally {
		saving.value = false
	}
}

function openPickup() {
	const state = props.courier.pickup
	pickup.value = { date: state?.date || '', from: state?.from || '09:00', to: state?.to || '17:00', instructions: '' }
	pickupOpen.value = true
}

function confirmPickup() {
	const { date, from, to } = pickup.value
	if (!date || !from || !to || from >= to) {
		toast.error('Give the pickup a date and a time window that ends after it starts')
		return
	}
	dialog.confirm({
		title: 'Book pickup',
		message: `Book ${props.courier.provider || 'the courier'} to collect the parcel on ${day(date)} between ${clock(from)} and ${clock(to)}${props.courier.pickup?.time_zone ? `, ${props.courier.pickup.time_zone}` : ''}?`,
		confirmLabel: 'Book pickup',
		onConfirm: () => bookPickup(false),
	})
}

async function bookPickup(again: boolean) {
	saving.value = true
	try {
		const result = (await call('shop.api.fulfillment.book_pickup', {
			fulfillment: props.fulfillment,
			pickup_date: pickup.value.date,
			pickup_from: pickup.value.from,
			pickup_to: pickup.value.to,
			instructions: pickup.value.instructions,
			book_again: again ? 1 : 0,
		})) as { confirm?: string }
		if (result.confirm) {
			dialog.confirm({
				title: 'Book pickup again?',
				message: result.confirm,
				confirmLabel: 'Book again',
				onConfirm: () => bookPickup(true),
			})
			return
		}
		pickupOpen.value = false
		toast.success('Pickup booked')
		emit('changed')
	} catch (error) {
		toast.error(errorMessage(error, 'Could not book the pickup'))
	} finally {
		saving.value = false
	}
}

function labelUrl(index: number) {
	const query = new URLSearchParams({ fulfillment: props.fulfillment, index: String(index) })
	return `/api/method/shop.api.fulfillment.label?${query}`
}

function printerLabelUrl() {
	return `/api/method/shop.api.fulfillment.printer_label?${new URLSearchParams({ fulfillment: props.fulfillment })}`
}

function openPrinterLabel(tab: Window | null = null) {
	if (tab) tab.location.href = printerLabelUrl()
	else window.open(printerLabelUrl(), '_blank')
}

function openLabels(count = props.courier.labels, tab: Window | null = null) {
	for (let index = 0; index < count; index++) {
		if (index === 0 && tab) tab.location.href = labelUrl(0)
		else window.open(labelUrl(index), '_blank')
	}
}

function confirmPrint() {
	dialog.confirm({
		title: 'Print label',
		message: 'Buy the label? The courier charges for it now. Opening it again later is free.',
		confirmLabel: 'Print label',
		onConfirm: async () => {
			// opened now, while the click allows it, and pointed at the label once it is bought
			const tab = window.open('', '_blank')
			printing.value = true
			try {
				const result = (await call('shop.api.fulfillment.print_label', {
					fulfillment: props.fulfillment,
				})) as { labels: string[]; printer_label?: string | null }
				if (result.printer_label) openPrinterLabel(tab)
				else if (result.labels.length) openLabels(result.labels.length, tab)
				else tab?.close()
				toast.success('Label printed')
				emit('changed')
			} catch (error) {
				tab?.close()
				toast.error(errorMessage(error, 'Could not print the label'))
			} finally {
				printing.value = false
			}
		},
	})
}
</script>
