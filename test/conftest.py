from unittest import mock

import em
import pytest
from rocker.core import DependencyMissing, get_docker_client


def _docker_reachable():
    try:
        get_docker_client()
        return True
    except DependencyMissing:
        return False


_DOCKER_REACHABLE = _docker_reachable()


@pytest.fixture(autouse=True)
def _reset_empy_stdout_proxy():
    """Reset empy 3.x stdout proxy state across pytest per-test capture swaps."""
    if hasattr(em, 'Interpreter') and hasattr(em.Interpreter, '_wasProxyInstalled'):
        em.Interpreter._wasProxyInstalled = False
    yield
    if hasattr(em, 'Interpreter') and hasattr(em.Interpreter, '_wasProxyInstalled'):
        em.Interpreter._wasProxyInstalled = False


@pytest.fixture(autouse=True)
def _fallback_network_choices_without_docker():
    """Allow unit tests invoking extend_cli_parser to run even without a Docker daemon."""
    if _DOCKER_REACHABLE:
        yield
        return
    fake_client = mock.MagicMock()
    fake_client.networks.return_value = [
        {'Name': 'bridge'},
        {'Name': 'host'},
        {'Name': 'none'},
    ]
    with mock.patch('rocker.extensions.get_docker_client', return_value=fake_client):
        yield
