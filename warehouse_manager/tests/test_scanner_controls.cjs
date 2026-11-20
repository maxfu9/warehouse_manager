const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../www/scanner.html'), 'utf8');
const script = source.match(/<script>\s*([\s\S]*?)<\/script>/)[1];
new vm.Script(script);
function extract(start, end) {
    return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
}
const calls = [];
const nodes = new Map();
const makeNode = () => ({children: [], style: {}, append(...children) { this.children.push(...children); },
    replaceChildren() { this.children = []; }, addEventListener(event, action) { this[event] = action; }});
const context = vm.createContext({
    stockMode: 'In', activeDN: {dn_id: 'DN-OLD'},
    getServerSessionKey: mode => `session-${mode}`,
    suppliersData: ["Ahmed's Trading", '<Example & Co>'], customersData: ["Customer's Name"],
    document: {getElementById(id) { if (!nodes.has(id)) nodes.set(id, makeNode()); return nodes.get(id); }, createElement: makeNode},
    processWorkflowLog: (...args) => calls.push(args)
});
vm.runInContext(extract('function buildStockLogPayload(', 'async function handleStockLog('), context);
assert.equal(vm.runInContext("buildStockLogPayload('CRT', {mode: 'In', delivery_note: 'DN-OLD'}).delivery_note", context), null);
context.stockMode = 'Out';
assert.equal(vm.runInContext("buildStockLogPayload('CRT', {mode: 'Out'}).delivery_note", context), null);
context.stockMode = 'Delivery';
assert.equal(vm.runInContext("buildStockLogPayload('CRT', {mode: 'Out'}).delivery_note", context), 'DN-OLD');
assert.equal(vm.runInContext("'manager_token' in buildStockLogPayload('CRT', {mode: 'Out'})", context), false);
vm.runInContext(extract('function renderMetadataList(', 'function buildStockLogPayload('), context);
vm.runInContext("renderMetadataList('Supplier')", context);
const row = nodes.get('metadata-results').children[0];
assert.equal(row.children[0].textContent, "Ahmed's Trading");
row.click();
assert.deepEqual(calls[0], ['Supplier', "Ahmed's Trading"]);
console.log('Scanner syntax, mode isolation, apostrophes, and literal party names passed.');

