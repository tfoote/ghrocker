# Keeping `ghrocker` Synchronized With Upstream `actions/jekyll-build-pages`

`ghrocker` mirrors the Ruby, Jekyll, Liquid, and plugin runtime of GitHub's official Pages builder ([`actions/jekyll-build-pages`](https://github.com/actions/jekyll-build-pages) and [`github/pages-gem`](https://github.com/github/pages-gem)) while supporting both multi-arch (`linux/amd64` + `linux/arm64`) execution and interactive `jekyll serve` previews.

## 1. Synchronization Specification

The tracked upstream baseline is declared in [`src/ghrocker/templates/upstream_sync_spec.yaml`](src/ghrocker/templates/upstream_sync_spec.yaml) and implemented by `DEVELOP_BASE_IMAGE` in [`src/ghrocker/ghpages_extension.py`](src/ghrocker/ghpages_extension.py) together with [`src/ghrocker/templates/ghpages_snippet.Dockerfile.em`](src/ghrocker/templates/ghpages_snippet.Dockerfile.em) (which `generate_ghrocker_dockerfile` renders into `Dockerfile.ghrocker` for `ghcr.io/tfoote/ghrocker/ghrocker:latest`).

### Components That Must Match Upstream

| Component | Upstream Source (`actions/jekyll-build-pages` & `github/pages-gem`) | `ghrocker` Target (`DEVELOP_BASE_IMAGE` + `ghpages_snippet.Dockerfile.em`) | Required Parity |
| :--- | :--- | :--- | :--- |
| Ruby runtime | `ARG RUBY_VERSION` / `FROM ruby:<ver>-slim` in `Dockerfile` | `DEVELOP_BASE_IMAGE = 'ruby:<ver>-slim-<suite>'` | Exact `major.minor` (e.g. `3.3`) |
| OS locale & JS runtime | `locales` (`en_US.UTF-8`), `nodejs`, `git`, `build-essential` | Same packages and `LANG=en_US.UTF-8` | Same locale & Node availability |
| `github-pages` gem | `gem "github-pages", "= <N>"` in `Gemfile` | `gem "github-pages", ">= <N>", group: :jekyll_plugins` | `>= <N>` (tracks upstream `<N>`) |
| `jekyll` & `liquid` | `VERSIONS` in `github/pages-gem` `lib/github-pages/dependencies.rb` | Resolved in `/opt/ghrocker/Gemfile.lock` | Exact `major.minor` (`3.10`, `4.0`) |
| `kramdown`, `rouge`, `jekyll-sass-converter` | `VERSIONS` in `github/pages-gem` `lib/github-pages/dependencies.rb` | Resolved in `/opt/ghrocker/Gemfile.lock` | Exact `major` (`2`, `3`, `1`) |
| Extra upstream gems | `jekyll-include-cache`, `jekyll-octicons` in `Gemfile` | Included in `/opt/ghrocker/Gemfile` | Same `major.minor` / `major` |

### Intentional `ghrocker` Invariants (Do Not Remove During Sync)

Unlike `actions/jekyll-build-pages` (which only runs one-shot `github-pages build` on `amd64` runners via `/entrypoint.sh`), `ghrocker` intentionally preserves:

1. **No standalone `jekyll` gem**: Never add `gem install jekyll` or top-level `gem "jekyll"` — all Jekyll/Liquid versions must come solely through `github-pages`.
2. **Isolated, frozen container bundle**: `/opt/ghrocker/Gemfile` and `/opt/ghrocker/bundle` with `ENV BUNDLE_GEMFILE=/opt/ghrocker/Gemfile`, `ENV BUNDLE_FROZEN=true`, and `chmod -R a+rX /opt/ghrocker` so mounted repositories never get `Gemfile.lock` pollution and arbitrary `--user` UIDs can execute Bundler.
3. **`webrick` and `faraday-retry`**: Required on Ruby 3.0+ for `jekyll serve` and clean Faraday v2 middleware loading.
4. **Offline DNS shim (`/opt/ghrocker/resolv_offline_fix.rb`)**: Loaded via `ENV RUBYOPT=-r/opt/ghrocker/resolv_offline_fix` so Ruby 3.3's `Resolv::DNS` raises `Resolv::ResolvError` instead of `Errno::ENETUNREACH` when building offline (`--network none`).
5. **No `/entrypoint.sh` and no baked-in user**: Omit upstream's GitHub-Actions-only `ENTRYPOINT ["/entrypoint.sh"]` and keep the prebuilt base image user-agnostic (`generate_ghrocker_dockerfile`) so `rocker` layers the caller's host UID dynamically and can invoke `bundle exec github-pages build`, `bundle exec ruby -rgithub-pages -S jekyll serve`, or `bash` (`--debug-inside`).

