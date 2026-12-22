import pytest

from classroom_core.lernstand5 import stufen


def test_grenzen_lernstand21():
    assert stufen([0, 2, 3, 3, 4]) == ("Lücken", "Lücken", "ok", "1a", "1")
    assert stufen([3, 4, 2, 4, 5]) == ("ok", "ok", "Lücken", "1b", "2a")
    assert stufen([4, 4, 4, 5, 7])[3:] == ("1b", "2a")
    assert stufen([4, 4, 4, 6, 8])[3:] == ("2", "2b")
    assert stufen([4, 4, 4, 10, 10])[3:] == ("2", "2b")
    assert stufen([4, 4, 4, 11, 11])[3:] == ("3", "3")
    for bad in ([0]*4, [0]*6, [0, -1, 0, 0, 0], [5, 0, 0, 0, 0], [0, 0, 0, 15, 0]):
        with pytest.raises(ValueError):
            stufen(bad)