async function testDispatchRecovery() {
    const sessionKey = 'example-session';
    const storage = new Map([['scanner_server_session_Out', sessionKey]]);
    const session = {
        mode: 'Out', status: 'Open', cartons: 2, outbound_cartons: ['CTN-1', 'CTN-2'],
        items: [{item: 'ITEM', scans: 2, qty: 96}], customer_cartons: {Customer: 2}
    };
    let sentUndo;
    const dispatch = vm.createContext({
        scannerStorage: {
            getItem: key => storage.get(key),
            setItem: (key, value) => storage.set(key, String(value)),
            removeItem: key => storage.delete(key)
        },
        document: {getElementById: () => ({style: {}, classList: {remove() {}}})},
        URLSearchParams,
        scannerIdentity: {warehouse_allowed: true},
        stockMode: 'Delivery', activeDN: {dn_id: 'MAT-DN-2027-0001'},
        dnChecklist: {}, dnMatchCount: 0, dnTotalCount: 0,
        activeCustomer: 'Customer', mappingCount: 0,
        lastScanData: {stock_log: 'LOG-2', scan_session: sessionKey}, scanRequestInFlight: false,
        sessionItems: {}, outboundSessionCartons: [], truckTotal: 0, sessionRestoreInFlight: false,
        getSummaryScope: () => 'Out',
        fetchSession: async (url, options) => {
            if (options?.method === 'POST') {
                sentUndo = JSON.parse(options.body);
                return {ok: true, json: async () => ({message: {
                    status: 'success', delivery_note: 'MAT-DN-2027-0001',
                    delivery_progress: {item_code: 'ITEM', qty: 96, uom: 'Set', scanned_qty: 48, scanned_cartons: 1},
                    session: {...session, cartons: 1, outbound_cartons: ['CTN-1'],
                        items: [{item: 'ITEM', scans: 1, qty: 48}], customer_cartons: {Customer: 1}}
                }})};
            }
            return {ok: true, json: async () => ({message: session})};
        },
        renderSessionBadges() {}, renderTruckSummary() {}, updateDNBadge() {}, renderChecklist() {},
        addToHistory() {}, showStatus() {}, resetSummaryState() {},
    });
    vm.runInContext(extract('function applySavedSession(', 'async function closeServerSession('), dispatch);
    vm.runInContext(extract('function deliveryNoteIdFromScan(', 'function checkDeliveryCompletion('), dispatch);
    assert.equal(vm.runInContext("deliveryNoteIdFromScan('MAT-DN-2027-0001')", dispatch), 'MAT-DN-2027-0001');
    assert.equal(vm.runInContext("deliveryNoteIdFromScan('ITEM|CTN-2|48')", dispatch), null);
    await vm.runInContext('restoreServerSession()', dispatch);
    assert.equal(dispatch.truckTotal, 2);
    assert.equal(dispatch.mappingCount, 2);
    assert.deepEqual(dispatch.outboundSessionCartons, ['CTN-1', 'CTN-2']);
    await vm.runInContext('undoLastScan()', dispatch);
    assert.deepEqual(sentUndo, {stock_log: 'LOG-2', session_key: sessionKey});
    assert.equal(dispatch.truckTotal, 1);
    assert.equal(dispatch.mappingCount, 1);
    assert.deepEqual(dispatch.outboundSessionCartons, ['CTN-1']);
    assert.equal(dispatch.dnMatchCount, 0);
    assert.equal(vm.runInContext('formatDeliveryProgress(dnChecklist.ITEM)', dispatch), '48 / 96 Set · 1 CTN picked');
    assert.equal(dispatch.lastScanData, null);
    console.log('Delivery Note IDs, dispatch restore, and exact scan reversal passed.');
}

async function testLoginAndHandoff() {
    const stored = new Map();
    const storage = {
        getItem: key => stored.get(key),
        setItem: (key, value) => stored.set(key, value),
        removeItem: key => stored.delete(key),
    };
    let request;
    let authError;
    const login = vm.createContext({
        Headers, storage, deviceSessionKeys: new Set(['scanner_server_session_Out']),
        scannerIdentity: {user: 'noted@example.test', csrf_token: 'csrf-test'},
        fetch: async (url, options) => {
            request = {url, options};
            return {ok: false, status: 403};
        },
        showScannerLogin: message => { authError = message; },
        stopScanner() {},
    });
    vm.runInContext(extract('function createScannerStorage(', 'function showScannerLogin('), login);
    vm.runInContext(extract('async function scannerFetch(', 'async function switchScannerOperator('), login);
    vm.runInContext(`
        const first = createScannerStorage(storage, 'first', false);
        const second = createScannerStorage(storage, 'second', false);
        const attendance = createScannerStorage(storage, null, true);
        first.setItem('scanner_server_session_Out', 'handoff-session');
        first.setItem('scanner_active_dn', 'first-user-note');
    `, login);
    assert.equal(vm.runInContext("second.getItem('scanner_server_session_Out')", login), 'handoff-session');
    assert.equal(vm.runInContext("second.getItem('scanner_active_dn')", login), undefined);
    assert.equal(vm.runInContext("attendance.getItem('scanner_server_session_Out')", login), undefined);
    await vm.runInContext("scannerFetch('/api/method/warehouse_manager.api.handle_stock_log', {method: 'POST'}, true)", login);
    assert.equal(request.options.headers.get('X-Frappe-CSRF-Token'), 'csrf-test');
    assert.equal(request.options.headers.get('X-Warehouse-Operator'), 'noted%40example.test');
    assert.equal(login.scannerIdentity, null);
    assert.match(authError, /Sign in again/);
    console.log('ERPNext session headers, stale login, and shared-device handoff passed.');
}

Promise.all([testDispatchRecovery(), testLoginAndHandoff()]).catch(error => {
    console.error(error);
    process.exitCode = 1;
});
