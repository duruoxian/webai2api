import fs from 'node:fs';
const p = 'docs/refactor/00-audit-frontend-plugin.md';
let s = fs.readFileSync(p, 'utf8');
const needle = '/opencode/connect|disconnect';
const n = s.split(needle).length - 1;
s = s.split(needle).join('/opencode/connect \| disconnect');
fs.writeFileSync(p, s);
console.log('replaced', n);
