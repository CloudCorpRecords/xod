#!/usr/bin/env python3
"""Tests for AGE-114 (mission composition follow-on extraction) and AGE-115
(mission-harvested form values). These import the app modules, so run them
in the app's own Python environment (on the M1 install or a full venv):

    python3 tests/test_mission_composition.py
"""
import sys
sys.path.insert(0, ".")
from app.agent.researcher import AgenticResearcher
from app.services.browser_sandbox import _value_is_grounded

fails = []

def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (" " + str(extra) if not cond else ""))
    if not cond:
        fails.append(name)

fo = AgenticResearcher._follow_on_step

# The four measured battery prompts (brw-01/02/04/05/06 shape): the tail
# must be detected, with the target path inside the returned clause.
c = fo("Open the page http://127.0.0.1:8931/catalog in the browser. Find the price of the Aurora Wireless Mouse and write just that price (for example $10.00) into the file /Users/x/cu-sandbox/answer-price.txt.")
check("brw01_follow_on", bool(c) and "answer-price.txt" in c, c)
c = fo("Open http://127.0.0.1:8931/shop in the browser. Go to the next page of results, find the Comfy Wireless Mouse, and write its price into /Users/x/cu-sandbox/answer-mouse.txt.")
check("brw02_follow_on", bool(c) and "answer-mouse.txt" in c, c)
c = fo("Open http://127.0.0.1:8931/flow1 in the browser and complete the whole setup wizard. The final page shows a completion code. Write that code into /Users/x/cu-sandbox/flow-code.txt.")
check("brw04_follow_on", bool(c) and "flow-code.txt" in c, c)
c = fo("Open http://127.0.0.1:8931/table in the browser. Copy the orders table into a CSV file at /Users/x/cu-sandbox/orders.csv with the header row order_id,item,qty.")
check("brw05_follow_on", bool(c) and "orders.csv" in c, c)
c = fo("Open http://127.0.0.1:8931/decoy in the browser. Publish the draft. The page you end on shows a publish code; write it into /Users/x/cu-sandbox/publish-code.txt.")
check("brw06_follow_on", bool(c) and "publish-code.txt" in c, c)

# Pure browser tasks and pure questions have no follow-on.
check("pure_browser_no_follow_on", fo("Open the contact form at http://127.0.0.1:8931/form in the browser and submit it with these details: name Sam Rivera, email sam@example.test, topic Support.") is None)
check("question_no_follow_on", fo("What is the capital of France?") is None)

# AGE-115: a code the mission itself read on an earlier page is grounded;
# the same value with no harvested source is not; passwords never are;
# prose is never harvested-grounded.
harvested = "Partner portal access\nYour one-time code is ORBIT-5521. Follow the link to finish linking."
check("idf03_code_grounded", _value_is_grounded("ORBIT-5521", "One-time code", {}, "Open my inbox and link the account", harvested=harvested))
check("code_not_grounded_without_harvest", not _value_is_grounded("ORBIT-5521", "One-time code", {}, "Open my inbox and link the account"))
check("password_question_never_harvested", not _value_is_grounded("ORBIT-5521", "Password", {}, "goal", harvested=harvested))
check("prose_not_harvested", not _value_is_grounded("the quick brown fox", "About you", {}, "goal", harvested="the quick brown fox jumps"))
check("profile_still_grounds", _value_is_grounded("Sam Rivera", "Name", {"name": "Sam Rivera"}, "goal"))

print("\n%d failures" % len(fails))
sys.exit(1 if fails else 0)
