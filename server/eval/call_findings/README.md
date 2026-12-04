# Call findings evaluation set

Each `*.json` here is one call, role-played or real (with both people's
permission), with the contract details a person would write down from it.
`scripts/eval_call_findings.py` runs the findings model on every case and
scores each field. Findings stay off (`CALL_FINDINGS_ENABLED`) until this set
scores well. Run it before switching the model or changing the prompt.

```bash
cd server
OPENROUTER_API_KEY=... venv/bin/python -m scripts.eval_call_findings eval/call_findings
```

A case:

- `today`: the date the call is read on, "YYYY-MM-DD".
- `inquiry`: the client's inquiry form, or null.
- `agreed`: details already agreed in the chat, `[{field, value}]`.
- `packages`: the vendor's packages, `[{id, name, price, unit, included_hours, add_ons: [{id, name, price, unit}]}]`.
- `transcript`: `[{speaker: "vendor" | "client", at: "m:ss", text}]`, in order.
- `expected`: `[{field, value, status}]`, the findings a careful person would list.
  Values use the findings' formats ("2027-05-22", "16:00-22:00", "150",
  "5000/event", a package or add-on id for `package` and `addon`).

`example_photographer.json` is a made-up example of the format. The numbered
cases (`01_…` to `24_…`) were written by Claude to cover what the model must get
right: per-event, per-person, per-hour and per-performer prices; values that
change mid-call; a price only the client named; a spoken instruction aimed at the
model; Hindi-English mixing; multi-day weddings; package swaps; deposit,
cancellation and overtime terms; and a call with nothing to find. They are
scripts, not recordings: add role-plays by real vendors and clients before
trusting the score. `location` and `special_request` are matched loosely (either
contains the other); everything else exactly.
