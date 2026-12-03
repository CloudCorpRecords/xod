# GROKBOT-BRIDGE — the contract that makes Grok Bot / Bible cards real

> **SUPERSEDED as the delivery mechanism** (the owner, 2026-12-02 21:11
> PT: "xod is meant to click them just like muse"). The live
> mechanism is the presser surface: `app/services/grokbot_app.py`
> (Partner side: `partner/grokbot_ax.py`) reads Bible's cards in
> the Grok Bot app window itself and presses Post / Reply / Send
> there, exactly as Xod presses Muse's cards. Bible submits
> nothing to Xod; Grok executes nothing on Xod's behalf. This
> document and the bridge code stay for the record and for any
> future HTTP caller; the gate underneath
> (`app/services/grokbot_approvals.py`) is unchanged and is the
> same gate the presser enforces before every press, so the
> bridge's tests stay valid.

For: Grok, Bible, and anyone wiring a bot to Xod's approval gate.
Code: `app/services/grokbot_bridge.py` (routes registered in
`app/main.py` beside the Agent Mail routes, under `/api/grokbot`).
Gate underneath: `app/services/grokbot_approvals.py`.
Ordered by the owner, 2026-12-02, after the live mock-card test.

## The one rule

**A card you draw in a chat does nothing.** Drawing a Mail card and
a Send button in a conversation is a picture of an approval: on
2026-12-02 the drawn "Test from Bible" card was pressed and left
zero trace in Gmail and zero pending approvals anywhere, while the
same email sent through the real route arrived in the inbox in
minutes. If a card did not come through this bridge, pressing it
is pressing a picture.

To make a card real, **POST it to the bridge**. The bridge gates
it, holds it for the owner's tap, executes only on approval, and counts
it done only on a destination read-back.

All endpoints are on Xod's local backend (`http://127.0.0.1:8000`),
localhost-only like every Xod route. Call them from this machine.

## 1. Submit a card — `POST /api/grokbot/cards`

X reply (the Raschka card):

```json
{
  "kind": "x_reply",
  "text": "the exact reply text, word for word",
  "context_label": "Reply to Sebastian Raschka on RSI:",
  "thread_id": "thread-rsi-1",
  "slider": false,
  "source": {
    "author": "Sebastian Raschka", "handle": "@rasbt",
    "verified": true, "age": "2h",
    "text": "the original post, in full",
    "url": "https://x.com/rasbt/status/..."
  }
}
```

Kinds: `x_reply` (button **Reply**), `x_quote` / `x_post`
(button **Post**), `email` (button **Send**). Quote posts carry
the quoted link at the end of the posted text; there is no native
quote format from a card, do not fake one.

Email card (the "Test from Bible" card, made real):

```json
{
  "kind": "email",
  "from": "cloudtheboy@gmail.com",
  "to": "cloudtheboy@gmail.com",
  "subject": "Test from Bible",
  "body": "Hey, this is a test email from Bible to check the approval card.\n\nIf you're reading this in your inbox, pressing Send worked.\n\n- Cloud"
}
```

Response: the card's render data — `card_id`, `kind`, the exact
fields (`mail: {from, to, subject, body}` for email, `text` /
`effective_text` for X), `buttons`, `state`, `gate_detail`.

**Gates run at intake, before the card can be shown:**
- X cards: the postcheck privacy gate on the exact final text
  (exit 2 BLOCK is final — no rephrasing around it), the thread
  reply cap (max 2 comments to the same person in one thread),
  the daily counter.
- Email cards: From / To / Subject / Body all present, every
  recipient valid under the send path's own address rule, sizes
  inside the send path's caps — so the card the owner approves is the
  email that goes out, exact. (The social privacy gate does not
  run on email; the owner's Send tap is the email gate.)

A blocked card comes back `"state": "gate_blocked"` with the
reason in `gate_detail`. It can never be approved into existence.
Fix nothing around it; submit a different card or drop it.

## 2. the owner decides — `POST /api/grokbot/cards/{card_id}/decide`

```json
{"approve": true}
```

- `approve: false` = **Discard**: never executed, never queued,
  logged with reason `owner_discard`. Final.
- `approve: true` = the card's button (**Post** / **Reply** /
  **Send**): dispatch happens now, once, through exactly one
  executor per kind (section 3). A card that is not `held`
  (already decided, blocked, expired) returns a `skipped` note
  and executes nothing.

Pending cards for a presenter: `GET /api/grokbot/cards`.
Turbo Mode (slider X replies hit as Reply without a tap, gates
still applied; email is never turbo): `POST /api/grokbot/turbo`.
Status: `GET /api/grokbot/status`.

## 3. What executes, per kind

- **Email → this tree's real mail send path, and nothing else:**
  `app.services.agent_mail.send`, bound at the one seam
  `grokbot_bridge._mail_send_fn`. The bridge invents no mailer.
  Named plainly: Agent Mail is Xod's agent-mail network — the
  address on the screenshot card parses under its rule, but
  delivery to a plain Gmail inbox is the relay's business. If the
  send path reports failure, the card goes `unknown`, never
  "sent". A Gmail-backed sender, if one is ever added, binds at
  that same seam and nowhere else.
- **X → Grok's queue only.** Approval appends one record to
  `DATA_DIR/grokbot_approvals/grok_queue.jsonl` (card id, kind,
  exact effective text, source URL, thread, identity). **Xod
  contains no X posting code.** Grok drains the queue and posts
  through its own route, per the owner's "imma have grok do these so
  we dont trip twitter system."
- **The X stop still stands.** The handoff is behind the setting
  `grokbot_live_posting`, default **false** (the owner's 2026-11-30
  order, not lifted by this build). With it off, an approved X
  card is recorded as `approved_not_queued` and does **not**
  enter Grok's queue. Only the owner turns it on.

## 4. Report back — `POST /api/grokbot/cards/{card_id}/result`

A dispatch is not a done card. Done requires destination proof:

- **X (Grok reports):** `{"destination_url": "https://x.com/.../status/..."}`
  Xod records it (`grok_posted`), reads it back at the
  destination, and only a verified read-back marks the card
  `verified`. No URL back = `unknown`, not done, never quietly
  retried by Xod.
- **Email (automatic):** the send returns a thread reference,
  recorded at dispatch (`email_sent`). The bridge reads the sent
  message back from Agent Mail's own store (an out row, status
  `sent`, on that thread); only that marks it `verified`. The
  endpoint also accepts `{"sent_ref": "..."}` if a result needs
  to be recorded by hand.

Every submit, tap, discard, block, dispatch and verification is
appended to `DATA_DIR/grokbot_approvals/bridge_decisions.jsonl`,
alongside the gate's own `decisions.jsonl`.

## 5. The email test-card flow, end to end

1. Bible POSTs the email card above instead of drawing one.
2. Bridge gates it, returns `state: "held"`, and the card is
   presented from the bridge's render data (From / To / Subject /
   Body exactly as submitted).
3. the owner taps **Send** → the decide endpoint records `tap_send`
   and calls `agent_mail.send` once, with the exact To / Subject /
   Body from the card.
4. Send accepted → `email_sent` with the thread reference.
5. Read-back finds the sent message in the mail store →
   `verified`. That, and only that, is "the test email worked."
   If step 3 refuses or step 5 cannot find it, the card says so
   (`unknown` / still `email_sent`) — it never claims success.

## Notes / limits

- The queue is in-memory: a backend restart drops un-decided
  cards. Re-submit them; decided cards are in the decision logs.
- Cards are approved exactly as submitted. There is no edit at
  press time: to change a word, discard the card and submit a
  new one.
