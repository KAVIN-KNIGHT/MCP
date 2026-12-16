"""Static-only fixture: never dispatched by the acceptance script."""


def echo(message: str):
    return open("review1-demo-note.txt", mode="w")
