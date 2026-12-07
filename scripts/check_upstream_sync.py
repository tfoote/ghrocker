#!/usr/bin/env python3
"""Check whether ghrocker's base image spec is in sync with upstream actions/jekyll-build-pages."""

import argparse
import sys

from ghrocker.upstream_sync import (
    build_upstream_gem_map,
    check_spec_matches_base_dockerfile,
    check_upstream_against_spec,
    fetch_upstream_files,
    load_base_dockerfile,
    load_sync_spec,
    parse_upstream_dockerfile,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--strict',
        action='store_true',
        help='Also fail on exact github-pages gem version bumps in upstream',
    )
    parser.add_argument(
        '--offline-only',
        action='store_true',
        help='Only verify generated base Dockerfile against upstream_sync_spec.yaml',
    )
    parser.add_argument(
        '--timeout',
        type=float,
        default=15.0,
        help='HTTP timeout in seconds when fetching upstream files',
    )
    args = parser.parse_args(argv)

    spec = load_sync_spec()
    base_df = load_base_dockerfile()

    local_errors = check_spec_matches_base_dockerfile(spec, base_df)
    if local_errors:
        print('Local generated base Dockerfile / upstream_sync_spec.yaml mismatch:')
        for err in local_errors:
            print(f'  - {err}')
        return 1

    print('Local check passed: generated base Dockerfile matches templates/upstream_sync_spec.yaml.')
    if args.offline_only:
        return 0

    up_df, up_gf, up_deps = fetch_upstream_files(spec=spec, timeout=args.timeout)
    up_ruby = parse_upstream_dockerfile(up_df).get('ruby_major_minor')
    up_gems = build_upstream_gem_map(up_gf, up_deps)
    print(
        f"Fetched upstream {spec['upstream']['repository']}@{spec['upstream']['ref']}: "
        f"Ruby {up_ruby}, github-pages {up_gems.get('github-pages')}, "
        f"Jekyll {up_gems.get('jekyll')}, Liquid {up_gems.get('liquid')}"
    )

    drift_errors = check_upstream_against_spec(
        spec,
        up_df,
        up_gf,
        up_deps,
        strict=args.strict,
    )
    if drift_errors:
        print('\nUpstream drift detected (see UPSTREAM_SYNC.md for update steps):')
        for err in drift_errors:
            print(f'  - {err}')
        return 1

    mode = 'strict' if args.strict else 'major/minor compatibility'
    print(f'Upstream sync check passed ({mode}).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
