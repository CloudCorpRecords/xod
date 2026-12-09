# Porting map: the rest of Tree's machinery

For the owner's review. The portable core (continuity memory, destination
read-back, rough notes, summaries as pointers, corrections becoming
standing rules) is implemented; see INVENTORY.md and PROOF.md in this
folder. The rest of Tree's machinery, one verdict each. Nothing in this
file has been built.

| Machinery | What it does for Tree | Verdict |
| --- | --- | --- |
| Hard guards registry | A machine-checked registry of repeat-corrected rules; a guarded action is checked against it before it runs, and a BLOCK is final for that attempt | Portable with work: Xod has the standing-rules file now, but the rules are prose. Making them machine-checked needs a registry format plus a check call in the tool-dispatch path (app/agent/tools.py) before guarded tools execute. |
| Social post privacy gate | Every outbound social post runs through a pattern checker first; a match blocks the post outright, no rephrasing around it | Portable with work: the checker itself is small and self-contained, but Xod's posting routes are spread across connectors and browser tools, so each outbound path needs the gate wired in front of it, plus a replay test set like Tree's. |
| Deadline guard | Hard deadlines are registered in a ledger with computed start-by times, feasibility is proven early, and an hourly watchdog escalates amber to red on its own | Portable with work: Xod has a task queue and routines, but no deadline ledger, no start-by computation, and no watchdog that escalates. The ledger and watchdog are a new service; the discipline of registering deadlines the day they are discovered ports as instruction only until then. |
| Password gate | Per-tenant passwords are generated and vaulted before an account is created, verified by read-back, and the account only counts as created when the gate passes | Portable with work: Xod already has a credential vault (macOS Keychain backed), so the storage half exists. The gate half (vault-before-create ordering, hash-verified read-back, no account counts as created without a PASS) is new logic in the account-creation paths. |
| Browser lane discipline | One lane claims a browser surface, identifies itself in it, reuses existing tabs before opening new ones, and finishes only on a destination read-back with a tab audit | Portable now, in part: the finish-on-read-back rule already landed with the working discipline, and Xod's browser is a single managed sandbox rather than a fleet of shared surfaces, so claiming and tab ledgers matter less. The reuse-before-open habit ports as instruction today; a tab audit would be new code in the browser pool. |
| Release claim ledger | Version numbers are claimed in a ledger before a release is stamped, checked against the highest shipped version, and flipped to shipped only after the release verifies at the destination | Tree-specific for now: the ledger exists because Tree ships Xod and a fleet of tools from many lanes at once. Inside Xod itself there is one release train (its own), and its version stamping is a repo-side script concern, not a runtime behavior. Revisit if Xod ever ships other software on the user's behalf. |

## Notes

- The pattern underneath all six is the same one the core port already
  carries: a rule the user has settled stops being a memory and becomes
  a check, and the check runs before the claim, not after.
- Order if the owner wants to continue: password gate first (the vault half
  already exists, and the failure it prevents is the most expensive),
  then the hard guards registry (it makes every other gate cheaper to
  add), then the deadline guard, then the post privacy gate, then the
  browser tab audit.
