---
name: crew-at-decision
description: "Hermes Teammates: run the one-round crew review on a proposal"
---

# Crew at decision

Use this when a proposal is being presented for a decision, or when the operator asks for the crew review:
the message `crew <proposal-id>`, or a proposal that carries a `Review:` line and a **Run crew review** button.

One round, one call. Do not pre-read the card, summarise the proposal, or describe what you are about to do:
`crew_ask` reads the card itself and the crew is blind to your view of it.

## 0. Classify the proposal — the step that makes the trigger possible

A card carries no review state until you put it there. When you card a proposal (or present one already
carded), make exactly one call first:

`crew_ask(proposal_id="<id>", tier=<0|1|2>, residual_risks=<n>)`

- `tier=0` (trivial, reversible, pinned evidence) writes `Review: none`. No review is owed.
- `tier=1` (substantive, self-red-teamed) writes `Review: self · residual risks: <n>`.
- `tier=2` (every Tier 2 trigger) writes `Review: crew · residual risks: <n>`.
- `residual_risks` is the count of OPEN/known risks the presentation leaves standing. Omit it only when you
  genuinely cannot count them; the line then says `unstated` rather than inventing a zero.

The reply carries `review.label` and `review.action`, and the card now has the line every later read depends on.
Calling it again with the same tier and count writes nothing (`changed: false`). Calling it with no `tier`
writes nothing at all — an unclassified card must not look classified.

## 1. `crew <proposal-id>`  (a surface with no buttons)

1. Call `crew_ask(proposal_id="<id>", wait_seconds=300)`. No other arguments: the card title is the question,
   the card body is the evidence, and the seats are the configured roster.
2. Reply with the returned `text` verbatim. It starts with the review label (`Review: crew 3/4 · 1 missing ·
   residual risks: 2`) and then one line per seat: role, verdict token, reason, attack.
3. Put the returned `review.action` on the reply only when the surface draws blocks
   (`show_blocks` with `[review.action]`, then paste the tag). Never reword the label to look better than it is.

## 2. Presenting a Tier 1/2 proposal  (a surface with buttons)

1. `crew_ask(proposal_id="<id>", state_only=true)` — no seat is asked; you get the review state and the action.
   If the label is `null`, the card was never classified: run step 0 first, then present.
2. Present the proposal with `review.label` exactly as returned (`Review: crew · residual risks: 2 · not run`,
   `Review: crew 3/4 · 1 missing · residual risks: 2`, `Review: self · residual risks: 1`, or a `stale` label)
   and the action `review.action` as a block. One tap on it sends `crew <id>` back to you, and step 1 runs.
3. A Tier 0 proposal (`Review: none`) returns `action: null`. Carry no button: the absence is the signal.

## 3. Reading the answer

- The verdict tokens are the gate's: `UNSOUND`, `DECIDABLE-WITH-FIXES`, `PROCEED-WITH-FIXES`,
  `UNINFORMATIVE`. `MISSING` is not a verdict: that seat did not answer, and the label counts it as absent.
- Relay each ruling verbatim — verdict, reason and attack — with your own commentary separate and after them.
- `off-vocabulary answer 'X'` means the seat answered in a word the gate does not use (for example `TRUE`).
  Report it as written; the attack it named is kept.
- Never re-run the round to get a friendlier answer. One round per proposal version; a card edited afterwards
  reports `stale, proposal changed since`, and that is the honest label.

## 4. Blindness

The briefs you pass are stripped of recommendation lines before any seat sees them — labelled ones
(`Recommendation: …`, `My view: …`) and first-person stances (`I'd go with D.`, `We lean toward D.`). A
paraphrase with neither (`Option D is clearly right`) is not caught: do not put your conclusion in the
question or the evidence at all, and pass none of it as commentary.

## 5. What this is not

- Not a veto and not an approval: the crew advises, the owner decides.
- Not recursive: a seat cannot start a crew of its own.
- No second store: the round is recorded as a comment on the proposal's own card.
