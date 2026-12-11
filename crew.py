"""crew.py — one-round crew ask for the tiered review gate.

Takes a question (or a Kanban proposal id), a seat list and an evidence string;
assigns to every seat in parallel; waits; returns one ruling per seat with role,
verdict token, reason and the attack named.

Vocabulary. The verdict tokens are the gate's own, the ones its recorded rounds
used (ai-memory `decisions/tiered-review-gate-2026-12-08.md`): UNSOUND,
DECIDABLE-WITH-FIXES, PROCEED-WITH-FIXES, UNINFORMATIVE. MISSING is not a verdict:
it marks a seat that did not answer, and it is never counted as a pass. TRUE and
FALSE (the adjudicator's words) are not in this vocabulary; a seat that answers
with them is off-vocabulary, comes back as UNINFORMATIVE with the raw token kept,
and keeps its attack.

Trigger. `crew_ask(proposal_id=...)` reads the proposal off its Kanban card,
runs the round, and returns the review label, the desktop action (a genui
`button` block) and the plain text for a surface with no buttons. The round is
recorded as a comment on the same card — the card is the store; this module keeps
no ledger of its own.

The seat list comes from the configured roster, never from a constant here. A
roster that changes (a seat retired, a frontier seat added) must not need this
module edited: the old hard-coded five named Leela and Cubert after both had
left the roster, and could not name Dwight or bender-sol at all.
"""

import hashlib
import json
import re
import time

from . import teammates_config
from .teammates_service import error

# The gate's verdict tokens, verbatim from its recorded rounds.
VERDICTS = ('UNSOUND', 'DECIDABLE-WITH-FIXES', 'PROCEED-WITH-FIXES', 'UNINFORMATIVE')
MISSING = 'MISSING'

# The answer shape the parser below reads. Every seat gets this frame; the seat's
# own operator-set instructions stay authoritative for the review itself.
_ANSWER_FRAME = (
    "Answer in exactly this shape, three lines, nothing else:\n"
    "VERDICT: UNSOUND | DECIDABLE-WITH-FIXES | PROCEED-WITH-FIXES | UNINFORMATIVE\n"
    "REASON: <one sentence>\n"
    "ATTACK: <the strongest concrete objection you can name, or NONE>"
)

# A line that states the presenter's own recommendation. The crew is blind to it:
# the gate's whole value is that the verdicts are not anchored by the author.
# Two families, because authors phrase it both ways: a labelled line
# ("Recommendation: …", "My view: …") and a bare first-person stance
# ("I'd go with option D.", "We lean toward D."). A paraphrase that names neither
# ("Option D is clearly right") is not caught; `strip_recommendation` returns the
# count it removed so the caller can see how much it took, and the tool
# description says where the limit is.
_RECOMMENDATION = re.compile(
    r'^\s*(?:[-*#>\s]*)(?:\*\*)?(?:'
    r'(?:hermes\'?s?|my|our|the)?\s*recommendation'
    r'|(?:i|we)\s+recommend'
    r'|(?:i|we)[’\']?d\s+(?:go|take|pick|choose|ship|prefer|lean|buy|adopt)'
    r'|(?:i|we)\s+(?:would|will)\s+(?:go|take|pick|choose|ship|prefer|lean|buy|adopt)'
    r'|(?:i|we)\s+(?:suggest|favor|favour|prefer|lean|think|believe|reckon|vote)'
    r'|(?:my|our)\s+(?:view|take|call|read|vote)'
    r'|in\s+my\s+(?:view|opinion|judg?ment)'
    r'|imo\b'
    r')\b.*$',
    re.IGNORECASE | re.MULTILINE,
)

# "residual risks: 2" inside the Review line, as the gate's label writes it.
_RESIDUAL = re.compile(r'residual\s+risks?\s*:\s*(\d+|unstated)', re.IGNORECASE)

# The round marker in a card comment. Everything the next read needs is on the
# comment, so no second store exists.
_ROUND_MARK = '<!-- crew-round:'
_ROUND_TAIL = '-->'
_REVIEW_LINE = re.compile(r'^\s*(?:\*\*)?Review:(?:\*\*)?\s*(\S[^\n]*)$', re.IGNORECASE | re.MULTILINE)


def roster_of(service):
    """The configured teammates, name -> settings. Empty when the roster is broken."""
    try:
        parsed = teammates_config.parse(service.config_reader())
    except Exception:
        return {}
    teammates = parsed.get('teammates') if isinstance(parsed, dict) else None
    return teammates if isinstance(teammates, dict) else {}


