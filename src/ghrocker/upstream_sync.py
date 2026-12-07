import pkgutil
import re
import urllib.error
import urllib.request

from rocker.core import DockerImageGenerator
import yaml

from ghrocker.ghpages_extension import DEVELOP_BASE_IMAGE, GHPages


def load_sync_spec():
    """Load the packaged upstream sync specification YAML."""
    raw = pkgutil.get_data('ghrocker', 'templates/upstream_sync_spec.yaml').decode('utf-8')
    return yaml.safe_load(raw)


def load_base_dockerfile():
    """Generate the prebuilt base Dockerfile text from DEVELOP_BASE_IMAGE + GHPages."""
    return DockerImageGenerator([GHPages()], {'ghpages': True}, DEVELOP_BASE_IMAGE).dockerfile


def _major(version_str):
    return int(str(version_str).strip().split('.')[0])


def _major_minor(version_str):
    parts = str(version_str).strip().split('.')
    if len(parts) < 2:
        return str(version_str).strip()
    return f'{int(parts[0])}.{int(parts[1])}'


def _extract_version_number(constraint_str):
    if not constraint_str:
        return None
    match = re.search(r'(\d+(?:\.\d+)*)', str(constraint_str))
    return match.group(1) if match else None


def parse_base_dockerfile(dockerfile_text):
    """Extract Ruby base image and gem constraints from ghrocker's generated base Dockerfile."""
    info = {}
    from_match = re.search(
        r'^\s*FROM\s+ruby:(\d+\.\d+)-slim-([a-z0-9]+)',
        dockerfile_text,
        re.MULTILINE,
    )
    if from_match:
        info['ruby_major_minor'] = from_match.group(1)
        info['debian_suite'] = from_match.group(2)

    gp_match = re.search(r'gem\s+"github-pages"\s*,\s*"(?:>=|=|~>)\s*(\d+)"', dockerfile_text)
    if gp_match:
        info['github_pages_min'] = int(gp_match.group(1))

    oct_match = re.search(r'gem\s+"jekyll-octicons"\s*,\s*"~>\s*(\d+)\.', dockerfile_text)
    if oct_match:
        info['jekyll_octicons_major'] = int(oct_match.group(1))

    info['has_include_cache'] = bool(re.search(r'gem\s+"jekyll-include-cache"', dockerfile_text))
    info['has_webrick'] = bool(re.search(r'gem\s+"webrick"', dockerfile_text))
    info['has_faraday_retry'] = bool(re.search(r'gem\s+"faraday-retry"', dockerfile_text))
    info['has_standalone_jekyll'] = bool(
        re.search(r'gem\s+install\s+jekyll\b|gem\s+["\']jekyll["\']', dockerfile_text)
    )
    info['has_en_us_utf8'] = 'LANG=en_US.UTF-8' in dockerfile_text
    info['has_bundle_frozen'] = 'BUNDLE_FROZEN=true' in dockerfile_text
    return info


def parse_upstream_dockerfile(dockerfile_text):
    """Extract Ruby major.minor version from upstream actions/jekyll-build-pages Dockerfile."""
    arg_vars = {}
    for match in re.finditer(
        r'^\s*ARG\s+([A-Z0-9_]+)=([^\s#]+)',
        dockerfile_text,
        re.MULTILINE,
    ):
        arg_vars[match.group(1)] = match.group(2).strip('"\'')

    from_match = re.search(r'^\s*FROM\s+ruby:([^\s]+)', dockerfile_text, re.MULTILINE)
    if not from_match:
        return {}

    tag = from_match.group(1)
    for var_name, var_val in arg_vars.items():
        tag = tag.replace(f'${{{var_name}}}', var_val).replace(f'${var_name}', var_val)

    ver_match = re.match(r'^(\d+\.\d+)', tag)
    if not ver_match:
        return {}
    return {'ruby_major_minor': ver_match.group(1), 'raw_from_tag': tag}


def parse_upstream_gemfile(gemfile_text):
    """Extract direct gem version pins from upstream actions/jekyll-build-pages Gemfile."""
    pins = {}
    for match in re.finditer(
        r'^\s*gem\s+["\']([^"\']+)["\'](?:\s*,\s*["\']([^"\']+)["\'])?',
        gemfile_text,
        re.MULTILINE,
    ):
        name = match.group(1)
        constraint = match.group(2)
        pins[name] = constraint
    return pins


