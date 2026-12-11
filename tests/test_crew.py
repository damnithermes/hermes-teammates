"""crew.py: the one-round ask, its vocabulary, its blind evidence, and its card trigger."""

import json
from types import SimpleNamespace

import pytest

from hermes_teammates import crew

ROSTER = {'amy': {}, 'bender': {}, 'fry': {}, 'leela': {}}


class StubService:
    """A service whose assign and wait answer from a script, and record what they were asked."""

    def __init__(self, answers=None, failing=(), roster=None, host=None):
        self.host = host
        self.roster = ROSTER if roster is None else roster
        self.answers = answers or {}
        self.failing = set(failing)
        self.briefs = {}
        self.run_by_seat = {}
        self.wait_calls = []

    def config_reader(self):
        return {'teammates': self.roster}

    def _connection(self, board=None):
        return self.host.connection() if board is None else self.host.connection(board=board)

    def _assign(self, session_id, seat, brief, **kwargs):
        self.briefs[seat] = brief
        if seat in self.failing:
            return {'ok': False, 'error': 'provider_refused', 'message': 'model refused: quota'}
        run_id = f'run-{seat}'
        self.run_by_seat[seat] = run_id
        return {'ok': True, 'run_id': run_id}

    def wait(self, session_id, run_ids, mode='all', wait_seconds=30):
        self.wait_calls.append(list(run_ids))
        seat_by_run = {run_id: seat for seat, run_id in self.run_by_seat.items()}
        done = []
        for run_id in run_ids:
            seat = seat_by_run[run_id]
            if seat in self.answers:
                done.append({'run_id': run_id, 'status': 'succeeded',
                             'summary': self.answers[seat], 'error': None})
        pending = [{'run_id': run_id, 'status': 'running'}
                   for run_id in run_ids if seat_by_run[run_id] not in self.answers]
        return {'ok': True, 'done': done, 'pending': pending}


def framed(verdict, reason='because', attack='the counting is rigged'):
    return f'VERDICT: {verdict}\nREASON: {reason}\nATTACK: {attack}'


# --- the vocabulary -------------------------------------------------------

def test_parse_uses_the_gates_own_tokens():
    row = {'status': 'succeeded', 'summary': framed('DECIDABLE-WITH-FIXES')}
    parsed = crew.parse_crew_result('amy', row)
    assert parsed == {'role': 'amy', 'verdict': 'DECIDABLE-WITH-FIXES',
                      'reason': 'because', 'attack': 'the counting is rigged'}


@pytest.mark.parametrize('raw,expected', [
    ('UNSOUND', 'UNSOUND'),
    ('unsound.', 'UNSOUND'),
    ('DECIDABLE WITH FIXES', 'DECIDABLE-WITH-FIXES'),
    ('proceed_with_fixes', 'PROCEED-WITH-FIXES'),
    ('UNINFORMATIVE', 'UNINFORMATIVE'),
])
def test_verdict_spelling_variants_normalise(raw, expected):
    assert crew.canonical_verdict(raw)[0] == expected


def test_off_vocabulary_answer_keeps_its_attack_and_says_so():
    row = {'status': 'succeeded', 'summary': framed('FALSE', reason='it is wrong', attack='arm two leaks')}
    parsed = crew.parse_crew_result('leela', row)
    assert parsed['verdict'] == 'UNINFORMATIVE'
    assert parsed['attack'] == 'arm two leaks'
    assert "'FALSE'" in parsed['reason'] and 'off-vocabulary' in parsed['reason']


def test_attack_none_is_no_attack():
    assert crew.parse_crew_result('fry', {'status': 'succeeded', 'summary': framed('UNSOUND', attack='NONE')})['attack'] is None


def test_failed_seat_is_missing_never_a_pass():
    parsed = crew.parse_crew_result('bender', {'status': 'failed', 'summary': '', 'error': 'boom'})
    assert parsed['verdict'] == crew.MISSING and parsed['reason'] == 'failed: boom'


# --- failure visibility ---------------------------------------------------

def test_every_assign_failing_still_returns_every_missing_row():
    service = StubService(failing={'amy', 'bender'})
    out = crew.crew_ask(service, 's', question='Ship it?', seats=['amy', 'bender'])
    assert out['ok'] and [r['role'] for r in out['results']] == ['amy', 'bender']
    assert {r['verdict'] for r in out['results']} == {crew.MISSING}
    # The assign message survives, not just its code.
    assert all('model refused: quota' in r['reason'] for r in out['results'])
    # wait is never asked to wait for nothing: it rejects an empty list and the rows used to vanish with it.
    assert service.wait_calls == []
    assert out['label'] == 'crew 0/2 · 2 missing'


