# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class ShopCheckout(Document):
	def on_payment_authorized(self, status: str | None = None) -> str | None:
		"""Called by the payments app's gateway controllers once the payment succeeds."""
		from shop.storefront import online_payment

		return online_payment.paid(self.name, status)
