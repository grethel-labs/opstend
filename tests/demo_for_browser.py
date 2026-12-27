"""`opstend demo` as the browser tests start it: with the maintenance window closed."""

import sys

from opstend.cli import main
from quiet_window import close_default_window

close_default_window()
sys.exit(main(["demo", *sys.argv[1:]]))
