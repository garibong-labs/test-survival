"""Check that an author-tool checkout is the repository and commit the configuration names.

A generator with `impl: author-tool` runs code from the checkout at
`tool_path`. Its configuration also names where that code must come from
(`tool_repo`) and which commit (`tool_commit`). Before the tool is used, the
checkout must have a remote with that repository address, its HEAD must be that
commit, and its tracked files must be unmodified; otherwise the run stops. With
`tool_branch`, the commit must also be on that branch of the remote, as the
checkout last fetched it. The checked values are written to
results/tool-sources.json.

These settings name the source of code the experiment runs; they do not enter
any stage hash, so adding them to an existing experiment repeats no stage.
"""
from pathlib import Path
import re
import subprocess

from .io import now, read_json, write_json

RECORD = 'results/tool-sources.json'
DEFAULT_PORTS = {'https': 443, 'http': 80, 'ssh': 22, 'git': 9418}


class ToolSourceError(RuntimeError):
    pass


def normalize(address):
    """One spelling for https, ssh and scp-style addresses of the same repository."""
    text = address.strip().rstrip('/')
    text = text.removesuffix('.git')
    scp = re.fullmatch(r'(?:[^@/:]+@)?([^/:]+):(?!//)(.+)', text)
    if scp and '://' not in text:
        host, path = scp.groups()
    else:
        match = re.fullmatch(r'([A-Za-z][A-Za-z0-9+.-]*)://(?:[^@/]+@)?([^/:]+)(?::(\d+))?/(.+)', text)
        if not match:
            return text  # a local path remote is compared as written
        scheme, host, port, path = match.groups()
        # A port other than the scheme's default can be another server.
        if port and int(port) != DEFAULT_PORTS.get(scheme.lower()):
            host += ':'+port
    return (host+'/'+path.strip('/')).lower()


def without_credentials(address):
    """An https address can carry a token as user information; it is never recorded or shown."""
    return re.sub(r'^([A-Za-z][A-Za-z0-9+.-]*://)[^@/]+@', r'\1', address.strip())


def _git(path, *args):
    result = subprocess.run(['git', '-C', str(path), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise ToolSourceError(f'git {" ".join(args)} failed in {path}: {result.stderr.strip()}')
    return result.stdout


def _on_remote_branch(path, commit, remote, branch):
    ref = f'refs/remotes/{remote}/{branch}'
    if subprocess.run(['git', '-C', str(path), 'rev-parse', '--verify', '--quiet', ref], capture_output=True).returncode != 0:
        return False
    return subprocess.run(['git', '-C', str(path), 'merge-base', '--is-ancestor', commit, ref], capture_output=True).returncode == 0


def author_tools(config, group=None):
    return [g for g in config['generators'] if g.get('impl') == 'author-tool' and (group is None or g['name'] == group)]


def check(generator):
    """The checkout's source, or ToolSourceError naming what differs from the configuration."""
    name, path = generator['name'], generator.get('tool_path')
    prefix = f'generators[{name}]: '
    missing = [key for key in ('tool_repo', 'tool_commit') if not generator.get(key)]
    if missing:
        raise ToolSourceError(prefix+' and '.join(missing)+' must be set for an author-tool generator: '
                              'the repository address and the commit of the tool checkout at tool_path')
    if path is None or not Path(path).is_dir():
        raise ToolSourceError(prefix+f'tool_path is not a directory: {path}')
    remotes = {remote: without_credentials(_git(path, 'remote', 'get-url', remote).strip())
               for remote in _git(path, 'remote').splitlines() if remote}
    repo = without_credentials(generator['tool_repo'])
    wanted = normalize(repo)
    matching = [remote for remote, url in remotes.items() if normalize(url) == wanted]
    if not matching:
        listed = ', '.join(f'{r} {u}' for r, u in remotes.items()) or 'none'
        raise ToolSourceError(prefix+f'no remote of the checkout at {path} is tool_repo {repo} '
                              f'(remotes: {listed}). Use a checkout of the configured repository.')
    head = _git(path, 'rev-parse', 'HEAD').strip()
    if not head.startswith(generator['tool_commit'].lower()):
        current = _git(path, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
        raise ToolSourceError(prefix+f'the checkout at {path} is at {head} ({current}), not tool_commit '
                              f'{generator["tool_commit"]}. Check out that commit, or set tool_commit to the commit you mean to use.')
    branch = generator.get('tool_branch')
    if branch:
        on_branch = [remote for remote in matching if _on_remote_branch(path, head, remote, branch)]
        if not on_branch:
            raise ToolSourceError(prefix+f'commit {head} is not on branch {branch} of {repo} '
                                  f'as the checkout at {path} last fetched it. Push the commit to that branch, '
                                  f'then run git fetch {matching[0]} in the checkout.')
        matching = on_branch
    changed = _git(path, 'status', '--porcelain', '--untracked-files=no').splitlines()
    if changed:
        shown = ', '.join(line[3:] for line in changed[:5]) + (f' and {len(changed)-5} more' if len(changed) > 5 else '')
        raise ToolSourceError(prefix+f'the checkout at {path} has uncommitted changes to tracked files ({shown}). '
                              'Commit them to the tool repository and set tool_commit, or discard them.')
    return dict(method=generator['method'], tool_repo=repo, tool_commit=head,
                tool_branch=branch, remote=matching[0], remote_url=remotes[matching[0]], tool_path=str(path), checked=now())


def verify(exp, config, group=None):
    """Check each author-tool group (or one group) and record what was checked."""
    tools = author_tools(config, group)
    if not tools:
        return {}
    checked = {g['name']: check(g) for g in tools}
    record = read_json(Path(exp)/RECORD, {})
    record.update(checked)
    write_json(Path(exp)/RECORD, record)
    return checked
