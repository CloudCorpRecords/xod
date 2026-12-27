"""Budget the planning request separately from the conversation history."""
import json
import math
import re

from app.services import long_execution


def limits():
    from app.services.llm import LOCAL_PROVIDERS
    info = long_execution.endpoint()
    local = info.get("provider") in LOCAL_PROVIDERS
    config = long_execution.load()
    if config.get("enabled") and long_execution.matches(config, info):
        return config["context_tokens"], config["safety_tokens"], config["output_tokens"], local
    window = int(info.get("context_length") or (8192 if local else 0))
    return window, max(128, window // 12), 1500, local


def cost(messages):
    return sum(12 + math.ceil(len(m["content"].encode()) / 3) for m in messages)


def _rank(query, workspace, catalog):
    from app.agent import tools
    words = lambda s: set(re.findall(r"[a-z0-9]{3,}", s.lower().replace("_", " ")))
    terms = words(query) - set("the and for with this that then from what how can you check".split())
    offered = {}
    from app.services.workers import READ_ONLY_TOOLS
    inspecting = tools._QUESTION_RE.search(query) and not tools._CHANGE_RE.search(query)
    for item in tools.select_tools_for_query(query, max_tools=60, active_workspace_path=workspace):
        fn = item["function"]
        name = fn["name"]
        if name not in catalog:
            continue
        if not workspace and name.startswith("fs_"):
            continue
        if inspecting and name.startswith(("computer_", "fs_")) and name not in READ_ONLY_TOOLS:
            continue
        if name in tools.CHANGE_TOOLS and not tools._CHANGE_RE.search(query):
            continue
        desc = catalog[name].split("Args:")[0].strip()
        score = 3 * len(words(name) & terms) + len(words(desc[:200]) & terms)
        if name == "web_search" and re.search(r"\b(?:online|look up|search the web|on the web)\b", query, re.I):
            score += 6
        if workspace and name.startswith("fs_"):
            score += 3
        offered[name] = (score, desc, fn.get("parameters") or {})
    ranked = sorted(offered.items(), key=lambda item: -item[1][0])
    if inspecting and ranked and ranked[0][0] in READ_ONLY_TOOLS:
        words_in_query = query.lower().split()
        def position(item):
            name, (_, desc, _) = item
            tokens = (words(name) | words(desc[:200])) & terms
            return next((i for i, word in enumerate(words_in_query) if word.strip(",.?") in tokens), 1000)
        ranked[:4] = sorted(ranked[:4], key=position)
    return ranked


def fit(messages, query, workspace, output, context=""):
    """Never cut the objective to make space for tool documentation."""
    window, margin, maximum, local = limits()
    output = min(output, maximum)
    if not window:
        return messages, output, None
    if not local and cost(messages) + output + margin <= window:
        return messages, output, None
    output = min(output, max(128, window // 3), 640 if local else output)
    available = window - margin - output
    catalog = dict(re.findall(r"^\s+- ([\w.-]+): (.+)$", messages[0]["content"].split("\nCONTEXT:")[0], re.M))
    ranked = _rank(query, workspace, catalog)
    system = ('Plan the request. Return JSON only. Use listed tools in order, e.g. '
              '{"steps":[{"tool":"name","args":{}}]}. No arguments needed? Use {"steps":["name"]}. '
              'For a question needing no tools use {"direct_response":"answer"}. '
              'No invented results. Respect permissions and user limits.\n')
    if workspace:
        system += f"Workspace: {workspace}\n"
    if context:
        system += context + "\n"
    goal = messages[-1]
    prompt = [{"role":"system", "content":system}, goal]
    if cost(prompt) + 24 > available:
        raise ValueError("The objective and constraints exceed the planner context window.")
    offered = {}
    # Budget recent history before optional tool descriptions. Keep a contiguous tail.
    for turn in reversed(messages[1:-1]):
        candidate = [prompt[0], turn, *prompt[1:]]
        if cost(candidate) > available - min(280, available // 3):
            break
        prompt = candidate
    for name, (score, description, schema) in ranked:
        if len(offered) >= 12:
            break
        if local and len(offered) >= 4 and score <= 1:
            continue
        params = schema.get("properties", {})
        required = schema.get("required", [])
        keys = [*required, *(k for k in params if k not in required)]
        signature = ", ".join(k if k in required else k + "?" for k in keys[:10])
        line = f"{name}({signature})"
        detail = description[:115]
        for text in (line + " " + detail, line):
            candidate = [{"role":"system","content":system + text + "\n"}, *prompt[1:]]
            if cost(candidate) <= available:
                prompt, system = candidate, candidate[0]["content"]
                offered[name] = schema
                break
    if not offered:
        raise ValueError("No applicable tools fit the planner budget.")
    return prompt, output, offered


def lookup_proposal(messages, query, offered):
    """For explicit standalone web questions, verify a read-only search before general planning."""
    from app.agent.tools import _CHANGE_RE
    from app.services.user_memory import SECRET_RE
    if ("web_search" not in offered or len(messages) != 2 or len(query) > 240
            or messages[-1]["content"] != "USER OBJECTIVE: " + query
            or not re.match(r"^(?:please )?(?:look up|search (?:online|the web) for|find online)\b", query, re.I)
            or not re.search(r"\b(?:online|the web)\b", query, re.I)
            or _CHANGE_RE.search(query) or SECRET_RE.search(query)
            or re.search(r"[^a-zA-Z0-9 ,.'?!-]|\b(?:my|our|private|local|file|email|inbox|account|"
                         r"password|without|not|never|except|only|avoid|then|instead|ignore|before|after|"
                         r"don't|login|sign|phone|address|message|post|apply|buy|book|schedule|cancel)\b|\d{5}", query, re.I)):
        return
    # Propose terms from this turn only. Preserve order, named subjects and
    # modifiers. The model may reject the proposal but cannot add arguments.
    text = re.sub(r"^(?:please )?(?:look up|search (?:online|the web) for|find online)\s+", "", query, flags=re.I)
    terms = re.findall(r"[a-z0-9]+(?:[-'][a-z0-9]+)*", text, re.I)
    skip = set("online how what which is are does do the a an many for each".split())
    phrase = " ".join(word for word in terms if word.lower() not in skip)
    if not 3 <= len(phrase) <= 160 or len(phrase.split()) < 2:
        return
    plan = parse(json.dumps({"steps":[{"tool":"web_search", "args":{"query":phrase}}]}), offered)
    if not plan:
        return
    check = [dict(role="user", content=(
        f"Request: {query}\nProposed web search: {phrase}\n"
        "Is this a suitable public search for the request? Answer YES or NO only."))]
    if cost(check) <= cost(messages):
        return check, plan


def read_proposal(messages, query, offered, local):
    """A closed plan is possible when every subject maps to a read-only probe with no parameters."""
    if not local or not offered or len(query) > 220 or len(messages) != 2:
        return
    from app.services.workers import READ_ONLY_TOOLS
    from app.agent.tools import _QUESTION_RE, _CHANGE_RE
    if not _QUESTION_RE.search(query) or _CHANGE_RE.search(query):
        return
    ignored = set("check the me my for and then list please what is are current show on this computer tell how much".split())
    def terms(text):
        return [w for w in re.findall(r"\w+", text.lower().replace("_", " ")) if w not in ignored]
    requested = terms(query)
    remaining = set(requested)
    rows = []
    for name, schema in offered.items():
        if name not in READ_ONLY_TOOLS or schema.get("required") or schema.get("properties"):
            continue
        line = next((s for s in messages[0]["content"].splitlines() if s.startswith(name + "() ")), "")
        matches = set(terms(line)) & remaining
        if len(matches) >= 2:
            rows.append((min(requested.index(w) for w in matches), name))
            remaining -= matches
    if remaining or not rows:
        return
    names = [name for _, name in sorted(rows)]
    plan = "\n".join(f"{i}. {name.replace('_',' ')}" for i, name in enumerate(names, 1))
    check = [{"role":"user", "content": (
        f"{messages[-1]['content']}\nProposed read-only checks:\n{plan}\n"
        "Do these checks cover the request? Answer YES or NO only.")}]
    if cost(check) > cost(messages):
        return
    return check, parse(json.dumps({"steps": names}), offered)


def _compatible(value, prop):
    if not isinstance(prop, dict):
        return True
    types = {"string": (str,), "integer": (int,), "number": (int, float),
             "boolean": (bool,), "array": (list,), "object": (dict,), "null": (type(None),)}
    kind = prop.get("type")
    if isinstance(kind, str) and kind in types and type(value) not in types[kind]:
        return False
    if "enum" in prop and value not in prop["enum"]:
        return False
    if type(value) in (int, float):
        if isinstance(value, float) and not math.isfinite(value):
            return False
        if value < prop.get("minimum", -math.inf) or value > prop.get("maximum", math.inf):
            return False
    return True


def parse(raw, offered):
    """A truncated response must never become a partially executable plan."""
    try:
        data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I))
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    steps = data.get("steps") or data.get("plan_steps")
    if not steps:
        if isinstance(data.get("direct_response"), str) and data["direct_response"].strip():
            return {"decision":"direct_answer", "direct_response":data["direct_response"]}
        return
    if not isinstance(steps, list) or len(steps) > 24:
        return
    clean = []
    for step in steps:
        if isinstance(step, str):
            step = {"tool":step}
        if not isinstance(step, dict):
            return
        if set(step) - {"tool", "args", "title", "id"}:
            return
        name, args = step.get("tool"), step.get("args", {})
        if not isinstance(name, str) or name not in offered or not isinstance(args, dict):
            return
        schema = offered[name]
        if any(k not in args for k in schema.get("required", [])):
            return
        if schema.get("properties") is not None and args.keys() - schema["properties"].keys():
            return
        if any(not _compatible(v, schema.get("properties", {}).get(k)) for k, v in args.items()):
            return
        clean.append({"title":name.replace("_", " "), "tools":[name], "tool_args":[args]})
    return {"decision":"execute_plan", "plan_steps":clean}
