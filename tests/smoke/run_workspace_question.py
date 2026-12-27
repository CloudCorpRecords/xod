"""Test prompt discovery without inference, network access or real user files."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.agent.workspace_question import resolve


with tempfile.TemporaryDirectory() as folder:
    def ask(prompt):
        return resolve(prompt, folder)

    for name in ["orders.csv", "invoices.csv", "payments.tsv", "crash.log"]:
        (Path(folder) / name).touch()
    for prompt in ("Why did this crash?", "Can you figure out why my app crashed?",
                   "What caused this failure?", "Please investigate the error"):
        assert ask(prompt) == ("Why did this crash? Check crash.log.", None), prompt
    for prompt, name in [("Which orders don't match?", "orders.csv"),
                         ("Have we been paid for every order?", "orders.csv"),
                         ("Which of my invoices haven't been paid?", "invoices.csv")]:
        goal, notice = ask(prompt)
        assert goal and name in goal and "payments.tsv" in goal and not notice, (prompt, goal, notice)
    for prompt in ("Fix this crash and deploy it", "Why did ../foo.py crash?",
                   "Which orders are unpaid? Send reminders.", "Who wrote this?",
                   "Check orders.csv against payments.tsv. Which orders don't match?"):
        assert ask(prompt) == (None, None), prompt
    (Path(folder) / "errors.txt").touch()
    for prompt in ("Why did it crash?", "Do the totals match?",
                   "What's the order ID for invoice ID INV-0042?"):
        goal, notice = ask(prompt)
        assert notice and not goal, prompt
    assert resolve("Why did this crash?", None) == (None, None)
    print("PASS folder scoping, paraphrases, explicit requests, ambiguous inputs and mixed actions")
