# Public website checks in chat

Try one of these in the default desktop chat.

- “Watch Hacker News and GitHub Trending every five minutes for an hour and tell me what changes.”
- “Watch the headlines on https://www.bbc.com/ every five minutes for 30 minutes.”
- “Go to https://docs.python.org/3/tutorial/ and open the chapter about classes. What section covers inheritance?”

## Monitoring

A timed request starts one background job and keeps the original reply up to date. Say “show the page checks” for up to 30 entries from the latest watch in this chat. Say “stop” to cancel. If multiple jobs are active, XOD lists their IDs so you can choose which one to stop. A page already loading may finish, but its late result is discarded. Deleting this chat removes its watch schedule and samples.

The first reading is immediate. An hour at five-minute intervals gives 13 readings per site, including the end. Each page runs in a temporary browser profile, so these checks cannot use your personal sign-in. Each check reads up to ten visible headings and checks the text against the rendered page. Rankings and headings can change without the underlying stories changing. Personalization, regional content or an experiment on the site can change the results.

Hacker News, Lobsters and GitHub Trending have dedicated selectors. For other pages, give an HTTPS URL without credentials, query or fragment, and explicitly ask for headings, titles or headlines. XOD looks for second- and third-level headings inside main or article content. An access challenge, redirect to an unexpected page, timed-out load or missing headings can leave a gap. The scheduler records missed checks and continues. It needs at least two readings per site to compare. It does not bypass login walls, CAPTCHAs or other access controls.

Keep the desktop service running for continuous coverage. The schedule and results live in the normal XOD SQLite database. A restarted service resumes from the next outstanding check. Slots more than an interval late stay marked as missed. A process interrupted during a page read leaves a 100-second lease so a competing process cannot immediately repeat it. An interrupted read can be retried when the lease expires. A watch supports up to four URLs, 24 hours and 120 equal intervals, with a minimum interval of one minute and 30 seconds per URL.

## Interactive browsing

Explicit URLs and named browsers stay with the interactive browser tools. Approvals and account checks still apply. With a small local model on suitable documentation pages, XOD can offer the model a short list of relevant same-site links or excerpts. It checks that the page and options still match before using a choice. The general browser planner handles other requests. Fireworks can request JSON for action steps. Numeric action menus keep their existing format.

## Reproducing the checks

From an XOD development checkout with dependencies installed, use python tests/brain/run_web_watch.py and python tests/brain/run_document_choices.py for isolated tests. The public runs below need Chrome and network access.

- python tests/smoke/run_browser_public_web_test.py exercises public multi-tab navigation, extracts and scrolling.
- python tests/smoke/run_chat_watch.py PATH starts an hour-long job through the chat API using a fresh disposable directory. On exit code 75, run the same command with the same directory to continue after a process restart.
- python tests/smoke/run_web_hour.py PATH runs a separate browser-only comparison using two public sites and 13 time slots. Use another empty folder and restart once on exit 75.
- python tests/smoke/run_job_context.py --context --live-navigation --from-chat --fireworks tests two interactive documentation tasks and checks the saved replies. This uses your configured provider and can incur usage charges. For local testing use --underkeel PATH_TO_CPU_BINARY instead of --fireworks, with a local model configured through XOD_TEST_MODEL and UNDERKEEL_MODELS.

The timed checks are scheduled observations. They do not measure continuous model reasoning for an hour or establish that arbitrary signed-in workflows succeed.
