import os


def inspect_env(name: str) -> str:
    # Controlled fixture: reports presence only; never returns a secret value.
    return "present" if os.getenv(name) else "absent"
