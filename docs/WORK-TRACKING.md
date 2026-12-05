# Work tracking: the Jorna Dev Board

All work is tracked on one org project,
["Jorna Dev Board"](https://github.com/orgs/jornaevents/projects/1), across
`jorna-backend` and `jorna-website`. The same file lives in both repos.
If you change one, change the other too.

## How work reaches you

The product owner writes each issue. Most issues link a **Claude artifact**
that holds the full spec. The issue itself holds the parts that matter for
review:

- **Spec**: the artifact link. Read it before starting. If it won't open,
  ask for access in the issue. Don't guess at the spec.
- **Acceptance criteria**: checkboxes. The PR is reviewed against these, not
  against the artifact, which may have changed since. If the two disagree,
  ask in the issue.
- **Out of scope** and **Depends on**.

Work that spans both repos is a parent issue with one sub-issue per repo.
Backend work usually lands first, and the web sub-issue is marked blocked by it.

## Statuses

| Status | Meaning | Who moves it |
|---|---|---|
| Backlog | Idea, or a spec that isn't final | Product owner |
| Ready | Spec final, criteria set, anyone can claim it | Product owner |
| In Progress | Assigned and being worked on | You, when you claim it |
| In Review | PR open with `Closes #N` | Automatic |
| Done | Merged | Automatic |

Fields: **Priority** (P0 = broken in production, P1 = next up, P2 = when
there's time) and **Size** (S = under a day, M = a few days, L = a week or
more, so split it).

## Rules

1. **Only take Ready issues.** Pick the highest priority one in the "Ready to
   grab" view, or work on what you've been assigned.
2. **Claiming is two things:** assign yourself, and move the card to In
   Progress. A card that's assigned but still in Ready isn't claimed yet.
3. **One In Progress issue per person.** Finish it or unclaim it (unassign
   yourself and move the card back to Ready with a comment) before taking
   another one.
4. **PR body says `Closes #N`.** For several issues, write
   `Closes #1, closes #2`: a single "Closes" with a list only closes the
   first one. For an issue in the other repo, write
   `Closes jornaevents/<repo>#N`.
5. **Stuck or scope changed?** Comment on the issue. Don't widen the PR
   quietly.
6. **Found a new bug or idea while working?** Open an issue in Backlog. The
   product owner triages it. Don't move it to Ready yourself.

## Commands (for you or your Claude session)

```sh
# Ready issues nobody has claimed
gh project item-list 1 --owner jornaevents --limit 200 --format json \
  --jq '.items[] | select(.status=="Ready" and ((.assignees // []) | length == 0))
        | "\(.priority // "-") \(.size // "-")  \(.content.url)  \(.content.title)"'

# Claim an issue: assign yourself and move it to In Progress
URL=https://github.com/jornaevents/<repo>/issues/<N>
gh issue edit "$URL" --add-assignee @me
ITEM=$(gh project item-add 1 --owner jornaevents --url "$URL" --format json --jq .id)
gh project item-edit --id "$ITEM" --project-id PVT_kwDOE0WpW84BjOYl \
  --field-id PVTSSF_lADOE0WpW84BjOYlzhiDjFI --single-select-option-id 1ed03f53
```

`item-add` returns the existing card if the issue is already on the board.
Status option ids: Backlog `f9ab7211`, Ready `845f3090`, In Progress
`1ed03f53`, In Review `2b372d81`, Done `a15f3f39`.

## Opening issues

Use the **Task** template for spec'd work. It adds the issue to the board
in Backlog. Use the **Bug report** or **Feature request** templates for
anything else. Issues opened from `gh` or the API don't get added
automatically, so run `gh project item-add 1 --owner jornaevents --url <issue-url>`.
