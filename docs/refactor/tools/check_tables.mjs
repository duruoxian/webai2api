import fs from 'node:fs';
const p = 'docs/refactor/00-audit-frontend-plugin.md';
const lines = fs.readFileSync(p, 'utf8').split(/\r?\n/);
// Escaped pipes (\|) are literal cell content; replace them before splitting.
const count = (s) => s.split('\\|').join('X').split('|').length - 2;
let i = 0;
const bad = [];
while (i < lines.length) {
  if (/^\|/.test(lines[i]) && i + 1 < lines.length && /^\|\s*-{2,}/.test(lines[i + 1])) {
    const head = count(lines[i]);
    let j = i + 2;
    while (j < lines.length && /^\|/.test(lines[j])) {
      const c = count(lines[j]);
      if (c !== head) bad.push([j + 1, c, head, lines[j].slice(0, 100)]);
      j++;
    }
    i = j;
    continue;
  }
  i++;
}
console.log('misaligned rows:', bad.length);
bad.forEach((b) => console.log(b[0], 'cols', b[1], 'want', b[2], '|', b[3]));