def parse_pages_gem_dependencies(dependencies_rb_text):
    """Parse locked gem versions from github/pages-gem lib/github-pages/dependencies.rb."""
    versions = {}
    for match in re.finditer(
        r'["\']([a-zA-Z0-9_.-]+)["\']\s*=>\s*["\']([0-9][0-9a-zA-Z_.-]*)["\']',
        dependencies_rb_text,
    ):
        versions[match.group(1)] = match.group(2)
    return versions


def parse_gemfile_lock_specs(gemfile_lock_text):
    """Parse top-level resolved gem versions from a Bundler Gemfile.lock."""
    versions = {}
    in_gem_section = False
    in_specs = False
    for line in gemfile_lock_text.splitlines():
        if re.match(r'^[A-Z]+$', line.strip()):
            in_gem_section = line.strip() == 'GEM'
            in_specs = False
            continue
        if not in_gem_section:
            continue
        if line.strip() == 'specs:':
            in_specs = True
            continue
        if in_specs:
            if not line.startswith('    ') or line.startswith('      '):
                continue
            match = re.match(r'^\s{4}([a-zA-Z0-9_.-]+)\s+\(([0-9][0-9a-zA-Z_.-]*)\)\s*$', line)
            if match:
                name, ver = match.group(1), match.group(2)
                clean_ver = re.split(r'-(?:x86|aarch64|arm|java|mswin|mingw)', ver)[0]
                versions[name] = clean_ver
    return versions


def check_spec_matches_base_dockerfile(spec, base_dockerfile_text):
    """Verify ghrocker's generated base Dockerfile aligns with upstream_sync_spec.yaml."""
    errors = []
    parsed = parse_base_dockerfile(base_dockerfile_text)
    runtime = spec['runtime']
    versions = spec['versions']

    if parsed.get('ruby_major_minor') != str(runtime['ruby_major_minor']):
        errors.append(
            f"Base Dockerfile Ruby is {parsed.get('ruby_major_minor')!r}, "
            f"expected {runtime['ruby_major_minor']!r}"
        )
    if parsed.get('debian_suite') != str(runtime['debian_suite']):
        errors.append(
            f"Base Dockerfile Debian suite is {parsed.get('debian_suite')!r}, "
            f"expected {runtime['debian_suite']!r}"
        )
    if parsed.get('github_pages_min') != int(versions['github-pages_min']):
        errors.append(
            f"Base Dockerfile github-pages min is {parsed.get('github_pages_min')!r}, "
            f"expected {versions['github-pages_min']!r}"
        )
    if parsed.get('jekyll_octicons_major') != int(versions['jekyll-octicons_major']):
        errors.append(
            f"Base Dockerfile jekyll-octicons major is {parsed.get('jekyll_octicons_major')!r}, "
            f"expected {versions['jekyll-octicons_major']!r}"
        )
    if parsed.get('has_standalone_jekyll'):
        errors.append('Base Dockerfile must not install standalone unpinned jekyll')
    for required_key in (
        'has_include_cache',
        'has_webrick',
        'has_faraday_retry',
        'has_en_us_utf8',
        'has_bundle_frozen',
    ):
        if not parsed.get(required_key):
            errors.append(f'Base Dockerfile missing required invariant: {required_key}')
    return errors


