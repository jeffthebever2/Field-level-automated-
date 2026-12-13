// Exercise the generated review's handlers with a small test DOM. No browser required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
class Element {
  constructor(tag) { this.tag=tag; this.children=[]; this.handlers={}; this.currentTime=0; this.readyState=1; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children=nodes; }
  addEventListener(k,fn) { this.handlers[k]=fn; }
  get valueAsNumber() { return this.value==="" ? NaN : Number(this.value); }
  focus() {}
  remove() {}
  click() { return this.handlers.click?.() ?? this.onclick?.(); }
  play() { this.playing=true; return Promise.resolve(); }
  pause() { this.playing=false; }
}
async function main() {
  const html=fs.readFileSync(path.join(__dirname,"review.html"),"utf8");
  const source={name:"match.mp4",bytes:999,duration:60};
  const clip=(start,end)=>({start,end,approved:false,label:"Other",note:""});
  const elements=new Map(), get=id=>{
    if(!elements.has(id))elements.set(id,new Element(id));
    return elements.get(id);
  };
  get("manifest").textContent=JSON.stringify({version:1,source,clips:[{...clip(4,14),note:"Evidence gate passed; review before approving."},clip(24,34)]});
  const body=new Element("body");
  let downloaded;
  const URL={createObjectURL(obj){if(obj instanceof Blob)downloaded=obj;return "blob:test"},revokeObjectURL(){}};
  const document={getElementById:get,createElement:tag=>new Element(tag),body};
  const script=html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];
  vm.runInNewContext(script,{document,URL,Blob,setTimeout:f=>f()});
  const all=(e,tag)=>e.children.flatMap(c=>[...(c.tag===tag?[c]:[]),...all(c,tag)]);
  const field=i=>all(get("list"),"fieldset")[i];
  const btn=(i,label)=>all(field(i),"button").find(b=>b.textContent===label);
  const include=i=>all(field(i),"input").find(e=>e.type==="checkbox");
  get("save").click();
  assert.equal(downloaded,undefined);
  assert.match(get("status").textContent,/Include at least one/);
  get("draft").click();
  assert.equal(JSON.parse(await downloaded.text()).clips.length,2);
  get("file").handlers.change({target:{files:[{name:"wrong.mp4",size:999}]}});
  assert.match(get("status").textContent,/exact source/);
  get("file").handlers.change({target:{files:[{name:source.name,size:source.bytes}]}});
  btn(0,"Preview").click();
  assert.equal(get("video").currentTime,4);
  assert.equal(get("video").playing,true);
  get("video").currentTime=14;
  get("video").handlers.timeupdate();
  assert.equal(get("video").playing,false);
  // A second preview must wait for the new position to finish seeking.
  get("video").seeking=true;
  btn(1,"Preview").click();
  assert.equal(get("video").playing,false);
  get("video").handlers.timeupdate();
  assert.equal(get("video").playing,false);
  get("video").seeking=false;
  get("video").handlers.seeked();
  assert.equal(get("video").playing,true);
  // Native scrubbing leaves bounded clip mode; it must not stop the full match.
  get("video").currentTime=50;
  get("video").handlers.seeking();
  get("video").handlers.timeupdate();
  assert.equal(get("video").playing,true);
  btn(1,"Preview").click();
  get("full").click();
  get("video").currentTime=50;
  get("video").handlers.timeupdate();
  assert.equal(get("video").playing,true);
  assert.equal(include(0).disabled,false);
  include(0).checked=true;
  include(0).onchange();
  assert.equal(include(0).checked,true);
  const number=(i,k)=>all(field(i),"input").filter(e=>e.type==="number")[k];
  number(0,0).value="4.00";
  number(0,0).oninput();
  assert.equal(include(0).checked,true,"same numeric time preserves approval");
  number(0,0).value="5";
  number(0,0).oninput();
  assert.equal(include(0).checked,false);
  assert.equal(include(0).disabled,true);
  assert.match(field(0).children.map(e=>e.textContent).join(" "),/previous evidence no longer applies/);
  number(0,1).value="15";
  number(0,1).oninput();
  get("draft").click();
  const changedDraft=downloaded;
  await get("load").onchange({target:{files:[changedDraft]}});
  assert.equal(include(0).disabled,true);
  assert.equal(include(0).checked,false);
  get("save").click();
  assert.equal(downloaded,changedDraft,"edited cut is not exported");
  btn(0,"Preview").click();
  get("video").currentTime=15;
  get("video").handlers.seeking();
  get("video").handlers.timeupdate();
  assert.equal(include(0).disabled,true,"scrubbing to end is not a complete preview");
  btn(0,"Preview").click();
  get("video").currentTime=15;
  get("video").handlers.timeupdate();
  include(0).checked=true;
  include(0).onchange();
  assert.equal(include(0).checked,true);
  get("video").currentTime=6.24;
  btn(0,"Set start here").click();
  assert.equal(include(0).checked,false);
  assert.equal(include(0).disabled,true);
  get("video").currentTime=12.75;
  btn(0,"Set end here").click();
  btn(0,"Preview").click();
  get("video").currentTime=12.75;
  get("video").handlers.timeupdate();
  include(0).checked=true;
  include(0).onchange();
  btn(0,"Move down").click();
  assert.equal(include(1).checked,true);
  const uncheckedStart=all(field(0),"input").find(e=>e.type==="number");
  uncheckedStart.value="";
  uncheckedStart.oninput();
  get("draft").click();
  const draft=downloaded;
  assert.equal(JSON.parse(await draft.text()).clips[0].start,null);
  get("save").click();
  const review=JSON.parse(await downloaded.text());
  assert.equal(review.clips.length,1);
  assert.deepEqual([review.clips[0].start,review.clips[0].end],[6.24,12.75]);
  btn(1,"Remove").click();
  assert.equal(all(get("list"),"fieldset").length,1);
  await get("load").onchange({target:{files:[draft]}});
  assert.equal(include(1).checked,true);
  assert.equal(all(field(0),"input").find(e=>e.type==="number").value,"");
  get("video").currentTime=46;
  get("add").click();
  assert.equal(all(get("list"),"fieldset").length,3);
  assert.equal(include(2).checked,false);
  const selector=all(field(1),"select")[0];
  selector.value="Serve";
  selector.onchange();
  assert.equal(include(1).checked,false,"changing the play label invalidates approval");
  assert.equal(include(1).disabled,true);
  const oldDraft=new Blob([JSON.stringify({version:1,source,clips:[{...clip(2,4),approved:true}]})]);
  await get("load").onchange({target:{files:[oldDraft]}});
  assert.equal(include(0).checked,false);
  assert.match(get("status").textContent,/Older approvals need a fresh preview/);
  console.log("Review handlers: source validation, playback bounds, trimming, reorder, export, restore, and add passed.");
}
main().catch(e=>{console.error(e);process.exitCode=1});
