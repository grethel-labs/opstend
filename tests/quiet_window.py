"""The default maintenance window (Sunday, 02:00 Europe/Berlin) is closed for tests (#963):
while it is open, the demo's automation works beside them. The one place that says so, for
pytest (conftest.py) and for the demo the browser tests start (demo_for_browser.py).
A test about the window sets its own."""

from datetime import UTC, datetime

from opstend.core.policy import Policy
from opstend.core.windows import DAYS, Window


def close_default_window() -> None:
    """The default window falls three days from now, at its usual time."""
    day = DAYS[(datetime.now(UTC).weekday() + 3) % 7]
    Policy.model_fields["window"].default_factory = lambda: Window(days=[day])
    Policy.model_rebuild(force=True)