def strip_recommendation(text):
    """Remove the presenter's own recommendation before a seat sees the proposal.

    Returns (text, removed). The crew is blind by construction: the gate is worth
    nothing if the author's "I recommend X" travels inside the evidence.
    """
    if not text:
        return '', 0
    kept, removed = [], 0
    for line in text.split('\n'):
        if _RECOMMENDATION.match(line):
            removed += 1
            continue
        kept.append(line)
    return '\n'.join(kept), removed


def build_crew_brief(seat, question, evidence):
    """The one-round brief for a seat.

    The evidence is always inlined. Most seats in a review round cannot read a
    path (web-only and todo-only toolsets, and a scratch path that is not on the
    seat's side), and a brief that says "read this file" to a seat that cannot is
    a silent MISSING.
    """
    parts = [
        f"You are {seat.upper()}. You are one seat in a one-round review of a proposal.",
        f"Question/Proposal: {question}",
        f"Evidence:\n{evidence}" if evidence else "Evidence: none provided.",
        _ANSWER_FRAME,
    ]
    return '\n\n'.join(parts)


def assign_crew(service, session_id, question, seats, evidence, board=None):
    """Assign the crew ask to every seat. Returns name -> assign result (or an error)."""
    roster = roster_of(service)
    results = {}
    for seat in seats:
        if seat not in roster:
            names = ', '.join(sorted(roster))
            results[seat] = error(
                'unknown_teammate',
                f'Seat {seat!r} is not on the roster; configured seats: {names}' if names
                else f'Seat {seat!r} is not on the roster, and the roster is empty',
            )
            continue
        results[seat] = service._assign(
            session_id,
            seat,
            build_crew_brief(seat, question, evidence),
            context=None,
            follow_up=False,
            kanban_task=None,
            parent_agent=None,
            source_run_ids=None,
            board=board,
        )
    return results


def _missing_row(seat, reason):
    return {'role': seat, 'verdict': MISSING, 'reason': str(reason)[:500], 'attack': None}


def wait_for_crew(service, session_id, assign_results, wait_seconds=30):
    """Wait for the assigned seats and map every result back to its seat.

    When no seat obtained a run_id (every assign failed, or the round is empty),
    the service is never asked to wait: `wait` rejects an empty list and that
    rejection used to throw away every MISSING row. The assign errors are the
    whole answer in that case.
    """
    run_ids = [r['run_id'] for r in assign_results.values()
               if isinstance(r, dict) and r.get('ok') and r.get('run_id')]

    if not run_ids:
        results = {seat: _missing_row(seat, _reason_of(result)) for seat, result in assign_results.items()}
        return {'ok': True, 'results': results}

    wait_result = service.wait(session_id, run_ids, mode='all', wait_seconds=wait_seconds)
    if not wait_result.get('ok'):
        return wait_result

    results_by_seat = {}
    done_by_run_id = {row['run_id']: row for row in wait_result.get('done', [])}
    pending_by_run_id = {row['run_id']: row for row in wait_result.get('pending', [])}

    for seat, result in assign_results.items():
        if isinstance(result, dict) and result.get('ok') and result.get('run_id'):
            run_id = result['run_id']
            if run_id in done_by_run_id:
                results_by_seat[seat] = parse_crew_result(seat, done_by_run_id[run_id])
            elif run_id in pending_by_run_id:
                results_by_seat[seat] = _missing_row(seat, 'seat did not answer within timeout')
            else:
                results_by_seat[seat] = _missing_row(seat, 'unknown run status')
        else:
            # An assign-level failure (unknown seat, provider refusal) is MISSING
            # for that seat, never a reason to drop the rest of the round.
            results_by_seat[seat] = _missing_row(seat, _reason_of(result))

    return {'ok': True, 'results': results_by_seat}


def _reason_of(result):
    """The most useful sentence an assign left behind: its message, else its code."""
    if isinstance(result, dict):
        return result.get('message') or result.get('error') or 'assign failed'
    return 'assign failed'


def canonical_verdict(raw):
    """Map a seat's token onto the gate's vocabulary. Returns (token, raw).

    "decidable with fixes" → ("DECIDABLE-WITH-FIXES", "DECIDABLE WITH FIXES")
    "UNSOUND." → ("UNSOUND", "UNSOUND.")
    "TRUE" → ("UNINFORMATIVE", "TRUE") — off-vocabulary, attack still kept
    """
    token = ' '.join(str(raw or '').split()).strip().strip('.').upper()
    normalised = token.replace('_', '-').replace(' ', '-')
    if normalised in VERDICTS:
        return normalised, token
    return 'UNINFORMATIVE', token


