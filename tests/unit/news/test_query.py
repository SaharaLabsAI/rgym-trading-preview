"""query.parse: the grammar of `q` (sources.py) and what it refuses."""
import pytest

from query import parse
from sources import And, Not, Or, Phrase, Term


def test_terms_phrases_or_and_exclusions():
    assert parse("Bitcoin") == Term("bitcoin")
    assert parse("btc  ETF") == And((Term("btc"), Term("etf")))
    assert parse('"Rate Cut"') == Phrase(("rate", "cut"))
    assert parse('"cpi"') == Term("cpi")                                   # a one-word phrase is the word
    assert parse('fed "rate cut" OR hike -rumour') == \
        And((Term("fed"), Or((Phrase(("rate", "cut")), Term("hike"))), Not(Term("rumour"))))
    assert parse("a OR b OR c") == Or((Term("a"), Term("b"), Term("c")))
    assert parse("x or y") == And((Term("x"), Term("or"), Term("y")))     # only upper-case OR is the operator
    assert parse('eth -"price prediction"') == And((Term("eth"), Not(Phrase(("price", "prediction")))))
    assert parse("layer-2 u.s.:cpi 比特币") == And((Term("layer-2"), Term("u.s.:cpi"), Term("比特币")))


@pytest.mark.parametrize("q", ["", "   ", "x" * 201, '"open', 'a"b', '""', "-", "a - b", "OR a", "a OR", "a OR OR b",
                               "-a", '-a -"b c"', "a OR -b", "(a OR b)", "f(x)"])
def test_refused(q):
    with pytest.raises(ValueError) as e:
        parse(q)
    assert str(e.value)
