import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Run only the shipped reveal/view/guide functions against synthetic state and fetch.
const html = readFileSync(new URL('../../webai2api/web/index.html', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
const clone = value => JSON.parse(JSON.stringify(value));
const FULL_A = 'synthetic-full-key-a', FULL_B = 'synthetic-full-key-b', MASK = 'synthetic…tail';
const flush = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
function source(name, optional = false) {
  const match = new RegExp(`^([ \\t]*)(?:async )?function ${name}\\(`, 'm').exec(html);
  if (!match && optional) return '';
  assert.ok(match, `missing panel function ${name}`);
  const start = match.index, lineEnd = html.indexOf('\n', start);
  const end = html.slice(start, lineEnd).trimEnd().endsWith('}') ? lineEnd : html.indexOf('\n' + match[1] + '}', lineEnd) + match[1].length + 2;
  assert.ok(end > start, `unterminated panel function ${name}`);
  return html.slice(start, end);
}
const response = (key = FULL_A, ok = true) => ({ ok, async json() { return { ok: true, key }; } });
function panel(fetcher = async () => response()) {
  const ids = ['keyViewValue', 'keyViewMeta', 'ocKeySel', 'ocSnippet', 'claudeSnippet', 'zcodeSnippet',
    'guideModels', 'wbBase', 'wbKeyHint', 'wbModels'];
  const elements = Object.fromEntries(ids.map(id => [id, { value: '', textContent: '', innerHTML: '', dataset: {} }]));
  elements.ocKeySel.value = 'key-a';
  const fetches = [], copies = [], builds = [], modelUpdates = [];
  const context = vm.createContext({
    document: { getElementById: id => elements[id] || null },
    window: { __lastModels: ['deepseek-test'], __wbKey: FULL_B, __setSnippet: models => modelUpdates.push(clone(models)) },
    location: { origin: 'http://127.0.0.1:8800' }, TOKEN: String(12345),
    LAST_STATE: { ok: true, settings: {}, keys: [
      { id: 'key-a', key: MASK, key_masked: true, name: 'A', enabled: true, created_at: 1 },
      { id: 'key-b', key: 'another…mask', key_masked: true, name: 'B', enabled: true, created_at: 1 },
    ] },
    KEY_PLAIN: {}, OC_SNIP: '',
    openModal() {}, fmtTime: () => 'synthetic-time', toast() {},
    copyText: value => copies.push(value),
    async refreshData() {}, renderSettings() {}, bindLimitInputs() {}, loadSystem() {},
    buildSnippet: (models, key) => { builds.push(['opencode', key]); return JSON.stringify({ models, key }); },
    buildClaudeSnippet: key => { builds.push(['claude', key]); return JSON.stringify({ key }); },
    buildZCodeSnippet: key => { builds.push(['zcode', key]); return JSON.stringify({ key }); },
    async fetch(url, options) { fetches.push(clone({ url, options })); return fetcher(url, options); },
  });
  vm.runInContext([
    ...['esc', 'jsq', 'openKeyView', 'getOcKeyOptions', 'maskKey', 'selectedKeyObj', 'rebuildSnippet', 'refresh'].map(name => source(name)),
    source('revealKeyById', true), source('copyKeyView', true),
  ].join('\n'), context);
  const modal = html.match(/<div id="keyViewModal"[\s\S]*?(?=<div id="keyEditModal")/)?.[0];
  const copyHandler = modal?.match(/<button\b[^>]*onclick="([^"]+)"[^>]*>复制 Key<\/button>/)?.[1];
  assert.ok(copyHandler, 'missing Key view copy button');
  return { context, elements, fetches, copies, builds, modelUpdates, copyView: () => vm.runInContext(copyHandler, context) };
}

test('Key view copies only a successfully revealed plaintext, never the state mask', async () => {
  const h = panel();
  await h.context.openKeyView('key-a');
  h.copyView();
  assert.deepEqual(h.copies, [FULL_A]);
  assert.equal(h.elements.keyViewValue.textContent, FULL_A);
  assert.equal(h.context.LAST_STATE.keys[0].key, MASK, 'plaintext must not be put back into /state data');
});

test('reveal failure leaves Key view non-copyable', async () => {
  const h = panel(async () => { throw new Error('synthetic offline failure'); });
  await h.context.openKeyView('key-a');
  h.copyView();
  assert.deepEqual(h.copies, []);
  assert.notEqual(h.elements.keyViewValue.textContent, MASK);
});

test('copy while reveal is pending cannot copy the mask or an earlier Key', async () => {
  const pending = deferred(), h = panel(() => pending.promise);
  h.elements.keyViewValue.textContent = FULL_B;
  const viewing = h.context.openKeyView('key-a');
  h.copyView();
  assert.deepEqual(h.copies, []);
  pending.resolve(response());
  await viewing;
  h.copyView();
  assert.deepEqual(h.copies, [FULL_A]);
});

test('reveal uses encoded id, authenticated same-origin no-store POST and caches only success', async () => {
  const h = panel();
  assert.equal(typeof h.context.revealKeyById, 'function');
  assert.equal(await h.context.revealKeyById('key /?'), FULL_A);
  assert.equal(await h.context.revealKeyById('key /?'), FULL_A);
  assert.equal(h.fetches.length, 1);
  const call = h.fetches[0];
  assert.equal(call.url, '/admin/api/keys/key%20%2F%3F/reveal');
  assert.equal(call.options.method, 'POST');
  assert.equal(call.options.cache, 'no-store');
  assert.equal(call.options.credentials, 'same-origin');
  assert.equal(call.options.headers['X-Admin-Token'], h.context.TOKEN);
});

for (const [name, reply] of [
  ['HTTP failure', response(FULL_A, false)],
  ['masked payload', response(MASK)],
  ['length-only mask', response('(len=20)')],
]) {
  test(`${name} is rejected and never cached as plaintext`, async () => {
    const h = panel(async () => reply);
    assert.equal(typeof h.context.revealKeyById, 'function');
    assert.equal(await h.context.revealKeyById('key-a'), '');
    assert.equal(h.context.KEY_PLAIN['key-a'], undefined);
  });
}

test('pending or failed reveal builds no snippets and clears the previous copyable Key immediately', async () => {
  const pending = deferred(), h = panel(() => pending.promise);
  h.context.OC_SNIP = FULL_B;
  for (const id of ['ocSnippet', 'claudeSnippet', 'zcodeSnippet']) h.elements[id].textContent = FULL_B;
  h.context.rebuildSnippet();
  assert.deepEqual(h.builds, []);
  assert.equal(h.context.window.__wbKey, '');
  for (const id of ['ocSnippet', 'claudeSnippet', 'zcodeSnippet']) assert.ok(!h.elements[id].textContent.includes(FULL_B));
  pending.resolve(response('', false));
  await flush();
  assert.deepEqual(h.builds, []);
  assert.equal(h.context.OC_SNIP, '');
  assert.equal(h.context.window.__wbKey, '');
  for (const id of ['ocSnippet', 'claudeSnippet', 'zcodeSnippet']) {
    assert.ok(!h.elements[id].textContent.includes(MASK));
    assert.ok(!h.elements[id].textContent.includes(FULL_B));
  }
});

test('successful reveal supplies all three builders and WorkBuddy only with plaintext', async () => {
  const h = panel();
  h.context.rebuildSnippet();
  await flush();
  assert.deepEqual(h.builds, [['opencode', FULL_A], ['claude', FULL_A], ['zcode', FULL_A]]);
  assert.equal(h.context.window.__wbKey, FULL_A);
});

test('a late reveal for A cannot replace B view or its snippets after selection changes', async () => {
  const a = deferred(), b = deferred();
  const h = panel(url => url.includes('/key-a/') ? a.promise : b.promise);
  const viewingA = h.context.openKeyView('key-a');
  h.context.rebuildSnippet();
  h.elements.ocKeySel.value = 'key-b';
  const viewingB = h.context.openKeyView('key-b');
  h.context.rebuildSnippet();
  b.resolve(response(FULL_B));
  await viewingB;
  await flush();
  a.resolve(response(FULL_A));
  await viewingA;
  await flush();
  assert.equal(h.elements.keyViewValue.textContent, FULL_B);
  assert.equal(h.context.window.__wbKey, FULL_B);
  h.copyView();
  assert.deepEqual(h.copies, [FULL_B]);
  assert.ok(h.builds.every(([, key]) => key === FULL_B));
});

test('refresh does not send a state mask as a model-list bearer token when reveal fails', async () => {
  const h = panel(async url => url.endsWith('/reveal') ? response('', false) : { ok: true, async json() { return { data: [{ id: 'deepseek-test' }] }; } });
  await h.context.refresh();
  assert.equal(h.fetches.length, 1);
  assert.ok(h.fetches[0].url.endsWith('/reveal'));
  assert.deepEqual(h.modelUpdates, []);
});

test('refresh fetches models with the revealed bearer token instead of the state mask', async () => {
  const h = panel(async url => url.endsWith('/reveal') ? response() : { ok: true, async json() { return { data: [{ id: 'deepseek-test' }] }; } });
  await h.context.refresh();
  assert.equal(h.fetches.length, 2);
  assert.equal(h.fetches[1].options.headers.Authorization, 'Bearer ' + FULL_A);
  assert.deepEqual(h.modelUpdates, [['deepseek-test']]);
});
