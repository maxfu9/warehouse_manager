"""Authorization for stock movements through the warehouse scanner."""

from urllib.parse import unquote

import frappe
from frappe import _

WAREHOUSE_SCANNER_ROLES = {"Stock User", "Stock Manager", "System Manager"}


def can_use_warehouse_scanner(user):
	return user != "Guest" and bool(WAREHOUSE_SCANNER_ROLES.intersection(frappe.get_roles(user)))


def require_warehouse_operator():
	user = frappe.session.user
	if user == "Guest":
		frappe.throw(_("Sign in to ERPNext to use the warehouse scanner."), frappe.PermissionError)
	if not can_use_warehouse_scanner(user):
		frappe.throw(_("Your ERPNext account does not have access to the warehouse scanner."), frappe.PermissionError)
	if getattr(frappe.local, "request", None):
		expected_user = frappe.get_request_header("X-Warehouse-Operator")
		if expected_user and unquote(expected_user) != user:
			frappe.throw(_("The ERPNext account changed. Reload the scanner."), frappe.PermissionError)
	return user
