import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Pin the user's chosen historical artwork, not an approximation of its colors/shape.
const PNG_BLOB = 'c3064896029398f24b22a576341e68df9c8f2171'; // 1ffc919:assets/webai2api-lite.png
const ICO_BLOB = '2abbfe8d772487ef0bc276f794d528415e247cbb'; // ecf2236:assets/webai2api-lite.ico
const read = path => readFileSync(new URL(path, import.meta.url));
const html = read('../../webai2api/web/index.html').toString('utf8');
const css = read('../../webai2api/web/app.css').toString('utf8');
const blob = bytes => createHash('sha1').update(`blob ${bytes.length}\0`).update(bytes).digest('hex');
function originalPNG(bytes, location) {
  assert.equal(blob(bytes), PNG_BLOB, `${location} must contain the exact historical blue PNG`);
  assert.equal(bytes.length, 11411);
  assert.equal(bytes.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
  assert.equal(bytes.readUInt32BE(16), 256);
  assert.equal(bytes.readUInt32BE(20), 256);
}
function embeddedPNG(uri, location) {
  assert.match(uri || '', /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/, `${location} must embed the original PNG`);
  originalPNG(Buffer.from(uri.slice('data:image/png;base64,'.length), 'base64'), location);
}
function rule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const body = css.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`))?.[1];
  assert.ok(body, `missing style ${selector}`);
  return Object.fromEntries(body.split(';').filter(part => part.trim()).map(part => part.trim().split(/\s*:\s*/)));
}

test('plugin PNG is the exact 256px historical blue original', () => {
  originalPNG(read('../assets/logo.png'), 'plugin/assets/logo.png');
});

test('desktop ICO is the historical corrected multiresolution original', () => {
  const ico = read('../../assets/webai2api.ico');
  assert.equal(blob(ico), ICO_BLOB);
  assert.equal(ico.readUInt16LE(0), 0);
  assert.equal(ico.readUInt16LE(2), 1);
  assert.equal(ico.readUInt16LE(4), 7);
  const sizes = [];
  for (let index = 0; index < 7; index++) {
    const entry = 6 + index * 16;
    const width = ico[entry] || 256, height = ico[entry + 1] || 256;
    const length = ico.readUInt32LE(entry + 8), offset = ico.readUInt32LE(entry + 12);
    assert.equal(width, height);
    assert.ok(offset >= 118 && offset + length <= ico.length);
    sizes.push(width);
    if (width === 256) originalPNG(ico.subarray(offset, offset + length), 'ICO 256px frame');
  }
  assert.deepEqual(sizes, [16, 24, 32, 48, 64, 128, 256]);
});

test('SVG preserves its dimensions and embeds the original pixels without redrawing', () => {
  const svg = read('../assets/logo.svg').toString('utf8');
  assert.match(svg, /<svg\b[^>]*viewBox="0 0 256 256"/);
  assert.match(svg, /<svg\b[^>]*width="256"[^>]*height="256"/);
  assert.doesNotMatch(svg, /<(?:path|rect|circle|filter|mask)\b/);
  embeddedPNG(svg.match(/<image\b[^>]*\bhref="([^"]+)"/)?.[1], 'plugin/assets/logo.svg');
});

for (const path of ['../../package.json', '../package.json']) {
  test(`${path} magpie.icon embeds the identical original PNG`, () => {
    embeddedPNG(JSON.parse(read(path).toString('utf8')).magpie.icon, path);
  });
}

test('desktop favicon embeds the identical original PNG without an extra HTTP dependency', () => {
  const icon = html.match(/<link\b[^>]*rel="icon"[^>]*>/)?.[0];
  embeddedPNG(icon?.match(/\bhref="([^"]+)"/)?.[1], 'desktop favicon');
});

test('login and topbar brand marks both use original PNG pixels and retain their layout wrappers', () => {
  const marks = [...html.matchAll(/<div class="brand-logo">([\s\S]*?)<\/div>/g)];
  assert.equal(marks.length, 2);
  for (const [index, mark] of marks.entries()) {
    assert.doesNotMatch(mark[1], /<svg\b/);
    assert.match(mark[1], /<img\b[^>]*\balt=""/);
    embeddedPNG(mark[1].match(/<img\b[^>]*\bsrc="([^"]+)"/)?.[1], `desktop brand ${index}`);
  }
  assert.equal(rule('.brand-logo').width, '22px');
  assert.equal(rule('.brand-logo').height, '22px');
  assert.equal(rule('.login-wrap .brand-logo').width, '56px');
  assert.equal(rule('.login-wrap .brand-logo').height, '56px');
  assert.equal(rule('.brand-logo img').width, '100%');
  assert.equal(rule('.brand-logo img').height, '100%');
});

test('desktop inline scripts remain syntactically valid after local DOM changes', () => {
  const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)];
  assert.ok(scripts.length >= 2);
  for (const [, script] of scripts) new vm.Script(script);
});
