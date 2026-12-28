"""Exercise documentation grounding using synthetic menu labels and a changed page."""
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.services.document_choices import choose
from app.services.browser_choices import decode

url = "https://example.org/docs/"
chapter = url + "maps.html"
goal = "Open the chapter about maps. What section covers polar projections?"
page = {"url":url, "links":[["Map basics", url + "intro.html"], ["Maps",chapter],
        ["Maps",url + "delete.html"],["Maps","https://example.org.other.com/docs/maps.html"],
        ["Projections","javascript:void(0)"], ["Maps",chapter+"?logout=yes"]], "facts":[]}
menu = choose(goal,url,page,False)
assert decode("1",menu[1]) == {"action":"navigate","url":chapter} and len(menu[1]) == 1
assert not decode("0",menu[1]) and not decode("2",menu[1])
assert not choose(goal,chapter,page,False)
assert not choose(goal,url,dict(page,links=[]),False)
assert not choose(goal+" Delete a page.",url,page,False)
assert not choose("Read my account and find the manual.",url,page,False)
print("PASS same-site document links, changed destination, blocked actions and out-of-range options")
article = {"url":chapter, "facts":[["9. Polar projections","Details"],["8. Maps","Unrelated details"]]}
p,choices = choose(goal,chapter,article,True)
assert len(choices) == 1 and "9. Polar projections" in choices[0]["answer"]
assert choose(goal,chapter,dict(article,facts=[["3. Cylinders","Other"]]),True) is None
print("PASS current heading required for evidence")
docs = "https://manual.example.org/"
guide = docs + "user/quickstart/"
task = "Find the official documentation from this project page. Open the Quickstart. How do I set query parameters?"
index = {"url":url,"links":[["Documentation",docs],["Documentation",docs]],"facts":[]}
assert choose(task,url,index,False)[1] == [{"action":"navigate","url":docs}]
for target in ["http://manual.example.org/", "https://localhost/", "https://127.0.0.1/",
               "https://example.org@evil.org/", "https://manual.example.org/confirm/",
               "https://manual.example.org:9000/", "https://manual.example.org/%64elete/"]:
    assert choose(task,url,dict(index,links=[["Documentation", target]]),False) is None
assert choose(task,url,dict(index,links=[["Documentation and offers",docs]]),False) is None
landing = {"url":docs, "links":[["Quickstart",guide]],"facts":[]}
assert choose(task,docs,landing,True)[1] == [{"action":"navigate","url":guide}]
answer = {"url":guide, "links":[], "facts":[], "paragraphs":["For query parameters use the query_args option."]}
assert "query_args" in choose(task,guide,answer,True)[1][0]["answer"]
assert choose(task,docs,dict(answer,url=docs),True) is None
assert choose(task,guide,dict(answer,paragraphs=["For details see the downloads."]),True) is None
print("PASS constrained public handoff, intermediate page and grounded paragraph")

import asyncio
from unittest.mock import AsyncMock, patch
from app.services import document_choices


async def verify_destinations():
    browser = AsyncMock()
    version = docs + "en/stable/"
    browser.evaluate_js.return_value = {"result": dict(landing,url=version)}
    assert await document_choices.redirected_index(browser,task,docs,version)
    assert not await document_choices.redirected_index(browser,task,url,version)
    assert not await document_choices.redirected_index(browser,task,docs,docs+"login/")
    browser.evaluate_js.return_value = {"result": dict(landing,url=version,links=[])}
    assert not await document_choices.redirected_index(browser,task,docs,version)
    browser.evaluate_js.return_value = {"result": index}
    mixed = [(2,1,6,"",(host,443)) for host in ("8.8.8.8","127.0.0.1")]
    with patch.object(asyncio.get_running_loop(),"getaddrinfo",AsyncMock(return_value=mixed)):
        assert not await document_choices.menu(browser,task,url,False)
    print("PASS version index, missing next link, unrelated redirect and mixed address rejection")


asyncio.run(verify_destinations())
