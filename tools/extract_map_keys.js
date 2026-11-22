const fs=require('fs'),zlib=require('zlib');
const src=fs.readFileSync(process.argv[2],'utf8');
const m=src.match(/DEVICE_INFO: Final = \(\s*((?:"[^"]*"\s*)+)\)/);
const b=[...m[1].matchAll(/"([^"]*)"/g)].map(x=>x[1]).join('');
const info=JSON.parse(zlib.gunzipSync(Buffer.from(b,'base64')));
const [devices,caps,keys,models]=info;
const out={};
for(const [model,idx] of Object.entries(models)){const d=devices[idx]; if(d&&d.length===4&&d[3]>=0) out[model]=keys[d[3]];}
console.log(Object.keys(out).length, 'models with key of', Object.keys(models).length);
console.log(JSON.stringify(Object.entries(out).slice(0,5)));
fs.writeFileSync(process.argv[3], JSON.stringify(out));
