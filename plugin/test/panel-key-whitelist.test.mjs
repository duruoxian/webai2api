import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Execute only the shipped Key editor and modal functions with synthetic DOM/state.
// No account, browser dependency, HTTP server or network access is needed.
const html = readFileSync(new URL('../../webai2api/web/index.html', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
const clone = value => JSON.parse(JSON.stringify(value));
function source(name) {
  const start = html.search(new RegExp(`^(?:async )?function ${name}\\(`, 'm'));
  assert.notEqual(start, -1, `missing panel function ${name}`);
  const lineEnd = html.indexOf('\n', start);
  const end = html.slice(start, lineEnd).trimEnd().endsWith('}') ? lineEnd : html.indexOf('\n}', lineEnd) + 2;
  assert.ok(end > start, `unterminated panel function ${name}`);
  return html.slice(start, end);
}
function attr(text, name) {
  return (text.match(new RegExp(`\\b${name}="([^"]*)"`))?.[1] || '')
    .replace(/&(amp|lt|gt|quot|#39);/g, (_, key) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[key]);
}
function element() {
  const classes = new Set();
  let markup = '';
  return {
    value: '', inputs: [],
    classList: { add: key => classes.add(key), remove: key => classes.delete(key), contains: key => classes.has(key) },
    set innerHTML(text) {
      markup = text;
      this.inputs = [...text.matchAll(/<label\b([^>]*)>([\s\S]*?)<\/label>/g)].flatMap(([, label, body]) =>
        [...body.matchAll(/<input\b([^>]*)>/g)].map(([, input]) => ({
          value: attr(input, 'value'), checked: /(?:^|\s)checked(?:\s|$)/.test(input),
          closest: () => ({ dataset: { provider: attr(label, 'data-provider') } }),
        })));
    },
    get innerHTML() { return markup; },
    querySelectorAll(selector) {
      if (selector === 'input') return this.inputs;
      if (selector === 'input:checked') return this.inputs.filter(input => input.checked);
      throw new Error(`unexpected element selector ${selector}`);
    },
    querySelector(selector) {
      if (selector === 'input:not([type=hidden]),button,select,textarea') return null;
      return this.querySelectorAll(selector)[0] || null;
    },
  };
}
function state(firstModels = ['deepseek-test']) {
  return {
    keys: [
      { id: 'key-a', name: 'A', note: 'note-a', accounts: ['acc-ds'], models: firstModels },
      { id: 'key-b', name: 'B', note: 'note-b', accounts: ['acc-qw'], models: ['qwen-test'] },
    ],
    accounts: [{ id: 'acc-ds', name: 'DS', provider: 'deepseek' }, { id: 'acc-qw', name: 'QW', provider: 'qwen' }],
    models: ['deepseek-test', 'qwen-test'], model_providers: { 'deepseek-test': 'deepseek', 'qwen-test': 'qwen' },
  };
}
function panel(initial = state()) {
  const elements = Object.fromEntries(['editKeyName', 'editKeyNote', 'editKeyAcc', 'editKeyModel', 'keyEditModal'].map(id => [id, element()]));
  const calls = [];
  const document = {
    body: element(), documentElement: element(),
    getElementById(id) { assert.ok(elements[id], `unexpected element ${id}`); return elements[id]; },
    querySelectorAll(selector) {
      const match = selector.match(/^#(editKeyAcc|editKeyModel) (input(?::checked)?)$/);
      assert.ok(match, `unexpected document selector ${selector}`);
      return elements[match[1]].querySelectorAll(match[2]);
    },
    querySelector(selector) {
      assert.equal(selector, '.modal-bg.show');
      return elements.keyEditModal.classList.contains('show') ? elements.keyEditModal : null;
    },
  };
  const context = vm.createContext({
    document, privateDialogs: {}, LAST_STATE: clone(initial), EDIT_KEY_ID: '', EDIT_KEY_MODELS: [],
    setTimeout() {}, refresh() {}, toast() {},
    async api(path, method, body) { calls.push(clone({ path, method, body })); return { ok: true }; },
  });
  vm.runInContext(['esc', 'openModal', 'closeModal', 'openKeyEdit', 'renderKeyModelPicker', 'saveKeyEdit'].map(source).join('\n'), context);
  return { context, elements, calls };
}

for (const firstModels of [['deepseek-test'], []]) {
  test(`opening ${firstModels.length ? 'restricted' : 'unrestricted'} A then B preserves B's actual PUT whitelist`, async () => {
    const h = panel(state(firstModels));
    h.context.openKeyEdit('key-a');
    await h.context.saveKeyEdit();
    h.context.openKeyEdit('key-b');
    await h.context.saveKeyEdit();
    assert.deepEqual(h.calls[0].body.models, firstModels);
    assert.deepEqual(h.calls[1], {
      path: '/keys/key-b', method: 'PUT', body: { name: 'B', note: 'note-b', accounts: ['acc-qw'], models: ['qwen-test'] },
    });
  });
}

test('opening an unrestricted B does not inherit restricted A selections', async () => {
  const initial = state();
  initial.keys[1].accounts = [];
  initial.keys[1].models = [];
  const h = panel(initial);
  h.context.openKeyEdit('key-a');
  await h.context.saveKeyEdit();
  h.context.openKeyEdit('key-b');
  await h.context.saveKeyEdit();
  assert.deepEqual(h.calls[1].body.models, []);
});

for (const reopen of ['key-a', 'key-b']) {
  test(`canceling unsaved edits then reopening ${reopen} reloads its stored whitelist`, async () => {
    const initial = state(), h = panel(initial);
    h.context.openKeyEdit('key-a');
    h.elements.editKeyModel.inputs[0].checked = false;
    h.elements.editKeyName.value = 'unsaved';
    h.context.closeModal('keyEditModal');
    assert.equal(h.elements.keyEditModal.classList.contains('show'), false);
    assert.equal(h.calls.length, 0, 'cancel must not issue an update');
    h.context.openKeyEdit(reopen);
    await h.context.saveKeyEdit();
    const stored = initial.keys.find(key => key.id === reopen);
    assert.deepEqual(h.calls[0].body.models, stored.models);
    assert.equal(h.calls[0].body.name, stored.name);
    assert.deepEqual(clone(h.context.LAST_STATE), initial, 'rendering must not mutate loaded Key state');
  });
}

test('account onchange still captures current in-dialog model checkbox edits', async () => {
  const initial = state();
  initial.keys[0].accounts = [];
  const h = panel(initial);
  h.context.openKeyEdit('key-a');
  for (const input of h.elements.editKeyModel.inputs) input.checked = input.value === 'qwen-test';
  h.elements.editKeyAcc.inputs.find(input => input.value === 'acc-qw').checked = true;
  h.context.renderKeyModelPicker();
  await h.context.saveKeyEdit();
  assert.deepEqual(h.calls[0].body.models, ['qwen-test']);
  assert.deepEqual(h.calls[0].body.accounts, ['acc-qw']);
});
