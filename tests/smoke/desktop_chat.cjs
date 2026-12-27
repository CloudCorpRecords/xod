// Drive the real Electron renderer. Only the workspace preference is preseeded.
const { _electron } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const [binary, shell, folder, field] = process.argv.slice(2);
const base = "http://127.0.0.1:" + process.env.XOD_PORT;
async function run() {
  const hello = await (await fetch(base + "/api/cli/hello")).json();
  assert.equal(hello.data_dir, process.env.XOD_DATA_DIR);
  assert.equal(hello.version, require(path.resolve(shell, "package.json")).version);
  const profile = path.join(hello.data_dir, "Electron");
  const app = await _electron.launch({
    executablePath: binary,
    args: [shell, "--disable-gpu", "--user-data-dir=" + profile],
    timeout: 45000
  });
  try {
    const context = app.context();
    assert.equal(await app.evaluate(({app}) => app.getPath("userData")), profile);
    assert.equal(await app.evaluate(({app}) => app.isPackaged), false);
    let page;
    for (let n=0;n<150 && !page;n++) {
      page = app.windows().find(w => w.url().startsWith(base + "/"));
      if (!page) await new Promise(r=>setTimeout(r,200));
    }
    assert.ok(page,"No chat window on the isolated server");
    page.on("pageerror", e => console.log("Renderer error",e.message.slice(0,150)));
    await page.waitForLoadState("load");
    await page.evaluate(folder => localStorage.setItem("xod_active_scope",JSON.stringify({
      name:"Demo", type:"folder", path:folder
    })), folder);
    await page.reload();
    const input = page.locator("#chatInput");
    await input.waitFor({state:"visible",timeout:15000});
    await page.waitForFunction(() => document.body.innerText.includes("Demo"),null,{timeout:15000});
    const sent = [];
    context.on("request",r => {
      if(r.url()===base+"/api/chat" && r.method()==="POST") sent.push(r.postDataJSON().active_workspace_path);
    });
    console.log("Ready",hello.version);
    await input.fill("Can you look at crash.log and tell me why it crashed?");
    await page.locator("#sendButton").click({timeout:10000});
    try {
      await page.waitForFunction(key => document.body.innerText.includes(key) &&
        document.body.innerText.includes("KeyError") && document.body.innerText.includes("billing.py:2"),
        field,{timeout:150000});
    } catch (e) {
      console.log("Visible answer", (await page.locator("body").innerText()).slice(-700));
      throw e;
    }
    assert.deepEqual(sent,[folder]);
    console.log("PASS desktop chat used one request, restored workspace, rendered exact key and location");
    await page.reload();
    await input.waitFor();
    await page.locator('[data-kind="chat"]:visible').first().click({timeout:15000});
    await page.waitForFunction(key => document.body.innerText.includes(key),field,{timeout:12000});
    assert.deepEqual(sent,[folder]);
    console.log("PASS restored answer without replay");
  } finally { await app.close(); }
}
run().catch(e => {console.error(e);process.exitCode=1;});
