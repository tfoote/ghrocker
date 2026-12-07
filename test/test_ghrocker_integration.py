import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

import pytest
from rocker.core import DependencyMissing, get_docker_client

from ghrocker.ghpages_extension import DEFAULT_PREBUILT_IMAGE, DEVELOP_BASE_IMAGE
from ghrocker.ghrocker import generate_dockerfile
from ghrocker.upstream_sync import (
    check_resolved_gems_against_spec,
    load_sync_spec,
    parse_gemfile_lock_specs,
)


def _docker_available():
    try:
        get_docker_client()
        return True
    except DependencyMissing:
        return False


pytestmark = pytest.mark.skipif(
    not _docker_available(),
    reason='Docker daemon is not accessible in this environment',
)


@pytest.fixture(scope='module', autouse=True)
def _ensure_local_prebuilt_image():
    """Build Dockerfile.ghrocker (via generate_dockerfile) locally as DEFAULT_PREBUILT_IMAGE."""
    orig_cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as td:
        try:
            os.chdir(td)
            assert generate_dockerfile([]) == 0
            res = subprocess.run(
                ['docker', 'build', '-f', 'Dockerfile.ghrocker', '-t', DEFAULT_PREBUILT_IMAGE, td],
                capture_output=True,
                text=True,
                check=False,
            )
        finally:
            os.chdir(orig_cwd)
        assert res.returncode == 0, f'Failed to build Dockerfile.ghrocker:\n{res.stdout}\n{res.stderr}'


