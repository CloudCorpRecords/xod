// Run the actual Work composer with a controlled asynchronous preview.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const folderA = "D:/projects/first", folderB = "D:/projects/other";
const card = {classList:{add(){},remove(){}}};
const previews = [], dispatched = [];
const ctx = {
  document: {getElementById:id => id === "workPlanCard" ? card : null, addEventListener(){}},
  setInterval(){}, WorkRouter: {classifyWorkRequest:()=>({kind:"mission",needsConfirm:true}),confirmReason:()=>"Review"},
  fetch:async url=>({json:async()=>url.endsWith("/plan") ? new Promise(resolve=>previews.push(resolve)) : {}}),
  __xodCreateMission:async (goal,keep,folder)=>{dispatched.push([goal,folder]);return true;},
  xodWorkFolder:()=>folderA
};
ctx.window = ctx;
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../../app/static/js/work.js"),"utf8"),ctx);
const tick = () => new Promise(resolve=>setImmediate(resolve));
(async()=>{
  const one = ctx.submitWorkText("first request");
  await tick();
  ctx.xodWorkFolder = ()=>folderB;
  previews[0]({success:true,steps:[{title:"first plan"}]});
  await one;
  assert(card.innerHTML.includes(folderA));
  await ctx.confirmWorkPlan();
  assert.deepEqual(dispatched,[["first request",folderA]]);
  const old = ctx.submitWorkText("old request");
  await tick();
  ctx.xodWorkFolder = ()=>folderA;
  const latest = ctx.submitWorkText("latest request");
  await tick();
  previews[2]({success:true,steps:[{title:"latest plan"}]});
  await latest;
  previews[1]({success:true,steps:[{title:"old plan"}]});
  await old;
  assert(card.innerHTML.includes("latest plan"));
  await ctx.confirmWorkPlan();
  assert.deepEqual(dispatched[1],["latest request",folderA]);
  console.log("PASS project switch, out-of-order previews and confirmed folder");
})().catch(err=>{console.error(err);process.exitCode=1;});
