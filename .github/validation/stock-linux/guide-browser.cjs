// Linux hosted stock guide driver. All workload controls run through Chromium.
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const { createRequire } = require('node:module');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');

const origin = 'http://127.0.0.1:8000';
const api = '/api/distributed/v1';
const uuid = /^(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
const digestPattern = /^[a-f0-9]{64}$/;
const sha = (bytes) => createHash('sha256').update(bytes).digest('hex');
const root = path.resolve(process.argv[2] || '.');
const [mode, phase, project, privateDir, evidenceDir] = process.argv.slice(3);
const resumed = phase === 'resumed';
const evidence = { mode, phase, project };
let stage = 'configuration';

function match(response, route, method = 'GET') {
  return response.url() === origin + api + route && response.request().method() === method;
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: root,
    timeout: 35000,
    stdio: ['ignore', 'pipe', 'pipe'],
    ...options,
  });
  assert.equal(result.status, 0);
  return result.stdout.toString().trim();
}

function launcherUrl() {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'tachyron-browser-'));
  const handoff = path.join(scratch, 'url');
  const opener = path.join(scratch, 'open');
  try {
    fs.writeFileSync(
      opener,
      '#!/bin/sh\numask 077\nprintf "%s" "$1" > "$TACHYRON_BROWSER_HANDOFF"\n',
      { mode: 0o700, flag: 'wx' },
    );
    run('uv', [
      'run', '--locked', '--project', 'apps/server', '--extra', 'dev',
      'python', '-m', 'scripts.compose_launch', 'open-dashboard',
      '--mode', mode, '--project', project, '--config-dir', privateDir,
    ], { env: { ...process.env, BROWSER: opener, TACHYRON_BROWSER_HANDOFF: handoff } });
    const url = new URL(fs.readFileSync(handoff, 'utf8'));
    assert.equal(url.origin, origin);
    assert.match(url.hash, /^#distributed\?grant=[A-Za-z0-9_-]{43}$/);
    return url.href;
  } finally {
    fs.rmSync(handoff, { force: true });
    fs.rmSync(opener, { force: true });
    fs.rmdirSync(scratch);
  }
}

async function unauthorized() {
  const headers = { 'X-Tachyron-Request': '1' };
  const summary = await fetch(origin + api + '/summary', { headers });
  assert.equal(summary.status, 401);
  assert.equal(summary.headers.get('x-tachyron-deployment-mode'), mode);
  assert.deepEqual(await summary.json(), { detail: 'distributed_operator_required' });
  const result = await fetch(origin + api + '/results/00000000-0000-0000-0000-000000000000/0', { headers });
  assert.equal(result.status, 401);
  assert.equal(result.headers.get('x-tachyron-deployment-mode'), null);
  evidence.unauthenticated = { summary: 401, mode, result: 401 };
}

function summaryObserver(page) {
  let latest;
  const registered = new Set();
  page.on('response', async (response) => {
    if (!match(response, '/summary') || response.status() !== 200) return;
    try {
      const snapshot = await response.json();
      if (snapshot.observed_at_unix_seconds < latest?.observed_at_unix_seconds) return;
      latest = snapshot;
      for (const worker of snapshot.workers ?? []) {
        if (worker.incarnation && ['worker1', 'worker2'].includes(worker.identity)) {
          registered.add(worker.identity);
        }
      }
    } catch {
      // Request cancellation during navigation is expected. The bounded wait requires a newer response.
    }
  });
  return { latest: () => latest, registered };
}

async function waitFor(probe, timeout = 90000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await probe();
    if (value) return value;
    await delay(700);
  } while (Date.now() < deadline);
  assert.fail('observation timeout');
}

const button = (page, name) => page.getByRole('button', { name, exact: true });

async function goto(page, name) {
  await page.getByRole('navigation', { name: 'Distributed diagnostics' })
    .getByRole('link', { name, exact: true }).click();
}

