# Job application drafts

Try “Fill out this job application [URL] using my earlier chats and leave it open for review.”

With recall and learning enabled, explicitly requesting earlier chats lets XOD check up to 1,500 recent short user messages from the last 90 days. It looks for direct statements such as “My full name is Riley Park.” Conflicting facts stay unresolved. Check the actual form before submitting.

When XOD asks for a missing text field, answer in the same chat within ten minutes. For example, reply `Use "Two weeks after an offer"` to a start date question. A direct statement like “I am authorized to work in the United States.” also works on a work authorization field. XOD copies the answer as written. This path skips automatic profile extraction for matched answers. The chat transcript still contains your answers.

The current draft needs to stay open and unchanged. XOD checks the original browser tab, document, field, and form before writing. Another browser mission or an app restart ends the handoff. If the page replaces a control or changes the form, review it directly. The follow-up only handles ordinary labeled text inputs and text areas. Review dropdowns, file uploads, and other unsupported controls yourself. This path never clicks Submit. Websites can still autosave entries.

## Reproduce in a temporary profile

Run from the repository root with the app dependencies and Chrome installed.

```sh
python tests/smoke/run_job_context.py --chat --reply --multi
python tests/smoke/run_job_context.py --chat --reply --change
python tests/smoke/run_bound_submit.py
```

The first two runs use a scripted model and a synthetic loopback application. The first checks six fields across three chat turns. The second replaces a field with a visually identical copy and expects the write to stop. The last script tests separate confirmation handling on a local fixture.

For live inference, add `--fireworks` to the first command with Fireworks configured (uses API credits), or pass `--underkeel PATH_TO_CPU_BINARY` with a local model available. The form and applicant records remain synthetic.