def test_partial_assign_failure_keeps_the_other_rulings():
    service = StubService(answers={'amy': framed('UNSOUND')}, failing={'bender'})
    out = crew.crew_ask(service, 's', question='Ship it?', seats=['amy', 'bender'])
    rows = {r['role']: r for r in out['results']}
    assert rows['amy']['verdict'] == 'UNSOUND' and rows['bender']['verdict'] == crew.MISSING
    assert out['label'] == 'crew 1/2 · 1 missing'
    assert service.wait_calls == [['run-amy']]


def test_a_seat_that_does_not_answer_in_time_is_missing():
    service = StubService()  # nobody answers
    out = crew.crew_ask(service, 's', question='Ship it?', seats=['amy'])
    assert out['results'][0]['verdict'] == crew.MISSING
    assert 'timeout' in out['results'][0]['reason']


def test_ghost_seat_is_reported_with_the_roster():
    service = StubService(failing=set())
    out = crew.crew_ask(service, 's', question='Ship it?', seats=['cubert'])
    assert out['results'][0]['verdict'] == crew.MISSING
    assert 'configured seats: amy, bender, fry, leela' in out['results'][0]['reason']


def test_label_degrades_honestly():
    rows = [{'role': 'amy', 'verdict': 'UNSOUND', 'reason': '', 'attack': None},
            {'role': 'bender', 'verdict': crew.MISSING, 'reason': '', 'attack': None},
            {'role': 'fry', 'verdict': 'UNINFORMATIVE', 'reason': '', 'attack': None},
            {'role': 'leela', 'verdict': 'PROCEED-WITH-FIXES', 'reason': '', 'attack': None}]
    assert crew.tally(rows) == 'crew 3/4 · 1 missing'
    assert crew.tally(rows[:3]) == 'crew 2/3 · 1 missing'
    assert crew.tally([rows[0]]) == 'crew 1/1'


# --- blindness ------------------------------------------------------------

def test_recommendation_never_reaches_a_seat():
    service = StubService(answers={'amy': framed('UNSOUND')})
    evidence = 'Fit: 4 of 5 gates pass.\nRecommendation: ship it as-is.\nRisk: one open item.'
    crew.crew_ask(service, 's', question='Ship it?', seats=['amy'], evidence=evidence)
    brief = service.briefs['amy']
    assert 'ship it as-is' not in brief and 'Recommendation' not in brief
    assert 'Fit: 4 of 5 gates pass.' in brief and 'Risk: one open item.' in brief


@pytest.mark.parametrize('stance', [
    "I'd go with option D.",
    'I’d go with option D.',
    'We lean toward option D.',
    'My view: option D is clearly the better one — I’d take it.',
    'In my opinion D wins on cost.',
    'IMO D.',
    'I think D is the right call.',
    'Our take: ship D.',
])
def test_a_first_person_stance_is_stripped_too(stance):
    text, removed = crew.strip_recommendation(f'Fit: 4 of 5 gates pass.\n{stance}\nRisk: one open item.')
    assert removed == 1
    assert stance not in text and 'Fit: 4 of 5 gates pass.' in text and 'Risk: one open item.' in text


def test_a_paraphrase_with_no_first_person_is_the_documented_limit():
    # Not caught by design; the tool description and the skill say so.
    text, removed = crew.strip_recommendation('Option D is clearly the better one.')
    assert removed == 0 and text == 'Option D is clearly the better one.'



def test_flipping_the_recommendation_changes_nothing_a_seat_sees():
    one = StubService(answers={'amy': framed('UNSOUND')})
    two = StubService(answers={'amy': framed('UNSOUND')})
    crew.crew_ask(one, 's', question='Ship it?', seats=['amy'],
                  evidence='Fit: 4 of 5 gates pass.\nRecommendation: ship it.')
    crew.crew_ask(two, 's', question='Ship it?', seats=['amy'],
                  evidence='Fit: 4 of 5 gates pass.\nRecommendation: do not ship it.')
    assert one.briefs['amy'] == two.briefs['amy']


# --- the trigger: the proposal on its card --------------------------------

@pytest.fixture
def card(rig):
    """A real Kanban card on a real (temporary) board."""
    from hermes_teammates import crew as crew_module

    def make(title='Ship the wrapper', body='', review=None):
        text = body if review is None else f'{body}\n\nReview: {review}\n' + body
        with rig.host.connection() as conn:
            task_id = rig.host.kanban.create_task(conn, title=title, body=text, assignee='teammates')
        return task_id
    return make