def parse_crew_result(seat, row):
    """Parse a teammate result into {role, verdict, reason, attack}."""
    status = row.get('status', 'unknown')
    summary = row.get('summary', '') or ''
    error_msg = row.get('error')

    if status == 'cancelled':
        return _missing_row(seat, f'cancelled: {error_msg}' if error_msg else 'cancelled')

    if status in ('failed', 'interrupted', 'unknown'):
        return _missing_row(seat, f'{status}: {error_msg}' if error_msg else status)

    verdict, raw = 'UNINFORMATIVE', ''
    reason = summary
    attack = None

    for line in summary.split('\n'):
        line = line.strip()
        upper = line.upper()
        if upper.startswith('VERDICT:'):
            raw = line.split(':', 1)[1].strip() if ':' in line else ''
            verdict, raw = canonical_verdict(raw)
        elif upper.startswith('REASON:'):
            reason = line.split(':', 1)[1].strip() if ':' in line else summary
        elif upper.startswith('ATTACK:'):
            attack = line.split(':', 1)[1].strip() if ':' in line else None

    if raw and raw.replace('_', '-').replace(' ', '-').upper() not in VERDICTS:
        # Off-vocabulary: say so, and keep the attack.
        reason = f'off-vocabulary answer {raw!r}: {reason}'.strip()
    if attack is not None and attack.upper() == 'NONE':
        attack = None
    return {'role': seat, 'verdict': verdict, 'reason': reason, 'attack': attack}


def tally(results):
    """'crew 3/4 · 1 missing' — answered over asked, and the shortfall named."""
    asked = len(results)
    answered = len([r for r in results if r.get('verdict') != MISSING])
    label = f'crew {answered}/{asked}'
    missing = asked - answered
    if missing:
        label += f' · {missing} missing'
    return label


def render_round(results, header=None):
    """The plain-text round, for a surface with no buttons and for the card comment."""
    lines = [header or tally(results)]
    for row in results:
        line = f"- {row['role']} — {row['verdict']} — {row['reason']}"
        if row.get('attack'):
            line += f" — attack: {row['attack']}"
        lines.append(line)
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# The trigger: a proposal on a Kanban card, its review state, and its action.
# ---------------------------------------------------------------------------

def review_route(body):
    """The gate route a card declares: none (Tier 0), self (Tier 1) or crew (Tier 2).

    Returns None when the card carries no `Review:` line at all — an unpresented
    card, which carries no action either. The declared `residual risks: n` is read
    from the same line, because the gate's label carries it.
    """
    match = _REVIEW_LINE.search(body or '')
    if not match:
        return None
    value = match.group(1).strip()
    lowered = value.lower()
    route = 'none'
    for candidate in ('none', 'self', 'crew'):
        if lowered.startswith(candidate):
            route = candidate
            break
    risks = _RESIDUAL.search(value)
    return {'route': route, 'declared': value,
            'residual_risks': (risks.group(1) if risks else None)}


_TIER_ROUTE = {0: 'none', 1: 'self', 2: 'crew'}


def canonical_review_line(tier, residual_risks=None):
    """The gate's label line for a tier: `Review: self · residual risks: 2`.

    Tier 0 is `Review: none` with no risk count — the gate's label has nothing to
    count when no review is owed. `unstated` is written when the caller gave no
    number, so the line never invents a zero.
    """
    route = _TIER_ROUTE[int(tier)]
    if route == 'none':
        return 'Review: none'
    risks = 'unstated' if residual_risks is None else str(int(residual_risks))
    return f'Review: {route} · residual risks: {risks}'


def replace_review_line(body, line):
    """Put `line` in place of the card's `Review:` line. Returns (body, changed).

    One line only: an existing line is replaced in place (its position kept), and a
    card with none gets the line above its body. Writing it twice changes nothing.
    """
    body = body or ''
    lines = body.split('\n')
    for index, existing in enumerate(lines):
        if _REVIEW_LINE.match(existing):
            if existing.strip() == line:
                return body, False
            lines[index] = line
            return '\n'.join(lines), True
    return (f'{line}\n\n{body}' if body else line), True


def review_label(route, residual_risks, recorded=None, stale=False):
    """The presentation label, in the gate's own wording.

    `Review: none` · `Review: self · residual risks: 2` ·
    `Review: crew · residual risks: 2 · not run` ·
    `Review: crew 3/4 · 1 missing · residual risks: 2` after a recorded round.
    """
    if route is None:
        return None
    if route == 'none':
        return 'none'
    risks = residual_risks or 'unstated'
    tail = f' · residual risks: {risks}'
    if recorded and recorded.get('label'):
        label = recorded['label'] + tail
        if stale:
            label += ' · stale, proposal changed since'
        return label
    if route == 'self':
        return f'self{tail}'
    return f'crew{tail} · not run'


