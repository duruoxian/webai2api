import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Exercise the actual panel code, including the copy handlers, against an offline DOM.
const html = readFileSync(new URL('../../webai2api/web/index.html', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
const A = 'synthetic-full-key-a', B = 'synthetic-full-key-b', MASK = 'synthetic…tail';
const previews = ['ocSnippet', 'claudeSnippet', 'zcodeSnippet'];
const response = (key = A, ok = true) => ({ ok, async json() { return { ok: true, key }; } });
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
function between(start, end) {
  const from = html.indexOf(start), to = html.indexOf(end, from + start.length);
  assert.ok(from >= 0 && to > from, 'missing panel block ' + start);
  return html.slice(from, to);
}
function source(name) {
  const match = new RegExp('^(?:async )?function ' + name + '\\(', 'm').exec(html);
  assert.ok(match, 'missing panel function ' + name);
  const start = match.index, lineEnd = html.indexOf('\n', start);
  const end = html.slice(start, lineEnd).trimEnd().endsWith('}') ? lineEnd : html.indexOf('\n}', lineEnd) + 2;
  assert.ok(end > start, 'unterminated panel function ' + name);
  return html.slice(start, end);
}
const program = new vm.Script([
  between('const privateDialogs=', 'function openModal('),
  ...['openModal', 'esc', 'jsq', 'renderKeys', 'refresh', 'switchTab'].map(source),
  between('async function revealKeyById(', 'function openKeyEdit('),
  between('  const loc=location.origin;', '  async function ocConnect('),
].join('\n'));
const viewAction = between('<div id="keyViewModal"', '<div id="keyEditModal"')
  .match(/<button\b[^>]*onclick="([^"]+)"[^>]*>复制 Key<\/button>/)?.[1];
assert.ok(viewAction, 'missing copy button');

function element(id) {
  const classes = new Set();
  return {
    id, value: '', textContent: '', dataset: {}, style: {}, children: [],
    classList: {
      contains: key => classes.has(key), add: key => classes.add(key), remove: key => classes.delete(key),
      toggle: (key, on) => on ? classes.add(key) : classes.delete(key),
    },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) {
      this.textContent = '';
      this.children = children;
      if (id === 'ocKeySel') this.value = children[0]?.value || '';
    },
    querySelector: () => null,
  };
}

function panel(fetcher = async () => response()) {
  const ids = ['keyViewValue', 'keyViewMeta', 'keyViewModal', 'keyModal', 'keyValue', 'keyResult',
    'ocResultModal', 'ocResultPre', 'ocKeySel', 'guideKeyHint', 'guideModels', 'wbBase', 'wbKeyHint',
    'wbModels', 'baseHint', 'baseHint2', 'modelHint', 'tab-keys', 'table', ...previews];
  const el = Object.fromEntries(ids.map(id => [id, element(id)]));
  el['tab-keys'].classList.add('active');
  const fetches = [], copies = [], timers = new Map(), events = {};
  const buttons = [...html.matchAll(/data-copy-config onclick="(copyConnection\('([^']+)'\))"/g)]
    .map(([, handler, kind]) => ({ handler, kind }));
  const on = (name, action) => { events[name] = action; };
  const doc = {
    hidden: false, body: element(), documentElement: element(), addEventListener: on,
    getElementById: id => el[id], createElement: () => element(),
    querySelector: selector => selector === '#keyTable tbody' ? el.table : null,
    querySelectorAll: selector => selector === '[data-copy-config]' ? buttons
      : selector === '.tabpane' ? [el['tab-keys']] : [],
  };
  const state = { settings: {}, keys: ['a', 'b'].map(id => ({
    id: 'key-' + id, name: id, key: MASK, key_masked: true, enabled: true,
    accounts: [], models: [], visible_models: ['synthetic-model'], created_at: 1,
  })) };
  const c = vm.createContext({
    document: doc, addEventListener: on, location: { origin: 'http://127.0.0.1:8800' },
    LAST_STATE: state, TOKEN: 'synthetic-admin',
    Option: function (text, value) { Object.assign(this, { text, value }); },
    selBuild() {}, segSet() {}, scrollTo() {}, requestAnimationFrame() {}, closeRowMenus() {},
    renderSettings() {}, bindLimitInputs() {}, toast() {}, fmtTime: () => 'test-time',
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; }, clearTimeout: fn => timers.delete(fn),
    async refreshData() { c.renderKeys(state); return state; },
    copyText: value => copies.push(value),
    async fetch(url, options) { fetches.push({ url, options }); return fetcher(url); },
  });
  c.window = c;
  program.runInContext(c);
  c.renderKeys(state);
  function select(id) { el.ocKeySel.value = id; c.onOcKeyChange(); }
  function copy(kind) {
    const button = buttons.find(b => b.kind === kind);
    assert.ok(button, 'missing copy action ' + kind);
    return vm.runInContext(button.handler, c);
  }
  function noSecrets() {
    for (const value of [JSON.stringify(state), ...Object.values(el).map(node => node.textContent)]) {
      assert.ok(!String(value).includes(A) && !String(value).includes(B), 'unexpected retained plaintext');
    }
    assert.equal(c.__wbKey, undefined);
    assert.equal(c.KEY_PLAIN, undefined);
  }
  return { c, el, doc, state, events, timers, buttons, fetches, copies, select, copy, noSecrets,
    view: (id = 'key-a') => c.openKeyView(id), copyView: () => vm.runInContext(viewAction, c) };
}