---

## 2. Automated Drift Detection

Synchronization is verified at three layers:

1. **Unit & CI major-version check (`pytest` & `scripts/check_upstream_sync.py`)**:
   - `TestUpstreamSync` in [`test/test_ghpages_unit.py`](test/test_ghpages_unit.py) verifies the generated base Dockerfile matches `upstream_sync_spec.yaml` offline and compares major/`major.minor` versions against live `actions/jekyll-build-pages` and `github/pages-gem` when network access is available.
   - `test_built_image_component_versions_match_upstream_spec` in [`test/test_ghrocker_integration.py`](test/test_ghrocker_integration.py) inspects the built container's actual Ruby and `/opt/ghrocker/Gemfile.lock` versions against `upstream_sync_spec.yaml`.
2. **Manual / CI CLI check**:
   ```bash
   # Check major/minor compatibility against live actions/jekyll-build-pages:
   python3 scripts/check_upstream_sync.py

   # Strict check (also flags exact github-pages integer version bumps):
   python3 scripts/check_upstream_sync.py --strict
   ```
3. **Scheduled weekly GitHub Action ([`.github/workflows/upstream-sync-check.yaml`](.github/workflows/upstream-sync-check.yaml))**:
   - Runs `python scripts/check_upstream_sync.py --strict` every Monday (and on `workflow_dispatch`) and opens or updates a GitHub Issue whenever upstream bumps Ruby or `github-pages`.

---

## 3. Migration Playbook & AI Agent Update Instructions

When `scripts/check_upstream_sync.py --strict` or the weekly workflow reports upstream drift, follow these steps in order:

1. **Inspect upstream changes**:
   - Run `python3 scripts/check_upstream_sync.py --strict` to see which versions changed in `actions/jekyll-build-pages` (`Dockerfile`, `Gemfile`) and `github/pages-gem` (`lib/github-pages/dependencies.rb`).
   - Check whether upstream added or removed any top-level gems in `https://raw.githubusercontent.com/actions/jekyll-build-pages/main/Gemfile`.

2. **Update `DEVELOP_BASE_IMAGE`, `ghpages_snippet.Dockerfile.em`, and `upstream_sync_spec.yaml`**:
   - Update `DEVELOP_BASE_IMAGE = 'ruby:<X.Y>-slim-<suite>'` in [`src/ghrocker/ghpages_extension.py`](src/ghrocker/ghpages_extension.py) if upstream bumped `RUBY_VERSION` or the Debian suite.
   - Update the minimum `github-pages` version (`gem "github-pages", ">= <N>", group: :jekyll_plugins`) and any updated top-level plugin constraints in [`src/ghrocker/templates/ghpages_snippet.Dockerfile.em`](src/ghrocker/templates/ghpages_snippet.Dockerfile.em), while keeping all 5 intentional `ghrocker` invariants listed above.
   - Update `last_verified_release`, `runtime`, and `versions` in [`src/ghrocker/templates/upstream_sync_spec.yaml`](src/ghrocker/templates/upstream_sync_spec.yaml) to match the new upstream versions.

3. **Handle major Jekyll / Liquid upgrades (if applicable)**:
   - If upstream upgrades Jekyll `major.minor` (e.g. `3.10` -> `4.x`) or Liquid `major.minor` (e.g. `4.0` -> `5.x`):
     - Verify `bundle exec github-pages build --help` inside the new image to check whether Mercenary CLI flags (`--config`, `--baseurl`, `--verbose`, `--trace`) changed, and adjust `build_jekyll_command` in [`src/ghrocker/ghrocker.py`](src/ghrocker/ghrocker.py) if needed.
     - Update version-specific assertions in [`test/test_ghrocker.py`](test/test_ghrocker.py) and [`test/test_ghrocker_integration.py`](test/test_ghrocker_integration.py) to reflect the new upstream GitHub Pages behavior.

4. **Rebuild and run the full test suite locally**:
   ```bash
   python3 scripts/check_upstream_sync.py --strict
   generate_ghrocker_dockerfile
   docker build -f Dockerfile.ghrocker -t ghcr.io/tfoote/ghrocker/ghrocker:latest .
   pytest -v test/
   ghrocker --develop --build-only test/test_site
   ```

5. **Publish the updated multi-arch base image**:
   - Open a PR and merge to `main`. Merging to `main` automatically triggers [`.github/workflows/build-image.yaml`](.github/workflows/build-image.yaml) to build and push native `linux/amd64` and `linux/arm64` images to `ghcr.io/tfoote/ghrocker/ghrocker:latest`.
   - If only transitive gems in RubyGems changed (no file diff needed), trigger **`build_packages`** (`build-image.yaml`) via `workflow_dispatch` on `main`.