def classify_proposal(service, task_id, tier, residual_risks=None, board=None):
    """Write the gate's `Review:` label onto the card — the producer for the trigger.

    Nothing else writes that line, so a presentation had no state to read. `tier`
    is the classification the presenter made (0, 1 or 2); `residual_risks` is the
    count the gate's label asks for. Idempotent: the same tier and count write
    nothing the second time.
    """
    try:
        tier = int(tier)
    except (TypeError, ValueError):
        return error('invalid_tier', f'tier must be 0 (none), 1 (self) or 2 (crew), not {tier!r}.')
    if tier not in _TIER_ROUTE:
        return error('invalid_tier', f'tier must be 0 (none), 1 (self) or 2 (crew), not {tier!r}.')

    proposal = read_proposal(service, task_id, board)
    if not proposal.get('ok'):
        return proposal
    line = canonical_review_line(tier, residual_risks)
    body, changed = replace_review_line(proposal['evidence'], line)
    if changed:
        try:
            with service._connection(board) as conn:
                written = service.host.edit_task(conn, task_id, body=body)
        except Exception as exc:
            return error('classify_failed', str(exc)[:500])
        if not written:
            return error('classify_failed',
                         'This build cannot edit the card body, so the review label was not written.')
        proposal = read_proposal(service, task_id, board)
        if not proposal.get('ok'):
            return proposal

    state = proposal['state']
    return {'ok': True, 'proposal': proposal['proposal'], 'version': proposal['version'],
            'title': proposal['title'], 'changed': changed, 'line': line,
            'review': {'route': state['route'], 'tier': state['tier'],
                       'label': (f"Review: {state['label']}" if state['label'] else None),
                       'action': state['action']},
            'text': (f"Review: {state['label']}" if state['label'] else '')}


def _recorded_round(comments):
    """The newest crew round recorded on the card, or None."""
    for comment in reversed(list(comments or [])):
        body = getattr(comment, 'body', None) or ''
        start = body.find(_ROUND_MARK)
        if start < 0:
            continue
        end = body.find(_ROUND_TAIL, start)
        if end < 0:
            continue
        try:
            return json.loads(body[start + len(_ROUND_MARK):end])
        except (ValueError, TypeError):
            continue
    return None


def proposal_version(title, body):
    """A stable identity for this version of the proposal; a card edit changes it."""
    return hashlib.sha256(((title or '') + '\n' + (body or '')).encode('utf-8', 'replace')).hexdigest()[:12]


def read_proposal(service, task_id, board=None):
    """Read a proposal card: its question, its evidence, its review state and its action."""
    kanban = getattr(service.host, 'kanban', None)
    if kanban is None or not getattr(service.host, 'kanban_available', False):
        return error('kanban_unavailable', 'This Hermes build has no Kanban store to read the proposal from.')
    try:
        with service._connection(board) as conn:
            task = service.host.get_task(conn, task_id)
            if task is None:
                return error('unknown_proposal', f'No card {task_id!r} on this board.')
            lister = getattr(kanban, 'list_comments', None)
            comments = lister(conn, task_id) if callable(lister) else []
    except Exception as exc:
        return error('proposal_unreadable', str(exc)[:500])

    title, body = task.title or '', task.body or ''
    version = proposal_version(title, body)
    route = review_route(body)
    recorded = _recorded_round(comments)

    state = {'route': None, 'tier': None, 'label': None, 'action': None, 'stale': False,
             'residual_risks': None}
    if route is not None:
        state['route'] = route['route']
        state['tier'] = {'none': 0, 'self': 1, 'crew': 2}[route['route']]
        state['residual_risks'] = route['residual_risks']
        stale = bool(recorded and recorded.get('label')
                     and recorded.get('version') != version)
        state['stale'] = stale
        state['label'] = review_label(route['route'], route['residual_risks'], recorded, stale)
        if route['route'] != 'none':
            # Tier 1 and Tier 2 both carry the action: a Tier 1 can be escalated
            # in one tap. Tier 0 carries none — the absence is the signal.
            state['action'] = {'type': 'button', 'label': 'Run crew review', 'run': f'crew {task_id}'}

    return {
        'ok': True,
        'proposal': task_id,
        'title': title,
        'question': title,
        'evidence': body,
        'version': version,
        'state': state,
        'recorded': recorded,
    }


