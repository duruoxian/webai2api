import fs from 'node:fs';
const L=fs.readFileSync('webai2api/web/index.html','utf8').split(/\r?\n/);
const inJs=i=>i>=845&&i<3382;
// ids declared in markup
const ids=new Set();
L.forEach((l,i)=>{ if(!inJs(i+1)) for(const m of l.matchAll(/\bid="([^"]+)"/g)) ids.add(m[1]); });
console.log('DOM ids in markup:',ids.size);
// access points
const acc={};
L.forEach((l,i)=>{const n=i+1; if(!inJs(n))return;
 for(const m of l.matchAll(/\$\('#([\w-]+)'\)/g)) (acc[m[1]]??=[]).push(n);
 for(const m of l.matchAll(/getElementById\(\s*'([\w-]+)'/g)) (acc[m[1]]??=[]).push(n);
});
const missing=[...ids].filter(x=>!acc[x]);
const ghost=Object.keys(acc).filter(x=>!ids.has(x));
console.log('accessed ids:',Object.keys(acc).length);
console.log('declared-but-never-accessed:',missing.length, missing.join(','));
console.log('accessed-but-not-in-markup (dynamic):',ghost.length, ghost.join(','));
// interval/timeout/SSE/listener
const pats={'setInterval':/setInterval\s*\(/,'setTimeout':/setTimeout\s*\(/,'requestAnimationFrame':/requestAnimationFrame\s*\(/,'EventSource':/new\s+EventSource\s*\(/,'addEventListener':/addEventListener\s*\(/,'onclick-inline':/onclick=/};
for(const [k,v] of Object.entries(pats)){
 const ls=[];L.forEach((l,i)=>{const n=i+1;if(!inJs(n))return;if(v.test(l)&&!/^\s*\/\//.test(l))ls.push(n);});
 console.log(k, ls.length, ls.slice(0,40).join(','));
}
fs.writeFileSync('docs/refactor/tools/acc.json',JSON.stringify(acc,null,0));
