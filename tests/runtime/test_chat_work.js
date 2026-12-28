// Exercise the production poller without a browser or network.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const code = fs.readFileSync("app/static/js/app.js", "utf8");
const start = code.indexOf("function watchChatWork(");
const end = code.indexOf("function renderStoredAssistantMessage", start);
assert(start >= 0 && end > start);
const timers = [];
const replies = [];
const ctx = {
  currentSessionId: "s",
  setTimeout: (fn, ms) => timers.push({ fn, ms }),
  fetch: async url => {
    assert.equal(url, "/api/sessions/s/work/m");
    return replies.shift()();
  }
};
vm.runInNewContext(code.slice(start,end), ctx);
const values = [];
const watch = () => ctx.watchChatWork("s","m",{isConnected:true}, value => values.push(value));
const respond = data => replies.push(() => ({ok:true, json: async () => data}));
(async () => {
  watch();
  replies.push(() => {throw new Error("offline");});
  await timers.shift().fn();
  assert(timers[0].ms > 1200);
  respond({id:"m",content:"Working"});
  await timers.shift().fn();
  respond({id:"m",content:"Complete",finished:true});
  await timers.shift().fn();
  assert.deepEqual(values,["Working","Complete"]);
  assert.equal(timers.length,0);
  watch();
  replies.push(() => ({ok:true,json:async () => {
    ctx.currentSessionId = "another";
    return {id:"m",content:"wrong thread"};
  }}));
  await timers.shift().fn();
  assert.equal(timers.length,0);
  assert.equal(values.length,2);
  console.log("PASS transient disconnect, progress, terminal state and thread isolation");
})().catch(e => {console.error(e);process.exitCode=1;});
