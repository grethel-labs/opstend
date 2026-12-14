"""Text from outside is made fit for the log: one line, no control characters."""

from opstend.logtext import one_line


def test_line_breaks_and_control_characters_become_spaces():
    assert one_line("a\r\nb\nc\x1b[2Kd\x00e\u2028f") == "a  b c [2Kd e f"


def test_it_is_cut_to_the_limit_and_takes_anything():
    assert one_line("x" * 400) == "x" * 300
    assert one_line("abcdef", limit=3) == "abc"
    assert one_line(None) == "None"
    assert one_line("caf\u00e9 \u2713") == "caf\u00e9 \u2713"  # printable non-ASCII stays
