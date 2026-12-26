import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Execute the shipped functions only; no browser, dependencies, network or data files.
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
function decode(value) {
  return value.replace(/&(amp|lt|gt|quot|#39);/g, (_, key) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[key]);
}
function attr(text, name) {
  return decode(text.match(new RegExp(`\\b${name}="([^"]*)"`))?.[1] || '');
}
function element(value = '') {
  let markup = '';
  const classes = new Set();
  return {
    value, textContent: '', style: {}, dataset: {}, children: [], inputs: [], disabled: false,
    classList: {
      add: key => classes.add(key), remove: key => classes.delete(key), contains: key => classes.has(key),
      toggle(key, on = !classes.has(key)) { if (on) classes.add(key); else classes.delete(key); },
    },
    focus() {},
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
      throw new Error(`unhandled element selector: ${selector}`);
    },
    querySelector(selector) {
      if (selector.startsWith('.row-menu')) return null;
      return this.querySelectorAll(selector)[0] || null;
    },
  };
}
function nativeSelect(id) {
  const markup = html.match(new RegExp(`<select id="${id}"[^>]*>([\\s\\S]*?)</select>`))?.[1];
  assert.ok(markup, `missing select ${id}`);
  const select = element();
  select.options = [...markup.matchAll(/<option\b([^>]*)>([^<]*)<\/option>/g)].map(([, attrs, textContent]) => ({
    value: attr(attrs, 'value'), textContent: decode(textContent),
  }));
  let selectedIndex = 0;
  Object.defineProperties(select, {
    value: { get: () => select.options[selectedIndex]?.value || '', set: value => { selectedIndex = select.options.findIndex(option => option.value === value); } },
    selectedIndex: { get: () => selectedIndex, set: value => { selectedIndex = value; } },
  });
  return select;
}
function panel({ state = {}, config = null, provider = '' } = {}) {
  const ids = ['checkAllBtn', 'editKeyName', 'editKeyNote', 'editKeyAcc', 'editKeyModel', 'accModalTitle', 'accId', 'accName',
    'accProviderLabel', 'accToken', 'accDevice', 'accSettings', 'accCookie', 'accSiteId', 'accBaseUrl', 'accApiKey',
    'accModels', 'accToolProto', 'accProxy', 'accProxyWrap', 'clashPreset', 'accEgressHint', 'accAdv', 'accCredHint',
    'accCustomWrap', 'accModalHint', 'sel-accProvider', 'lbl-accProvider', 'menu-accProvider', 'sel-accEgress', 'provAccCount'];
  const elements = Object.fromEntries(ids.map(id => [id, element()]));
  elements.accProvider = nativeSelect('accProvider');
  elements.accEgress = nativeSelect('accEgress');
  const table = element();
  const calls = [], messages = [];
  const rows = [], fallbacks = [];
  const fields = new Map();
  const document = {
    getElementById: id => elements[id] || null,
    querySelectorAll(selector) {
      if (selector === '.model-v2-row') return rows;
      if (selector === '.model-fallback') return fallbacks;
      if (selector === '.sel.open') return [];
      const match = selector.match(/^#(editKeyAcc|editKeyModel) (input(?::checked)?)$/);
      if (match) return elements[match[1]].querySelectorAll(match[2]);
      throw new Error(`unhandled document selector: ${selector}`);
    },
    querySelector(selector) {
      if (fields.has(selector)) return fields.get(selector);
      if (selector === '#accTable tbody') return table;
      if (selector === '.row-menu.open') return null;
      const match = selector.match(/^#provModelsBox \.model-v2-row\[data-model="((?:\\.|[^"\\])*)"\]$/);
      if (match) return rows.find(row => row.dataset.model === match[1].replace(/\\(.)/g, '$1')) || null;
      if (selector === '.model-map' || selector === '.model-alias') return null;
      throw new Error(`unhandled document selector: ${selector}`);
    },
  };
  const context = vm.createContext({
    document, window: {}, LAST_STATE: clone(state), MODEL_CFG: clone(config), DETAIL_PROV: provider,
    EDIT_KEY_ID: '', EDIT_KEY_MODELS: [], ACC_TOOL_DIRTY: false, CHECKING_ALL: false,
    toast: message => messages.push(message), refresh() {}, openModal() {}, closeModal() {}, closeRowMenus() {},
    renderModelMapBox() {}, renderProvModels() {}, setTimeout() {}, apiOk: result => result?.ok === true,
    async uiConfirm(message) { messages.push(message); return true; },
    refreshData() {}, provMeta() { return { enabled: true }; },
    async api(path, method, body) {
      calls.push(clone({ path, method, ...(body === undefined ? {} : { body }) }));
      return { ok: true, config: body?.config };
    },
  });
  const functions = ['esc', 'escHtml', 'jsq', 'empty', 'egressTag', 'openKeyEdit', 'renderKeyModelPicker', 'saveKeyEdit',
    'parseKV', 'saveModelsConfig', 'modelEditorRowHTML', 'openAccModal', 'onProviderChange', 'onEgressChange',
    'selEl', 'selSync', 'selOpen', 'saveAccount', 'browserLogin', 'renderAccounts', 'checkAcc', 'checkAllAcc', 'deriveProviders'];
  const builtins = html.match(/^const BUILTIN_PROVS=\[[\s\S]*?^\];/m)?.[0];
  assert.ok(builtins);
  vm.runInContext(`${builtins}\n${functions.map(source).join('\n')}`, context);
  return { context, elements, calls, messages, rows, fallbacks, fields, table };
}
function modelDOM(harness, edits = {}) {
  const { context, rows, fallbacks, fields } = harness;
  const cfg = context.MODEL_CFG;
  for (const [id, entry] of Object.entries(cfg.models)) {
    if (entry.provider !== context.DETAIL_PROV || edits.removed?.includes(id)) continue;
    const markup = context.modelEditorRowHTML(id, entry);
    const selected = markup.match(/<option value="([^"]*)"[^>]*\bselected\b/)?.[1] || '';
    const display = element(edits.display?.[id] ?? entry.display ?? id);
    const quality = element(edits.quality?.[id] ?? selected);
    rows.push({ dataset: { model: id }, querySelector: selector => ({ '.model-v2-display': display, '.model-v2-quality': quality })[selector] || null });
  }
  if (context.DETAIL_PROV) fallbacks.push({ dataset: { prov: context.DETAIL_PROV }, value: cfg.fallbacks?.[context.DETAIL_PROV] || '' });
  if (!edits.noMap) fields.set('.model-map', element(edits.internalMap ?? Object.entries(cfg.internal_map || {}).map(([key, value]) => `${key}=${value}`).join('\n')));
  if (!edits.noAliases) fields.set('.model-alias', element(edits.aliases ?? Object.entries(cfg.aliases || {}).map(([key, value]) => `${key}=${value}`).join('\n')));
}

// Python contracts feed synthetic state via stdin, then send these exact requests to TestClient.
export async function panelProbe(input) {
  const harness = panel(input);
  const { context, elements, calls } = harness;
  if (input.kind === 'keys') {
    for (const id of input.opens) { context.openKeyEdit(id); await context.saveKeyEdit(); }
  } else if (input.kind === 'models') {
    modelDOM(harness, input.edits);
    await context.saveModelsConfig();
  } else if (input.kind === 'account') {
    context.openAccModal(input.account || null, input.provider);
    elements.accName.value = 'panel-test';
    await context.saveAccount();
  } else {
    throw new Error(`unknown probe ${input.kind}`);
  }
  return { calls, messages: harness.messages };
}
function catalog() {
  return {
    schema_version: 2,
    models: {
      'kimi-k3': { provider: 'kimi', display: 'Kimi', internal: { id: 'old-id', scenario: 'keep', support_functions: ['text'], x_internal: { keep: true } },
        quality: { state: 'degraded', reason: 'canonical reason', x_review: { keep: true } }, limits: { context: 12345, output: 123 }, x_model: ['keep'] },
      'qwen3.7-plus': { provider: 'qwen', display: 'Qwen', internal: { id: 'other-id', x_internal: [1] }, quality: { state: 'verified', x_other: true } },
    },
    quality: { 'kimi-k3': { state: 'verified', x_mirror: true }, 'qwen3.7-plus': { state: 'verified' } },
    internal_map: { 'kimi-k3': 'old-id', 'qwen3.7-plus': 'other-id', 'extension-model': 'extension-id' },
    aliases: { latest: 'kimi-k3' }, fallbacks: { kimi: 'kimi-k3', qwen: 'qwen3.7-plus' },
    platforms: { kimi: { default_model: 'kimi-k3', x_platform: true }, qwen: { default_model: 'qwen3.7-plus' } },
    fallback_chains: {}, x_config: { keep: true },
  };
}
function keyState(firstModels) {
  return { keys: [
    { id: 'key-a', name: 'A', accounts: ['acc-ds'], models: firstModels },
    { id: 'key-b', name: 'B', note: 'keep', accounts: ['acc-qw'], models: ['qwen3.7-plus'] },
  ], accounts: [
    { id: 'acc-ds', name: 'DS', provider: 'deepseek' }, { id: 'acc-qw', name: 'QW', provider: 'qwen' },
  ], models: ['deepseek-v4.1-flash', 'qwen3.7-plus'], model_providers: { 'deepseek-v4.1-flash': 'deepseek', 'qwen3.7-plus': 'qwen' } };
}

if (process.argv.includes('--panel-probe')) {
  let input = '';
  for await (const chunk of process.stdin) input += chunk;
  process.stdout.write(JSON.stringify(await panelProbe(JSON.parse(input))));
} else {
  for (const [name, firstModels] of [['restricted A', ['deepseek-v4.1-flash']], ['unrestricted A', []]]) {
    test(`opening ${name} then restricted B preserves the actual PUT whitelist`, async () => {
      const { calls } = await panelProbe({ kind: 'keys', state: keyState(firstModels), opens: ['key-a', 'key-b'] });
      assert.deepEqual(calls[1], { path: '/keys/key-b', method: 'PUT', body: { name: 'B', note: 'keep', accounts: ['acc-qw'], models: ['qwen3.7-plus'] } });
      assert.deepEqual(calls[0].body.models, firstModels);
    });
  }
  test('reopening after cancel discards stale unsaved model selections', async () => {
    const h = panel({ state: keyState(['deepseek-v4.1-flash']) });
    h.context.openKeyEdit('key-a');
    h.elements.editKeyModel.inputs[0].checked = false;
    h.context.openKeyEdit('key-b');
    await h.context.saveKeyEdit();
    assert.deepEqual(h.calls[0].body.models, ['qwen3.7-plus']);
  });
  test('account onchange still reads current model checkbox edits', async () => {
    const state = keyState(['deepseek-v4.1-flash']);
    state.keys[0].accounts = [];
    const h = panel({ state });
    h.context.openKeyEdit('key-a');
    for (const input of h.elements.editKeyModel.inputs) input.checked = input.value === 'qwen3.7-plus';
    h.elements.editKeyAcc.inputs.find(input => input.value === 'acc-qw').checked = true;
    h.context.renderKeyModelPicker();
    await h.context.saveKeyEdit();
    assert.deepEqual(h.calls[0].body.models, ['qwen3.7-plus']);
  });
  test('quality display follows canonical nested state over the compatibility mirror', () => {
    const cfg = catalog(), h = panel({ config: cfg });
    assert.match(h.context.modelEditorRowHTML('kimi-k3', cfg.models['kimi-k3']), /value="degraded" selected/);
  });
  test('save edits canonical internal.id and quality while preserving hidden fields and other platforms', async () => {
    const cfg = catalog();
    const { calls } = await panelProbe({ kind: 'models', config: cfg, provider: 'kimi', edits: {
      quality: { 'kimi-k3': 'verified' }, display: { 'kimi-k3': 'Renamed' },
      internalMap: 'kimi-k3=new-id\nqwen3.7-plus=other-id\nextension-model=extension-id',
    } });
    const saved = calls[0].body.config;
    assert.equal(saved.models['kimi-k3'].internal.id, 'new-id');
    assert.equal(saved.models['kimi-k3'].quality.state, 'verified');
    assert.equal(saved.quality['kimi-k3'].state, 'verified');
    assert.deepEqual(saved.models['kimi-k3'].internal.x_internal, cfg.models['kimi-k3'].internal.x_internal);
    assert.deepEqual(saved.models['kimi-k3'].quality.x_review, cfg.models['kimi-k3'].quality.x_review);
    assert.equal(saved.quality['kimi-k3'].x_mirror, true);
    assert.equal(saved.models['kimi-k3'].quality.reason, 'canonical reason');
    assert.equal(saved.models['kimi-k3'].display, 'Renamed');
    for (const key of ['limits', 'x_model']) assert.deepEqual(saved.models['kimi-k3'][key], cfg.models['kimi-k3'][key]);
    assert.deepEqual(saved.models['qwen3.7-plus'], cfg.models['qwen3.7-plus']);
    assert.deepEqual(saved.platforms.qwen, cfg.platforms.qwen);
    assert.deepEqual(saved.x_config, cfg.x_config);
    assert.equal(saved.internal_map['extension-model'], 'extension-id');
    assert.deepEqual(cfg, catalog(), 'saving must not mutate the loaded config');
  });
  test('saving one platform does not add blank internal fields to an untouched platform', async () => {
    const cfg = catalog();
    delete cfg.models['qwen3.7-plus'].internal.id;
    delete cfg.internal_map['qwen3.7-plus'];
    const { calls } = await panelProbe({ kind: 'models', config: cfg, provider: 'kimi' });
    assert.deepEqual(calls[0].body.config.models['qwen3.7-plus'], cfg.models['qwen3.7-plus']);
  });
  test('clearing quality removes canonical and mirror entries', async () => {
    const { calls } = await panelProbe({ kind: 'models', config: catalog(), provider: 'kimi', edits: { quality: { 'kimi-k3': '' } } });
    assert.equal('quality' in calls[0].body.config.models['kimi-k3'], false);
    assert.equal('kimi-k3' in calls[0].body.config.quality, false);
  });
  test('removing an internal mapping also clears nested id without dropping other internal fields', async () => {
    const { calls } = await panelProbe({ kind: 'models', config: catalog(), provider: 'kimi', edits: { internalMap: 'qwen3.7-plus=other-id\nextension-model=extension-id' } });
    const saved = calls[0].body.config;
    assert.equal(saved.models['kimi-k3'].internal.id, '');
    assert.equal(saved.models['kimi-k3'].internal.scenario, 'keep');
    assert.equal('kimi-k3' in saved.internal_map, false);
  });
  test('absent mapping and alias editors preserve their stored values', async () => {
    const cfg = catalog();
    const { calls } = await panelProbe({ kind: 'models', config: cfg, provider: 'kimi', edits: { noMap: true, noAliases: true } });
    assert.deepEqual(calls[0].body.config.internal_map, cfg.internal_map);
    assert.deepEqual(calls[0].body.config.aliases, cfg.aliases);
  });
  test('deleting a model still prunes fallback links without deleting other platform models', async () => {
    const cfg = catalog();
    cfg.fallback_chains = { 'kimi-k3': ['qwen3.7-plus'], 'qwen3.7-plus': ['kimi-k3'] };
    const { calls } = await panelProbe({ kind: 'models', config: cfg, provider: 'kimi', edits: { removed: ['kimi-k3'] } });
    const saved = calls[0].body.config;
    assert.equal('kimi-k3' in saved.models, false);
    assert.equal('kimi-k3' in saved.quality, false);
    assert.deepEqual(saved.fallback_chains, {});
    assert.deepEqual(saved.models['qwen3.7-plus'], cfg.models['qwen3.7-plus']);
  });
  test('Yuanbao add-account preset selects its builtin enum and displays state-only guidance', async () => {
    const h = panel();
    h.context.openAccModal(null, 'yuanbao');
    assert.equal(h.elements.accProvider.value, 'yuanbao');
    assert.match(h.elements['lbl-accProvider'].textContent, /Yuanbao/);
    assert.equal(h.elements.accCustomWrap.style.display, 'none');
    assert.match(h.elements.accCredHint.textContent, /元宝.*浏览器.*登录态/);
    assert.match(h.elements.accCredHint.textContent, /不.*(?:提取|填写).*token/i);
    h.elements.accName.value = 'YB';
    await h.context.saveAccount();
    assert.equal(h.calls[0].path, '/accounts');
    assert.equal(h.calls[0].body.provider, 'yuanbao');
    assert.equal('auth_token' in h.calls[0].body, false);
    assert.equal('models' in h.calls[0].body, false);
  });
  test('switching to Yuanbao hides manual credentials and never submits stale tokens', async () => {
    const h = panel();
    h.context.openAccModal(null, 'deepseek');
    h.elements.accToken.value = 'synthetic-stale-token';
    h.elements.accCookie.value = 'synthetic-stale-cookie';
    h.elements.accProvider.value = 'yuanbao';
    h.context.onProviderChange();
    assert.equal(h.elements.accAdv.style.display, 'none');
    assert.match(h.elements.accModalHint.textContent, /元宝.*登录态/);
    await h.context.saveAccount();
    assert.equal('auth_token' in h.calls[0].body, false);
    assert.equal('cookie' in h.calls[0].body, false);
    h.elements.accProvider.value = 'deepseek';
    h.context.onProviderChange();
    assert.equal(h.elements.accAdv.style.display, '');
    assert.match(h.elements.accModalHint.innerHTML, /凭证会自动抓取/);
  });
  test('Yuanbao metadata fallback is builtin, not a custom API site', () => {
    const h = panel();
    const card = clone(h.context.deriveProviders({ accounts: [] })).find(item => item.id === 'yuanbao');
    assert.ok(card);
    assert.equal(card.custom, false);
    assert.match(card.name, /Yuanbao/);
  });
  test('existing Yuanbao accounts keep their enum and browser login endpoint', async () => {
    const h = panel();
    h.context.openAccModal({ id: 'acc-yb', name: 'YB', provider: 'yuanbao' });
    assert.equal(h.elements.accProvider.value, 'yuanbao');
    assert.equal(h.elements.accProvider.disabled, true);
    await h.context.browserLogin('acc-yb');
    assert.equal(h.calls[0].path, '/accounts/acc-yb/login');
  });
  test('custom-site preset retains the existing custom flow', () => {
    const h = panel();
    h.context.openAccModal(null, 'my-custom-api');
    assert.equal(h.elements.accProvider.value, '__custom__');
    assert.equal(h.elements.accCustomWrap.style.display, '');
  });
  for (const ready of [false, true]) {
    test(`Yuanbao account display uses login state, not empty token fields (ready=${ready})`, () => {
      const h = panel({ provider: 'yuanbao' });
      h.context.renderAccounts({ accounts: [{ id: 'acc-yb', name: 'YB', provider: 'yuanbao', enabled: true, profile: { credential_mode: 'profile', login: { ok: ready } } }] });
      assert.doesNotMatch(h.table.innerHTML, /未填写凭证/);
      assert.match(h.table.innerHTML, ready ? /登录态已保存/ : /待浏览器登录/);
    });
  }
  test('unsupported Yuanbao credential check is explained without calling the generic endpoint', async () => {
    const h = panel({ state: { accounts: [{ id: 'acc-yb', name: 'YB', provider: 'yuanbao' }] } });
    await h.context.checkAcc('acc-yb');
    assert.equal(h.calls.length, 0);
    assert.match(h.messages.join(' '), /元宝.*不支持.*凭证检查/);
  });
  test('check-all skips Yuanbao and still checks supported accounts', async () => {
    const h = panel({ state: { accounts: [{ id: 'acc-yb', name: 'YB', provider: 'yuanbao' }, { id: 'acc-ds', name: 'DS', provider: 'deepseek', enabled: true, login_ready: true }] } });
    await h.context.checkAllAcc();
    assert.deepEqual(h.calls.map(call => call.path), ['/accounts/acc-ds/check']);
    assert.match(h.messages.join(' '), /跳过.*元宝/);
  });
  test('batch check skips disabled, pending, expired and cooling accounts, and requires confirmation', async () => {
    const base = { provider: 'kimi', enabled: true, login_ready: true };
    const accounts = [{ id: 'disabled', enabled: false }, { id: 'empty', login_ready: false },
      { id: 'expired', health: 'expired' }, { id: 'cooling' }, { id: 'ok' }].map(row => ({ ...base, ...row }));
    const h = panel({ state: { accounts, cooldowns: { cooling: 60 } } });
    h.context.uiConfirm = async () => false;
    await h.context.checkAllAcc();
    assert.equal(h.calls.length, 0);
    assert.equal(h.elements.checkAllBtn.disabled, false);
    h.context.uiConfirm = async () => true;
    await h.context.checkAllAcc();
    assert.deepEqual(h.calls.map(call => call.path), ['/accounts/ok/check']);
  });
  test('Yuanbao-only check-all explains the unsupported operation', async () => {
    const h = panel({ state: { accounts: [{ id: 'acc-yb', name: 'YB', provider: 'yuanbao' }] } });
    await h.context.checkAllAcc();
    assert.equal(h.calls.length, 0);
    assert.match(h.messages.join(' '), /元宝.*不支持.*凭证检查/);
  });
}