def check_resolved_gems_against_spec(
    spec,
    ruby_version,
    gem_versions,
    label='image',
    strict=False,
    require_mercenary=True,
):
    """Compare resolved Ruby and gem versions against upstream_sync_spec.yaml."""
    errors = []
    expected_ruby = str(spec['runtime']['ruby_major_minor'])
    if ruby_version and _major_minor(ruby_version) != expected_ruby:
        errors.append(
            f"{label} Ruby major.minor is {_major_minor(ruby_version)!r} (from {ruby_version!r}), "
            f"expected {expected_ruby!r}"
        )

    v = spec['versions']
    gp_ver = gem_versions.get('github-pages')
    if not gp_ver:
        errors.append(f'{label} is missing github-pages gem')
    else:
        gp_int = _major(gp_ver)
        if gp_int < int(v['github-pages_min']):
            errors.append(
                f"{label} github-pages is {gp_int}, expected >= {v['github-pages_min']}"
            )
        if strict and gp_int != int(v['github-pages_min']):
            errors.append(
                f"{label} github-pages is {gp_int}, spec tracks {v['github-pages_min']} "
                '(bump upstream_sync_spec.yaml & ghpages_snippet.Dockerfile.em)'
            )

    major_minor_checks = {
        'jekyll': str(v['jekyll_major_minor']),
        'liquid': str(v['liquid_major_minor']),
        'jekyll-include-cache': str(v['jekyll-include-cache_major_minor']),
    }
    if require_mercenary or 'mercenary' in gem_versions:
        major_minor_checks['mercenary'] = str(v['mercenary_major_minor'])

    for gem_name, expected_mm in major_minor_checks.items():
        actual = gem_versions.get(gem_name)
        if not actual:
            errors.append(f'{label} is missing {gem_name}')
        elif _major_minor(actual) != expected_mm:
            errors.append(
                f'{label} {gem_name} major.minor is {_major_minor(actual)!r} '
                f'(from {actual!r}), expected {expected_mm!r}'
            )

    major_checks = {
        'kramdown': int(v['kramdown_major']),
        'jekyll-sass-converter': int(v['jekyll-sass-converter_major']),
        'rouge': int(v['rouge_major']),
        'jekyll-octicons': int(v['jekyll-octicons_major']),
    }
    for gem_name, expected_maj in major_checks.items():
        actual = gem_versions.get(gem_name)
        if not actual:
            errors.append(f'{label} is missing {gem_name}')
        elif _major(actual) != expected_maj:
            errors.append(
                f'{label} {gem_name} major is {_major(actual)} '
                f'(from {actual!r}), expected {expected_maj}'
            )

    return errors


def build_upstream_gem_map(upstream_gemfile_text, pages_gem_dependencies_text):
    """Combine pins from actions/jekyll-build-pages/Gemfile and github/pages-gem/dependencies.rb."""
    gems = parse_pages_gem_dependencies(pages_gem_dependencies_text)
    pins = parse_upstream_gemfile(upstream_gemfile_text)
    for gem_name, constraint in pins.items():
        ver = _extract_version_number(constraint)
        if ver and gem_name not in gems:
            gems[gem_name] = ver
        elif ver and gem_name == 'github-pages':
            gems['github-pages'] = ver
    return gems


def check_upstream_against_spec(
    spec,
    upstream_dockerfile,
    upstream_gemfile,
    pages_gem_dependencies,
    strict=False,
):
    """Compare upstream actions/jekyll-build-pages + github/pages-gem against ghrocker's spec."""
    up_docker = parse_upstream_dockerfile(upstream_dockerfile)
    up_ruby = up_docker.get('ruby_major_minor')
    errors = []
    if not up_ruby:
        errors.append('Could not parse Ruby version from upstream Dockerfile')

    up_pins = parse_upstream_gemfile(upstream_gemfile)
    if 'github-pages' not in up_pins:
        errors.append('Upstream Gemfile no longer declares github-pages')

    up_gems = build_upstream_gem_map(upstream_gemfile, pages_gem_dependencies)
    errors.extend(
        check_resolved_gems_against_spec(
            spec,
            ruby_version=up_ruby,
            gem_versions=up_gems,
            label='upstream actions/jekyll-build-pages',
            strict=strict,
            require_mercenary=False,
        )
    )
    return errors


def _http_get_text(url, timeout):
    req = urllib.request.Request(
        url,
        headers={'User-Agent': 'ghrocker-upstream-sync-check'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode('utf-8')


def fetch_upstream_files(spec=None, timeout=10.0):
    """Fetch Dockerfile & Gemfile from actions/jekyll-build-pages and dependencies.rb from pages-gem."""
    if spec is None:
        spec = load_sync_spec()
    upstream = spec['upstream']
    up_dockerfile = _http_get_text(upstream['dockerfile_url'], timeout=timeout)
    up_gemfile = _http_get_text(upstream['gemfile_url'], timeout=timeout)

    pins = parse_upstream_gemfile(up_gemfile)
    gp_ver = _extract_version_number(pins.get('github-pages'))
    deps_text = None
    if gp_ver and 'pages_gem_dependencies_url_template' in upstream:
        tagged_url = upstream['pages_gem_dependencies_url_template'].format(
            github_pages_version=gp_ver
        )
        try:
            deps_text = _http_get_text(tagged_url, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    if deps_text is None:
        deps_text = _http_get_text(upstream['pages_gem_dependencies_fallback_url'], timeout=timeout)

    return up_dockerfile, up_gemfile, deps_text
