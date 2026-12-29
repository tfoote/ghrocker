import argparse
import os
import shlex
import sys

from rocker.core import DockerImageGenerator
from rocker.core import get_rocker_version
from rocker.core import RockerExtensionManager


def _warn_about_symlinks(directory):
    """Check the source tree without following linked directories."""
    for root, dirs, files in os.walk(directory):
        if '.git' in dirs:
            dirs.remove('.git')
        for name in dirs + files:
            path = os.path.join(root, name)
            if not os.path.islink(path):
                continue
            try:
                target = os.readlink(path)
            except OSError:
                # The link may have disappeared since the directory was read.
                continue
            link = os.path.relpath(path, directory)
            if not os.path.exists(path):
                print(f'Warning: Broken symlink: {link} -> {target}', file=sys.stderr)
            elif (os.path.isabs(target) or
                  os.path.commonpath([directory, os.path.realpath(path)]) != directory):
                print(f'Warning: Symlink may not resolve when mounted at /tmp/jekyll: '
                      f'{link} -> {target}', file=sys.stderr)


def main(argv=None):

    parser = argparse.ArgumentParser(
        description='A tool for building and testing gh-pages locally',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('directory')
    #parser.add_argument('command', nargs='*', default='')
    parser.add_argument('--nocache', action='store_true',
        help='Force a rebuild of the image')
    parser.add_argument('--develop', action='store_true',
       help='Build the image locally not using the prebuilt image.')
    parser.add_argument('--config', type=str, nargs="+", action='append', default=None)
    parser.add_argument('--baseurl', type=str, action='store', default=None)
    parser.add_argument('--prebuilt-image', type=str, action='store', default='ghcr.io/tfoote/ghrocker/ghrocker:latest')
    parser.add_argument('-v', '--version', action='version',
        version='%(prog)s ' + get_rocker_version())
    parser.add_argument('--build-only', '--build', action='store_true', dest='build_only',
        help='Build the site and exit without serving')
    parser.add_argument('--serve-only', action='store_true',
        help='Serve the pre-built site without initial rebuild or file watching')
    parser.add_argument('--debug-inside', action='store_true')
    # TODO(tfoote) add verbose parser.add_argument('--verbose', action='store_true')


    extension_manager = RockerExtensionManager()
    default_args = {'ghpages': True, 'user': True, 'network': 'host'}
    extension_manager.extend_cli_parser(parser, default_args)

    args = parser.parse_args(argv)
    args_dict = vars(args)
    args_dict['directory'] = os.path.abspath(args_dict['directory'])

    if args.build_only and args.baseurl:
        parser.error("build and baseurl options are incompatible")

    if args.build_only and args.serve_only:
        parser.error("build-only and serve-only options are incompatible")

    if not args.serve_only and not args.debug_inside:
        _warn_about_symlinks(os.path.realpath(args.directory))

    if args.build_only:
        args_dict['command'] = 'jekyll build -V --trace'
        del args_dict['network']
    elif args.serve_only:
        args_dict['command'] = 'jekyll serve --skip-initial-build --no-watch'
        if args.baseurl is not None:
            # Don't output to the default location if generating using a modified baseurl
            args_dict['command'] += ' --baseurl=\'{baseurl}\' -d /tmp/aliased_site'.format(**args_dict)
    else:
        args_dict['command'] = 'jekyll serve -w'
        if args.baseurl is not None:
            # Don't output to the default location if generating using a modified baseurl
            args_dict['command'] += ' --baseurl=\'{baseurl}\' -d /tmp/aliased_site'.format(**args_dict)

    if args.config:
        config_args = ','.join(args.config[0])
        args_dict['command'] += ' --config={config_args}'.format(**locals())

    active_extensions = extension_manager.get_active_extensions(args_dict)
    print("Active extensions %s" % [e.get_name() for e in active_extensions])

    base_image = 'ruby:3.1-bookworm' if args.develop else args.prebuilt_image
    dig = DockerImageGenerator(active_extensions, args_dict, base_image)

    exit_code = dig.build(**vars(args))
    if exit_code != 0:
        print("Build failed exiting")
        return exit_code

    if args.debug_inside:
        args_dict['command'] = 'bash'

    return dig.run(**args_dict)

def generate_dockerfile(argv=None):

    parser = argparse.ArgumentParser(
        description='Generate the dockerfile for the prebuilt image',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('-v', '--version', action='version',
        version='%(prog)s ' + get_rocker_version())

    extension_manager = RockerExtensionManager()
    default_args = {'ghpages': True}
    extension_manager.extend_cli_parser(parser, default_args)

    args = parser.parse_args(argv)
    args_dict = vars(args)

    active_extensions = extension_manager.get_active_extensions(args_dict)
    print("Active extensions %s" % [e.get_name() for e in active_extensions])

    dig = DockerImageGenerator(active_extensions, args_dict, 'ruby:3.1-bookworm')
    with open('Dockerfile.ghrocker', 'w') as fh:
        fh.write(dig.dockerfile)
    return 0