def _run_ghrocker(args, extra_env=None):
    env = os.environ.copy()
    env.pop('JEKYLL_GITHUB_TOKEN', None)
    env.pop('GITHUB_TOKEN', None)
    env.pop('PAGES_REPO_NWO', None)
    env.pop('JEKYLL_ENV', None)
    if extra_env:
        env.update(extra_env)

    return subprocess.run(
        [
            sys.executable,
            '-c',
            'import sys; from ghrocker.ghrocker import main; sys.exit(main())',
            *args,
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _free_local_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def test_built_image_component_versions_match_upstream_spec():
    """Confirm built base image's Ruby and resolved Gemfile.lock versions match upstream spec."""
    spec = load_sync_spec()
    ruby_res = subprocess.run(
        ['docker', 'run', '--rm', '--network', 'none', DEFAULT_PREBUILT_IMAGE, 'ruby', '-e', 'puts RUBY_VERSION'],
        capture_output=True,
        text=True,
        check=True,
    )
    lock_res = subprocess.run(
        ['docker', 'run', '--rm', '--network', 'none', DEFAULT_PREBUILT_IMAGE, 'cat', '/opt/ghrocker/Gemfile.lock'],
        capture_output=True,
        text=True,
        check=True,
    )

    ruby_ver = ruby_res.stdout.strip()
    gem_versions = parse_gemfile_lock_specs(lock_res.stdout)
    errors = check_resolved_gems_against_spec(
        spec,
        ruby_version=ruby_ver,
        gem_versions=gem_versions,
        label=DEFAULT_PREBUILT_IMAGE,
        strict=False,
    )
    assert errors == [], '\n'.join(errors)


def test_exact_version_enforcement_ignores_repo_gemfile(tmp_path):
    """Test 1: Logs github-pages and Jekyll 3.10.x even when repo Gemfile lacks github-pages."""
    site_dir = tmp_path / 'version_site'
    site_dir.mkdir()

    # Repo Gemfile intentionally omits github-pages and leaves jekyll unpinned
    (site_dir / 'Gemfile').write_text(
        'source "https://rubygems.org"\n'
        'gem "jekyll-seo-tag"\n',
        encoding='utf-8',
    )
    (site_dir / '_config.yml').write_text(
        'title: Version Enforcement Site\n'
        'plugins:\n'
        '  - jekyll-seo-tag\n',
        encoding='utf-8',
    )
    (site_dir / 'index.md').write_text(
        '---\n'
        'title: Home\n'
        '---\n'
        'RenderedJekyll={{ jekyll.version }}\n'
        '{% seo %}\n',
        encoding='utf-8',
    )

    res = _run_ghrocker(['--build-only', str(site_dir)])
    combined = (res.stdout or '') + '\n' + (res.stderr or '')
    assert res.returncode == 0, f'ghrocker build failed:\n{combined}'

    assert f'FROM {DEFAULT_PREBUILT_IMAGE}' in combined, combined
    assert 'github-pages' in combined.lower(), combined
    assert re.search(r'\bjekyll\s+v?3\.10\.', combined, re.IGNORECASE), combined
    assert not re.search(r'\bjekyll\s+v?4\.\d', combined, re.IGNORECASE), combined

    rendered = (site_dir / '_site' / 'index.html').read_text(encoding='utf-8')
    assert 'RenderedJekyll=3.10.' in rendered
    assert 'Jekyll v3.10.' in rendered


def test_jekyll4_syntax_rejected(tmp_path):
    """Test 2: Jekyll 4-only compound where_exp fails with Liquid::SyntaxError."""
    site_dir = tmp_path / 'jekyll4_syntax_site'
    site_dir.mkdir()

    (site_dir / '_config.yml').write_text('title: Jekyll 4 Syntax Check\n', encoding='utf-8')
    (site_dir / 'index.md').write_text(
        '---\n'
        'title: Invalid Liquid on Pages\n'
        '---\n'
        '{% assign x = site.pages | where_exp: "p", "p.title and p.url" %}\n'
        'Count={{ x | size }}\n',
        encoding='utf-8',
    )

    res = _run_ghrocker(['--build-only', str(site_dir)])
    combined = (res.stdout or '') + '\n' + (res.stderr or '')
    assert res.returncode != 0, f'Expected Jekyll 4 where_exp syntax to fail:\n{combined}'
    assert 'Liquid::SyntaxError' in combined, combined


def test_no_workspace_gemfile_lock_mutation(tmp_path):
    """Test 3: Building a clean repo with a Gemfile leaves zero untracked/modified files."""
    repo_dir = tmp_path / 'clean_repo'
    repo_dir.mkdir()

    subprocess.run(['git', 'init', str(repo_dir)], check=True, capture_output=True)
    subprocess.run(
        ['git', '-C', str(repo_dir), 'config', 'user.email', 'test@example.com'],
        check=True,
    )
    subprocess.run(
        ['git', '-C', str(repo_dir), 'config', 'user.name', 'Test User'],
        check=True,
    )

    (repo_dir / '.gitignore').write_text(
        '_site/\n.sass-cache/\n.jekyll-cache/\n.jekyll-metadata\n',
        encoding='utf-8',
    )
    (repo_dir / 'Gemfile').write_text(
        'source "https://rubygems.org"\n'
        'gem "jekyll"\n'
        'gem "jekyll-seo-tag"\n',
        encoding='utf-8',
    )
    (repo_dir / '_config.yml').write_text(
        'title: Clean Workspace Check\n'
        'plugins:\n'
        '  - jekyll-seo-tag\n',
        encoding='utf-8',
    )
    (repo_dir / 'index.md').write_text(
        '---\n'
        'title: Clean Home\n'
        '---\n'
        'Hello clean repo!\n',
        encoding='utf-8',
    )

    subprocess.run(['git', '-C', str(repo_dir), 'add', '.'], check=True)
    subprocess.run(
        ['git', '-C', str(repo_dir), 'commit', '-m', 'Initial clean state'],
        check=True,
        capture_output=True,
    )

    pre_status = subprocess.run(
        ['git', '-C', str(repo_dir), 'status', '--porcelain'],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert pre_status == ''

    res = _run_ghrocker(['--build-only', str(repo_dir)])
    combined = (res.stdout or '') + '\n' + (res.stderr or '')
    assert res.returncode == 0, f'ghrocker build failed:\n{combined}'

    assert not (repo_dir / 'Gemfile.lock').exists()
    assert not (repo_dir / '.bundle').exists()

    post_status = subprocess.run(
        ['git', '-C', str(repo_dir), 'status', '--porcelain'],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert post_status == '', f'Workspace had unexpected modifications:\n{post_status}'


def test_default_ghpages_plugins_and_git_worktree_offline(tmp_path):
    """Test 4: Frontmatter-less Markdown renders & git worktree builds offline without token."""
    parent_repo = tmp_path / 'parent_repo'
    parent_repo.mkdir()

    subprocess.run(['git', 'init', str(parent_repo)], check=True, capture_output=True)
    subprocess.run(
        ['git', '-C', str(parent_repo), 'config', 'user.email', 'test@example.com'],
        check=True,
    )
    subprocess.run(
        ['git', '-C', str(parent_repo), 'config', 'user.name', 'Test User'],
        check=True,
    )
    subprocess.run(
        [
            'git',
            '-C',
            str(parent_repo),
            'remote',
            'add',
            'origin',
            'https://github.com/octo-org/worktree-pages-site.git',
        ],
        check=True,
    )
    (parent_repo / 'README.md').write_text('# Parent Repo\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(parent_repo), 'add', 'README.md'], check=True)
    subprocess.run(
        ['git', '-C', str(parent_repo), 'commit', '-m', 'init'],
        check=True,
        capture_output=True,
    )

    worktree_dir = tmp_path / 'feature_worktree'
    subprocess.run(
        [
            'git',
            '-C',
            str(parent_repo),
            'worktree',
            'add',
            str(worktree_dir),
            '-b',
            'docs-worktree',
        ],
        check=True,
        capture_output=True,
    )
    assert (worktree_dir / '.git').is_file()

    # Root Markdown file intentionally has NO YAML frontmatter
    (worktree_dir / 'no-frontmatter.md').write_text(
        '# Optional Front Matter Title\n\n'
        'InferredRepo={{ site.github.repository_nwo }}\n'
        'InferredRev={{ site.github.build_revision }}\n',
        encoding='utf-8',
    )
    subprocess.run(['git', '-C', str(worktree_dir), 'add', 'no-frontmatter.md'], check=True)
    subprocess.run(
        ['git', '-C', str(worktree_dir), 'commit', '-m', 'add frontmatter-less doc'],
        check=True,
        capture_output=True,
    )
    expected_sha = subprocess.run(
        ['git', '-C', str(worktree_dir), 'rev-parse', 'HEAD'],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    res = _run_ghrocker(
        [
            '--build-only',
            '--network',
            'none',
            '--env',
            'JEKYLL_GITHUB_TOKEN=',
            '--',
            str(worktree_dir),
        ],
        extra_env={'JEKYLL_GITHUB_TOKEN': '', 'GITHUB_TOKEN': ''},
    )
    combined = (res.stdout or '') + '\n' + (res.stderr or '')
    assert res.returncode == 0, f'Offline worktree build failed:\n{combined}'

    rendered_file = worktree_dir / '_site' / 'no-frontmatter.html'
    assert rendered_file.is_file(), f'Expected {rendered_file} to be generated by jekyll-optional-front-matter'
    html = rendered_file.read_text(encoding='utf-8')
    assert 'Optional Front Matter Title' in html
    assert 'InferredRepo=octo-org/worktree-pages-site' in html
    assert f'InferredRev={expected_sha}' in html


def test_serve_mode_and_dynamic_unmapped_uid(tmp_path):
    """Verify serve mode matches GitHub Pages semantics and bundle works for unmapped UIDs."""
    serve_dir = tmp_path / 'serve_site'
    serve_dir.mkdir()

    port = _free_local_port()
    (serve_dir / '_config.yml').write_text(
        f'title: Serve Check\nport: {port}\n',
        encoding='utf-8',
    )
    (serve_dir / 'preview-doc.md').write_text(
        '# Live Serve Check\n\n'
        'ServeVersion={{ jekyll.version }}\n',
        encoding='utf-8',
    )

    container_name = f'ghrocker_test_{uuid.uuid4().hex[:10]}'
    env = os.environ.copy()
    env.pop('JEKYLL_GITHUB_TOKEN', None)
    env.pop('GITHUB_TOKEN', None)

    proc = subprocess.Popen(
        [
            sys.executable,
            '-c',
            'import sys; from ghrocker.ghrocker import main; sys.exit(main())',
            '--name',
            container_name,
            '--baseurl',
            '/subpreview',
            str(serve_dir),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    try:
        url = f'http://127.0.0.1:{port}/subpreview/preview-doc.html'
        body = None
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ''
                pytest.fail(f'ghrocker serve exited early ({proc.returncode}):\n{out}')
            try:
                with urllib.request.urlopen(url, timeout=1.0) as resp:
                    if resp.status == 200:
                        body = resp.read().decode('utf-8')
                        break
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                time.sleep(0.3)

        assert body is not None, f'Timed out waiting for jekyll serve at {url}'
        assert 'Live Serve Check' in body
        assert 'ServeVersion=3.10.' in body
        assert not (serve_dir / '_site').exists()
    finally:
        subprocess.run(
            ['docker', 'rm', '-f', container_name],
            capture_output=True,
            check=False,
        )
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    # Also verify arbitrary unmapped --user UID can read /opt/ghrocker/bundle & Gemfile
    uid_site = tmp_path / 'uid_site'
    uid_site.mkdir(mode=0o777)
    os.chmod(uid_site, 0o777)
    idx = uid_site / 'index.md'
    idx.write_text('# Unmapped UID Page\n', encoding='utf-8')
    os.chmod(idx, 0o644)

    uid_run = subprocess.run(
        [
            'docker',
            'run',
            '--rm',
            '--user',
            '54321:54321',
            '--network',
            'none',
            '-w',
            '/tmp/jekyll',
            '-v',
            f'{uid_site}:/tmp/jekyll',
            '-e',
            'PAGES_REPO_NWO=local/uid-check',
            '-e',
            'JEKYLL_ENV=development',
            DEFAULT_PREBUILT_IMAGE,
            'bundle',
            'exec',
            'github-pages',
            'build',
            '--verbose',
            '--trace',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    uid_out = (uid_run.stdout or '') + '\n' + (uid_run.stderr or '')
    assert uid_run.returncode == 0, f'Unmapped UID build failed:\n{uid_out}'
    assert (uid_site / '_site' / 'index.html').is_file()


def test_develop_flag_builds_locally_from_slim(tmp_path):
    """Verify --develop builds directly from ruby:3.3-slim-bookworm."""
    site_dir = tmp_path / 'develop_site'
    site_dir.mkdir()
    (site_dir / 'index.md').write_text('# Develop Mode Build\n\nDevJekyll={{ jekyll.version }}\n', encoding='utf-8')

    res = _run_ghrocker(['--develop', '--build-only', '--network', 'none', str(site_dir)])
    combined = (res.stdout or '') + '\n' + (res.stderr or '')
    assert res.returncode == 0, f'--develop build failed:\n{combined}'
    assert f'FROM {DEVELOP_BASE_IMAGE}' in combined, combined
    html = (site_dir / '_site' / 'index.html').read_text(encoding='utf-8')
    assert 'DevJekyll=3.10.' in html


def test_repo_bundled_test_site_builds_cleanly():
    """Verify the repository's own test/test_site builds cleanly without creating Gemfile.lock."""
    repo_root = Path(__file__).resolve().parent.parent
    test_site = repo_root / 'test' / 'test_site'
    lockfile = test_site / 'Gemfile.lock'
    assert not lockfile.exists()

    try:
        res = _run_ghrocker(['--build', '--', str(test_site)])
        combined = (res.stdout or '') + '\n' + (res.stderr or '')
        assert res.returncode == 0, f'test/test_site build failed:\n{combined}'
        assert (test_site / '_site' / 'index.html').is_file()
        assert not lockfile.exists()
    finally:
        for generated in ('_site', '.sass-cache', '.jekyll-cache', '.jekyll-metadata'):
            target = test_site / generated
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
