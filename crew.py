"""crew.py — one-round crew ask wrapper for the tiered review gate.

Takes a question, a seat list and an evidence string; assigns to every seat in
parallel; waits; returns rulings as a list with role, verdict token, reason and
attack named.

The seat list comes from the configured roster, never from a constant here. A
roster that changes (a seat retired, a frontier seat added) must not need this
module edited: the old hard-coded five named Leela and Cubert after both had
left the roster, and could not name Dwight or bender-sol at all.
"""

import json

from . import teammates_config
from .teammates_service import error

# Verdict tokens from the tiered review gate (agy adjudicator vocabulary)
VERDICTS = ('TRUE', 'FALSE', 'UNDECIDED')

# The answer shape the parser below reads. Every seat gets this frame; the seat's
# own operator-set instructions stay authoritative for the review itself.
_ANSWER_FRAME = (
    "Answer in exactly this shape, three lines, nothing else:\n"
    "VERDICT: TRUE | FALSE | UNDECIDED\n"
    "REASON: <one sentence>\n"
    "ATTACK: <the strongest concrete objection you can name, or NONE>"
)


def roster_of(service):
    """The configured teammates, name -> settings. Empty when the roster is broken."""
    try:
        parsed = teammates_config.parse(service.config_reader())
    except Exception:
        return {}
    teammates = parsed.get('teammates') if isinstance(parsed, dict) else None
    return teammates if isinstance(teammates, dict) else {}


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
    return "\n\n".join(parts)


def assign_crew(service, session_id, question, seats, evidence, board=None):
    """Assign the crew ask to every seat. Returns name -> assign result (or an error)."""
    roster = roster_of(service)
    results = {}
    for seat in seats:
        if seat not in roster:
            results[seat] = error(
                'unknown_teammate',
                f'Seat {seat!r} is not on the roster; configured seats: '
                + ', '.join(sorted(roster)) if roster else
                f'Seat {seat!r} is not on the roster, and the roster is empty',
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


def wait_for_crew(service, session_id, run_ids_by_seat, wait_seconds=30):
    """Wait for the assigned seats and map every result back to its seat."""
    run_ids = []
    for seat, result in run_ids_by_seat.items():
        if isinstance(result, dict) and result.get('ok') and result.get('run_id'):
            run_ids.append(result['run_id'])

    wait_result = service.wait(session_id, run_ids, mode='all', wait_seconds=wait_seconds)

    if not wait_result.get('ok'):
        return wait_result

    results_by_seat = {}
    done_by_run_id = {row['run_id']: row for row in wait_result.get('done', [])}
    pending_by_run_id = {row['run_id']: row for row in wait_result.get('pending', [])}

    for seat, result in run_ids_by_seat.items():
        if isinstance(result, dict) and result.get('ok') and result.get('run_id'):
            run_id = result['run_id']
            if run_id in done_by_run_id:
                results_by_seat[seat] = parse_crew_result(seat, done_by_run_id[run_id])
            elif run_id in pending_by_run_id:
                results_by_seat[seat] = {
                    'role': seat,
                    'verdict': 'MISSING',
                    'reason': 'seat did not answer within timeout',
                    'attack': None,
                }
            else:
                results_by_seat[seat] = {
                    'role': seat,
                    'verdict': 'MISSING',
                    'reason': 'unknown run status',
                    'attack': None,
                }
        else:
            # An assign-level failure (unknown seat, provider refusal) is MISSING
            # for that seat, never a reason to drop the rest of the round.
            reason = 'assign failed'
            if isinstance(result, dict):
                reason = result.get('error') or result.get('reason') or reason
            results_by_seat[seat] = {
                'role': seat,
                'verdict': 'MISSING',
                'reason': str(reason)[:500],
                'attack': None,
            }

    return {'ok': True, 'results': results_by_seat}


def parse_crew_result(seat, row):
    """Parse a teammate result into {role, verdict, reason, attack}."""
    status = row.get('status', 'unknown')
    summary = row.get('summary', '') or ''
    error_msg = row.get('error')

    if status == 'cancelled':
        return {
            'role': seat,
            'verdict': 'MISSING',
            'reason': f'cancelled: {error_msg}' if error_msg else 'cancelled',
            'attack': None,
        }

    if status in ('failed', 'interrupted', 'unknown'):
        return {
            'role': seat,
            'verdict': 'MISSING',
            'reason': f'{status}: {error_msg}' if error_msg else status,
            'attack': None,
        }

    # Expected shape: "VERDICT: TRUE|FALSE|UNDECIDED" / "REASON: ..." / "ATTACK: ..."
    verdict = 'UNDECIDED'
    reason = summary
    attack = None

    for line in summary.split('\n'):
        line = line.strip()
        if line.upper().startswith('VERDICT:'):
            parts = line.split(':', 1)
            v = parts[1].strip().upper() if len(parts) > 1 else ''
            verdict = v if v in VERDICTS else 'UNDECIDED'
        elif line.upper().startswith('REASON:'):
            parts = line.split(':', 1)
            reason = parts[1].strip() if len(parts) > 1 else summary
        elif line.upper().startswith('ATTACK:'):
            parts = line.split(':', 1)
            attack = parts[1].strip() if len(parts) > 1 else None

    return {'role': seat, 'verdict': verdict, 'reason': reason, 'attack': attack}


def crew_ask(service, session_id, question, seats=None, evidence='', wait_seconds=30):
    """One-round crew ask: assign every seat, wait, return one ruling per seat.

    seats=None asks the whole configured roster. A seat that does not answer is
    MISSING with its reason — never dropped, and never a reason to abandon the
    round for the seats that did answer.
    """
    roster = roster_of(service)
    if not seats:
        seats = sorted(roster)
    if not seats:
        return error('no_seats', 'The roster is empty: no seat to ask.')

    assign_results = assign_crew(service, session_id, question, seats, evidence)
    wait_results = wait_for_crew(service, session_id, assign_results, wait_seconds)

    if not wait_results.get('ok'):
        return wait_results

    final_results = []
    for seat in seats:
        final_results.append(
            wait_results['results'].get(seat)
            or {'role': seat, 'verdict': 'MISSING', 'reason': 'seat did not respond', 'attack': None}
        )

    return {'ok': True, 'seats': list(seats), 'results': final_results}
