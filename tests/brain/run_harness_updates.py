"""Isolated harness checks. Optionally target an installed backend with XOD_BENCH_BACKEND."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import AsyncMock, patch

tmp=tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
from app import paths, platform_info
paths.DEV_ENV_PATH = Path(tmp.name)/"absent.env"
from app.agent import tools
from app.services import execution_context as ctx, storage, llm_routing, pricing, llm, model_hub

storage.init_db()
original=[dict(role="user",content="Quote: Mac")]
host=ctx.host_messages(original)
assert platform_info.OS_NAME in host[0]["content"] and host[1:]==original
assert host==ctx.host_messages(host)
select="browser_select"
fill="browser_fill_form"
assert tools._browser_args(select,dict(css="#office",option="North"))==dict(selector="#office",value="North")
assert tools._browser_args(fill,dict(inputs='[{"label":"Project","text":"Harbor"}]'))==dict(fields=[dict(label="Project",value="Harbor")])
for bad in (dict(fields=[]),dict(fields=[dict(value="x")]),dict(label="A",text="x",value="y"),
            dict(fields="bad"),dict(label="A",value="x",submit=True),dict(index=-1,value="x")):
    try:
        tools._browser_args(fill,bad)
    except ValueError:
        continue
    raise AssertionError(bad)

async def recovery():
    with patch.object(tools,"_execute_tool",new=AsyncMock(side_effect=[TimeoutError(),{"success":True}])) as mock:
        res=await tools._dispatch_with_recovery("computer_read_file",{},None)
        assert res["recovery_attempts"]==1 and mock.await_count==2
    with patch.object(tools,"_execute_tool",new=AsyncMock(side_effect=TimeoutError())) as mock:
        for name in ("computer_write_file",fill,"browser_interact"):
            try:
                await tools._dispatch_with_recovery(name,{},None)
            except TimeoutError:
                pass
        assert mock.await_count==3
asyncio.run(recovery())
ev=dict(type="tool_result",name=select,data=dict(error="permission denied",tab_id="xyz",url="https://example.com/?secret=test"))
assert "permission denied" in ctx.footer([ev])
assert not ctx.footer([ev,dict(ev,data={"success":True})])
sid=storage.create_session()["id"]
storage.add_message(sid,"user","Fill this draft")
storage.add_message(sid,"assistant","Paused",tool_events=[ev])
turn=storage.add_message(sid,"user","continue")["id"]
ref=ctx.reference(sid,turn,"continue")
assert all(s in ref for s in ("xyz","example.com","Fill this draft")) and "secret" not in ref
assert not ctx.reference("unrelated",turn,"continue") and not ctx.reference(sid,turn,"other task")
assert len(model_hub.FIREWORKS_FEATURED)>=5
for item in llm._fireworks_presets():
    m=item["id"]
    assert m in model_hub.FIREWORKS_FEATURED and "uncensored status unverified" in item["name"]
    rates=pricing.price_for("fireworks",m)
    assert llm_routing.price_for(m)==(rates["input"],rates["output"])
route=llm_routing.start_turn()
llm_routing.record("fireworks",m,dict(prompt_tokens=15,completion_tokens=9,prompt_tokens_details={"cached_tokens":5}))
assert ctx.usage(route.call_records)[m]==dict(calls=1,prompt=15,output=9,cached=5,unknown=0,errors=0)
print("PASS platform, tool repair, bounded recovery, issue reporting, context isolation, pricing and usage")

from app.services import setup_wizard, browser_choice
from app.config import settings
empty=dict(models=[],online=False)
state=dict(cloud_keys=["fireworks"],underkeel=empty,ollama=empty,lm_studio=empty,builtin=[],brain={})
with patch.object(setup_wizard,"status",AsyncMock(return_value=state)), \
     patch.object(settings,"llm_provider","fireworks"),patch.object(settings,"llm_model",m):
    choices=asyncio.run(setup_wizard.quick())["choices"]
    fw=[c for c in choices if c["provider"]=="fireworks"]
    assert len(fw)==5 and sum(c["current"] for c in fw)==1
    for choice in fw:
        assert "out per 1M" in choice["rate_note"] and "uncensored status unverified" in choice["rate_note"]
title=browser_choice.named_tab('use my "Acme Jobs" tab')
assert title=="title:Acme Jobs"
assert not browser_choice.named_tab('use "Acme" tab or "Careers" tab')
tabs=[dict(type="page",id=str(i),title="Acme Jobs") for i in range(2)]
assert len(browser_choice.title_tabs(title[6:],tabs,[]))==2
assert browser_choice.title_tabs(title[6:],tabs,["0"])==tabs[1:]
print("PASS Fireworks quick picker, named tab matching and exclusions")

assert llm_routing.price_for("accounts/fireworks/models/unknown") is None

requested = browser_choice.requested_application_page
goal="Use the already open tab at https://jobs.example.com to fill this job application."
assert requested(goal, "https://jobs.example.com/role/123")
for wrong in ("http://jobs.example.com/", "https://jobs.example.com.other.org/",
              "https://jobs.example.com:8443/", "https://jobs.example.com@other.org/"):
    assert not requested(goal,wrong)
assert not requested(goal.replace(".com",".com/other"), "https://jobs.example.com/role/123")
assert not requested(goal+" https://example.net", "https://jobs.example.com/role/123")

assert browser_choice.named_tab("in Chrome use the Training desk 42 tab")=="title:Training desk 42"
assert not browser_choice.named_tab("use the last tab")
assert not browser_choice.named_tab("use my first tab or the last tab")
for turn in ("I've got it open", "it’s open in Chrome", "don't open another tab", "the tab is ready"):
    assert browser_choice.existing_tab_request(turn)
assert not browser_choice.existing_tab_request("open a new tab")

from app.services import application_answers as answers
line = "I'm authorized to work in Canada, can start in two weeks and prefer remote."
assert answers.collect(line) == {"authorization":"I'm authorized to work in Canada",
                                 "start":"in two weeks","arrangement":"remote"}
assert answers.collect("I can start immediately, prefer hybrid, and can work 30 hours a week.") == {
    "start":"immediately","arrangement":"hybrid","weekly:hour":"30"}
for ambiguous in ("I prefer remote and prefer hybrid.", "I can start tomorrow and prefer remote, maybe.",
                  "I can start in two weeks and prefer nights but I'm not sure.",
                  "I can start immediately, prefer nights and submit it."):
    assert not answers.collect(ambiguous), ambiguous
assert answers.collect("I am authorized to work in Trinidad and Tobago.") == {
    "authorization":"I am authorized to work in Trinidad and Tobago."}
print("PASS natural multi-field replies, conflicts, corrections and country names")
from app.services import application_reply
grouped=application_reply._prompt("Work authorization",{},[("Earliest start date",5),("Preferred work arrangement",6)])
assert "one sentence" in grouped and "Earliest start date" in grouped and "Preferred work arrangement" in grouped
assert "one sentence" not in application_reply._prompt("Work authorization",{},[("Salary",3)])
assert "one sentence" not in application_reply._prompt("Preferred schedule",{"choices":["Days","Nights"]},[("Start date",3)])
print("PASS grouped questions and exact-option prompts")
