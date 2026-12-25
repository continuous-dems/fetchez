import logging
import pytest


def pytest_collection_modifyitems(config, items):
    """Skip live service health checks unless explicitly selected."""

    if config.getoption("markexpr", "").strip() == "health":
        return

    skip_health = pytest.mark.skip(
        reason="Live service check; run with: pytest -m health"
    )

    for item in items:
        if item.get_closest_marker("health") is not None:
            item.add_marker(skip_health)


@pytest.fixture(autouse=True)
def reset_logging_infrastructure():
    root_logger = logging.getLogger()
    orig_handlers = list(root_logger.handlers)
    orig_level = root_logger.level

    my_logger = logging.getLogger("fetchez")
    orig_propagate = my_logger.propagate

    yield

    root_logger.handlers = orig_handlers
    root_logger.setLevel(orig_level)

    my_logger.propagate = orig_propagate
