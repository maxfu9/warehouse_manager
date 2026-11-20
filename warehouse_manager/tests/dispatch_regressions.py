"""Scanner dispatch and reversal integration test using temporary tables."""

from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import now_datetime

from warehouse_manager import api
from warehouse_manager.dispatch import CARTON_UOMS
from warehouse_manager.scanner_access import require_warehouse_operator
from warehouse_manager.scanner_sessions import close_scan_session, get_scan_session


def run():
	item = next(
		(row for row in frappe.get_all("Item", {"disabled": 0, "is_stock_item": 1}, ["name", "stock_uom"])
			if row.stock_uom and row.stock_uom.casefold() not in CARTON_UOMS),
		None,
	)
	customer = frappe.db.get_value("Customer", {}, "name")
	assert item and customer, "Test site needs a stock item with a non-carton UOM and a customer."
	shortcut_file = (Path(__file__).resolve().parents[1] /
		"warehouse_management_hub/workspace/europlast_stock_log/europlast_stock_log.json")
	workspace = frappe.get_doc(frappe.parse_json(shortcut_file.read_text(encoding="utf-8")))
	assert workspace.shortcuts[0].url == "/stock-scanner"
	assert frappe.get_meta("Workspace Shortcut").has_field("url")
	operator = require_warehouse_operator()
	check_guest_cannot_post_stock()

	tables = []
	try:
		for name in ("Stock Log", "Warehouse Scan Session", "Carton QR", "Delivery Note",
				"Delivery Note Item", "Version", "Series"):
			ddl = frappe.db.sql(f"SHOW CREATE TABLE `tab{name}`")[0][1]
			# Compressed persistent-table options cannot be used for temporary tables.
			schema = ddl.rsplit(") ENGINE=", 1)[0]
			frappe.db.sql(schema.replace("CREATE TABLE", "CREATE TEMPORARY TABLE", 1) + ") ENGINE=InnoDB")
			tables.append(name)
		with patch.object(frappe, "publish_realtime"), patch.object(frappe, "log_error") as errors:
			try:
				check_picking_and_undo(item, customer, operator)
			except Exception as error:
				if errors.call_args:
					error.add_note(str(errors.call_args.args[0]))
				raise
		return {"status": "passed", "checks": "Authenticated attribution, guest denial, receipt, dispatch, session restore, exact undo"}
	finally:
		frappe.db.rollback()
		for name in reversed(tables):
			frappe.db.sql(f"DROP TEMPORARY TABLE `tab{name}`")


def check_guest_cannot_post_stock():
	operator = frappe.session.user
	frappe.session.user = "Guest"
	try:
		api.handle_stock_log(manager_token="legacy-token", scan_data="WM-GUEST-TEST", log_type="In")
	except frappe.PermissionError:
		pass
	else:
		raise AssertionError("Guest warehouse write was accepted")
	finally:
		frappe.session.user = operator


def check_picking_and_undo(item, customer, operator):
	stamp = now_datetime()
	prefix = f"WM-TEST-{uuid4().hex[:8]}"
	notes = [f"{prefix}-sets", f"{prefix}-cartons"]
	for note, unit, qty, factor in ((notes[0], item.stock_uom, 96, 1), (notes[1], "Carton", 1, 48)):
		frappe.get_doc({
			"doctype": "Delivery Note", "name": note, "customer": customer, "docstatus": 1,
			"creation": stamp, "modified": stamp,
		}).db_insert()
		frappe.get_doc({
			"doctype": "Delivery Note Item", "name": f"{note}-1", "parent": note, "parenttype": "Delivery Note",
			"parentfield": "items", "idx": 1, "item_code": item.name, "stock_uom": item.stock_uom,
			"uom": unit, "qty": qty, "conversion_factor": factor, "stock_qty": qty * factor,
			"creation": stamp, "modified": stamp,
		}).db_insert()
	inbound, outbound = str(uuid4()), str(uuid4())
	cartons = [f"{prefix}-{index}" for index in range(1, 5)]
	for carton in cartons:
		result = api.handle_stock_log(
			scan_data=f"{item.name}|{carton}|48", log_type="In",
			source_type="Production", session_key=inbound, recorded_by="Guest",
		)
		assert result["status"] == "success", result
		assert frappe.db.get_value("Carton QR", carton, "status") == "In Stock"
		assert frappe.db.get_value("Stock Log", result["stock_log"], "recorded_by") == operator
	assert get_scan_session(inbound)["cartons"] == 4
	assert api.get_delivery_note_details(dn_id=notes[0])["items"][item.name]["qty"] == 96

	def pick(carton, note=None):
		return api.handle_stock_log(
			scan_data=carton, log_type="Out", customer=customer,
			delivery_note=note, session_key=outbound,
		)

	def undo(result):
		return api.revert_stock_log(stock_log=result["stock_log"], session_key=outbound)

	first = pick(cartons[0], notes[0])
	assert first["status"] == "success", first
	second = pick(cartons[1], notes[0])
	assert second["status"] == "success", second
	assert first["delivery_progress"]["scanned_qty"] == 48
	assert second["delivery_progress"]["scanned_qty"] == 96
	assert second["delivery_progress"]["scanned_cartons"] == 2
	assert frappe.db.get_value("Stock Log", second["stock_log"], "recorded_by") == operator
	assert api.get_delivery_note_details(dn_id=notes[0], include_completed=1)["complete"]
	assert get_scan_session(outbound)["outbound_cartons"] == cartons[:2]
	frappe.db.commit()  # All modified documents are in temporary tables.
	over_pick = pick(cartons[3], notes[0])
	assert over_pick["status"] == "error" and "remain" in over_pick["message"], over_pick
	assert frappe.db.get_value("Carton QR", cartons[3], "status") == "In Stock"
	reversal = undo(second)
	assert reversal["carton_status"] == "In Stock"
	assert reversal["delivery_progress"]["scanned_qty"] == 48
	assert reversal["session"]["outbound_cartons"] == cartons[:1]
	assert reversal["session"]["customer_cartons"] == {customer: 1}
	assert undo(second)["session"]["cartons"] == 1
	audit = frappe.db.get_value("Stock Log", second["stock_log"],
		["movement_status", "recorded_by", "reversed_by", "reversed_at"], as_dict=True)
	assert audit.movement_status == "Cancelled"
	assert audit.recorded_by == operator and audit.reversed_by == operator and audit.reversed_at
	assert not api.get_delivery_note_details(dn_id=notes[0])["complete"]
	retry_pick = pick(cartons[1], notes[0])
	assert retry_pick["status"] == "success", retry_pick
	assert retry_pick["stock_log"] != second["stock_log"]
	assert undo(second)["session"]["cartons"] == 2
	assert frappe.db.get_value("Stock Log", retry_pick["stock_log"], "movement_status") == "Logged"
	assert undo(retry_pick)["session"]["cartons"] == 1

	carton_pick = pick(cartons[2], notes[1])
	assert carton_pick["delivery_progress"]["scanned_qty"] == 1
	assert carton_pick["delivery_progress"]["uom"] == "CTN"
	manual = pick(cartons[3])
	assert manual["status"] == "success", manual
	assert undo(manual)["session"]["cartons"] == 2
	assert close_scan_session(outbound)["status"] == "success"
	assert get_scan_session(outbound)["status"] == "Closed"
