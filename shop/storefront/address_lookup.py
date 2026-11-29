"""Addresses suggested in the storefront's address forms, from the provider chosen in Frappe's
Geolocation Settings. These endpoints let shoppers who aren't signed in use it, limited per visitor."""

import json

import frappe
import requests
from frappe.integrations.doctype.geolocation_settings import geolocation_settings
from frappe.rate_limiter import rate_limit

MIN_TEXT = 3
ATTRIBUTION = {
	"Photon": "Addresses © OpenStreetMap contributors",
	"Nomatim": "Addresses © OpenStreetMap contributors",
	"Geoapify": "Powered by Geoapify",
	"HERE": "Addresses © HERE",
	"Google Places": "Powered by Google",
}


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=90, seconds=60)
def suggest(text: str, country: str | None = None, session: str | None = None) -> dict:
	settings = frappe.get_cached_doc("Geolocation Settings")
	if not settings.enable_address_autocompletion:
		return {"enabled": False, "suggestions": []}

	reply = {"enabled": True, "suggestions": [], "attribution": ATTRIBUTION.get(settings.provider)}
	text = (text or "").strip()[:200]
	if len(text) < MIN_TEXT:
		return reply

	try:
		results = geolocation_settings.autocomplete(text, country=country, session_token=session)
	except requests.RequestException:
		return reply

	for result in results:
		value = json.loads(result["value"])
		detail = result.get("description") or ""
		suggestion = {"id": value.get("place_id") or f"{result['label']}|{detail}", "label": result["label"], "detail": detail}
		if not value.get("place_id"):
			suggestion["address"] = value
		reply["suggestions"].append(suggestion)
	return reply


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=30, seconds=60)
def address(id: str, session: str | None = None) -> dict:
	try:
		return geolocation_settings.get_address(id, session_token=session)
	except requests.RequestException:
		frappe.throw(frappe._("The address couldn't be looked up just now. Please type it in."))


def status() -> dict:
	settings = frappe.get_cached_doc("Geolocation Settings")
	return {
		"enabled": bool(settings.enable_address_autocompletion and settings.provider),
		"service": settings.provider,
		"settings_url": "/app/geolocation-settings",
	}
