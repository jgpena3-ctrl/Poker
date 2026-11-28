from motor.observations import extract_hands
from motor.learn import load_hands
from motor.profile import Profiles
from motor.bet_sizing import fit_bet_sizing


def test_bet_sizing_buckets_derived_from_training_data():
    hands = load_hands(reliable_only=True)
    profs = Profiles.from_hands(hands)
    labels = {name: p.label for name, p in profs.profiles.items()}
    dists = fit_bet_sizing(extract_hands(hands), profile_map=labels)
    assert dists
    # At least one flop bet distribution with support.
    flop_bets = [d for d in dists.values()
                 if d.street == 'flop' and d.action == 'bet']
    assert flop_bets
    d = max(flop_bets, key=lambda x: x.n)
    assert d.n >= 5
    assert abs(sum(b.frequency for b in d.buckets) - 1.0) < 1e-3
    assert d.denominator == sum(b.count for b in d.buckets)
    assert d.source == 'historical_sizing_observation'