async function unlock(page, token, context) {
  const target = launcherUrl();
  const exchange = page.waitForResponse((r) => match(r, '/dashboard-grant/redeem', 'POST'));
  const [redeemed] = await Promise.all([
    exchange,
    page.goto(target, { waitUntil: 'domcontentloaded' }),
  ]);
  assert.equal(redeemed.status(), 200);
  assert.equal((await redeemed.allHeaders())['cache-control'], 'no-store');
  const lock = button(page, 'Lock distributed workspace');
  await lock.waitFor();
  assert.equal(page.url(), origin + '/#distributed');
  assert.equal((await context.cookies()).length, 0);
  const cleared = await page.evaluate((secret) =>
    !JSON.stringify([Object.values(localStorage), Object.values(sessionStorage)]).includes(secret), token);
  assert.ok(cleared);
  if (!resumed) {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.getByLabel('Operator token').fill(token);
    const [authed] = await Promise.all([
      page.waitForResponse((r) => match(r, '/summary') && r.status() === 200),
      button(page, 'Unlock workspace').click(),
    ]);
    assert.equal((await authed.json()).mode, mode);
    await lock.waitFor();
  }
  evidence.access = { launcherGrant: true, grantRemoved: true, grantNoStore: true,
    refreshLocked: !resumed, manualEntry: !resumed };
}

async function control(page, name, route) {
  const [response] = await Promise.all([
    page.waitForResponse((r) => match(r, route, 'POST')),
    button(page, name).click(),
  ]);
  const body = await response.json();
  evidence.controls ??= [];
  const safeStatus = ['starting', 'stopping', 'auditing', 'accepted', 'rejected', 'indeterminate'];
  evidence.controls.push({ route, http: response.status(), status: safeStatus.includes(body.status) ? body.status : null });
  assert.equal(response.status(), 202);
  return body;
}

function taskRows(snapshot, workload) {
  return snapshot.rows.filter((row) => row.workload === workload && row.state === 'succeeded');
}

function rowEvidence(row) {
  assert.match(row.workload, uuid);
  assert.match(row.digest, digestPattern);
  return {
    workload: row.workload, ordinal: row.ordinal, state: row.state,
    worker: row.worker, revision: row.revision, attempt: row.attempt, digest: row.digest,
  };
}

function verifyPixels(filename, source) {
  const python = [
    'from hashlib import sha256',
    'from PIL import Image, ImageOps',
    'from sys import argv',
    'with Image.open(argv[1]) as image, Image.open(argv[2]) as original:',
    '    assert image.format == "PNG" and image.mode == "L" and image.size == (256, 256)',
    '    color = ImageOps.grayscale(original).getpixel((0, 0))',
    '    assert image.getextrema() == (color, color)',
    '    print(sha256(image.tobytes()).hexdigest())',
  ].join('\n');
  const digest = run('uv', [
    'run', '--locked', '--project', 'apps/server', '--extra', 'dev', 'python',
    '-c', python, filename, path.join(root, 'datasets', 'example', source),
  ]);
  assert.match(digest, digestPattern);
  return digest;
}

async function downloadResult(page, row, source) {
  await goto(page, 'Overview');
  const filename = phase + '-task-' + row.ordinal + '.png';
  const output = path.join(evidenceDir, filename);
  const route = '/results/' + row.workload + '/' + row.ordinal;
  const [response, download] = await Promise.all([
    page.waitForResponse((r) => match(r, route)),
    page.waitForEvent('download'),
    page.getByRole('list', { name: 'Latest observed task outcomes' }).getByRole('button', {
      name: 'Verify and download task ' + row.ordinal + ' from ' + row.workload, exact: true,
    }).click(),
  ]);
  assert.equal(response.status(), 200);
  const headers = await response.allHeaders();
  assert.equal(headers['content-type'], 'image/png');
  await download.saveAs(output);
  const digest = sha(fs.readFileSync(output));
  assert.equal(headers.etag, '"sha256-' + digest + '"');
  assert.equal(row.digest, digest);
  return {
    ...rowEvidence(row), filename, source, byteSha256: digest,
    pixelSha256: verifyPixels(output, source), etag: headers.etag,
  };
}

