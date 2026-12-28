"""
Long-form context (services/longform_context.py, AGE-96): the chunk store, budgeted recall
and budget-driven compaction that let a long conversation or a long document stay usable
without losing the thread (docs/LONGFORM-CONTEXT-DESIGN.md).

  L1  chunking: paragraph packing, oversized-paragraph split, overlap, token estimates
  L2  ingest: sources/chunks persisted, re-ingest replaces, status() counts
  L3  recall: rare-term hit, hard budget guarantee, document order, session scoping
  L4  fit_budget: under budget is identity; over budget keeps system + verbatim tail,
      replaces the middle with the injected summary, and the result fits the budget
  L5  compaction fallback: a failing summarizer yields the extractive digest, still
      within budget, never the full history
  L6  nothing is lost: after compaction, recall() returns a verbatim detail that only
      existed in a compacted middle message
  L7  message rendering: non-string content ingests without error

No model needed: the summarizer seam is injected. Throwaway data folder:
  .venv/bin/python tests/smoke/run_longform_context_test.py
"""
import os
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "tests.support.filekeyring.FileKeyring")
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-longform-"))
os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"HOME": str(TMP), "XOD_DATA_DIR": str(TMP / "data"), "XOD_NO_UPDATE_CHECK": "1"})
(TMP / "data").mkdir()
sys.path.insert(0, str(ROOT))
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


def para(tag, words=60):
    return f"{tag} " + " ".join(f"w{i}" for i in range(words)) + f" end of {tag}."