def record_round(service, task_id, payload, text, board=None):
    """Write the round onto the card as a comment. The card is the store."""
    body = f'{_ROUND_MARK}{json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}{_ROUND_TAIL}\n{text}'
    try:
        with service._connection(board) as conn:
            written = service.host.add_comment(conn, task_id, 'crew', body)
    except Exception as exc:
        return error('record_failed', str(exc)[:500])
    if not written:
        return error('record_failed', 'This build has no add_comment to record the round on the card.')
    return {'ok': True}


def crew_ask(service, session_id=None, question=None, seats=None, evidence='', wait_seconds=30,
             proposal_id=None, board=None, record=True, state_only=False,
             tier=None, residual_risks=None):
    """One-round crew ask: assign every seat, wait, return one ruling per seat.

    With proposal_id the proposal is read off its card and the round is recorded
    back onto it; the result then carries the review label, the desktop action
    and the plain text. seats=None asks the whole configured roster. A seat that
    does not answer is MISSING with its reason — never dropped, and never a
    reason to abandon the round for the seats that did answer.

    state_only reads the proposal and returns its review state and action
    without dispatching a round: that is what a proposal presentation carries.

    tier (0, 1 or 2) is the producer: it writes the gate's `Review:` line onto the
    card first, so the presentation has a state to read. `residual_risks` is the
    count the gate's label carries. Without tier nothing is written — a card
    nobody classified stays unclassified rather than being silently labelled.
    """
    proposal, removed, classified = None, 0, None
    if proposal_id:
        if tier is not None:
            classified = classify_proposal(service, proposal_id, tier, residual_risks, board)
            if not classified.get('ok'):
                return classified
        proposal = read_proposal(service, proposal_id, board)
        if not proposal.get('ok'):
            return proposal
        if state_only:
            if classified is not None:
                # classify_proposal already answered exactly this shape, `changed` included.
                return classified
            state = proposal['state']
            return {'ok': True, 'proposal': proposal['proposal'], 'version': proposal['version'],
                    'title': proposal['title'],
                    'review': {'route': state['route'], 'tier': state['tier'],
                               'label': (f"Review: {state['label']}" if state['label'] else None),
                               'action': state['action']},
                    'text': (f"Review: {state['label']}" if state['label'] else '')}
        question = question or proposal['question']
        card_evidence = proposal['evidence']
        evidence = f'{card_evidence}\n\n{evidence}'.strip() if evidence else card_evidence

    if not isinstance(question, str) or not question.strip():
        return error('no_question', 'Pass a question, or a proposal_id whose card has one.')

    # Blindness, enforced rather than assumed: the author's recommendation never
    # reaches a seat.
    question, q_removed = strip_recommendation(question)
    evidence, e_removed = strip_recommendation(evidence)
    removed = q_removed + e_removed

    roster = roster_of(service)
    if not seats:
        seats = sorted(roster)
    if not seats:
        return {'ok': False, 'error': 'no_seats', 'message': 'The roster is empty: no seat to ask.'}

    assign_results = assign_crew(service, session_id, question, list(seats), evidence or '', board)
    wait_results = wait_for_crew(service, session_id, assign_results, wait_seconds)
    if not wait_results.get('ok'):
        return wait_results

    results = [wait_results['results'].get(seat) or _missing_row(seat, 'seat did not respond')
               for seat in seats]
    values = {'ok': True, 'seats': list(seats), 'results': results,
              'label': tally(results), 'blind': {'removed_lines': removed}}
    if classified is not None:
        values['changed'] = classified.get('changed')
        values['line'] = classified.get('line')

    if proposal:
        state = proposal['state']
        risks = state.get('residual_risks')
        labelled = values['label'] + (f' · residual risks: {risks}' if risks else '')
        values['proposal'] = proposal['proposal']
        values['version'] = proposal['version']
        values['review'] = {
            'route': state['route'],
            'tier': state['tier'],
            'label': f"Review: {labelled}",
            'action': state['action'],
            'residual_risks': risks,
        }
        values['text'] = render_round(results, header=f"Review: {labelled}")
        if record:
            payload = {'proposal': proposal['proposal'], 'version': proposal['version'],
                       'label': values['label'], 'created_at': int(time.time()),
                       'results': results}
            wrote = record_round(service, proposal['proposal'], payload, values['text'], board)
            values['recorded'] = bool(wrote.get('ok'))
            if not wrote.get('ok'):
                values['record_error'] = wrote.get('message') or wrote.get('error')
    else:
        values['text'] = render_round(results)

    return values
