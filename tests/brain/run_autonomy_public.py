"""Optional live supplement to run_autonomy.py. Public pages in disposable Chrome profiles."""
from run_autonomy import asyncio, W, json
import time

PAGES = [
    ("Find the Python license", "https://docs.python.org/3/license.html", "license"),
    ("Locate SQLite copyright terms", "https://www.sqlite.org/copyright.html", "public domain"),
    ("Check how to restore a Git working tree", "https://git-scm.com/docs/git-restore", "working tree"),
    ("Find the pip installation command", "https://pip.pypa.io/en/stable/installation/", "install"),
    ("Find Rust installation prerequisites", "https://doc.rust-lang.org/book/ch01-01-installation.html", "rustup"),
    ("Locate PostgreSQL backup instructions", "https://www.postgresql.org/docs/current/backup.html", "backup"),
    ("Identify how to create Go modules", "https://go.dev/doc/tutorial/create-module", "module"),
    ("Look up HTTP retry guidance", "https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Retry-After", "retry-after"),
    ("Find Docker container basics", "https://docs.docker.com/learn/content/what-is-a-container/", "container"),
    ("Check how Kubernetes pods are defined", "https://kubernetes.io/docs/concepts/workloads/pods/", "pod"),
]


async def main():
    limit = asyncio.Semaphore(2)

    async def read(task,url,term):
        async with limit:
            start = time.monotonic()
            row = dict(task=task,url=url,passed=False)
            try:
                page = await asyncio.wait_for(W.observe(url,research=True),60)
                body = page.get("paragraphs",[]) + page.get("blocks",[])
                row["title"] = page["title"]
                row["landed"] = page["url"]
                row["matches"] = sum(term in s.lower() for s in body)
                row["passed"] = row["matches"] > 0
            except Exception as exc:
                row["error"] = type(exc).__name__ + " " + str(exc)[:90]
            row["seconds"] = round(time.monotonic()-start,2)
            print(json.dumps(row),flush=True)
            return row["passed"]

    ok = await asyncio.gather(*(read(*task) for task in PAGES))
    print(sum(ok),"of",len(ok),"live page checks passed")
    if not all(ok):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
