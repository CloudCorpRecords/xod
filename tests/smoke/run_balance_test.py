"""Verify inferred column choices and balances without an inference server."""
import asyncio
from pathlib import Path
import sys
import tempfile
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.agent.reconciliation import question
from app.agent.workspace_question import resolve


async def run():
    with tempfile.TemporaryDirectory() as root:
        billed, paid = "invoices.csv", "payments.tsv"
        for name in (billed, paid):
            (Path(root) / name).touch()
        prompt, notice = resolve("How much am I still owed?", root)
        assert prompt and not notice
        (Path(root) / "orders.csv").touch()
        assert resolve("How much is outstanding?", root)[1]
        print("PASS ambiguous source roles require clarification")

    async def compare(first, second, expected_error=None):
        job = question(prompt)
        job.sources = {billed: first, paid: second}
        review = AsyncMock(return_value={"content": "YES"})
        await job.prepare(prompt, review)
        if expected_error:
            assert expected_error in job.error, job.error
            review.assert_not_awaited()
            return
        assert not job.error and job.body, job.error
        review.assert_awaited_once()
        assert "PRIVATE" not in str(review.await_args)
        return job.summary(job.body)

    a = "Invoice ID,Currency Code,Total\n"
    b = "InvoiceID\tCCY\tAmount Paid\n"
    answer = await compare(
        a + "PRIVATE,USD,10.00\nA,USD,9.90\nB,EUR,20\nC,USD,15\nD,USD,8\nE,USD,0\nF,USD,-1\n",
        b + "PRIVATE\tUSD\t-10\nA\tUSD\t0\nB\tEUR\t19.99\nC\tUSD\t12\nC\tUSD\t-1\nD\tUSD\t999\n")
    for phrase in ("USD — 1 with no net payment, 1 partially paid", "**13.90**", "**0.01**",
                   "1 with negative net payments", "D · USD", "difference -991.00"):
        assert phrase in answer, (phrase, answer)
    print("PASS mixed currencies, refunds, credits, zero, excess payment and repeated lines")
    await compare(a, b.replace("CCY", "CCY\tCurrency"), "Multiple columns")
    await compare(a, b.replace("CCY", "Code"), "same single currency")
    await compare(a, b.replace("Amount Paid", "Amount Paid\tAmount"), "Several amount columns")
    await compare(a.replace("Total", "Gross Amount"), b, "shared ID and amount")
    await compare(a, b.replace("InvoiceID", "PaymentID"), "shared ID and amount")
    print("PASS conflicting amounts, duplicate aliases, wrong ID and inconsistent units refused before review")


asyncio.run(run())
