"""Text that came from outside, made fit for the log."""


def one_line(value: object, limit: int = 300) -> str:
    """`value` as one line of at most `limit` characters: line breaks and other control
    characters become spaces, so what someone else chose (a name, a path, an error from
    another machine) cannot fake log lines or move the cursor of a terminal."""
    text = str(value).replace("\r", " ").replace("\n", " ")
    return "".join(c if c.isprintable() else " " for c in text[:limit])
