"""Delivery Note picking progress shared by the scanner and Desk Stock Logs."""

import frappe
from frappe import _
from frappe.utils import flt

from warehouse_manager.stock_queries import active_log

CARTON_UOMS = {"ctn", "carton", "cartons"}


def get_delivery_note_progress(delivery_note, item_code=None, exclude_log=None, for_update=False):
	"""Compare picked cartons in the same unit as the Delivery Note target."""
	params = {"delivery_note": delivery_note, "item": item_code, "exclude_log": exclude_log}
	lock = "FOR UPDATE" if for_update else ""
	lines = frappe.db.sql(f"""
		SELECT item_code, item_name, uom, stock_uom, qty, stock_qty, conversion_factor
		FROM `tabDelivery Note Item`
		WHERE parent = %(delivery_note)s AND qty > 0
			AND (%(item)s IS NULL OR item_code = %(item)s)
		ORDER BY idx {lock}
	""", params, as_dict=True)
	groups = {}
	for line in lines:
		groups.setdefault(line.item_code, []).append(line)

	logs = frappe.db.sql(f"""
		SELECT sl.item, sl.qty, sl.uom FROM `tabStock Log` sl
		WHERE sl.delivery_note = %(delivery_note)s AND sl.type = 'Out' AND {active_log('sl')}
			AND (%(item)s IS NULL OR sl.item = %(item)s)
			AND (%(exclude_log)s IS NULL OR sl.name != %(exclude_log)s)
		{lock}
	""", params, as_dict=True)
	logs_by_item = {}
	for log in logs:
		logs_by_item.setdefault(log.item, []).append(log)

	progress = {}
	for code, item_lines in groups.items():
		item = frappe.get_cached_doc("Item", code)
		if not item.is_stock_item:
			continue
		target = get_item_target(item, item_lines)
		picked = logs_by_item.get(code, [])
		target.update(
			scanned_qty=flt(sum(carton_quantity(target, log.qty, log.uom) for log in picked), 6),
			scanned_cartons=len(picked),
		)
		progress[code] = target
	return progress


def get_item_target(item, lines):
	stock_uom = lines[0].stock_uom or item.stock_uom
	units = {(line.uom or stock_uom) for line in lines}
	carton_target = all(unit.casefold() in CARTON_UOMS for unit in units)
	unit = next(iter(units)) if len(units) == 1 else stock_uom
	if carton_target:
		unit = "CTN"

	factors = {stock_uom: 1}
	factors.update({row.uom: flt(row.conversion_factor) for row in item.uoms if row.conversion_factor})
	factors[stock_uom] = 1
	for line in lines:
		line_unit = line.uom or stock_uom
		factor = flt(line.conversion_factor) or flt(line.stock_qty) / flt(line.qty)
		if factor > 0 and line_unit != stock_uom:
			factors[line_unit] = factor

	if carton_target or len(units) == 1:
		quantity = sum(flt(line.qty) for line in lines)
	else:
		quantity = sum(flt(line.stock_qty) or flt(line.qty) * factors.get(line.uom or stock_uom, 0)
			for line in lines)
	if carton_target and any(flt(line.qty) % 1 for line in lines):
		frappe.throw(_("Delivery Note carton quantities must be whole numbers for Item {0}.").format(item.name))

	return {
		"item_code": item.name,
		"item_name": lines[0].item_name or item.item_name,
		"qty": flt(quantity, 6),
		"uom": unit,
		"stock_uom": stock_uom,
		"carton_target": carton_target,
		"factors": factors,
	}


def carton_quantity(target, packing_qty, packing_uom):
	if target["carton_target"]:
		return 1
	stock_uom = target["stock_uom"]
	packing_uom = packing_uom or stock_uom
	qty = flt(packing_qty)
	# A carton-based stock unit represents the physical carton. Label contents
	# are a separate quantity and may also be entered in another unit.
	if packing_uom.casefold() in CARTON_UOMS:
		qty = 1
	if packing_uom == target["uom"]:
		return qty
	factors = target["factors"]
	if stock_uom.casefold() in CARTON_UOMS:
		stock_qty = 1
	else:
		stock_qty = qty * factors.get(packing_uom, 0)
	target_factor = factors.get(target["uom"], 0)
	if stock_qty <= 0 or target_factor <= 0:
		frappe.throw(_("Set a UOM conversion between {0} and {1} for Item {2} before picking this carton.").format(
			packing_uom, target["uom"], target["item_code"]
		))
	return stock_qty / target_factor


def scanner_progress(progress):
	"""Return the picking quantities and carton count without conversion internals."""
	return {field: progress[field] for field in
		("item_code", "item_name", "qty", "uom", "scanned_qty", "scanned_cartons")}