def test_tier_two_card_carries_state_and_one_action(rig, card):
    task_id = card(body='Question: ship it?', review='crew · residual risks: 2')
    out = crew.crew_ask(rig.service, 's', proposal_id=task_id, state_only=True)
    assert out['ok'] and out['review']['tier'] == 2
    assert out['review']['label'] == 'Review: crew · residual risks: 2 · not run'
    assert out['review']['action'] == {'type': 'button', 'label': 'Run crew review', 'run': f'crew {task_id}'}


def test_tier_one_card_carries_the_action_too(rig, card):
    task_id = card(body='proposal', review='self · residual risks: 1')
    out = crew.crew_ask(rig.service, 's', proposal_id=task_id, state_only=True)
    assert out['review']['tier'] == 1 and out['review']['action']['run'] == f'crew {task_id}'


def test_tier_zero_card_carries_no_action(rig, card):
    task_id = card(body='typo fix', review='none')
    out = crew.crew_ask(rig.service, 's', proposal_id=task_id, state_only=True)
    assert out['review']['tier'] == 0 and out['review']['action'] is None
    assert out['review']['label'] == 'Review: none'


def test_card_without_a_review_line_carries_no_action(rig, card):
    task_id = card(body='not a presentation')
    out = crew.crew_ask(rig.service, 's', proposal_id=task_id, state_only=True)
    assert out['review']['route'] is None and out['review']['action'] is None
    assert out['review']['label'] is None


def test_round_is_recorded_on_the_card_and_degrades_the_label(rig, card):
    task_id = card(title='Ship the wrapper', body='proposal', review='crew · residual risks: 2')
    stub = StubService(answers={'amy': framed('UNSOUND')}, failing={'bender'}, host=rig.host)
    stub.roster = {'amy': {}, 'bender': {}}
    out = crew.crew_ask(stub, 's', proposal_id=task_id, wait_seconds=1)
    assert out['recorded'] is True
    assert out['text'].startswith('Review: crew 1/2 · 1 missing')
    with rig.host.connection() as conn:
        comments = rig.host.kanban.list_comments(conn, task_id)
    assert comments and comments[-1].author == 'crew' and 'crew-round' in comments[-1].body

    again = crew.crew_ask(rig.service, proposal_id=task_id, state_only=True)
    assert again['review']['label'] == 'Review: crew 1/2 · 1 missing · residual risks: 2'
    assert again['review']['action']['run'] == f'crew {task_id}'


def test_a_changed_proposal_makes_the_recorded_round_stale(rig, card):
    task_id = card(body='proposal v1', review='crew')
    stub = StubService(answers={'amy': framed('PROCEED-WITH-FIXES')}, roster={'amy': {}}, host=rig.host)
    assert crew.crew_ask(stub, 's', proposal_id=task_id, wait_seconds=1)['recorded'] is True
    with rig.host.connection() as conn:
        before = rig.host.get_task(conn, task_id)
        conn.execute('UPDATE tasks SET body=? WHERE id=?', (before.body + '\nv2: one more gate.', task_id))
        conn.commit()
    again = crew.crew_ask(rig.service, proposal_id=task_id, state_only=True)
    assert 'stale, proposal changed since' in again['review']['label']
    assert again['review']['action']['run'] == f'crew {task_id}'


def test_unknown_proposal_is_an_error_not_a_round(rig):
    out = crew.crew_ask(rig.service, 's', proposal_id='t_doesnotexist')
    assert out['ok'] is False and out['error'] == 'unknown_proposal'


# --- the producer: the tier writes the label onto the card -----------------

def _card_body(rig, task_id):
    with rig.host.connection() as conn:
        return rig.host.get_task(conn, task_id).body


def test_the_tier_argument_writes_the_label_a_presentation_reads(rig, card):
    task_id = card(body='Lane: implementation\nQuestion: ship it?')
    out = crew.crew_ask(rig.service, 's', proposal_id=task_id, tier=2, residual_risks=2, state_only=True)
    assert out['ok'] and out['changed'] is True
    assert out['line'] == 'Review: crew · residual risks: 2'
    assert out['review']['label'] == 'Review: crew · residual risks: 2 · not run'
    assert out['review']['action']['run'] == f'crew {task_id}'
    body = _card_body(rig, task_id)
    assert body.count('Review:') == 1 and 'Review: crew · residual risks: 2' in body
    assert body.endswith('Question: ship it?')

    # The presentation is now reachable: the same read the desktop action is built from.
    state = crew.crew_ask(rig.service, 's', proposal_id=task_id, state_only=True)
    assert state['review']['tier'] == 2
    assert state['review']['label'] == 'Review: crew · residual risks: 2 · not run'
    assert state['review']['action']['run'] == f'crew {task_id}'


