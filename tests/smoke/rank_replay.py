"""CPU retrieval benchmark. No websites or personal data."""
import json
from unittest.mock import patch


async def trial():
    from app.services import llm,web_research as R
    original = llm.llm_service.chat_completion
    samples = [
        ("Chicago museums and art exhibitions", "Chicago's art museums announce ten new exhibitions of modern sculpture.", "Art exhibitions"),
        ("train fares between London and York", "Return rail fares from London to York start at twenty pounds.", "Train fares"),
        ("Python virtual environments", "Create a Python virtual environment with the venv module.", "Python environments"),
        ("Portland bicycle routes", "Portland has new cycling routes and protected bicycle lanes near the river.", "Bicycle map"),
    ]
    async def capture(**kwargs):
        out = await original(**kwargs)
        assert out["_provider"]=="underkeel"
        print("Response",repr(out.get("content","")[:100]),out.get("_finish_reason"),flush=True)
        return out
    scores = []
    with patch.object(llm.llm_service,"chat_completion",capture):
        for i,(topic,passage,label) in enumerate(samples):
            paragraphs = ["The cafeteria serves coffee every morning until noon.",
                          "Annual subscriptions renew in December unless canceled.",
                          "Review the site privacy policy and settings here."]
            links = ["Home","Privacy","Sign up"]
            paragraphs.insert(i,passage)
            j = (i+2)%4
            links.insert(j,label)
            result = await R.choose(topic,paragraphs,list(enumerate(links)))
            score = [result["passage"]==i+1,result["next"]==j+1]
            print("Expected",i+1,j+1,"selected",result["passage"],result["next"],flush=True)
            scores.append(score)
        for topic,wrong in [
                ("Python snake habitat","Install a Python interpreter and update your software packages."),
                ("Chicago museums","Chicago weather forecast and baseball results for the weekend.")]:
            r = await R.choose(topic,[wrong],[])
            assert R.weak_match(topic,wrong)
            print("Distractor review",topic,r.get("review"),"limited keyword overlap",flush=True)
    totals = [sum(v) for v in zip(*scores)]
    print("Correct out of four",totals,flush=True)
    assert min(totals)>=3,totals
