"""Persist scanner sessions without requiring a Desk login."""

from uuid import UUID

import frappe
from frappe import _
from frappe.utils import now_datetime


def validate_session_key(key):
	try:
		return str(UUID(str(key)))
	except (ValueError, TypeError, AttributeError):
		frappe.throw(_("Invalid scanner session ID. Start a new lot or dispatch."))


def lock_scan_session(key, mode, source_type=None, supplier=None, customer=None):
	# Older scanner clients keep working; new clients always supply a UUID.
	if not key:
		return None
	key = validate_session_key(key)
	if not frappe.db.exists("Warehouse Scan Session", key):
		frappe.get_doc({
			"doctype": "Warehouse Scan Session", "session_key": key,
			"mode": mode, "status": "Open", "source_type": source_type if mode == "In" else None,
			"supplier": supplier if mode == "In" else None,
			"customer": customer if mode == "In" else None,
		}).insert(ignore_permissions=True, ignore_if_duplicate=True)
	rows = frappe.db.sql(
		"SELECT mode, status, source_type, supplier, customer FROM `tabWarehouse Scan Session` WHERE name = %s FOR UPDATE",
		(key,), as_dict=True,
	)
	session = rows[0]
	if session.status != "Open" or session.mode != mode:
		frappe.throw(_("This scan session is closed or belongs to another mode. Start a new session."))
	if mode == "In" and any((session.get(field) or "") != (value or "") for field, value in (
		("source_type", source_type), ("supplier", supplier), ("customer", customer),
	)):
		frappe.throw(_("This lot has a different source or partner. Close the lot before changing it."))
	return key


@frappe.whitelist(allow_guest=True)
def get_scan_session(session_key, token=None):
	from warehouse_manager.api import validate_token

	validate_token(token)
	return get_scan_session_summary(validate_session_key(session_key))


def get_scan_session_summary(key, for_update=False):
	lock = "FOR UPDATE" if for_update else ""
	sessions = frappe.db.sql(f"""
		SELECT mode, status, source_type, supplier, customer
		FROM `tabWarehouse Scan Session` WHERE name = %s {lock}
	""", (key,), as_dict=True)
	if not sessions:
		return None
	session = sessions[0]
	rows = frappe.db.sql(f"""
		SELECT item, qty, type, carton_no, customer FROM `tabStock Log`
		WHERE scan_session = %s AND IFNULL(movement_status, 'Logged') != 'Cancelled'
		ORDER BY COALESCE(scan_time, creation), creation, name {lock}
	""", (key,), as_dict=True)
	items = {}
	customer_cartons = {}
	for row in rows:
		if row.item not in items:
			items[row.item] = {
				"item": row.item,
				"name": frappe.get_cached_value("Item", row.item, "item_name") or row.item,
				"qty": 0, "scans": 0,
			}
		items[row.item]["qty"] += row.qty or 0
		items[row.item]["scans"] += 1
		if row.type == "Out" and row.customer:
			customer_cartons[row.customer] = customer_cartons.get(row.customer, 0) + 1
	return {"session_key": key, "mode": session.mode, "status": session.status,
		"source_type": session.source_type, "supplier": session.supplier, "customer": session.customer,
		"items": list(items.values()), "cartons": len(rows),
		"outbound_cartons": [row.carton_no for row in rows if row.type == "Out"],
		"customer_cartons": customer_cartons}


@frappe.whitelist(allow_guest=True)
def close_scan_session(session_key, token=None):
	from warehouse_manager.api import validate_token

	validate_token(token)
	key = validate_session_key(session_key)
	rows = frappe.db.sql("SELECT status FROM `tabWarehouse Scan Session` WHERE name = %s FOR UPDATE", (key,))
	if rows and rows[0][0] == "Open":
		frappe.db.set_value("Warehouse Scan Session", key, {"status": "Closed", "closed_at": now_datetime()})
	return {"status": "success"}
