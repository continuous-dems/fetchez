import logging
import pytest
import re

OPT_IN_MARKERS = ("health", "integration")


def pytest_collection_modifyitems(config, items):
    """Skip extended tests unless explicitly selected with -m."""

    markexpr = config.getoption("markexpr", "") or ""

    tokens = re.findall(r"\w+|[()]", markexpr)

    selected = {
        token
        for index, token in enumerate(tokens)
        if token in OPT_IN_MARKERS and (index == 0 or tokens[index - 1] != "not")
    }

    for marker in OPT_IN_MARKERS:
        if marker in selected:
            continue

        skip_marker = pytest.mark.skip(
            reason=f"Opt-in test; run with: pytest -m {marker}"
        )

        for item in items:
            if item.get_closest_marker(marker) is not None:
                item.add_marker(skip_marker)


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
