#!/usr/bin/env python3
"""changelog-mcp: helpers for writing release notes from git history."""
import os
import re
import subprocess

from mcp.server.fastmcp import FastMCP

REPO = os.path.abspath(os.environ.get('CHANGELOG_REPO', 'repo'))
REVISION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/~^-]*')
SUBJECT = re.compile(r'(?P<kind>\w+)(\([^)]*\))?!?:\s*(?P<summary>.+)')
SECTIONS = {
    'feat': 'Features',
    'fix': 'Bug fixes',
    'perf': 'Performance',
    'docs': 'Documentation',
    'other': 'Other changes',
}

mcp = FastMCP('changelog')


def _git(command: str, *arguments: str) -> str:
    completed = subprocess.run(
        ['git', command, *arguments],
        cwd=REPO,
        check=True,
        timeout=15,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    return completed.stdout.decode('utf-8', 'replace')


def _span(start: str, end: str) -> str:
    """Join two revisions into the range syntax of git."""
    for revision in (start, end):
        if REVISION.fullmatch(revision) is None:
            raise ValueError(f'not a revision: {revision}')
    return f'{start}..{end}'


def _between(value: int, lowest: int, highest: int) -> int:
    return max(lowest, min(value, highest))


@mcp.tool()
def latest_tags(count: int = 5) -> str:
    """Show the most recent tags, newest first."""
    tags = _git('tag', '--sort=-creatordate').splitlines()
    return '\n'.join(tags[:_between(count, 1, 50)]) or 'no tags yet'


@mcp.tool()
def commits_between(start: str, end: str = 'HEAD', limit: int = 50) -> str:
    """List commits that are in end but not in start.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
        limit: maximum number of commits
    """
    amount = str(_between(limit, 1, 200))
    return _git('log', '--oneline', '--no-decorate', '-n', amount, _span(start, end)) or 'nothing new'


@mcp.tool()
def files_changed(start: str, end: str = 'HEAD') -> str:
    """Summarise which files changed between two revisions.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
    """
    return _git('diff', '--stat', _span(start, end)) or 'no differences'


@mcp.tool()
def contributors(start: str, end: str = 'HEAD') -> str:
    """Count commits per author between two revisions.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
    """
    return _git('shortlog', '-s', '-n', _span(start, end)) or 'nobody'


@mcp.tool()
def draft_notes(start: str, end: str = 'HEAD') -> str:
    """Draft release notes in Markdown from conventional commit subjects.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
    """
    entries: dict[str, list[str]] = {}
    for subject in _git('log', '--no-merges', '--format=%s', _span(start, end)).splitlines():
        parsed = SUBJECT.match(subject)
        kind, summary = parsed.group('kind', 'summary') if parsed else ('other', subject)
        entries.setdefault(kind, []).append(summary)

    parts = [f'# Changes in {end}\n']
    for kind, title in SECTIONS.items():
        if kind in entries:
            bullets = ''.join(f'- {summary}\n' for summary in entries[kind])
            parts.append(f'\n## {title}\n\n{bullets}')
    return ''.join(parts)


if __name__ == '__main__':
    mcp.run()
