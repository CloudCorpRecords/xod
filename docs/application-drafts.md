# Job application drafts

Try “Fill out this job application [URL] using my earlier chats and leave it open for review.”

For a search without a link, try “Draft applications for jobs that match my background using my earlier chats.” XOD looks for your stated job preference first. If you asked for a match and no preference is available, it can use a single current title from your job profile or a statement like “I work as a Python developer.” Conflicting roles prompt a question. This is a title-based search. Review each opening for qualifications and location eligibility.

You can give several details in one message, for example “My full name is Riley Park. My email is riley@example.test.” Use a separate sentence for each fact. XOD skips grouped messages containing unrecognized sentences.

With recall and learning enabled, explicitly requesting earlier chats lets XOD check up to 1,500 recent short user messages from the last 90 days. It looks for direct statements such as “My full name is Riley Park.” Conflicting facts stay unresolved. Check the actual form before submitting.

When XOD asks for a missing text field, answer in the same chat within ten minutes. For example, reply `Use "Two weeks after an offer"` to a start date question. A direct statement like “I am authorized to work in the United States.” also works on a work authorization field. XOD copies the answer as written. This path skips automatic profile extraction for matched answers. The chat transcript still contains your answers.

You can answer several questions in one reply, starting with the pending field. For example, if the form asks for your start date, try “I can start in two weeks. I prefer nights. I can work three nights a week.” XOD can also match labels directly.

```text
Earliest start date: March 15
Preferred work arrangement: Remote
Preferred schedule: Nights
How many nights per week?: 3
```

The same reply format works in Tasks. XOD matches up to eight statements locally. It recognizes a limited set of phrases for work authorization, start dates, work arrangements, shifts and weekly counts. For other questions use the exact visible label and a colon. A current reply takes precedence over an older saved preference. Conflicting answers for the same field stop the batch.

XOD checks each field in form order, including questions that appear after selecting an option. It stops if the form changes unexpectedly or an answer is missing or invalid. Earlier edits can remain on the page. Unused answers are discarded, so include them again in your next reply if needed. Always review the draft.

For a standard single-choice dropdown, reply with the visible option, such as “Nights”. XOD ignores capitalization and checks the option list again before selecting. If a quoted answer such as `Use "Weekend"` is unavailable, XOD leaves the dropdown blank and lets you correct it. It can also use an exact preference such as “My preferred work arrangement is hybrid.” from a prior chat when requested. This applies to preferred schedule, work arrangement, and employment type. Conflicting preferences require your answer.

XOD checks the same form again after each answer. If “Nights” reveals “How many nights per week?”, reply with a number. XOD checks the field’s range and step before entering it. A rejected number leaves the field blank for correction. XOD waits at least half a second for dependent fields to appear and stops if the form keeps changing for over 2.4 seconds. It can miss later updates.

Keep the draft open and unchanged while XOD waits for your reply. XOD checks the original browser tab, document, field, and form before writing. For direct chat replies, another browser mission or an app restart ends the handoff. If the page replaces a control or changes the form, review it directly. The follow-up only handles ordinary labeled text inputs, numbers, text areas, and blank native single-choice dropdowns. Review custom menus, grouped choices, file uploads, and other unsupported controls yourself. This path never clicks Submit. Websites can still autosave entries.

## Prepare several drafts in Tasks

Try “Prepare job applications using my earlier chats” after telling XOD something like “I'm looking for remote Python developer jobs.” The search can queue up to three matches. Preparing drafts requires a name and email, which can come from your earlier chats. This request skips résumé uploads and submission. Ordinary application requests still use the separate résumé and approval workflow.

You can also say “Prepare applications for remote Python developer jobs using my earlier chats.” If XOD asks for a role, reply directly in the same chat within 30 minutes, for example “Remote Python developer” or “Remote Python developer jobs”. This carries the original draft request and chat-history preference forward. Include “jobs” for uncommon titles.

Answer questions in the corresponding task. For free text use `Use "your answer"`. Each pending question is tied to that task and its original tab. A queued question stays valid for up to 24 hours while its original page and form stay unchanged. XOD records the task, tab, label, field index, expiry, a random identifier and a fingerprint in its local database. Spent checkpoints are removed before writing. Expired entries are cleared when a new question is saved.

An answer stays in the worker’s memory and expires after ten minutes. A fresh worker can recover the question if it can reach the same Chrome session. If it lost the answer before filling the field, it asks again. If the tab was closed, the page changed, or an earlier worker may have started the write, inspect the draft manually. XOD does not replay the answer or restart the application. Use **Open draft** to review a prepared form. A draft can still have unsupported or incomplete fields.

## Reproduce in a temporary profile

Run from the repository root with the app dependencies and Chrome installed.

```sh
python tests/smoke/run_job_context.py --chat --reply --multi
python tests/smoke/run_job_context.py --chat --reply --change
python tests/smoke/run_job_context.py --chat --reply --multi --select --preference
python tests/smoke/run_job_context.py --chat --reply --multi --select --swap
python tests/smoke/run_job_context.py --chat --reply --multi --select --preference --dynamic
python tests/smoke/run_job_context.py --chat --reply --multi --select --preference --reset
python tests/smoke/run_bound_submit.py
```

The first two runs use a scripted model and a synthetic loopback application. The first checks six fields across three chat turns. The second replaces a field with a visually identical copy and expects the write to stop. The third checks a remembered work arrangement and a corrected schedule choice across eight fields. The fourth changes the hidden value of an option while preserving its wording. The fifth replaces a question and exercises numeric correction. The sixth changes an already filled email during the page update. The last script tests separate confirmation handling on a local fixture.

To exercise the queue, run `python tests/smoke/run_job_launch.py` for the job search with a simulated board. Run `python tests/smoke/run_job_context.py --queue` for two actual Chrome tabs and the regular worker loop against local forms. Add `--lost` to close one tab while it waits.

For an integrated run, use `python tests/smoke/run_job_context.py --queue --pipeline --clarify`. This requires the Python cryptography package. The test replaces the job listing service with synthetic results. It sends messages through the chat API, exercises task scheduling and Chrome on two local HTTPS forms, answers each through the task API, and checks that draft review handles unavailable tabs. The browser fixture pins an ephemeral loopback certificate in its temporary Chrome profile. Omit `--clarify` to test a remembered job target. Use `--fit` in its place to start with a current role and name in the same prior message, without a stated job target.

Add `--restart --fresh-worker` to the integrated run to interrupt the queue after it receives an answer, then start a separate Python process on the same temporary database and Chrome instance. The test checks that the pending question survives, the interrupted reply stays unused and each draft receives the new answer. Use `--queue --restart --changed` or `--queue --restart --lost` without the pipeline to test manual edits or a closed tab.

Add `--multi --select --preference --dynamic --batch` to the integrated restart test to check two nine-field drafts, conflicting preferences and different answers across tabs. For a single draft run `python tests/smoke/run_job_context.py --chat --reply --multi --select --preference --dynamic --batch`. Append `--reset` to test a page changing an earlier field while filling the schedule.

For live inference, add `--fireworks` to the first command with Fireworks configured (uses API credits), or pass `--underkeel PATH_TO_CPU_BINARY` with a local model available. The form and applicant records remain synthetic.