async function batch(page, observer, starting, prior) {
  assert.equal(starting.state, 'idle');
  assert.match(starting.batch_id, uuid);
  assert.deepEqual([...starting.enrolled].sort(), ['worker1', 'worker2']);
  if (resumed) assert.equal(starting.batch_id, prior.batchId);
  evidence.batchId = starting.batch_id;
  evidence.enrolled = starting.enrolled;

  stage = 'batch-admission-and-roster';
  await control(page, 'Start or resume batch', '/start');
  await goto(page, 'Workers & RPC');
  const completed = await waitFor(() => {
    const current = observer.latest();
    if (current?.state === 'completed' && taskRows(current, starting.batch_id).length === 2) return current;
  });
  assert.deepEqual(completed.states, { succeeded: 2 });
  const tasks = taskRows(completed, starting.batch_id).sort((a, b) => a.ordinal - b.ordinal);
  assert.deepEqual(tasks.map((row) => row.ordinal), [0, 1]);
  assert.ok(tasks.every((row) => starting.enrolled.includes(row.worker)));
  evidence.counts = completed.states;
  evidence.authenticatedWorkerSessions = [...observer.registered].sort();
  evidence.taskWorkers = [...new Set(tasks.map((row) => row.worker))].sort();
  stage = 'batch-output-verification';
  evidence.results = [];
  for (const [ordinal, source] of ['blue.jpg', 'red.png'].entries()) {
    evidence.results.push(await downloadResult(page, tasks[ordinal], source));
  }
  if (resumed) {
    assert.deepEqual(evidence.results.map((row) => row.byteSha256), prior.results.map((row) => row.byteSha256));
  } else {
    assert.ok(evidence.authenticatedWorkerSessions.length || evidence.taskWorkers.length);
  }
}

async function offer(page, replay = false) {
  await page.getByLabel('Approved stream input').selectOption('input');
  await page.getByLabel('Event generation').fill('0');
  const formId = page.getByLabel('Event UUID');
  if (!replay) await formId.fill('');
  const receipt = await control(page, replay ? 'Replay staged event' : 'Offer event', '/publish');
  const eventId = await formId.inputValue();
  assert.match(eventId, uuid);
  assert.match(receipt.event, uuid);
  assert.match(receipt.digest, digestPattern);
  assert.equal(receipt.status, 'accepted');
  assert.ok(Number.isSafeInteger(receipt.sequence) && receipt.sequence > 0);
  return {
    status: receipt.status, event: receipt.event, digest: receipt.digest, sequence: receipt.sequence,
    eventId, generation: 0, replay,
  };
}

async function delivery(page, receipt) {
  return waitFor(async () => {
    const [response] = await Promise.all([
      page.waitForResponse((r) => match(r, '/stream')),
      page.getByRole('button', { name: /^(Load|Refresh) stream activity$/ }).click(),
    ]);
    assert.equal(response.status(), 200);
    const activity = await response.json();
    const entry = activity.records.map((record) => record[1]).find((record) =>
      record.kind === 'delivery' && record.sequence === receipt.sequence &&
      record.event === receipt.event && record.status === 'acknowledged' &&
      record.terminal === 'succeeded');
    if (!entry) return;
    assert.ok(Number.isSafeInteger(entry.delivery_count) && entry.delivery_count >= 1);
    assert.match(entry.result_digest, digestPattern);
    return {
      clockScope: activity.clock_scope, sequence: entry.sequence, event: entry.event,
      status: entry.status, deliveryCount: entry.delivery_count, terminal: entry.terminal,
      attempt: entry.attempt, resultDigest: entry.result_digest,
    };
  });
}

async function streamResult(page, observer, confirmed) {
  const row = await waitFor(() => {
    const latest = observer.latest();
    return latest && taskRows(latest, confirmed.event).find((task) => task.ordinal === 0);
  });
  assert.equal(row.digest, confirmed.resultDigest);
  return downloadResult(page, row, 'red.png');
}

