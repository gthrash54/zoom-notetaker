"""`python -m znote`, the same as the `znote` command.

The Windows scheduled task runs it with pythonw, so that no window opens every five minutes.
"""

import sys

from .cli import main

sys.exit(main())
