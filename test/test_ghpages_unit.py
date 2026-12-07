import shlex
import subprocess
from unittest import mock

import pytest
from rocker.core import DockerImageGenerator

from ghrocker.ghpages_extension import (
    DEFAULT_PREBUILT_IMAGE,
    DEVELOP_BASE_IMAGE,
    FALLBACK_REPO_NWO,
    GHPages,
    get_git_head_revision,
    get_nwo_from_config,
    get_nwo_from_git,
    parse_github_nwo_from_url,
    resolve_repo_nwo,
)
from ghrocker.ghrocker import build_jekyll_command, main


class TestBaseDockerfileAndSnippet:
    def test_base_image_constants(self):
        assert DEFAULT_PREBUILT_IMAGE == 'ghcr.io/tfoote/ghrocker/ghrocker:latest'
        assert DEVELOP_BASE_IMAGE == 'ruby:3.3-slim-bookworm'

    def test_develop_snippet_uses_locked_isolated_github_pages_bundle(self):
        snippet = GHPages().get_snippet({'develop': True})

        assert 'gem install jekyll' not in snippet
        assert 'gem "jekyll"' not in snippet
        assert "gem 'jekyll'" not in snippet

        assert 'gem "github-pages"' in snippet
        assert '>= 232' in snippet
        assert 'gem "jekyll-include-cache"' in snippet
        assert 'gem "jekyll-octicons"' in snippet
        assert 'gem "webrick"' in snippet
        assert 'gem "faraday-retry"' in snippet

        assert 'BUNDLE_GEMFILE=/opt/ghrocker/Gemfile bundle install' in snippet
        assert 'chmod -R a+rX /opt/ghrocker' in snippet
        assert 'ENV BUNDLE_GEMFILE=/opt/ghrocker/Gemfile' in snippet
        assert 'ENV BUNDLE_FROZEN=true' in snippet
        assert 'ENV RUBYOPT=-r/opt/ghrocker/resolv_offline_fix' in snippet

    def test_prebuilt_mode_snippet_is_empty(self):
        assert GHPages().get_snippet({'develop': False}) == ''


