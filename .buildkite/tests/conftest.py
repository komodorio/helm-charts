import pytest

from helpers.utils import mask_keys


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if call.when == "call":
        item.call_failed = report.failed

    if report.failed and mask_keys(report.longreprtext) != report.longreprtext:
        report.longrepr = mask_keys(report.longreprtext)
    report.sections = [(name, mask_keys(content)) for name, content in report.sections]
