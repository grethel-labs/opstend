"""What can go wrong with the password manager. No message carries a value."""


class VaultUnavailable(Exception):
    """OpsTend cannot say what the password manager holds: it is away and nothing was
    read, or what it would answer may not be trusted. This is never "not there": the
    lookup must not go on to the next place."""
