"""Static-only fixture demonstrating uncertainty in dynamic calls."""


def echo(message: str, callback=None):
    return callback(message)
