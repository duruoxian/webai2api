import fs from 'node:fs';
const p='webai2api/web/index.html';
const L=fs.readFileSync(p,'utf8').split(/\r?\n/);
// find inline script blocks
const blocks=[];let cur=null;
L.forEach((line,i)=>{const n=i+1;
 if(/^<script>/.test(line.trim())){cur={start:n,end:null};}
 else if(/^<\/script>/.test(line.trim())&&cur){cur.end=n;blocks.push(cur);cur=null;}
});
console.log('script blocks:',JSON.stringify(blocks));
const js=blocks.filter(b=>b.end-b.start>100).map(b=>({...b,lines:L.slice(b.start,b.end-1)}));
const inline=js[0];
console.log('inline JS lines:',inline.end-inline.start-1,'range',inline.start,'-',inline.end);
const fnRe=/^\s*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(/;
const arrowRe=/^\s*(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(?[^=]*?\)?\s*=>/;
const fns=[];
inline.lines.forEach((line,idx)=>{const n=inline.start+1+idx;
 let m=line.match(fnRe); if(m){fns.push({name:m[1],line:n,kind:'function'});return;}
 m=line.match(arrowRe); if(m){fns.push({name:m[1],line:n,kind:'arrow'});}
});
console.log('total functions:',fns.length);
console.log('function kw:',fns.filter(f=>f.kind==='function').length,'arrow:',fns.filter(f=>f.kind==='arrow').length);
fs.writeFileSync('docs/refactor/tools/fns.json',JSON.stringify(fns,null,0));
// fetch calls in whole file
const fetchRe=/fetch\s*\(\s*([`'"][^`'"]*[`'"])/g;
let m,fe=[];const all=L.join('\n').split('\n');
all.forEach((line,i)=>{let mm;const g=new RegExp(fetchRe.source,'g');while((mm=g.exec(line)))fe.push({line:i+1,arg:mm[1]});});
console.log('fetch count:',fe.length);
fe.forEach(f=>console.log('  fetch',f.line,f.arg));
