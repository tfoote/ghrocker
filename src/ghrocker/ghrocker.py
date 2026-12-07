import argparse
import os
import shlex
import sys

from rocker.core import DockerImageGenerator
from rocker.core import get_rocker_version
from rocker.core import OPERATIONS_INTERACTIVE
from rocker.core import OPERATIONS_NON_INTERACTIVE
from rocker.core import OPERATION_MODES
from rocker.core import RockerExtensionManager

from ghrocker.ghpages_extension import DEFAULT_PREBUILT_IMAGE
from ghrocker.ghpages_extension import DEVELOP_BASE_IMAGE
from ghrocker.ghpages_extension import sanitize_cli_env


def _flatten_config_args(config_option):
    if not config_option:
        return None
    configs = []
    for group in config_option:
        items = group if isinstance(group, (list, tuple)) else [group]
        for item in items:
            if item:
                configs.append(str(item))
    return ','.join(configs) if configs else None


def build_jekyll_command(args_dict):
    """Construct the container command for build-only, serve-only, serve, or debug-inside."""
    use_repo_gemfile = bool(args_dict.get('use_repo_gemfile'))
    env_prefix = 'env -u BUNDLE_GEMFILE -u BUNDLE_FROZEN ' if use_repo_gemfile else ''

    if args_dict.get('debug_inside'):
        return f'{env_prefix}bash'

    config_args = _flatten_config_args(args_dict.get('config'))
    baseurl = args_dict.get('baseurl')

    if args_dict.get('build_only'):
        if use_repo_gemfile:
            cmd = f'{env_prefix}bundle exec jekyll build --verbose --trace'
        elif config_args is None and baseurl is None:
            cmd = 'bundle exec github-pages build --verbose --trace'
        else:
            cmd = 'bundle exec ruby -rgithub-pages -S jekyll build --safe --verbose --trace'

        if baseurl is not None:
            cmd += f' --baseurl={shlex.quote(baseurl)}'
    elif args_dict.get('serve_only'):
        if use_repo_gemfile:
            cmd = f'{env_prefix}bundle exec jekyll serve --skip-initial-build --no-watch'
        else:
            cmd = 'bundle exec ruby -rgithub-pages -S jekyll serve --safe --skip-initial-build --no-watch'

        if baseurl is not None:
            # Don't output to the default location if generating using a modified baseurl
            cmd += f' --baseurl={shlex.quote(baseurl)} -d /tmp/aliased_site'
    else:
        if use_repo_gemfile:
            cmd = f'{env_prefix}bundle exec jekyll serve -w'
        else:
            cmd = 'bundle exec ruby -rgithub-pages -S jekyll serve --safe -w'

        if baseurl is not None:
            # Don't output to the default location if generating using a modified baseurl
            cmd += f' --baseurl={shlex.quote(baseurl)} -d /tmp/aliased_site'

    if config_args is not None:
        cmd += f' --config={shlex.quote(config_args)}'

    return cmd


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='A tool for building and testing gh-pages locally',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument('directory')
    parser.add_argument(
        '--nocache',
        action='store_true',
        help='Force a rebuild of the image',
    )
    parser.add_argument(
        '--pull',
        action='store_true',
        help='Pull newer version of the prebuilt or base image',
    )
    parser.add_argument(
        '--develop',
        action='store_true',
        help='Build the image locally not using the prebuilt image.',
    )
    parser.add_argument('--config', type=str, nargs='+', action='append', default=None)
    parser.add_argument('--baseurl', type=str, action='store', default=None)
    parser.add_argument(
        '--prebuilt-image',
        type=str,
        action='store',
        default=DEFAULT_PREBUILT_IMAGE,
    )
    parser.add_argument(
        '-v',
        '--version',
        action='version',
        version='%(prog)s ' + get_rocker_version(),
    )
    parser.add_argument(
        '--build-only',
        '--build',
        action='store_true',
        dest='build_only',
        help='Build the site and exit without serving',
    )
    parser.add_argument(
        '--serve-only',
        action='store_true',
        help='Serve the pre-built site without initial rebuild or file watching',
    )
    parser.add_argument('--debug-inside', action='store_true')

    extension_manager = RockerExtensionManager()
    default_args = {'ghpages': True, 'user': True}
    extension_manager.extend_cli_parser(parser, default_args)

    args = parser.parse_args(argv)
    args_dict = vars(args)
    args_dict['directory'] = os.path.abspath(args_dict['directory'])

    if args.build_only and args.baseurl:
        parser.error('build and baseurl options are incompatible')

    if args.build_only and args.serve_only:
        parser.error('build-only and serve-only options are incompatible')

    if args.build_only:
        if args_dict.get('network') is None:
            args_dict.pop('network', None)
    elif not args_dict.get('network'):
        args_dict['network'] = 'host'

    if args_dict.get('mode') not in OPERATION_MODES:
        if args.build_only and not args.debug_inside:
            args_dict['mode'] = OPERATIONS_NON_INTERACTIVE
        elif not args_dict.get('detach') and sys.__stdin__ and os.isatty(sys.__stdin__.fileno()):
            args_dict['mode'] = OPERATIONS_INTERACTIVE
        else:
            args_dict['mode'] = OPERATIONS_NON_INTERACTIVE

    sanitize_cli_env(args_dict)
    args_dict['command'] = build_jekyll_command(args_dict)

    active_extensions = extension_manager.get_active_extensions(args_dict)
    print('Active extensions %s' % [e.get_name() for e in active_extensions])

    base_image = DEVELOP_BASE_IMAGE if args.develop else args.prebuilt_image
    dig = DockerImageGenerator(active_extensions, args_dict, base_image)

    exit_code = dig.build(**args_dict)
    if exit_code != 0:
        print('Build failed exiting')
        return exit_code

    return dig.run(**args_dict)


def generate_dockerfile(argv=None):
    parser = argparse.ArgumentParser(
        description='Generate the dockerfile for the prebuilt image',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        '-v',
        '--version',
        action='version',
        version='%(prog)s ' + get_rocker_version(),
    )

    extension_manager = RockerExtensionManager()
    default_args = {'ghpages': True}
    extension_manager.extend_cli_parser(parser, default_args)

    args = parser.parse_args(argv)
    args_dict = vars(args)

    active_extensions = extension_manager.get_active_extensions(args_dict)
    print('Active extensions %s' % [e.get_name() for e in active_extensions])

    dig = DockerImageGenerator(active_extensions, args_dict, DEVELOP_BASE_IMAGE)
    with open('Dockerfile.ghrocker', 'w', encoding='utf-8') as fh:
        fh.write(dig.dockerfile)
    return 0
