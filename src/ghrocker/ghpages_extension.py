# Copyright 2019 Open Source Robotics Foundation

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import pkgutil
import re
import shlex
import subprocess

import yaml

from rocker.extensions import RockerExtension
from rocker.em import empy_expand

DEVELOP_BASE_IMAGE = 'ruby:3.3-slim-bookworm'
DEFAULT_PREBUILT_IMAGE = 'ghcr.io/tfoote/ghrocker/ghrocker:latest'
FALLBACK_REPO_NWO = 'local/ghrocker-preview'

_GITHUB_URL_PATTERNS = (
    re.compile(
        r'^(?:https?|ssh|git)://(?:[^@/\s]+@)?github\.com(?::\d+)?/([^/:\s]+)/([^/:\s]+)$'
    ),
    re.compile(
        r'^(?:[^@/\s]+@)?github\.com:([^/:\s]+)/([^/:\s]+)$'
    ),
)


def parse_github_nwo_from_url(url):
    """Extract 'owner/repo' from an HTTPS, SSH, or git:// GitHub remote URL."""
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip().rstrip('/')
    if cleaned.endswith('.git'):
        cleaned = cleaned[:-4]
    for pattern in _GITHUB_URL_PATTERNS:
        match = pattern.match(cleaned)
        if match:
            owner, repo = match.group(1), match.group(2)
            if owner and repo:
                return f'{owner}/{repo}'
    return None


