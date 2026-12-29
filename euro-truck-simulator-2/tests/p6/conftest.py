"""tests/p6 fixtures.

Memory (a full run of the p6 suites, 115 tests in one process, peaked at 15.6 GB private): a
Drive and its AllowedArea raster (rd67's interim 2·reach square, measured at about 0.57 GB per drive on S1) sit in
reference cycles, so a finished test's drive is freed only by the cyclic collector. Its full pass is triggered by
object counts, not bytes, so across the suite's drive tests the unreachable rasters piled up. Collecting after each
test releases every drive before the next one starts (measured, with executor._lane_dp's reroute no
longer capturing the Drive: a 4.7 GiB peak over the suite, in test_startup_work_is_not_a_rule_b_sample, over about
2.6 GiB of map data and models the process holds)."""
import gc

import pytest


@pytest.fixture(autouse=True)
def _release_drives():
    yield
    gc.collect()
