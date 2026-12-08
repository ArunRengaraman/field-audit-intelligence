import pytest


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", default=False, help="run eval cases against the live API and record fixtures")


@pytest.fixture
def live(request):
    return request.config.getoption("--live")