test('initial render, selection and refresh use placeholders without revealing a key or sending a bearer', async () => {
  const h = panel();
  assert.deepEqual(h.buttons.map(b => b.kind).sort(), ['claude', 'key', 'key', 'opencode', 'zcode']);
  h.select('key-b');
  await h.c.refresh();
  for (const id of previews) {
    assert.ok(h.el[id].textContent.includes('<API_KEY>'));
    assert.ok(!h.el[id].textContent.includes(MASK));
  }
  assert.ok(h.el.ocSnippet.textContent.includes('synthetic-model'));
  for (const id of ['guideKeyHint', 'wbKeyHint']) assert.equal(h.el[id].textContent, MASK);
  assert.deepEqual(h.fetches, []);
  assert.deepEqual(h.copies, []);
  h.noSecrets();
});

test('each explicit copy reveals once, uses the matching builder and leaves previews untouched', async () => {
  const h = panel();
  for (const kind of ['opencode', 'claude', 'zcode', 'key', 'key']) {
    await h.copy(kind);
    const copied = h.copies.at(-1);
    const preview = { opencode: 'ocSnippet', claude: 'claudeSnippet', zcode: 'zcodeSnippet' }[kind];
    assert.equal(copied, preview ? h.el[preview].textContent.replace('<API_KEY>', A) : A);
    h.noSecrets();
  }
  assert.equal(h.fetches.length, 5);
  assert.equal(h.copies.length, 5);
});

test('reveal is an authenticated same-origin no-store POST with encoded ID and no success cache', async () => {
  const h = panel();
  for (let i = 0; i < 2; i++) assert.equal(await h.c.revealKeyById('key /?'), A);
  assert.equal(h.fetches.length, 2);
  for (const { url, options } of h.fetches) {
    assert.equal(url, '/admin/api/keys/key%20%2F%3F/reveal');
    assert.equal(options.method, 'POST');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.headers['X-Admin-Token'], h.c.TOKEN);
  }
  h.noSecrets();
});

test('view permits copy only after success and clears on timeout', async () => {
  const pending = deferred(), h = panel(() => pending.promise);
  h.el.keyViewValue.textContent = B;
  h.el.keyViewValue.dataset.ready = '1';
  const viewed = h.view();
  h.copyView();
  assert.deepEqual(h.copies, []);
  h.noSecrets();
  pending.resolve(response());
  await viewed;
  assert.equal(h.el.keyViewValue.textContent, A);
  assert.equal(h.state.keys[0].key, MASK);
  assert.deepEqual(h.copies, []);
  h.copyView();
  assert.deepEqual(h.copies, [A]);
  assert.equal(h.timers.size, 1);
  const [[expire, ms]] = h.timers;
  assert.ok(ms > 0 && ms <= 60_000);
  expire();
  h.copyView();
  assert.deepEqual(h.copies, [A]);
  assert.equal(h.el.keyViewValue.dataset.ready, undefined);
  h.noSecrets();
});

