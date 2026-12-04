import pytest

from test_survival.rules.survival import outcome, transition


def test_per_commit_verdicts_break_recover_and_carry_over():
    rows=[{'id':'a','state':'fail'},{'id':'b','state':'pass'}]
    passing,broken,recovered=transition({'a','b'},rows)
    assert passing=={'b'} and [r['id'] for r in broken]==['a'] and recovered==[]
    # An unevaluated commit carries the last verdicts over unchanged.
    assert transition(passing,[{'id':'a','state':'pass'},{'id':'b','state':'fail'}],evaluated=False)==({'b'},[],[])
    # A method that failed is judged again: it counts once it passes.
    passing,broken,recovered=transition(passing,[{'id':'a','state':'pass'},{'id':'b','state':'compile-fail'}])
    assert passing=={'a'} and [r['id'] for r in broken]==['b'] and [r['id'] for r in recovered]==['a']
    # Staying broken is neither a new break nor a recovery.
    assert transition(passing,[{'id':'a','state':'pass'},{'id':'b','state':'absent'}])==({'a'},[],[])


@pytest.mark.parametrize('state',['dead','not-selected','unknown'])
def test_states_of_the_removed_cumulative_rule_are_rejected(state):
    with pytest.raises(ValueError,match='Unknown method state: '+state):
        transition({'a'},[{'id':'a','state':state}])


def test_outcome_classes():
    assert outcome(0,'pass')=='always-pass'
    assert outcome(3,'pass')=='recovered'
    assert outcome(1,'fail')=='broken-at-end'