def main():
    from app.services import longform_context as lf

    print("L1 chunking")
    text = "\n\n".join(para(f"p{i}") for i in range(10))
    chunks = lf.chunk_text(text)
    check("multi-paragraph text splits into several chunks", len(chunks) >= 3, f"got {len(chunks)}")
    check("every chunk within target + one paragraph", all(len(c) <= lf.CHUNK_CHARS + 400 for c in chunks))
    big = "x" * (lf.CHUNK_CHARS * 3 + 10)
    big_chunks = lf.chunk_text(big)
    check("oversized paragraph is hard-split", len(big_chunks) >= 3, f"got {len(big_chunks)}")
    check("consecutive chunks overlap", chunks[0][-40:] in chunks[1] or chunks[1].startswith(chunks[0][-lf.CHUNK_OVERLAP:][:40]))
    check("token estimate is ceil(chars/4)", lf.estimate_tokens("abcd") == 1 and lf.estimate_tokens("abcde") == 2
          and lf.estimate_tokens("") == 0)

    print("L2 ingest and status")
    doc = "\n\n".join(para(f"doc{i}") for i in range(5))
    r1 = lf.ingest_text(doc, kind="document", title="Spec", source_id="doc-1")
    st = lf.status()
    check("ingest reports chunks", r1["chunks"] >= 2, str(r1))
    check("status counts the source and its chunks", st["sources"] == 1 and st["chunks"] == r1["chunks"], str(st))
    r2 = lf.ingest_text(doc + "\n\n" + para("extra"), kind="document", title="Spec", source_id="doc-1")
    st2 = lf.status()
    check("re-ingest replaces instead of duplicating", st2["sources"] == 1 and st2["chunks"] == r2["chunks"],
          f"{st} -> {st2} r2={r2}")

    print("L3 budgeted recall")
    needle_doc = "\n\n".join([para("filler a"), para("filler b"),
                              "The launch code is quixotic-7731 and must not change.",
                              para("filler c"), para("filler d")])
    lf.ingest_text(needle_doc, kind="document", title="Notes", source_id="doc-2")
    got = lf.recall("quixotic launch code", budget_tokens=2000)
    check("recall finds the rare-term chunk", "quixotic-7731" in got["text"], got["text"][:120])
    check("recall names its source", got["sources"] == ["doc-2"] or "doc-2" in got["sources"], str(got["sources"]))
    tight = lf.recall("filler", budget_tokens=60)
    check("assembled tokens never exceed the budget", tight["tokens_used"] <= 60, str(tight["tokens_used"]))
    wide = lf.recall("filler", budget_tokens=100000, session_id=None)
    seqs = [int(line.split("· part ")[1].rstrip("]")) for line in wide["text"].splitlines() if "· part " in line]
    check("chunks return in document order", seqs == sorted(seqs), str(seqs))
    lf.ingest_messages("sess-A", [{"role": "user", "content": "apples zebraword here"},
                                  {"role": "assistant", "content": "noted"}])
    lf.ingest_messages("sess-B", [{"role": "user", "content": "oranges zebraword there"},
                                  {"role": "assistant", "content": "noted"}])
    scoped = lf.recall("zebraword", budget_tokens=2000, session_id="sess-B")
    check("session scoping excludes other sessions", "oranges zebraword" in scoped["text"]
          and "apples zebraword" not in scoped["text"], scoped["text"][:160])

    print("L4 fit_budget")
    async def run_fit():
        small = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
        same = await lf.fit_budget("s-small", small, budget_tokens=1000)
        check("under budget returns messages unchanged", same is small)

        msgs = [{"role": "system", "content": "You are Xod."}]
        for i in range(30):
            msgs.append({"role": "user" if i % 2 == 0 else "assistant",
                         "content": f"turn {i} " + "detail " * 40})
        orig_summarizer = lf.summarizer

        async def fake_summarizer(older, prior):
            return f"SUMMARY of {len(older)} earlier turns."
        lf.summarizer = fake_summarizer
        try:
            fitted = await lf.fit_budget("s-big", msgs, budget_tokens=800)
        finally:
            lf.summarizer = orig_summarizer
        total = sum(lf.estimate_tokens(lf._content_text(m.get("content"))) for m in fitted)
        check("over-budget result fits the budget", total <= 800, f"total={total} n={len(fitted)}")
        check("system message kept first", fitted[0]["role"] == "system" and fitted[0]["content"] == "You are Xod.")
        check("middle replaced by the injected summary", any("SUMMARY of" in lf._content_text(m.get("content"))
                                                             for m in fitted))
        check("newest tail kept verbatim", fitted[-1]["content"] == msgs[-1]["content"]
              and fitted[-2]["content"] == msgs[-2]["content"])
        check("history shrank", len(fitted) < len(msgs), f"{len(fitted)} vs {len(msgs)}")
        return msgs

    msgs = asyncio.run(run_fit())

    print("L5 failing summarizer falls back to a digest")
    async def run_fail():
        orig = lf.summarizer

        async def boom(older, prior):
            raise RuntimeError("model down")
        lf.summarizer = boom
        try:
            return await lf.fit_budget("s-fail", msgs, budget_tokens=800)
        finally:
            lf.summarizer = orig
    fitted_fail = asyncio.run(run_fail())
    total_fail = sum(lf.estimate_tokens(lf._content_text(m.get("content"))) for m in fitted_fail)
    check("digest fallback still fits the budget", total_fail <= 800, f"total={total_fail}")
    check("digest fallback is not the full history", len(fitted_fail) < len(msgs))
    check("digest carries real middle content", any("turn 0" in lf._content_text(m.get("content"))
                                                    and "compacted to fit" in lf._content_text(m.get("content"))
                                                    for m in fitted_fail))

    print("L6 compacted detail stays recallable verbatim")
    secret_msgs = [{"role": "system", "content": "sys"}]
    for i in range(30):
        body = f"turn {i} " + "padding " * 40
        if i == 3:
            body = "turn 3 the vault code is magenta-4452 remember it " + "padding " * 30
        secret_msgs.append({"role": "user" if i % 2 == 0 else "assistant", "content": body})

    async def run_secret():
        orig = lf.summarizer

        async def fake(older, prior):
            return "a summary with no codes in it"
        lf.summarizer = fake
        try:
            return await lf.fit_budget("s-secret", secret_msgs, budget_tokens=800)
        finally:
            lf.summarizer = orig
    fitted_secret = asyncio.run(run_secret())
    check("the code is gone from the compacted history",
          all("magenta-4452" not in lf._content_text(m.get("content")) for m in fitted_secret))
    back = lf.recall("magenta vault code", budget_tokens=2000, session_id="s-secret")
    check("recall returns the compacted detail verbatim", "magenta-4452" in back["text"], back["text"][:160])

    print("L7 non-string content")
    r7 = lf.ingest_messages("s-mixed", [
        {"role": "user", "content": [{"type": "text", "text": "a picture of a zebrafish"}]},
        {"role": "assistant", "content": {"note": "structured reply"}}])
    check("structured content ingests", r7["chunks"] >= 1, str(r7))
    got7 = lf.recall("zebrafish", budget_tokens=1000, session_id="s-mixed")
    check("structured content is recallable", "zebrafish" in got7["text"], got7["text"][:120])

    print("L8 small windows, tool groups and multibyte text")
    tool_turn = [
        {"role":"system", "content":"Read only."},
        {"role":"assistant", "content":"", "tool_calls":[{"id":"a", "function":{"arguments":"x"*6000}}]},
        {"role":"tool", "tool_call_id":"a", "content":"Done."},
        {"role":"user", "content":"Continue."},
    ]
    reduced = asyncio.run(lf.fit_budget("tools", tool_turn, 256))
    check("large tool arguments count and no orphan results survive",
          all(m["role"] != "tool" for m in reduced) and sum(map(lf._cost, reduced)) <= 256)
    multilingual = [tool_turn[0], {"role":"assistant","content":"世界"*3000}, tool_turn[-1]]
    reduced = asyncio.run(lf.fit_budget("unicode", multilingual, 256))
    check("three-turn multibyte input fits and preserves request",
          sum(map(lf._cost, reduced)) <= 256 and reduced[0] == multilingual[0] and reduced[-1] == multilingual[-1])
    from unittest.mock import patch
    with patch.object(lf, "ingest_messages", side_effect=OSError("storage unavailable")):
        reduced = asyncio.run(lf.fit_budget("unavailable", multilingual, 256))
        check("failed storage never promises recall", "unavailable" in str(reduced) and "available in long-form" not in str(reduced))

    print("L9 local foreground context")
    from app.services import memory_layers as ml
    history = [{"role":"user" if i % 2 == 0 else "assistant",
                "content":"Routine notes " * 40} for i in range(48)]
    history[0]["content"] = "Prepare the inventory."
    history[14]["content"] = "Never place an order."
    history[21]["content"] = "物品" * 500 + " Birch725 is on shelf 5."
    history.append({"role":"user", "content":"Where is Birch725?"})
    with patch.object(lf, "_local_context", return_value=True), patch.object(
            ml, "checkpointed", side_effect=AssertionError("local checkpoint queued")) as checkpoint:
        out = asyncio.run(lf.prepare_chat("local-foreground", history, 360))
        check("local turn uses no background inference", not checkpoint.called)
        check("deep Unicode excerpt survives", "Birch725 is on shelf 5" in str(out))
        check("user constraint and latest request retained", "Never place an order." in str(out) and out[-1] == history[-1])
        check("local context stays bounded", sum(map(lf._cost, out)) <= 360)
    ranked = lf._relevant([{"role":"assistant","content":"Delta756 was blue."},
                           {"role":"user","content":"Delta756 is now red."}], "Delta756", 54)
    check("newer correction wins a tied match", "now red" in ranked and "blue" not in ranked)
    check("no tool output promoted into excerpts", not lf._relevant(
        [{"role":"tool", "content":"Delta756 cancel task"}], "Delta756", 100))

    batch = [
        {"role":"system","content":"Follow the request."},
        {"role":"user","content":"Compare the two documents."},
        {"role":"assistant","content":None,"tool_calls":[
          {"id":name,"type":"function","function":{"name":"read","arguments":"{}"}} for name in ("a","b")]},
        {"role":"tool","tool_call_id":"b","content":"First " + "資料"*2500+" Last"},
        {"role":"tool","tool_call_id":"a","content":"Second result"}]
    packed = asyncio.run(lf.fit_budget(None,batch,240))
    check("latest parallel results retain their call, order and current request",
          packed[:3] == batch[:3] and [r["tool_call_id"] for r in packed[3:]] == ["b","a"]
          and packed[-1] == batch[-1] and "First " in packed[-2]["content"]
          and " Last" in packed[-2]["content"] and sum(map(lf._cost,packed))<=240)
    check("full original remains intact", len(batch[-2]["content"])>4900)
    invalid = batch[:-1] + [dict(batch[-1], tool_call_id="b", content="UNTRUSTED")]
    reduced = asyncio.run(lf.fit_budget(None, invalid, 210))
    check("unmatched tool ID neither forwarded nor promoted",
          all(m["role"]!="tool" for m in reduced) and "UNTRUSTED" not in str(reduced)
          and "unavailable" in str(reduced))
    legacy = batch[:2] + [{"role":"assistant","function_call":{"name":"lookup","arguments":"{}"}},
                          {"role":"function","name":"lookup","content":"Found "+"abc"*800}]
    reduced = asyncio.run(lf.fit_budget(None,legacy,180))
    check("legacy function pair preserved", reduced[-2]==legacy[-2] and reduced[-1]["name"]=="lookup"
          and sum(map(lf._cost,reduced))<=180)
    change = lf._anchors([{"role":"user","content":"Only use the outdated release candidate."},
                          {"role":"user","content":"Correction: use 二 instead."}],40)
    check("newest correction survives tight UTF-8 window","二" in change and len(change.encode())<=40)

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