def get_nwo_from_git(target_dir):
    """Run git on the host to resolve origin's owner/repo (supports git worktrees)."""
    if not target_dir or not os.path.isdir(target_dir):
        return None
    try:
        proc = subprocess.run(
            ['git', '-C', target_dir, 'config', '--get', 'remote.origin.url'],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_github_nwo_from_url(proc.stdout)


def get_git_head_revision(target_dir):
    """Run git on the host to resolve HEAD SHA (supports git worktrees)."""
    if not target_dir or not os.path.isdir(target_dir):
        return None
    try:
        proc = subprocess.run(
            ['git', '-C', target_dir, 'rev-parse', 'HEAD'],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    if re.fullmatch(r'[0-9a-fA-F]{40}', sha):
        return sha
    return None


def _iter_config_paths(target_dir, config_files=None):
    if config_files:
        flattened = []
        for entry in config_files:
            items = entry if isinstance(entry, (list, tuple)) else [entry]
            for item in items:
                for part in str(item).split(','):
                    part = part.strip()
                    if part:
                        flattened.append(part)
        for cfg in reversed(flattened):
            yield cfg if os.path.isabs(cfg) else os.path.join(target_dir, cfg)
    else:
        yield os.path.join(target_dir, '_config.yml')
        yield os.path.join(target_dir, '_config.yaml')


def get_nwo_from_config(target_dir, config_files=None):
    """Read 'repository' ('owner/repo') from Jekyll _config.yml if present."""
    if not target_dir:
        return None
    for config_path in _iter_config_paths(target_dir, config_files=config_files):
        if not os.path.isfile(config_path):
            continue
        try:
            with open(config_path, 'r', encoding='utf-8') as fh:
                data = yaml.safe_load(fh)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            repo = data.get('repository')
            if isinstance(repo, str) and '/' in repo:
                parts = [p.strip() for p in repo.strip().split('/', 1)]
                if len(parts) == 2 and parts[0] and parts[1] and '/' not in parts[1]:
                    return f'{parts[0]}/{parts[1]}'
    return None


def resolve_repo_nwo(target_dir, config_files=None):
    """Determine PAGES_REPO_NWO on the host: git remote -> _config.yml -> fallback."""
    return (
        get_nwo_from_git(target_dir)
        or get_nwo_from_config(target_dir, config_files=config_files)
        or FALLBACK_REPO_NWO
    )


def _parse_env_entry(entry, host_env):
    if '=' in entry:
        key, val = entry.split('=', 1)
        return key, val
    return entry, host_env.get(entry)


def _read_env_files(env_file_args, host_env):
    parsed = {}
    if not env_file_args:
        return parsed
    for sublist in env_file_args:
        files = sublist if isinstance(sublist, (list, tuple)) else [sublist]
        for env_file in files:
            if not os.path.isfile(env_file):
                continue
            try:
                with open(env_file, 'r', encoding='utf-8') as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if not line or line.startswith('#'):
                            continue
                        key, val = _parse_env_entry(line, host_env)
                        parsed[key] = val
            except OSError:
                continue
    return parsed


def sanitize_cli_env(cli_args, host_env=None):
    """Remove empty JEKYLL_GITHUB_TOKEN entries from cli_args['env'] and return resolved user env."""
    env_source = os.environ if host_env is None else host_env
    resolved = _read_env_files(cli_args.get('env_file'), env_source)

    raw_env = cli_args.get('env')
    if raw_env:
        cleaned_groups = []
        for group in raw_env:
            items = group if isinstance(group, list) else [group]
            cleaned_items = []
            for item in items:
                key, val = _parse_env_entry(item, env_source)
                if key == 'JEKYLL_GITHUB_TOKEN' and not (val and val.strip()):
                    continue
                resolved[key] = val
                cleaned_items.append(item)
            if cleaned_items:
                cleaned_groups.append(cleaned_items)
        cli_args['env'] = cleaned_groups

    return resolved


class GHPages(RockerExtension):

    @staticmethod
    def get_name():
        return 'ghpages'

    def precondition_environment(self, cli_args):
        sanitize_cli_env(cli_args)

    def validate_environment(self, cli_args, parser=None):
        pass

    def get_preamble(self, cli_args):
        return ''

    def get_snippet(self, cliargs):
        if not cliargs.get('develop', True):
            return ''
        snippet = pkgutil.get_data(
            'ghrocker', 'templates/%s_snippet.Dockerfile.em' % self.get_name()
        ).decode('utf-8')
        return empy_expand(snippet, {})

    def get_docker_args(self, cli_args, host_env=None):
        env_source = os.environ if host_env is None else host_env
        user_env = sanitize_cli_env(cli_args, host_env=env_source)

        directory = cli_args['directory']
        args = ' -w /tmp/jekyll'
        args += ' -v ' + shlex.quote(f'{directory}:/tmp/jekyll')

        user_nwo = user_env.get('PAGES_REPO_NWO')
        if not (user_nwo and user_nwo.strip()):
            nwo = resolve_repo_nwo(directory, config_files=cli_args.get('config'))
            args += ' -e ' + shlex.quote(f'PAGES_REPO_NWO={nwo}')

        user_rev = user_env.get('JEKYLL_BUILD_REVISION')
        if not (user_rev and user_rev.strip()):
            head_sha = get_git_head_revision(directory)
            if head_sha:
                args += ' -e ' + shlex.quote(f'JEKYLL_BUILD_REVISION={head_sha}')

        # Determine whether a non-empty GitHub token is configured via --env or host env.
        cli_jekyll_token = (user_env.get('JEKYLL_GITHUB_TOKEN') or '').strip()
        cli_github_token = (user_env.get('GITHUB_TOKEN') or '').strip()
        host_jekyll_token = (env_source.get('JEKYLL_GITHUB_TOKEN') or '').strip()
        host_github_token = (env_source.get('GITHUB_TOKEN') or '').strip()

        effective_token = (
            cli_jekyll_token
            or cli_github_token
            or host_jekyll_token
            or host_github_token
        )

        if effective_token:
            if not cli_jekyll_token:
                if host_jekyll_token and effective_token == host_jekyll_token:
                    args += ' -e JEKYLL_GITHUB_TOKEN'
                else:
                    args += ' -e ' + shlex.quote(f'JEKYLL_GITHUB_TOKEN={effective_token}')
            if 'JEKYLL_ENV' not in user_env:
                args += ' -e JEKYLL_ENV=production'
        else:
            if 'JEKYLL_ENV' not in user_env:
                args += ' -e JEKYLL_ENV=development'

        return args

    @staticmethod
    def register_arguments(parser, defaults={}):
        parser.add_argument(
            '--ghpages',
            action='store_true',
            default=defaults.get('ghpages', False),
            help='Setup environment for ghpages render with jekyll',
        )
        parser.add_argument(
            '--use-repo-gemfile',
            action='store_true',
            default=defaults.get('use_repo_gemfile', False),
            help="Unset BUNDLE_GEMFILE and BUNDLE_FROZEN to use the repository's Gemfile",
        )
