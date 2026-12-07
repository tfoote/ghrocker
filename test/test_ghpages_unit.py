import shlex
import subprocess
from unittest import mock
import urllib.error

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
from ghrocker.upstream_sync import (
    check_spec_matches_base_dockerfile,
    check_upstream_against_spec,
    fetch_upstream_files,
    load_base_dockerfile,
    load_sync_spec,
)


SAMPLE_UPSTREAM_DOCKERFILE = """\
ARG RUBY_VERSION=3.3
FROM ruby:$RUBY_VERSION-slim

RUN apt-get update && apt-get install -y build-essential git locales nodejs
COPY Gemfile Gemfile
RUN bundle install
ENTRYPOINT ["/entrypoint.sh"]
"""

SAMPLE_UPSTREAM_GEMFILE = """\
source "https://rubygems.org"
gem "github-pages", "= 232"
gem "jekyll-include-cache", "= 0.2.1"
gem "jekyll-octicons", "~> 14.2"
"""

SAMPLE_PAGES_GEM_DEPENDENCIES_RB = """\
module GitHubPages
  class Dependencies
    VERSIONS = {
      "jekyll" => "3.10.0",
      "jekyll-sass-converter" => "1.5.2",
      "kramdown" => "2.4.0",
      "liquid" => "4.0.4",
      "rouge" => "3.30.0",
      "jekyll-include-cache" => "0.2.1",
    }.freeze
  end
end
"""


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


class TestUpstreamSync:
    def test_generated_base_dockerfile_matches_upstream_sync_spec(self):
        spec = load_sync_spec()
        base_df = load_base_dockerfile()
        assert check_spec_matches_base_dockerfile(spec, base_df) == []

    def test_matching_upstream_files_pass_major_and_strict_checks(self):
        spec = load_sync_spec()
        assert (
            check_upstream_against_spec(
                spec,
                SAMPLE_UPSTREAM_DOCKERFILE,
                SAMPLE_UPSTREAM_GEMFILE,
                SAMPLE_PAGES_GEM_DEPENDENCIES_RB,
                strict=True,
            )
            == []
        )

    def test_detects_major_and_minor_version_drift_from_upstream(self):
        spec = load_sync_spec()
        drifted_df = SAMPLE_UPSTREAM_DOCKERFILE.replace('RUBY_VERSION=3.3', 'RUBY_VERSION=3.4')
        drifted_gf = SAMPLE_UPSTREAM_GEMFILE.replace('"= 232"', '"= 240"')
        drifted_deps = (
            SAMPLE_PAGES_GEM_DEPENDENCIES_RB.replace('"3.10.0"', '"4.4.1"')
            .replace('"4.0.4"', '"5.1.0"')
            .replace('"1.5.2"', '"3.0.0"')
        )

        errors = check_upstream_against_spec(
            spec,
            drifted_df,
            drifted_gf,
            drifted_deps,
            strict=True,
        )
        joined = '\n'.join(errors)
        assert 'Ruby major.minor' in joined
        assert 'jekyll major.minor' in joined
        assert 'liquid major.minor' in joined
        assert 'jekyll-sass-converter major' in joined
        assert 'github-pages is 240' in joined

    def test_live_upstream_major_versions_match_spec_when_online(self):
        """Confirm major/minor versions match live actions/jekyll-build-pages when reachable."""
        spec = load_sync_spec()
        try:
            up_df, up_gf, up_deps = fetch_upstream_files(spec=spec, timeout=5.0)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            pytest.skip(f'Network unavailable for live upstream sync check: {exc}')

        errors = check_upstream_against_spec(
            spec,
            up_df,
            up_gf,
            up_deps,
            strict=False,
        )
        assert errors == [], (
            'Major/minor version drift detected against upstream actions/jekyll-build-pages '
            '(see UPSTREAM_SYNC.md):\n' + '\n'.join(errors)
        )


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