for (const [name, failure] of [
  ['offline', () => { throw new Error('synthetic offline failure'); }],
  ['HTTP error', () => response(A, false)],
  ['invalid JSON', () => ({ ok: true, json() { throw new Error(); } })],
  ['application error', () => ({ ok: true, json: () => ({ ok: false, key: A }) })],
  ['masked key', () => response(MASK)], ['length mask', () => response('(len=20)')],
  ['empty key', () => response('')], ['invalid key type', () => response(42)],
]) {
  test(name + ' cannot reuse a previous successful view or copy a configuration', async () => {
    let first = true;
    const h = panel(() => { if (first) { first = false; return response(B); } return failure(); });
    await h.view();
    assert.equal(h.el.keyViewValue.textContent, B);
    await h.view();
    h.copyView();
    await h.copy('key');
    await h.copy('opencode');
    assert.equal(h.fetches.length, 4);
    assert.deepEqual(h.copies, []);
    assert.notEqual(h.el.keyViewValue.textContent, MASK);
    h.noSecrets();
  });
}

test('an earlier reveal cannot overwrite the most recent view', async () => {
  const pending = deferred(), h = panel(url => url.includes('/key-a/') ? pending.promise : response(B));
  const first = h.view();
  await h.view('key-b');
  pending.resolve(response());
  await first;
  h.copyView();
  assert.deepEqual(h.copies, [B]);
  assert.equal(h.el.keyViewValue.textContent, B);
  h.c.closeModal('keyViewModal');
  h.noSecrets();
});

for (const [name, invalidate] of [
  ['close', h => h.c.closeModal('keyViewModal')],
  ['hidden document', h => { h.doc.hidden = true; h.events.visibilitychange(); h.doc.hidden = false; }],
  ['pagehide', h => h.events.pagehide()],
  ['disabled key', h => { h.state.keys[0].enabled = false; h.c.renderKeys(h.state); }],
  ['deleted key', h => { h.state.keys.shift(); h.c.renderKeys(h.state); }],
]) {
  test(name + ' invalidates both a visible key and a pending reveal', async () => {
    for (const late of [false, true]) {
      const pending = deferred(), h = panel(() => pending.promise);
      const viewed = h.view();
      if (!late) { pending.resolve(response()); await viewed; }
      invalidate(h);
      if (late) { pending.resolve(response()); await viewed; }
      h.copyView();
      assert.deepEqual(h.copies, []);
      h.noSecrets();
    }
  });
}

test('disabled keys cannot be revealed or copied and old previews are removed', async () => {
  const h = panel();
  for (const key of h.state.keys) key.enabled = false;
  h.c.renderKeys(h.state);
  await h.view();
  h.copyView();
  await h.copy('key');
  assert.deepEqual(h.fetches, []);
  assert.deepEqual(h.copies, []);
  assert.ok(h.buttons.every(b => b.disabled));
  for (const id of previews) assert.ok(!h.el[id].textContent.includes('<API_KEY>'));
  h.noSecrets();
});

for (const [name, invalidate] of [
  ['changing selection', h => h.select('key-b')],
  ['switching away and back', h => { h.select('key-b'); h.select('key-a'); }],
  ['changing tabs', h => { h.c.switchTab('usage'); h.c.switchTab('keys'); }],
  ['hiding page', h => { h.doc.hidden = true; h.events.visibilitychange(); h.doc.hidden = false; }],
  ['disabling key', h => { h.state.keys[0].enabled = false; h.c.renderKeys(h.state); }],
]) {
  test(name + ' invalidates an in-flight copy', async () => {
    const pending = deferred(), h = panel(() => pending.promise);
    const requested = h.copy('claude');
    assert.equal(h.fetches.length, 1);
    assert.deepEqual(h.copies, []);
    invalidate(h);
    pending.resolve(response());
    await requested;
    assert.deepEqual(h.copies, []);
    h.noSecrets();
  });
}

test('an old response cannot replace a newer copy of the same key', async () => {
  const pending = deferred();
  let n = 0;
  const h = panel(() => ++n === 1 ? pending.promise : response(B));
  const first = h.copy('zcode');
  await h.copy('key');
  pending.resolve(response());
  await first;
  assert.deepEqual(h.copies, [B]);
  h.noSecrets();
});
