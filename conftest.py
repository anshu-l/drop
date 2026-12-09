import pytest


def pytest_addoption(parser):
    parser.addoption("--all", action="store_true", help="also run slow scenarios (4 GB file etc.)")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--all") or "slow" in (config.getoption("-m") or ""):
        return
    skip = pytest.mark.skip(reason="slow scenario; run with --all (scripts/test --all)")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)