class TestRepoNwoResolution:
    @pytest.mark.parametrize(
        'url,expected',
        [
            ('https://github.com/tfoote/ghrocker.git', 'tfoote/ghrocker'),
            ('https://github.com/tfoote/ghrocker', 'tfoote/ghrocker'),
            ('https://github.com/tfoote/ghrocker/', 'tfoote/ghrocker'),
            ('https://github.com/tfoote/tfoote.github.io.git', 'tfoote/tfoote.github.io'),
            ('https://github.com/tfoote/tfoote.github.io', 'tfoote/tfoote.github.io'),
            ('https://x-access-token:secret@github.com/osrf/rocker.git', 'osrf/rocker'),
            ('http://github.com/osrf/rocker.git', 'osrf/rocker'),
            ('git@github.com:tfoote/ghrocker.git', 'tfoote/ghrocker'),
            ('git@github.com:tfoote/tfoote.github.io', 'tfoote/tfoote.github.io'),
            ('ssh://git@github.com/tfoote/ghrocker.git', 'tfoote/ghrocker'),
            ('ssh://git@github.com:22/tfoote/ghrocker.git', 'tfoote/ghrocker'),
            ('git://github.com/tfoote/ghrocker.git', 'tfoote/ghrocker'),
            ('/tmp/local/bare_repo.git', None),
            ('https://gitlab.com/example/project.git', None),
            ('', None),
            (None, None),
        ],
    )
    def test_parse_github_nwo_from_url(self, url, expected):
        assert parse_github_nwo_from_url(url) == expected

    def test_git_worktree_host_resolution(self, tmp_path):
        main_repo = tmp_path / 'main_repo'
        main_repo.mkdir()
        subprocess.run(['git', 'init', str(main_repo)], check=True, capture_output=True)
        subprocess.run(
            ['git', '-C', str(main_repo), 'config', 'user.email', 'test@example.com'],
            check=True,
        )
        subprocess.run(
            ['git', '-C', str(main_repo), 'config', 'user.name', 'Test User'],
            check=True,
        )
        subprocess.run(
            [
                'git',
                '-C',
                str(main_repo),
                'remote',
                'add',
                'origin',
                'git@github.com:example-org/worktree-repo.git',
            ],
            check=True,
        )
        (main_repo / 'README.md').write_text('# Hello\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(main_repo), 'add', 'README.md'], check=True)
        subprocess.run(
            ['git', '-C', str(main_repo), 'commit', '-m', 'init'],
            check=True,
            capture_output=True,
        )

        worktree_dir = tmp_path / 'linked_worktree'
        subprocess.run(
            [
                'git',
                '-C',
                str(main_repo),
                'worktree',
                'add',
                str(worktree_dir),
                '-b',
                'wt-branch',
            ],
            check=True,
            capture_output=True,
        )

        assert (worktree_dir / '.git').is_file()
        assert get_nwo_from_git(str(worktree_dir)) == 'example-org/worktree-repo'
        assert resolve_repo_nwo(str(worktree_dir)) == 'example-org/worktree-repo'
        sha = get_git_head_revision(str(worktree_dir))
        assert sha is not None and len(sha) == 40

    def test_fallback_to_config_yml_repository(self, tmp_path):
        (tmp_path / '_config.yml').write_text(
            'title: Test\nrepository: config-owner/config-repo\n',
            encoding='utf-8',
        )
        assert get_nwo_from_config(str(tmp_path)) == 'config-owner/config-repo'
        assert resolve_repo_nwo(str(tmp_path)) == 'config-owner/config-repo'

    def test_config_override_order(self, tmp_path):
        (tmp_path / '_config.yml').write_text(
            'repository: first/repo\n',
            encoding='utf-8',
        )
        (tmp_path / '_extra.yml').write_text(
            'repository: override/repo\n',
            encoding='utf-8',
        )
        assert (
            resolve_repo_nwo(
                str(tmp_path),
                config_files=[['_config.yml,_extra.yml']],
            )
            == 'override/repo'
        )

    def test_fallback_to_default_preview_nwo(self, tmp_path):
        assert resolve_repo_nwo(str(tmp_path)) == FALLBACK_REPO_NWO


class TestDockerEnvAndTokenHandling:
    def test_default_unauthenticated_sets_development_and_nwo(self, tmp_path):
        (tmp_path / '_config.yml').write_text(
            'repository: acme/docs-site\n',
            encoding='utf-8',
        )
        ext = GHPages()
        cli_args = {'directory': str(tmp_path), 'env': []}
        docker_args = shlex.split(ext.get_docker_args(cli_args, host_env={}))

        assert '-w' in docker_args
        assert '/tmp/jekyll' in docker_args
        assert 'PAGES_REPO_NWO=acme/docs-site' in docker_args
        assert 'JEKYLL_ENV=development' in docker_args
        assert not any('JEKYLL_GITHUB_TOKEN' in a for a in docker_args)

    def test_never_passes_empty_jekyll_github_token(self, tmp_path):
        ext = GHPages()
        cli_args = {
            'directory': str(tmp_path),
            'env': [['JEKYLL_GITHUB_TOKEN='], ['JEKYLL_GITHUB_TOKEN', 'FOO=bar']],
        }
        host_env = {'JEKYLL_GITHUB_TOKEN': '', 'GITHUB_TOKEN': '   '}
        docker_args = shlex.split(ext.get_docker_args(cli_args, host_env=host_env))

        assert cli_args['env'] == [['FOO=bar']]
        assert not any('JEKYLL_GITHUB_TOKEN' in a for a in docker_args)
        assert 'JEKYLL_ENV=development' in docker_args

    def test_respects_user_supplied_pages_repo_nwo(self, tmp_path):
        (tmp_path / '_config.yml').write_text(
            'repository: acme/docs-site\n',
            encoding='utf-8',
        )
        ext = GHPages()
        cli_args = {
            'directory': str(tmp_path),
            'env': [['PAGES_REPO_NWO=custom/repo']],
        }
        docker_args = shlex.split(ext.get_docker_args(cli_args, host_env={}))
        assert not any(a.startswith('PAGES_REPO_NWO=') for a in docker_args)

    def test_non_empty_github_token_enables_production_and_forwards_token(self, tmp_path):
        ext = GHPages()
        cli_args = {'directory': str(tmp_path), 'env': []}
        host_env = {'GITHUB_TOKEN': 'ghs_valid_token_123'}
        docker_args = shlex.split(ext.get_docker_args(cli_args, host_env=host_env))

        assert 'JEKYLL_GITHUB_TOKEN=ghs_valid_token_123' in docker_args
        assert 'JEKYLL_ENV=production' in docker_args


class TestJekyllCommandConstruction:
    def test_build_only_with_config_uses_github_pages_bootstrapped_jekyll(self):
        cmd = build_jekyll_command(
            {'build_only': True, 'config': [['_config.yml', '_extra.yml']]}
        )
        assert (
            cmd
            == 'bundle exec ruby -rgithub-pages -S jekyll build --safe --verbose --trace '
            '--config=_config.yml,_extra.yml'
        )

    def test_use_repo_gemfile_unsets_bundle_env(self):
        build_cmd = build_jekyll_command({'build_only': True, 'use_repo_gemfile': True})
        assert (
            build_cmd
            == 'env -u BUNDLE_GEMFILE -u BUNDLE_FROZEN bundle exec jekyll build --verbose --trace'
        )

        serve_cmd = build_jekyll_command({'build_only': False, 'use_repo_gemfile': True})
        assert (
            serve_cmd
            == 'env -u BUNDLE_GEMFILE -u BUNDLE_FROZEN bundle exec jekyll serve -w'
        )

        serve_only_cmd = build_jekyll_command({'serve_only': True, 'use_repo_gemfile': True})
        assert (
            serve_only_cmd
            == 'env -u BUNDLE_GEMFILE -u BUNDLE_FROZEN bundle exec jekyll serve --skip-initial-build --no-watch'
        )

        debug_cmd = build_jekyll_command({'debug_inside': True, 'use_repo_gemfile': True})
        assert debug_cmd == 'env -u BUNDLE_GEMFILE -u BUNDLE_FROZEN bash'

    def test_cli_main_dry_run_preserves_explicit_network_in_build_mode(self, tmp_path):
        with mock.patch.object(DockerImageGenerator, 'build', autospec=True) as mock_build:

            def _mark_built(self_dig, **kwargs):
                self_dig.image_id = 'deadbeef1234'
                self_dig.built = True
                return 0

            mock_build.side_effect = _mark_built
            rc = main(
                [
                    '--mode',
                    'dry-run',
                    '--build',
                    '--network',
                    'none',
                    str(tmp_path),
                ]
            )
            assert rc == 0
