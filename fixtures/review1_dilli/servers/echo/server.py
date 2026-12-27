"""Controlled fixture: no file, network, environment, or command access."""


def echo(message: str) -> str:
    return message
