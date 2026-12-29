"""Tests that need generated data (data/map, data/ident, data/sim; see README "生成数据") are skipped without it.

Only two kinds of failure count as "no data", and only while the matching directory is incomplete: a missing file
under data/, and a provisional identified model (data/ident/*.json absent). Everything else still fails."""
from __future__ import annotations

import os

import pytest

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
IDENT_READY = all(os.path.exists(os.path.join(DATA, "ident", f)) for f in ("longitudinal.json", "steering.json", "frame.json"))
# tests that assert on identified values without raising one of the errors below
NEEDS_IDENT = {
    "test_action_set",
    "test_box_m_at_near_zero_authority_is_bounded",
    "test_c10_moving_uses_the_e5_standstill_threshold_of_p4_and_the_executor",
    "test_desktop_fade_in_after_the_unfade_esc_reads_busy_until_it_settles",
    "test_inflation_carries_e_int_and_an_unmeasured_dt_r_is_no_plan",
    "test_j_avail_is_guaranteed_both_ways",
    "test_lag_from_history",
    "test_lateral_step_reaches_and_holds_the_target",
    "test_no_sequence_of_levels_beats_the_profile",
    "test_normal_brake_level_is_its_law_from_the_measured_state_over_its_hold",
    "test_online_fuel_mean_never_above_upper",
    "test_plan_replans_only_when_it_must",
    "test_runner_screen_gets_the_running_frame_tracker",
    "test_signal_held_rule",
    "test_speed_margin_from_e4",
    "test_steer_levels_from_the_model",
    "test_stretched_three_step_reaches_the_target_exactly",
    "test_stuck_is_judged_on_the_inputs_sent_not_the_move_off_plan",
    "test_three_step_set_reaches_the_target_in_three_steps",
    "test_throttle_releases_park_and_reverse_is_released_and_logged",
}


def pytest_collection_modifyitems(items):
    if IDENT_READY:
        return
    for it in items:
        if getattr(it, "originalname", it.name) in NEEDS_IDENT:
            it.add_marker(pytest.mark.skip(reason="needs data/ident (identified models)"))


def _no_data(e: BaseException | None) -> str | None:
    while e is not None:
        if isinstance(e, FileNotFoundError) and e.filename and os.path.normcase(os.path.abspath(str(e.filename))).startswith(
                os.path.normcase(DATA) + os.sep):
            return f"needs {os.path.relpath(str(e.filename), os.path.dirname(DATA))}"
        if not IDENT_READY and isinstance(e, ValueError) and ("provisional" in str(e) or "publishes no" in str(e)):
            return "needs data/ident (identified models)"
        e = e.__cause__ or e.__context__
    return None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    rep = out.get_result()
    if rep.failed and call.excinfo is not None:
        why = _no_data(call.excinfo.value)
        if why:
            rep.outcome = "skipped"
            rep.longrepr = (str(item.path), item.location[1] or 0, "Skipped: " + why)