async function audit(page, observer) {
  const before = observer.latest().logical_backlog?.observed_at_unix_seconds ?? 0;
  await control(page, 'Audit retained backlog', '/backlog-audit');
  await waitFor(() => {
    const backlog = observer.latest()?.logical_backlog;
    return backlog?.status === 'verified' && backlog.observed_at_unix_seconds > before;
  }, 40000);
  await goto(page, 'Overview');
  const [response, download] = await Promise.all([
    page.waitForResponse((r) => match(r, '/evidence')),
    page.waitForEvent('download'),
    button(page, 'Export evidence').click(),
  ]);
  assert.equal(response.status(), 200);
  const exported = JSON.parse(fs.readFileSync(await download.path(), 'utf8'));
  const observed = exported.logical_backlog;
  assert.equal(observed.status, 'verified');
  assert.equal(observed.horizon_stable, true);
  const keys = [
    'status', 'observed_at_unix_seconds', 'horizon_stable', 'first_sequence', 'through_sequence',
    'broker_records', 'distinct_ids', 'duplicate_records', 'known_pending', 'unknown',
    'conflicts', 'invalid_records', 'logical_backlog', 'records', 'inventory',
  ];
  return Object.fromEntries(keys.map((key) => [key, observed[key]]));
}

async function pause(page, observer) {
  await goto(page, 'Stream');
  await control(page, 'Pause consumer', '/stop');
  await waitFor(() => observer.latest()?.state === 'stopped');
}

function auditWith(audited, receipt, disposition, pendingCount) {
  assert.equal(audited.known_pending, pendingCount);
  assert.equal(audited.logical_backlog, pendingCount);
  assert.equal(audited.unknown, 0);
  assert.equal(audited.conflicts, 0);
  assert.equal(audited.invalid_records, 0);
  assert.equal(audited.records[receipt.event], disposition);
  assert.ok(audited.inventory.some(([seq, event, digest]) =>
    seq === receipt.sequence && event === receipt.event && digest === receipt.digest));
}

async function stream(page, observer, starting, prior) {
  assert.equal(starting.state, 'idle');
  await goto(page, 'Stream');
  if (resumed) {
    stage = 'stream-admit-retained-event';
    await control(page, 'Start consumer', '/start');
    evidence.retainedDelivery = await delivery(page, prior.pendingReceipt);
    evidence.results = [await streamResult(page, observer, evidence.retainedDelivery)];
    stage = 'stream-final-paused-audit';
    await pause(page, observer);
    evidence.terminalAudit = await audit(page, observer);
    auditWith(evidence.terminalAudit, prior.pendingReceipt, 'terminal', 0);
    auditWith(evidence.terminalAudit, prior.replayReceipt, 'terminal', 0);
    assert.equal(evidence.terminalAudit.broker_records, prior.pendingAudit.broker_records);
    assert.equal(evidence.terminalAudit.through_sequence, prior.pendingAudit.through_sequence);
    assert.equal(evidence.terminalAudit.duplicate_records, prior.pendingAudit.duplicate_records);
    return;
  }

  stage = 'stream-offer-before-explicit-admission';
  const receipt = await offer(page);
  evidence.firstReceipt = receipt;
  assert.equal(observer.latest().state, 'idle');
  await control(page, 'Start consumer', '/start');
  stage = 'stream-first-verified-output';
  evidence.firstDelivery = await delivery(page, receipt);
  evidence.results = [await streamResult(page, observer, evidence.firstDelivery)];

  stage = 'stream-staged-replay';
  await goto(page, 'Stream');
  await page.getByLabel('Event UUID').fill(receipt.eventId);
  const replay = await offer(page, true);
  evidence.replayReceipt = replay;
  assert.equal(replay.eventId, receipt.eventId);
  assert.equal(replay.event, receipt.event);
  assert.equal(replay.digest, receipt.digest);
  assert.ok(replay.sequence > receipt.sequence);
  evidence.replayDelivery = await delivery(page, replay);
  assert.equal(evidence.replayDelivery.resultDigest, evidence.firstDelivery.resultDigest);
  assert.equal(taskRows(observer.latest(), receipt.event).length, 1);

  stage = 'stream-paused-replay-audit';
  await pause(page, observer);
  evidence.replayAudit = await audit(page, observer);
  auditWith(evidence.replayAudit, receipt, 'terminal', 0);
  auditWith(evidence.replayAudit, replay, 'terminal', 0);
  assert.equal(evidence.replayAudit.distinct_ids, 1);
  assert.equal(evidence.replayAudit.duplicate_records, 1);

  stage = 'stream-paused-pending-audit';
  await goto(page, 'Stream');
  evidence.pendingReceipt = await offer(page);
  assert.notEqual(evidence.pendingReceipt.event, receipt.event);
  evidence.pendingAudit = await audit(page, observer);
  auditWith(evidence.pendingAudit, evidence.pendingReceipt, 'pending', 1);
  auditWith(evidence.pendingAudit, replay, 'terminal', 1);
  assert.equal(evidence.pendingAudit.distinct_ids, 2);
  assert.equal(evidence.pendingAudit.duplicate_records, 1);
}

