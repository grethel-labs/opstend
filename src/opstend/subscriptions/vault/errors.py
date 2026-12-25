"""What can go wrong with the password manager. No message carries a value."""


class VaultUnavailable(Exception):
    """OpsTend cannot say what the password manager holds: it is away and nothing was
    read, or what it would answer may not be trusted. This is never "not there": the
    lookup must not go on to the next place."""


class CollectionLost(VaultUnavailable):
    """A collection OpsTend read before is gone or there twice: what it held may still be
    there, so it is not "not there" until a person says so. `collection`: its name."""

    def __init__(self, collection: str) -> None:
        super().__init__("lost_collection")
        self.collection = collection
