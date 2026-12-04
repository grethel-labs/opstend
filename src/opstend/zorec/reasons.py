"""Why a model provider did not work, in words that are safe to show.

A provider's error can carry text from elsewhere: an address, a status code, or the last
line a command printed. Only reasons of a known form are shown, in the reader's language
and rebuilt from what the person entered and from numbers. Anything else is logged on the
node and shown as a general reason.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from opstend.i18n import tr
from opstend.zorec.providers import CLI_GONE, ProviderError

log = logging.getLogger("opstend.zorec")

# The provider's own words, and what a person reads instead.
FIXED: dict[str, Callable[[], str]] = {
    "an API address is required": lambda: tr("The provider needs an API address."),
    "an API key is required": lambda: tr("The provider needs an API key."),
    "no model selected": lambda: tr("No model is selected."),
    "the model did not answer in time": lambda: tr("The model did not answer in time."),
    "the API key is not valid": lambda: tr("The API key is not valid."),
    "the Anthropic API key is not valid": lambda: tr("The API key is not valid."),
    "the model is busy or rate limited": lambda: tr("The model is busy or rate limited."),
    "Claude is rate limited; try again shortly": lambda: tr("The model is busy or rate limited."),
    "this model server cannot call tools": lambda: tr("This model server cannot call tools."),
    "this model cannot call tools": lambda: tr("This model cannot call tools."),
    "install opstend[anthropic] to use Claude": lambda: tr(
        "Claude needs the extra package opstend[anthropic] on this node."
    ),
    "listing Claude models failed": lambda: tr("Listing the models of Claude failed."),
    "Claude is not reachable from this node": lambda: tr(
        "Claude cannot be reached from this node."
    ),
    "unknown command line tool": lambda: tr("This command line tool is not known."),
    CLI_GONE: lambda: tr(
        "OpsTend no longer runs a command line tool for a subscription on its nodes: run the "
        "AI gateway under Model service, sign in there and add it here as a source in your "
        "network."
    ),
}

# Forms that name the provider's address at the start: the address the provider was
# given is shown, not the text that came back.
WITH_ADDRESS: tuple[tuple[str, Callable[[str], str]], ...] = (
    (
        " did not answer (firewall or wrong address?)",
        lambda a: tr("{address} did not answer. Check the firewall and the address.", address=a),
    ),
    (
        ": the TLS certificate is not trusted (add its CA)",
        lambda a: tr("The TLS certificate of {address} is not trusted. Add its CA.", address=a),
    ),
    (
        " is not a plain http:// or https:// API address",
        lambda a: tr("{address} is not a plain API address with http or https.", address=a),
    ),
    (
        " refused the connection or is not reachable",
        lambda a: tr("{address} refused the connection or cannot be reached.", address=a),
    ),
)

# Forms that end in an HTTP status: only the number is taken over.
WITH_STATUS: tuple[tuple[str, Callable[[int], str]], ...] = (
    (
        "listing models returned ",
        lambda s: tr("Listing the models returned HTTP status {status}.", status=s),
    ),
    ("the model returned ", lambda s: tr("The model returned HTTP status {status}.", status=s)),
    ("Claude returned ", lambda s: tr("Claude returned HTTP status {status}.", status=s)),
)

# Forms that name the command line tool at the start.
WITH_COMMAND: tuple[tuple[str, Callable[[str], str]], ...] = (
    (
        " is not installed on this node",
        lambda c: tr("{command} is not installed on this node.", command=c),
    ),
)


def _status(text: str) -> int | None:
    if not (text.isascii() and text.isdigit() and len(text) == 3):
        return None
    number = int(text)
    return number if 100 <= number <= 599 else None


def reason(exc: ProviderError, address: str = "", command: str = "") -> str:
    """What to tell a person about `exc`. `address` and `command` are what the provider
    was set up with.
    """
    text = str(exc)
    fixed = FIXED.get(text)
    if fixed is not None:
        return fixed()
    for prefix, says in WITH_STATUS:
        if text.startswith(prefix):
            status = _status(text.removeprefix(prefix))
            if status is not None:
                return says(status)
    if address:
        for suffix, says_address in WITH_ADDRESS:
            # A long address is named only by its start.
            for named in (address, address[:120]):
                if text == named + suffix:
                    return says_address(named)
    if command:
        for suffix, says_command in WITH_COMMAND:
            if text == command + suffix:
                return says_command(command)
    # Another system's words (a library's error, a command's output): kept for the log.
    log.warning("model provider failed: %s", text.replace("\n", " ")[:500])
    return tr("The provider did not work. The node's log has the details.")
