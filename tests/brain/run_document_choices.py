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
