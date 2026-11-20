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
const nodes = new Map();
const makeNode = () => ({children: [], style: {}, replaceChildren(...children) { this.children = children; }});
const context = vm.createContext({
    stockMode: 'In', activeDN: {dn_id: 'DN-OLD'},
    getServerSessionKey: mode => `session-${mode}`,
    document: {getElementById(id) { if (!nodes.has(id)) nodes.set(id, makeNode()); return nodes.get(id); }, createElement: makeNode},
});
vm.runInContext(extract('function buildStockLogPayload(', 'async function handleStockLog('), context);
assert.equal(vm.runInContext("buildStockLogPayload('CRT', {mode: 'In', delivery_note: 'DN-OLD'}).delivery_note", context), null);
context.stockMode = 'Out';
assert.equal(vm.runInContext("buildStockLogPayload('CRT', {mode: 'Out'}).delivery_note", context), null);
context.stockMode = 'Delivery';
assert.equal(vm.runInContext("buildStockLogPayload('CRT', {mode: 'Out'}).delivery_note", context), 'DN-OLD');
assert.equal(vm.runInContext("'manager_token' in buildStockLogPayload('CRT', {mode: 'Out'})", context), false);
vm.runInContext(extract('function populateScannerChoices(', 'async function fetchMetadata('), context);
vm.runInContext("populateScannerChoices('supplier-list', [\"Ahmed's Trading\", '<Example & Co>'])", context);
assert.deepEqual(Array.from(nodes.get('supplier-list').children, option => option.value),
    ["Ahmed's Trading", '<Example & Co>']);
console.log('Scanner syntax, mode isolation, apostrophes, and literal party names passed.');

async function testEmployeeScanRouting() {
    const statuses = [];
    const posts = [];
    const attendanceCards = [];
    const notes = [];
    const productSelection = [];
    let activityOpen = false;
    let cartonInStock = false;
    const controls = vm.createContext({
        URLSearchParams, scannerReady: true, employeeView: 'scan', stockMode: 'In',
        attendanceOnly: false, pendingScanData: null,
        isScanningBlocked: false, scanRequestInFlight: false, sessionRestoreInFlight: false,
        lastScanAt: 0, lastScannedValue: '', lastDecodeTickAt: 0, scansSinceRestart: 0,
        employeeTaskBusy() { return controls.scanRequestInFlight; },
        document: {getElementById: id => ({
            style: {}, classList: {contains: name => id === 'activity-overlay' && name === 'open' && activityOpen},
        })},
        currentWorkflowScan: null,
        activeCustomer: 'Customer',
        getInboundSourceSelection: () => ({source_type: 'Purchase', supplier: "Ahmed's Trading"}),
        getOutboundGuardMessage: () => null,
        handleAttendance: async value => attendanceCards.push(value),
        deliveryNoteIdFromScan: value => value.startsWith('MAT-DN-') ? value : null,
        handleDeliveryVerification: async (value, note) => notes.push({value, note}),
        fetchSession: async () => ({ok: true, json: async () => ({message: [{
            carton_no: 'NEW-CARTON', current_status: cartonInStock ? 'In Stock' : 'New',
            item: cartonInStock ? 'ITEM' : 'Unknown', move_type: cartonInStock ? 'Out' : 'In',
        }]})}),
        handleStockLog: async (code, callback, params) => {
            posts.push({code, params});
            callback({status: 'success', item_name: 'Product', carton_no: 'NEW-CARTON', qty: 24, uom: 'Each'});
        },
        playSound() {}, vibrate() {}, addBlockedScan() {}, updateSessionStats() {}, showInboundScanCard() {},
        showOutboundScanCard() {},
        showWorkflow: status => productSelection.push(status.carton_no),
        showStatus: (title, reason) => statuses.push({title, reason}),
    });
    vm.runInContext(extract('function warehouseOverlayOpen(', 'function deliveryNoteIdFromScan('), controls);
    const scan = value => controls.onScanSuccess(value, null, true);
    controls.employeeView = 'choose';
    await scan('ITEM|NEW-CARTON|24');
    assert.equal(posts.length, 0);
    controls.employeeView = 'scan';
    await scan('MAT-DN-2026-0001');
    assert.equal(notes.length, 0);
    assert.match(statuses.at(-1).reason, /Choose Dispatch Cartons/);
    await scan('msqr1.employee-card');
    assert.equal(attendanceCards.length, 0);
    await scan('UNKNOWN-CARTON');
    assert.deepEqual(productSelection, ['NEW-CARTON']);
    await scan('ITEM|NEW-CARTON|24');
    assert.equal(posts[0].params.mode, 'In');
    assert.equal(posts[0].params.supplier, "Ahmed's Trading");
    controls.stockMode = 'Out';
    await scan('ITEM|NEW-CARTON|24');
    assert.equal(posts.length, 1);
    assert.match(statuses.at(-1).reason, /Receive this carton before dispatching/);
    cartonInStock = true;
    activityOpen = true;
    await scan('ITEM|NEW-CARTON|24');
    assert.equal(posts.length, 1);
    activityOpen = false;
    await scan('ITEM|NEW-CARTON|24');
    assert.equal(posts[1].params.mode, 'Out');
    assert.equal(posts[1].params.customer, 'Customer');
    controls.stockMode = 'Delivery';
    await controls.onScanSuccess('CUSTOM-ORDER', 'CUSTOM-ORDER', true);
    assert.deepEqual(notes, [{value: 'CUSTOM-ORDER', note: 'CUSTOM-ORDER'}]);
    controls.attendanceOnly = true;
    await scan('msqr1.employee-card');
    assert.deepEqual(attendanceCards, ['msqr1.employee-card']);
    console.log('Explicit task routing, receive source, manual Delivery Note, and attendance isolation passed.');
}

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

Promise.all([testEmployeeScanRouting(), testDispatchRecovery(), testLoginAndHandoff()]).catch(error => {
    console.error(error);
    process.exitCode = 1;
});