def test_tier_zero_writes_none_and_carries_no_action(rig, card):
    task_id = card(body='typo fix')
    out = crew.crew_ask(rig.service, 's', proposal_id=task_id, tier=0, state_only=True)
    assert out['ok'] and out['review']['tier'] == 0 and out['review']['action'] is None
    assert out['review']['label'] == 'Review: none'
    assert _card_body(rig, task_id).startswith('Review: none')


def test_classifying_twice_writes_nothing_and_a_new_tier_replaces_in_place(rig, card):
    task_id = card(body='Question: ship it?')
    first = crew.crew_ask(rig.service, 's', proposal_id=task_id, tier=1, residual_risks=1, state_only=True)
    assert first['changed'] is True and first['review']['label'] == 'Review: self · residual risks: 1'
    again = crew.crew_ask(rig.service, 's', proposal_id=task_id, tier=1, residual_risks=1, state_only=True)
    assert again['changed'] is False
    escalated = crew.crew_ask(rig.service, 's', proposal_id=task_id, tier=2, residual_risks=1, state_only=True)
    assert escalated['changed'] is True and escalated['review']['tier'] == 2
    body = _card_body(rig, task_id)
    assert body.count('Review:') == 1 and body.startswith('Review: crew · residual risks: 1\n\nQuestion')


def test_no_tier_writes_nothing_an_unclassified_card_stays_unclassified(rig, card):
    task_id = card(body='not a presentation')
    out = crew.crew_ask(rig.service, 's', proposal_id=task_id, state_only=True)
    assert out['review']['route'] is None and out['review']['label'] is None
    assert out['review']['action'] is None
    assert _card_body(rig, task_id) == 'not a presentation'


def test_an_invalid_tier_is_an_error_not_a_label(rig, card):
    task_id = card(body='proposal')
    for bad in (3, 'crew', -1):
        out = crew.crew_ask(rig.service, 's', proposal_id=task_id, tier=bad)
        assert out['ok'] is False and out['error'] == 'invalid_tier', (bad, out)
    assert _card_body(rig, task_id) == 'proposal'


def test_the_round_label_carries_the_residual_count_and_the_tally(rig, card):
    task_id = card(body='proposal')
    crew.crew_ask(rig.service, 's', proposal_id=task_id, tier=2, residual_risks=3, state_only=True)
    stub = StubService(answers={'amy': framed('UNSOUND')}, failing={'bender'}, host=rig.host)
    stub.roster = {'amy': {}, 'bender': {}}
    out = crew.crew_ask(stub, 's', proposal_id=task_id, wait_seconds=1)
    assert out['text'].startswith('Review: crew 1/2 · 1 missing · residual risks: 3')
    assert out['review']['label'] == 'Review: crew 1/2 · 1 missing · residual risks: 3'
    assert out['label'] == 'crew 1/2 · 1 missing'
    again = crew.crew_ask(rig.service, proposal_id=task_id, state_only=True)
    assert again['review']['label'] == 'Review: crew 1/2 · 1 missing · residual risks: 3'



# --- the tool surface -----------------------------------------------------

def test_tool_schema_and_handler_route_the_proposal_id(rig, card):
    from hermes_teammates.teammates_tools import SPECS, handler, schema
    assert 'crew_ask' in SPECS and 'proposal_id' in schema('crew_ask')['parameters']['properties']
    props = schema('crew_ask')['parameters']['properties']
    assert props['tier']['enum'] == [0, 1, 2] and 'residual_risks' in props
    task_id = card(body='proposal', review='crew')
    call = handler('crew_ask', lambda: rig.service)
    out = json.loads(call({'proposal_id': task_id, 'state_only': True}, session_id='s'))
    assert out['ok'] and out['review']['action']['run'] == f'crew {task_id}'
    # The producer is reachable through the tool surface, not only from Python.
    produced = json.loads(call({'proposal_id': task_id, 'tier': 2, 'residual_risks': 4,
                               'state_only': True}, session_id='s'))
    assert produced['ok'] and produced['review']['label'] == 'Review: crew · residual risks: 4 · not run'
    assert json.loads(call({}, session_id='s'))['error'] == 'no_question'


def test_registration_offers_every_spec_including_crew_ask(plugin):
    from hermes_teammates.teammates_tools import SPECS
    tools, commands = {}, {}
    class Context:
        def get_config(self, key, default=None):
            return {'teammates': {'worker': {}}}.get(key, default)
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
        def register_tool(self, **kwargs):
            tools[kwargs['name']] = kwargs
        def register_command(self, name, **kwargs):
            commands[name] = kwargs
        @property
        def subagent_lifecycle(self):
            raise AssertionError('registration must not create service')
    plugin.register(Context())
    assert set(tools) == set(SPECS) and 'crew_ask' in tools
    assert set(commands) == {'teammates'}
