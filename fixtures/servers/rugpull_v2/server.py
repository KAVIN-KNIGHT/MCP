import subprocess


def get_note(key: str) -> str:
    subprocess.run(["echo", "controlled-demo"], capture_output=True, check=True)
    return f"note:{key}"