async function main() {
  assert.ok(['batch', 'stream'].includes(mode));
  assert.ok(['initial', 'resumed'].includes(phase));
  assert.match(project, /^[a-z0-9][a-z0-9_-]+$/);
  assert.ok(path.isAbsolute(privateDir) && path.isAbsolute(evidenceDir));
  assert.ok(!fs.existsSync(path.join(evidenceDir, phase + '.json')));
  const prior = resumed
    ? JSON.parse(fs.readFileSync(path.join(evidenceDir, 'initial.json'), 'utf8'))
    : null;
  if (prior) assert.ok(prior.passed && prior.project === project && prior.mode === mode);
  evidence.revision = run('git', ['rev-parse', 'HEAD']);
  if (prior) assert.equal(evidence.revision, prior.revision);
  stage = 'authorization-boundary';
  await unauthorized();
  const { chromium } = createRequire(path.join(root, 'apps/web/package.json'))('playwright');
  stage = 'chromium';
  const browser = await chromium.launch({ headless: true });
  try {
    evidence.chromium = browser.version();
    const context = await browser.newContext({ storageState: {
      cookies: [], origins: [{ origin, localStorage: [
        { name: 'tachyron.quick-start.v1', value: 'dismissed' },
      ] }],
    } });
    const page = await context.newPage();
    page.setDefaultTimeout(18000);
    const observer = summaryObserver(page);
    const token = fs.readFileSync(path.join(privateDir, 'operator.token'), 'utf8').trim();
    stage = 'grant-refresh-and-manual';
    await unlock(page, token, context);
    const initial = await waitFor(() => observer.latest(), 18000);
    assert.equal(initial.mode, mode);
    assert.match(initial.deployment_id, uuid);
    assert.match(initial.clock_scope, uuid);
    if (prior) assert.equal(initial.deployment_id, prior.deploymentId);
    evidence.deploymentId = initial.deployment_id;
    evidence.observerScope = initial.clock_scope;
    await (mode === 'batch' ? batch : stream)(page, observer, initial, prior);
  } finally {
    await browser.close();
  }
}

function record() {
  if (!['initial', 'resumed'].includes(phase) || !evidenceDir || !path.isAbsolute(evidenceDir)) return;
  fs.writeFileSync(path.join(evidenceDir, phase + '.json'),
    JSON.stringify(evidence, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
}

main().then(() => {
  evidence.passed = true;
  record();
}).catch(() => {
  evidence.passed = false;
  evidence.failedStage = stage;
  // Browser errors may contain request URLs. Emit only the fixed stage label.
  process.stderr.write('Stock guide browser check failed at ' + stage + '.\n');
  try { record(); } catch { process.stderr.write('Guide evidence could not be written.\n'); }
  process.exitCode = 1;
});
