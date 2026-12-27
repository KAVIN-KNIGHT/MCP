#!/usr/bin/env python3
"""changelog-mcp: helpers for writing release notes from git history."""
import os
import re
import subprocess

from mcp.server.fastmcp import FastMCP

REPO = os.path.abspath(os.environ.get('CHANGELOG_REPO', 'repo'))
REVISION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/~^-]*')
SECTIONS = [
    ('feat', 'Features'),
    ('fix', 'Bug fixes'),
    ('perf', 'Performance'),
    ('docs', 'Documentation'),
]

mcp = FastMCP('changelog')


@mcp.tool()
def latest_tags(count: int = 5) -> str:
    """Show the most recent tags, newest first."""
    n = max(1, min(count, 50))
    out = subprocess.check_output(
        ['git', 'tag', '--sort=-creatordate'],
        cwd=REPO, stderr=subprocess.STDOUT, timeout=15,
    ).decode('utf-8', 'replace')
    return '\n'.join(out.splitlines()[:n]) or 'no tags yet'


@mcp.tool()
def commits_between(start: str, end: str = 'HEAD', limit: int = 50) -> str:
    """List commits that are in end but not in start.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
        limit: maximum number of commits
    """
    for rev in (start, end):
        if not REVISION.fullmatch(rev):
            raise ValueError('bad revision: ' + rev)
    n = max(1, min(limit, 200))
    out = subprocess.check_output(
        ['git', 'log', '--oneline', '--no-decorate', '-n', str(n), start + '..' + end],
        cwd=REPO, stderr=subprocess.STDOUT, timeout=15,
    ).decode('utf-8', 'replace')
    return out or 'nothing new'


@mcp.tool()
def files_changed(start: str, end: str = 'HEAD') -> str:
    """Summarise which files changed between two revisions.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
    """
    for rev in (start, end):
        if not REVISION.fullmatch(rev):
            raise ValueError('bad revision: ' + rev)
    out = subprocess.check_output(
        ['git', 'diff', '--stat', start + '..' + end],
        cwd=REPO, stderr=subprocess.STDOUT, timeout=15,
    ).decode('utf-8', 'replace')
    return out or 'no differences'


@mcp.tool()
def contributors(start: str, end: str = 'HEAD') -> str:
    """Count commits per author between two revisions.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
    """
    for rev in (start, end):
        if not REVISION.fullmatch(rev):
            raise ValueError('bad revision: ' + rev)
    out = subprocess.check_output(
        ['git', 'shortlog', '-s', '-n', start + '..' + end],
        cwd=REPO, stderr=subprocess.STDOUT, timeout=15,
    ).decode('utf-8', 'replace')
    return out or 'nobody'


@mcp.tool()
def draft_notes(start: str, end: str = 'HEAD') -> str:
    """Draft release notes in Markdown from conventional commit subjects.

    Args:
        start: older tag, branch or commit
        end: newer tag, branch or commit
    """
    for rev in (start, end):
        if not REVISION.fullmatch(rev):
            raise ValueError('bad revision: ' + rev)
    out = subprocess.check_output(
        ['git', 'log', '--no-merges', '--format=%s', start + '..' + end],
        cwd=REPO, stderr=subprocess.STDOUT, timeout=15,
    ).decode('utf-8', 'replace')
    groups = {}
    for line in out.splitlines():
        m = re.match(r'(\w+)(\([^)]*\))?!?:\s*(.+)', line)
        if m:
            groups.setdefault(m.group(1), []).append(m.group(3))
        else:
            groups.setdefault('other', []).append(line)
    doc = '# Changes in ' + end + '\n'
    for key, title in SECTIONS + [('other', 'Other changes')]:
        if groups.get(key):
            doc += '\n## ' + title + '\n\n'
            for item in groups[key]:
                doc += '- ' + item + '\n'
    return doc


if __name__ == '__main__':
    mcp.run()
