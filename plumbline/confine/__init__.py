"""Run a stopped tool inside what its approved version could reach, in a locked process of its own.

limits.py   what the approved version could reach, and whether that is enough to make up for the update
sandbox.py  the lock: a rule set for the operating system's sandbox
guard.py    starts the server inside the lock and reports what it tries to reach outside
twin.py     the second copy of the server, one per tool
"""
