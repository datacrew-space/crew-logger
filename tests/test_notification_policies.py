"""Repeat policies: ``always``, ``limit`` and ``back_off``, pauses, and the SQLite record."""

import dataclasses
import multiprocessing
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

import crew_logger
from crew_logger import (
    CrewLogger,
    LogLevel,
    NaiveDatetimeError,
    NotificationDecision,
    NotificationPolicies,
    NotificationPolicyError,
    NotPausableError,
    PauseEndError,
    PolicyConfigError,
    PolicyStoreError,
    UnknownPolicyKeyError,
    create_file_config,
    notification_policies,
    notification_store,
)
from crew_logger.client.exceptions import LoggingError

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
CANARY = "FAKEcanary0000"
# Built in pieces so that the secret scanner does not read the test text as a credential.
FIELD_A = "api_" + "key"
FIELD_B = "pass" + "word"
MAPPING = {
    "door.*": {
        "kind": "back_off",
        "first_minutes": 15,
        "longest_minutes": 240,
        "forget_after_minutes": 360,
    },
    "disk.full": {"kind": "limit", "minutes": 15},
    "smoke": {"kind": "always"},
}


def minutes(count):
    return timedelta(minutes=count)


def build(path, mapping=MAPPING, **options):
    return NotificationPolicies.from_mapping(mapping, path=path, **options)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "notifications.db"


@pytest.fixture
def policies(path):
    return build(path)


@pytest.fixture(autouse=True)
def log_text(tmp_path, monkeypatch):
    """Send the global logger to a file and return a reader of that file."""
    log_file = tmp_path / "library.log"
    config = create_file_config(file_path=str(log_file), level=LogLevel.DEBUG)
    monkeypatch.setattr(
        crew_logger.logger, "_global_logger", CrewLogger(config, "policies-test")
    )
    return lambda: log_file.read_text(encoding="utf-8") if log_file.exists() else ""


def run_sql(path, statement):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(statement)


def wait_after_send(policies, key, now):
    """Record a send and return how long the key is then held for."""
    policies.sent(key, now)
    decision = policies.decide(key, now)
    assert decision.reason == "waiting"
    return decision.until - now


# --- configuration ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "named"),
    [
        ({"kind": "sometimes"}, "kind"),
        ({}, "kind"),
        ({"kind": ["limit"]}, "kind"),
        ({"kind": "limit"}, "minutes"),
        ({"kind": "limit", "minutes": 5, "extra": 1}, "extra"),
        ({"kind": "limit", "minutes": True}, "minutes"),
        ({"kind": "limit", "minutes": "15"}, "minutes"),
        ({"kind": "limit", "minutes": -1}, "minutes"),
        ({"kind": "limit", "minutes": 0}, "minutes"),
        ({"kind": "limit", "minutes": float("nan")}, "minutes"),
        ({"kind": "limit", "minutes": float("inf")}, "minutes"),
        ({"kind": "limit", "minutes": 10**400}, "minutes"),
        ({"kind": "limit", "minutes": 1e12}, "minutes"),
        (
            {"kind": "limit", "minutes": 5, "longest_pause_minutes": False},
            "longest_pause_minutes",
        ),
        ({"kind": "always", "minutes": 5}, "minutes"),
        ({"kind": "always", "longest_pause_minutes": 5}, "longest_pause_minutes"),
        (
            {"kind": "back_off", "first_minutes": 15, "longest_minutes": 240},
            "forget_after_minutes",
        ),
        (
            {
                "kind": "back_off",
                "first_minutes": 60,
                "longest_minutes": 30,
                "forget_after_minutes": 360,
            },
            "longest_minutes",
        ),
        ("limit", "mapping"),
    ],
)
def test_a_bad_setting_names_the_key_and_the_setting(path, entry, named):
    with pytest.raises(PolicyConfigError) as raised:
        build(path, {"disk.bad": entry})
    assert "disk.bad" in str(raised.value)
    assert named in str(raised.value)


@pytest.mark.parametrize("bad", [True, -1, 0, float("nan"), float("inf"), "1440"])
def test_a_bad_global_pause_limit_is_refused(path, bad):
    with pytest.raises(PolicyConfigError, match="longest_pause_minutes"):
        build(path, longest_pause_minutes=bad)


@pytest.mark.parametrize("mapping", [["smoke"], {1: {"kind": "always"}}])
def test_the_mapping_itself_is_checked(path, mapping):
    with pytest.raises(PolicyConfigError):
        build(path, mapping)


def test_errors_share_the_library_base_class():
    for error in (
        PolicyConfigError,
        NaiveDatetimeError,
        NotPausableError,
        PauseEndError,
        PolicyStoreError,
    ):
        assert issubclass(error, NotificationPolicyError)
    assert issubclass(NotificationPolicyError, LoggingError)


def test_an_exact_key_wins_then_the_longest_pattern(path):
    policies = build(
        path,
        {
            "*": {"kind": "limit", "minutes": 1},
            "door.*": {"kind": "limit", "minutes": 2},
            "door.back.*": {"kind": "limit", "minutes": 3},
            "door.back.left": {"kind": "limit", "minutes": 4},
        },
    )
    expected = {"other": 1, "door.front": 2, "door.back.right": 3, "door.back.left": 4}
    for key, wait in expected.items():
        assert wait_after_send(policies, key, NOW) == minutes(wait), key


def test_patterns_are_case_sensitive(policies):
    policies.sent("Door.front", NOW)
    assert policies.decide("Door.front", NOW).send


# --- always and unmatched ---------------------------------------------------------


@pytest.mark.parametrize("key", [None, "unknown", "smoke"])
def test_unlimited_keys_always_send_and_store_nothing(policies, path, key):
    policies.sent(key, NOW)
    policies.held(key, NOW)
    assert policies.decide(key, NOW) == NotificationDecision(send=True)
    assert not path.exists()


@pytest.mark.parametrize("key", [None, "unknown", "smoke"])
def test_unlimited_keys_cannot_be_paused_or_resumed(policies, path, key):
    with pytest.raises(NotPausableError):
        policies.pause(key, NOW + minutes(5), "sam", "noisy", NOW)
    with pytest.raises(NotPausableError):
        policies.resume(key, "sam", NOW)
    assert not path.exists()


def test_a_key_that_became_always_ignores_its_old_pause(path):
    build(path).pause("disk.full", NOW + minutes(60), "sam", "noisy", NOW)
    changed = build(path, {"disk.full": {"kind": "always"}})
    assert changed.decide("disk.full", NOW).send
    assert changed.status(NOW)[0].pause is None


# --- waits ------------------------------------------------------------------------


def test_decide_only_answers(policies, path):
    for _ in range(3):
        assert policies.decide("door.front", NOW).send
    assert not path.exists()


def test_a_failed_send_starts_no_wait(policies):
    assert policies.decide("disk.full", NOW).send
    assert policies.decide("disk.full", NOW + minutes(1)).send


def test_sent_starts_the_wait_and_it_ends(policies):
    policies.sent("disk.full", NOW)
    decision = policies.decide("disk.full", NOW + minutes(14))
    assert decision == NotificationDecision(
        send=False, until=NOW + minutes(15), reason="waiting"
    )
    assert policies.decide("disk.full", NOW + minutes(15)).send


def test_back_off_doubles_to_the_longest_wait(policies):
    now, waits = NOW, []
    for _ in range(7):
        wait = wait_after_send(policies, "door.front", now)
        waits.append(wait / minutes(1))
        now += wait
    assert waits == [15, 30, 60, 120, 240, 240, 240]


def test_held_keeps_a_lasting_condition_growing(policies):
    policies.sent("door.front", NOW)
    policies.held("door.front", NOW + minutes(300))
    # 600 minutes after the send, 300 after the last sighting.
    assert wait_after_send(policies, "door.front", NOW + minutes(600)) == minutes(30)


def test_back_off_starts_over_after_the_condition_was_gone(policies):
    policies.sent("door.front", NOW)
    policies.held("door.front", NOW + minutes(10))
    later = NOW + minutes(10 + 360)
    assert wait_after_send(policies, "door.front", later) == minutes(15)


def test_held_alone_records_no_send(policies):
    policies.held("door.front", NOW)
    assert policies.decide("door.front", NOW).send
    assert "door.front" not in [entry.key for entry in policies.status(NOW)]


def test_a_flat_limit_never_grows(policies):
    now = NOW
    for _ in range(5):
        assert wait_after_send(policies, "disk.full", now) == minutes(15)
        now += minutes(15)


def test_a_clock_set_back_never_makes_a_wait_longer(policies):
    policies.sent("door.front", NOW)
    policies.sent("door.front", NOW + minutes(15))
    earlier = NOW - minutes(600)
    assert policies.decide("door.front", earlier).send
    assert wait_after_send(policies, "door.front", earlier) == minutes(15)


# --- starting over ----------------------------------------------------------------


def poll(policies, present, total, pause=None):
    """The documented loop every 5 minutes; the (minute, wait) of each send."""
    sends = []
    for at in range(0, total, 5):
        now = NOW + minutes(at)
        if pause and at == pause[0]:
            policies.pause("door.front", now + minutes(pause[1]), "sam", "x", now)
        if not present(at):
            continue
        if policies.decide("door.front", now).send:
            policies.sent("door.front", now)
            until = policies.decide("door.front", now).until
            sends.append((at, (until - now) / minutes(1)))
        else:
            policies.held("door.front", now)
    return sends


def door(forget):
    return {"door.*": {**MAPPING["door.*"], "forget_after_minutes": forget}}


def test_a_condition_that_returns_during_a_pause_starts_over(path):
    sends = poll(
        build(path), lambda at: at < 520 or at >= 1900, 2000, pause=(500, 1440)
    )
    assert [send for send in sends if send[0] > 500][:2] == [(1940, 15), (1955, 30)]


def test_a_condition_that_returns_during_a_wait_starts_over(path):
    policies = build(path, door(30))
    sends = poll(policies, lambda at: at < 480 or at >= 650, 750)
    # The wait of 240 that started at 465 is not cut short.
    assert sends[-3:] == [(465, 240), (705, 15), (720, 30)]


def test_a_condition_that_never_goes_away_never_starts_over(path):
    sends = poll(build(path, door(30)), lambda _: True, 1200)
    assert [wait for _, wait in sends] == [15, 30, 60, 120, 240, 240, 240, 240, 240]


def test_holding_one_key_leaves_the_others_alone(policies):
    policies.sent("door.a", NOW)
    policies.sent("door.b", NOW)
    policies.held("door.a", NOW + minutes(300))
    assert wait_after_send(policies, "door.b", NOW + minutes(400)) == minutes(15)


def test_a_send_during_the_wait_keeps_its_length(policies):
    policies.sent("door.front", NOW)
    policies.sent("door.front", NOW + minutes(15))
    again = NOW + minutes(20)
    assert wait_after_send(policies, "door.front", again) == minutes(30)
    assert wait_after_send(policies, "door.front", again) == minutes(30)


def test_a_send_slightly_out_of_order_keeps_the_wait(policies):
    policies.sent("door.front", NOW)
    later = NOW + minutes(15)
    policies.sent("door.front", later + timedelta(seconds=1))
    assert wait_after_send(policies, "door.front", later) == minutes(30)


def test_a_stored_wait_is_cut_to_the_longest_of_today(path):
    build(path, {"k": {"kind": "limit", "minutes": 100000}}).sent("k", NOW)
    changed = build(path, {"k": {"kind": "limit", "minutes": 5}})
    assert changed.decide("k", NOW).until == NOW + minutes(5)
    assert changed.decide("k", NOW + minutes(10)).send
    assert changed.status(NOW + minutes(10))[0].next_allowed is None


def test_a_raised_first_wait_applies_to_the_next_send(path):
    build(path, {"k": {**MAPPING["door.*"], "first_minutes": 1}}).sent("k", NOW)
    changed = build(path, {"k": MAPPING["door.*"]})
    assert wait_after_send(changed, "k", NOW + minutes(5)) == minutes(15)


def test_a_send_after_the_held_wait_ended_doubles_it(path):
    build(path, {"k": {**MAPPING["door.*"], "first_minutes": 10}}).sent("k", NOW)
    changed = build(path, {"k": MAPPING["door.*"]})
    assert wait_after_send(changed, "k", NOW + minutes(12)) == minutes(20)


@pytest.mark.parametrize("held_first", [False, True])
def test_a_send_during_a_wait_never_resets_it_and_the_next_one_starts_over(
    path, held_first
):
    policies = build(path, door(30))
    start, wait = NOW, wait_after_send(policies, "door.front", NOW)
    for _ in range(4):
        for at in range(5, int(wait / minutes(1)), 5):
            policies.held("door.front", start + minutes(at))
        start += wait
        wait = wait_after_send(policies, "door.front", start)
    assert wait == minutes(240)
    if held_first:
        policies.held("door.front", start + minutes(100))
    during = start + minutes(105)
    assert wait_after_send(policies, "door.front", during) == minutes(240)
    after = during + minutes(240)
    # Watched closely from here on: only the remembered absence can start it over.
    for at in range(10, 240, 25):
        policies.held("door.front", during + minutes(at))
    assert wait_after_send(policies, "door.front", after) == minutes(15)
    assert wait_after_send(policies, "door.front", after + minutes(15)) == minutes(30)


# --- pauses -----------------------------------------------------------------------


def test_a_pause_holds_and_ends_by_itself(policies):
    pause = policies.pause("disk.full", NOW + minutes(60), "sam", "fixing it", NOW)
    assert (pause.key, pause.until, pause.by, pause.reason) == (
        "disk.full",
        NOW + minutes(60),
        "sam",
        "fixing it",
    )
    assert policies.decide("disk.full", NOW + minutes(59)) == NotificationDecision(
        send=False, until=NOW + minutes(60), reason="paused"
    )
    assert policies.decide("disk.full", NOW + minutes(60)).send


@pytest.mark.parametrize(
    ("pause_minutes", "until_minutes", "reason"),
    [(5, 15, "waiting"), (60, 60, "paused")],
)
def test_the_later_end_wins(policies, pause_minutes, until_minutes, reason):
    policies.sent("disk.full", NOW)
    policies.pause("disk.full", NOW + minutes(pause_minutes), "sam", "x", NOW)
    assert policies.decide("disk.full", NOW) == NotificationDecision(
        send=False, until=NOW + minutes(until_minutes), reason=reason
    )


def test_a_pause_is_cut_to_the_longest_allowed(policies):
    pause = policies.pause("disk.full", NOW + timedelta(days=30), "sam", "x", NOW)
    assert pause.until == NOW + minutes(1440)
    assert policies.decide("disk.full", NOW).until == pause.until


def test_a_policy_can_override_the_longest_pause(path):
    policies = build(
        path,
        {
            "short": {"kind": "limit", "minutes": 1, "longest_pause_minutes": 10},
            "long": {"kind": "limit", "minutes": 1, "longest_pause_minutes": 100},
            "plain": {"kind": "limit", "minutes": 1},
        },
        longest_pause_minutes=30,
    )
    for key, allowed in {"short": 10, "long": 100, "plain": 30}.items():
        pause = policies.pause(key, NOW + timedelta(days=1), "sam", "x", NOW)
        assert pause.until == NOW + minutes(allowed), key


@pytest.mark.parametrize("offset", [0, -1])
def test_a_pause_must_end_in_the_future(policies, offset):
    with pytest.raises(PauseEndError):
        policies.pause("disk.full", NOW + minutes(offset), "sam", "x", NOW)


def test_resume_ends_the_pause_and_clears_the_wait(policies, log_text):
    policies.sent("door.front", NOW)
    policies.sent("door.front", NOW + minutes(15))
    policies.pause("door.front", NOW + minutes(600), "sam", "x", NOW + minutes(16))
    policies.resume("door.front", "sam", NOW + minutes(17))
    assert policies.decide("door.front", NOW + minutes(17)).send
    assert wait_after_send(policies, "door.front", NOW + minutes(17)) == minutes(15)
    assert "resumed by 'sam'" in log_text()


def test_recording_never_removes_another_instances_pause(path):
    sender, agent = build(path), build(path)
    assert sender.decide("disk.full", NOW).send
    agent.pause("disk.full", NOW + minutes(60), "agent", "known", NOW)
    sender.sent("disk.full", NOW)
    sender.held("disk.full", NOW + minutes(1))
    decision = sender.decide("disk.full", NOW + minutes(30))
    assert (decision.reason, decision.until) == ("paused", NOW + minutes(60))


def test_two_threads_recording_at_once_lose_no_update(path, log_text, monkeypatch):
    def count_up(_policy, previous, _now):
        time.sleep(0.005)  # widen the gap between the read and the write
        return (previous.minutes + 1 if previous else 1), False

    monkeypatch.setattr(notification_policies, "_next_wait", count_up)
    instances = [build(path) for _ in range(2)]
    barrier = threading.Barrier(2)

    def record(policies):
        barrier.wait()
        for _ in range(8):
            policies.sent("door.front", NOW)

    threads = [threading.Thread(target=record, args=(p,)) for p in instances]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert instances[0].decide("door.front", NOW).until == NOW + minutes(16)
    assert log_text() == ""


def count_in_a_process(path, ready, start, reading, other_reading):
    """Add one to the stored wait, pausing between the read and the write."""
    notification_store.BUSY_TIMEOUT_SECONDS = 10

    def count_up(previous):
        reading.set()
        if other_reading is not None:
            other_reading.wait(1)
        return previous.minutes + 1, False

    if start is None:
        if not ready.wait(60):
            raise TimeoutError("the other process never started")
    else:
        ready.set()
        if not start.wait(60):
            raise TimeoutError("the other process never read")
    notification_store.Store(path).write_sent("disk.full", NOW, count_up)


def test_a_second_process_cannot_read_while_one_is_updating(policies, path):
    policies.sent("disk.full", NOW)
    context = multiprocessing.get_context("spawn")
    ready, first_reading, second_reading = (context.Event() for _ in range(3))
    workers = [
        context.Process(
            target=count_in_a_process,
            args=(path, ready, None, first_reading, second_reading),
        ),
        context.Process(
            target=count_in_a_process,
            args=(path, ready, first_reading, second_reading, None),
        ),
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(90)
    assert [worker.exitcode for worker in workers] == [0, 0]
    wait, _, _ = notification_store.Store(path).read("disk.full")
    assert wait.minutes == 17


# --- status -----------------------------------------------------------------------


def test_status_lists_each_known_key(policies):
    policies.sent("door.front", NOW)
    policies.pause("door.back", NOW + minutes(60), "sam", "open on purpose", NOW)
    listed = {entry.key: entry for entry in policies.status(NOW + minutes(1))}
    assert sorted(listed) == ["disk.full", "door.back", "door.front", "smoke"]
    front = listed["door.front"]
    assert (front.kind, front.last_sent, front.next_allowed, front.pause) == (
        "back_off",
        NOW,
        NOW + minutes(15),
        None,
    )
    back = listed["door.back"]
    assert (back.last_sent, back.next_allowed) == (None, NOW + minutes(60))
    assert (back.pause.by, back.pause.reason) == ("sam", "open on purpose")
    assert listed["smoke"].kind == "always"
    assert listed["disk.full"].next_allowed is None


def test_status_drops_ended_pauses_and_waits(policies):
    policies.sent("door.front", NOW)
    policies.pause("door.front", NOW + minutes(5), "sam", "x", NOW)
    entry = {e.key: e for e in policies.status(NOW + minutes(60))}["door.front"]
    assert (entry.last_sent, entry.next_allowed, entry.pause) == (NOW, None, None)


def test_results_are_frozen(policies):
    decision = policies.decide("disk.full", NOW)
    with pytest.raises(dataclasses.FrozenInstanceError):
        decision.send = False


# --- datetimes --------------------------------------------------------------------


def test_naive_datetimes_are_refused(policies):
    naive = datetime(2030, 1, 1, 12, 0)
    end = NOW + minutes(5)
    calls = [
        lambda: policies.decide(None, naive),
        lambda: policies.decide("disk.full", naive),
        lambda: policies.sent("disk.full", naive),
        lambda: policies.held("disk.full", naive),
        lambda: policies.pause("disk.full", naive, "sam", "x", NOW),
        lambda: policies.pause("disk.full", end, "sam", "x", naive),
        lambda: policies.resume("disk.full", "sam", naive),
        lambda: policies.status(naive),
    ]
    for call in calls:
        with pytest.raises(NaiveDatetimeError):
            call()


def test_other_time_zones_compare_by_instant(policies):
    ahead = NOW.astimezone(timezone(timedelta(hours=5)))
    policies.sent("disk.full", ahead)
    assert policies.decide("disk.full", NOW).until == NOW + minutes(15)


def test_returned_datetimes_are_in_utc(policies):
    zone = timezone(timedelta(hours=5))
    now = NOW.astimezone(zone)
    policies.sent("disk.full", now)
    waiting = policies.decide("disk.full", now)
    pause = policies.pause("disk.full", now + minutes(60), "sam", "x", now)
    (entry,) = [e for e in policies.status(now) if e.key == "disk.full"]
    for value in (
        waiting.until,
        pause.until,
        entry.last_sent,
        entry.next_allowed,
        entry.pause.until,
    ):
        assert value.utcoffset() == timedelta(0)


@pytest.mark.parametrize("key", [None, "retired"])
def test_an_unknown_key_has_its_own_error(policies, path, key):
    for call in (
        lambda: policies.pause(key, NOW + minutes(5), "sam", "x", NOW),
        lambda: policies.resume(key, "sam", NOW),
    ):
        with pytest.raises(UnknownPolicyKeyError):
            call()
    assert issubclass(UnknownPolicyKeyError, NotPausableError)
    assert not path.exists()


def test_an_always_key_is_not_an_unknown_key(policies):
    with pytest.raises(NotPausableError) as raised:
        policies.resume("smoke", "sam", NOW)
    assert not isinstance(raised.value, UnknownPolicyKeyError)


@pytest.mark.parametrize("until", ["'soon'", "until"])
def test_resume_clears_the_pause_of_a_key_no_longer_configured(policies, path, until):
    policies.pause("disk.full", NOW + minutes(60), "sam", "x", NOW)
    run_sql(path, f"UPDATE pauses SET until = {until}")
    changed = build(path, {"smoke": {"kind": "always"}})
    changed.resume("disk.full", "sam", NOW)
    assert policies.decide("disk.full", NOW).send
    with pytest.raises(UnknownPolicyKeyError):
        changed.resume("disk.full", "sam", NOW)


@pytest.mark.parametrize(
    "zone", [timezone.utc, timezone(timedelta(hours=5)), timezone(timedelta(hours=-5))]
)
def test_a_pause_until_the_end_of_time_is_cut_or_refused(policies, zone):
    until = datetime.max.replace(tzinfo=zone)
    try:
        pause = policies.pause("disk.full", until, "sam", "x", NOW)
    except PauseEndError:
        assert zone.utcoffset(None) < timedelta(0)
    else:
        assert pause.until == NOW + minutes(1440)


def test_a_time_outside_the_calendar_gets_a_named_error(policies):
    early = datetime.min.replace(tzinfo=timezone(timedelta(hours=5)))
    with pytest.raises(NotificationPolicyError):
        policies.decide("disk.full", early)


def test_a_pause_made_at_the_end_of_the_calendar_is_not_saved(policies):
    now = datetime.max.replace(tzinfo=timezone.utc) - minutes(5)
    with pytest.raises(PolicyStoreError):
        policies.pause("disk.full", now + minutes(1), "sam", "x", now)


# --- an unreadable record ---------------------------------------------------------


def test_a_corrupt_file_sends_but_refuses_to_pause(policies, path, log_text):
    path.write_bytes(b"this is not a database, " * 100)
    assert policies.decide("disk.full", NOW).send
    policies.sent("disk.full", NOW)
    policies.held("disk.full", NOW)
    with pytest.raises(PolicyStoreError):
        policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
    with pytest.raises(PolicyStoreError):
        policies.resume("disk.full", "sam", NOW)
    with pytest.raises(PolicyStoreError):
        policies.status(NOW)
    assert log_text().count("disk.full") == 3
    assert "DatabaseError" in log_text()
    path.unlink()  # every connection was closed, or this fails on Windows


def test_a_record_in_a_missing_folder_is_reported(tmp_path, log_text):
    policies = build(tmp_path / "nowhere" / "notifications.db")
    assert policies.decide("disk.full", NOW).send
    policies.sent("disk.full", NOW)
    with pytest.raises(PolicyStoreError):
        policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
    assert "OperationalError" in log_text()


def test_an_empty_file_is_an_empty_record(policies, path, log_text):
    path.touch()
    assert policies.decide("disk.full", NOW).send
    assert [entry.key for entry in policies.status(NOW)] == ["disk.full", "smoke"]
    assert log_text() == ""


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("sent_at", "yesterday"),
        ("sent_at", "2030-01-01T12:00:00"),
        ("seen_at", 12),
        ("minutes", "many"),
        ("minutes", -5),
        ("minutes", 1e300),
    ],
)
def test_a_corrupt_wait_sends_and_is_overwritten(
    policies, path, log_text, column, value
):
    policies.sent("disk.full", NOW)
    with sqlite3.connect(path) as db:
        db.execute(f"UPDATE waits SET {column} = ?", (value,))
    db.close()
    assert policies.decide("disk.full", NOW).send
    assert "disk.full" in log_text()
    assert wait_after_send(policies, "disk.full", NOW) == minutes(15)


def test_a_corrupt_pause_sends_and_resume_clears_it(policies, path, log_text):
    policies.pause("disk.full", NOW + minutes(60), "sam", "x", NOW)
    run_sql(path, "UPDATE pauses SET until = 'soon'")
    assert policies.decide("disk.full", NOW).send
    (entry,) = [e for e in policies.status(NOW) if e.key == "disk.full"]
    assert entry.pause is None
    assert "disk.full" in log_text()
    policies.resume("disk.full", "sam", NOW)
    assert policies.status(NOW)


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE waits SET minutes = -5",
        "UPDATE waits SET sent_at = CAST(x'ff' AS TEXT)",
        "UPDATE waits SET sent_at = '9999-12-31T23:59:00-05:00'",
    ],
)
def test_a_corrupt_wait_does_not_hide_a_pause(policies, path, log_text, damage):
    policies.sent("disk.full", NOW)
    run_sql(path, damage)
    policies.pause("disk.full", NOW + minutes(60), "sam", "x", NOW)
    decision = policies.decide("disk.full", NOW)
    assert (decision.reason, decision.until) == ("paused", NOW + minutes(60))
    assert "disk.full" in log_text()


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE pauses SET until = 'soon'",
        "UPDATE pauses SET reason = CAST(x'ff' AS TEXT)",
    ],
)
def test_a_corrupt_pause_does_not_break_a_wait(policies, path, log_text, damage):
    policies.sent("disk.full", NOW)
    policies.pause("disk.full", NOW + minutes(60), "sam", "x", NOW)
    run_sql(path, damage)
    decision = policies.decide("disk.full", NOW)
    assert (decision.reason, decision.until) == ("waiting", NOW + minutes(15))
    assert "disk.full" in log_text()


def test_one_corrupt_row_does_not_fail_status_for_the_others(policies, path, log_text):
    policies.sent("disk.full", NOW)
    policies.sent("door.good", NOW)
    policies.pause("door.bad", NOW + minutes(60), "sam", "x", NOW)
    run_sql(path, "UPDATE pauses SET until = 'soon'")
    run_sql(
        path,
        "INSERT INTO waits (key, sent_at, seen_at, minutes)"
        " VALUES (x'00', 'x', 'x', 5)",
    )
    listed = {entry.key: entry for entry in policies.status(NOW)}
    assert sorted(listed) == ["disk.full", "door.good", "smoke"]
    assert listed["door.good"].next_allowed == NOW + minutes(15)
    assert "door.bad" in log_text()


def schema_of(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()


def test_the_record_carries_a_schema_version(policies, path):
    policies.sent("disk.full", NOW)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


OLD_WAITS = "CREATE TABLE waits (key TEXT PRIMARY KEY, sent_at TEXT)"


@pytest.mark.parametrize(
    "statements",
    [
        [OLD_WAITS],
        [OLD_WAITS, "PRAGMA user_version = 1"],
        ["PRAGMA user_version = 7"],
        ["CREATE TABLE someone_elses (x)"],
    ],
)
def test_a_record_of_another_shape_is_never_written(
    policies, path, log_text, statements
):
    for statement in statements:
        run_sql(path, statement)
    before = schema_of(path)
    with pytest.raises(PolicyStoreError):
        policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
    with pytest.raises(PolicyStoreError):
        policies.resume("disk.full", "sam", NOW)
    with pytest.raises(PolicyStoreError):
        policies.status(NOW)
    assert policies.decide("disk.full", NOW).send
    policies.sent("disk.full", NOW)
    policies.held("disk.full", NOW)
    assert schema_of(path) == before
    assert log_text().count("SchemaError") == 3


def test_a_newer_version_of_a_good_record_is_refused(policies, path):
    policies.sent("disk.full", NOW)
    run_sql(path, "PRAGMA user_version = 2")
    with pytest.raises(PolicyStoreError):
        policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
    assert policies.decide("disk.full", NOW).send


def test_a_pause_that_cannot_be_read_back_is_not_saved(policies, path):
    policies.sent("disk.full", NOW)
    run_sql(
        path,
        "CREATE TRIGGER spoil AFTER INSERT ON pauses"
        " BEGIN UPDATE pauses SET until = 'soon'; END",
    )
    with pytest.raises(PolicyStoreError):
        policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM pauses").fetchone() == (0,)


@pytest.mark.parametrize(
    "bad",
    [":memory:", "./:memory:", "file::memory:", "file:x?mode=memory", "", "a\0b"],
)
def test_a_path_that_is_not_a_file_is_refused(bad):
    with pytest.raises(PolicyConfigError, match="path"):
        build(bad)


def test_a_change_of_directory_keeps_the_same_record(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    policies = build("notifications.db")
    policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert policies.decide("disk.full", NOW).reason == "paused"


def test_a_missing_folder_is_not_an_empty_record(tmp_path, log_text):
    policies = build(tmp_path / "nowhere" / "notifications.db")
    assert policies.decide("disk.full", NOW).send
    assert "FileNotFoundError" in log_text()
    with pytest.raises(PolicyStoreError):
        policies.status(NOW)


def test_a_locked_record_sends_and_refuses_to_pause(
    policies, path, log_text, monkeypatch
):
    policies.sent("disk.full", NOW)
    monkeypatch.setattr(notification_store, "BUSY_TIMEOUT_SECONDS", 0.05)
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        assert policies.decide("disk.full", NOW).send
        policies.sent("disk.full", NOW)
        policies.held("disk.full", NOW)
        with pytest.raises(PolicyStoreError):
            policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
        with pytest.raises(PolicyStoreError):
            policies.resume("disk.full", "sam", NOW)
        with pytest.raises(PolicyStoreError):
            policies.status(NOW)
    assert log_text().count("OperationalError") == 3


def test_a_read_only_record_still_holds_but_cannot_change(policies, path, log_text):
    policies.sent("disk.full", NOW)
    path.chmod(0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this user can write to read-only files")
        assert policies.decide("disk.full", NOW).reason == "waiting"
        policies.sent("disk.full", NOW)
        with pytest.raises(PolicyStoreError):
            policies.pause("disk.full", NOW + minutes(5), "sam", "x", NOW)
        assert "OperationalError" in log_text()
    finally:
        path.chmod(0o666)


def test_text_sqlite_cannot_encode_fails_open(policies):
    key = "door.\udcff"
    assert policies.decide(key, NOW).send
    policies.sent(key, NOW)
    policies.held(key, NOW)
    for args in [(key, "x"), ("door.front", "bad \udcff")]:
        with pytest.raises(PolicyStoreError):
            policies.pause(args[0], NOW + minutes(5), "sam", args[1], NOW)


# --- secrets ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"api_key={CANARY}",
        f"retry with api_key={CANARY}, then wait",
        f"see https://example.invalid/x?api_key={CANARY} please",
        f"{'x' * 495} api_key={CANARY}",
        f"host=web1,api_key={CANARY}",
        f"user=sam;password={CANARY}",
        f"url=https://example.invalid/?api_key={CANARY}",
        f"api_key=abc,{CANARY}",
        f'{FIELD_A}="my {CANARY}"',
        f"{FIELD_B}='a {CANARY} b' then retry",
        f'--{FIELD_A}="x \\" {CANARY}"',
        f'api_key="never closed {CANARY}',
        f"note=\"{FIELD_A}='my {CANARY}'\"",
        f"host=a;api_key=b;{CANARY}",
        "db=postgres://u:" + CANARY + "@example.invalid/x",
        "(postgres://u:" + CANARY + "@example.invalid/x)",
        "see <postgres://u:" + CANARY + "@example.invalid/x>, then retry",
    ],
)
def test_a_secret_in_by_or_reason_is_never_stored(policies, path, log_text, text):
    pause = policies.pause("disk.full", NOW + minutes(5), text, text, NOW)
    (entry,) = [e for e in policies.status(NOW) if e.key == "disk.full"]
    policies.resume("disk.full", text, NOW)
    policies.pause("disk.full", NOW + minutes(5), text, text, NOW)
    for shown in (repr(pause), repr(entry), log_text()):
        assert "FAKE" not in shown
    assert b"FAKE" not in path.read_bytes()


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("host=web1;api_key=b;FAKE;port=5432 now", ("host=web1", "port=5432", "now")),
        (f'name="web one" {FIELD_A}="my FAKE" now', ('name="web one"', "now")),
        (
            "db=postgres://u:" + CANARY + "@example.invalid/x is down",
            ("db=postgres://", "example.invalid/x", "is down"),
        ),
    ],
)
def test_redaction_keeps_the_text_around_a_secret(policies, text, kept):
    reason = policies.pause("disk.full", NOW + minutes(5), "sam", text, NOW).reason
    assert "FAKE" not in reason
    for part in kept:
        assert part in reason


def test_by_and_reason_are_length_limited(policies):
    pause = policies.pause("disk.full", NOW + minutes(5), "b" * 999, "r" * 999, NOW)
    assert (len(pause.by), len(pause.reason)) == (100, 500)


def test_a_secret_in_a_key_is_hidden_in_status_errors_and_logs(path, log_text):
    key = f"door.api_key={CANARY}"
    policies = build(path)
    policies.sent(key, NOW)
    pause = policies.pause(key, NOW + minutes(5), "sam", "x", NOW)
    assert policies.decide(key, NOW).reason == "waiting"
    shown = [repr(pause), repr(policies.status(NOW))]
    with pytest.raises(NotPausableError) as not_pausable:
        policies.pause(f"api_key={CANARY}", NOW + minutes(5), "sam", "x", NOW)
    with pytest.raises(PolicyConfigError) as bad_config:
        build(path, {key: {"kind": "nope"}})
    path.write_bytes(b"not a database " * 100)
    policies.decide(key, NOW)
    with pytest.raises(PolicyStoreError) as unsaved:
        policies.pause(key, NOW + minutes(5), "sam", "x", NOW)
    assert "[REDACTED]" in log_text()
    shown += [str(e.value) for e in (not_pausable, bad_config, unsaved)]
    shown.append(log_text())
    for text in shown:
        assert "FAKE" not in text


# --- the cap on text before it is redacted ---------------------------------------

LIMIT = notification_policies._TEXT_LIMIT
#: Redaction takes quadratic time on this, about half a minute for each uncapped string.
CRAFTED = "a=" * 16_000


def test_a_crafted_by_or_reason_does_not_stall_a_pause(policies):
    start = time.monotonic()
    policies.pause("disk.full", NOW + minutes(5), CRAFTED, CRAFTED, NOW)
    policies.resume("disk.full", CRAFTED, NOW)
    # Generous: well under a second with the cap.
    assert time.monotonic() - start < 10


def test_a_crafted_key_does_not_stall_any_call(policies):
    start = time.monotonic()
    key = "door." + CRAFTED
    policies.pause(key, NOW + minutes(5), "sam", "x", NOW)
    policies.status(NOW)
    policies.resume(key, "sam", NOW)
    with pytest.raises(UnknownPolicyKeyError):
        policies.pause(CRAFTED, NOW + minutes(5), "sam", "x", NOW)
    assert time.monotonic() - start < 10


@pytest.mark.parametrize(
    "secret",
    [
        f"db=postgres://u:{CANARY}@example.invalid/x",
        f"{FIELD_A}={CANARY}",
        f'{FIELD_B}="one two {CANARY}" after',
        f'{FIELD_B}="x&y={CANARY}"',
        f'{{"{FIELD_A}":"{CANARY}"}}',
    ],
)
def test_the_cut_never_shows_part_of_a_credential(policies, secret):
    """Put the limit at every place inside ``secret``.

    The filler is a long hidden value, so that what stands near the limit ends up inside the
    500 characters that are kept.
    """
    for inside in range(len(secret) + 1):
        for lead, tail in (("", " z" * 50), (" ", "z" * 99)):
            head = f"{FIELD_B}={'z' * (LIMIT - inside - len(FIELD_B) - 2)}"
            text = lead + head + " " + secret + tail
            reason = policies.pause("disk.full", NOW + minutes(5), "sam", text, NOW)
            assert "FAKE" not in reason.reason, (inside, lead)
            assert CANARY[:6] not in reason.reason, (inside, lead)


@pytest.mark.parametrize(
    "start",
    [
        f'{{"{FIELD_B}": {{"v": "',
        f'[{{"{FIELD_B}": ["',
        "https://user:",
    ],
)
def test_a_long_document_that_cannot_be_cut_safely_is_hidden_whole(policies, start):
    """JSON and a URL are read as one, so a part of one is not redacted the same way."""
    text = f"{start}{CANARY} " + "y " * LIMIT + '"}}@example.invalid/'
    pause = policies.pause("disk.full", NOW + minutes(5), "sam", text, NOW)
    assert pause.reason == "[REDACTED]"


def test_the_words_before_a_cut_are_not_read_as_a_form_body(policies):
    """Alone, the first word reads as a form body, which hides less of it."""
    text = f'{FIELD_B}="q&x={CANARY}" ' + "z" * LIMIT
    pause = policies.pause("disk.full", NOW + minutes(5), "sam", text, NOW)
    assert "FAKE" not in pause.reason


def test_a_long_reason_keeps_its_start(policies):
    text = "replacing the disk " * 500
    pause = policies.pause("disk.full", NOW + minutes(5), "sam", text, NOW)
    assert pause.reason == text[:500]


# --- a condition that is over ----------------------------------------------------


@pytest.mark.parametrize("key", ["door.back", "disk.full"])
def test_ended_clears_the_wait_so_the_next_one_sends(policies, key):
    policies.sent(key, NOW)
    policies.ended(key, NOW + minutes(1))
    assert policies.decide(key, NOW + minutes(1)) == NotificationDecision(send=True)


def test_after_ended_a_grown_back_off_starts_at_the_first_wait(policies):
    wait_after_send(policies, "door.back", NOW)
    assert wait_after_send(policies, "door.back", NOW + minutes(15)) == minutes(30)
    policies.ended("door.back", NOW + minutes(46))
    assert wait_after_send(policies, "door.back", NOW + minutes(46)) == minutes(15)


def test_ended_keeps_a_pause_and_leaves_other_keys_waiting(policies):
    policies.sent("door.back", NOW)
    policies.sent("door.front", NOW)
    pause = policies.pause("door.back", NOW + minutes(60), "sam", "painting", NOW)
    policies.ended("door.back", NOW + minutes(1))
    assert policies.decide("door.back", NOW + minutes(1)) == NotificationDecision(
        send=False, until=pause.until, reason="paused"
    )
    status = {s.key: s for s in policies.status(NOW + minutes(1))}
    assert status["door.back"].last_sent is None
    assert status["door.back"].pause == pause
    assert status["door.front"].last_sent == NOW


@pytest.mark.parametrize("key", [None, "unmatched", "smoke", "disk.full"])
def test_ended_does_nothing_without_a_record_to_clear(policies, path, log_text, key):
    policies.ended(key, NOW)
    assert not path.exists()
    assert log_text() == ""


@pytest.mark.parametrize("damage", ["sent_at = 'nonsense'", "minutes = 'soon'"])
def test_ended_clears_a_damaged_wait(policies, path, damage):
    policies.sent("disk.full", NOW)
    run_sql(path, f"UPDATE waits SET {damage}")
    policies.ended("disk.full", NOW)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM waits").fetchone() == (0,)


@pytest.mark.parametrize("damage", ["until = 'nonsense'", "reason = NULL"])
def test_ended_leaves_a_damaged_pause_as_it_is(policies, path, damage):
    policies.sent("disk.full", NOW)
    policies.pause("disk.full", NOW + minutes(60), "sam", "x", NOW)
    run_sql(path, f"UPDATE pauses SET {damage}")
    with closing(sqlite3.connect(path)) as db:
        before = db.execute("SELECT * FROM pauses").fetchall()
    policies.ended("disk.full", NOW)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM pauses").fetchall() == before
        assert db.execute("SELECT count(*) FROM waits").fetchone() == (0,)


@pytest.mark.parametrize("record", ["not a database", "missing folder"])
def test_ended_warns_and_returns_when_the_record_cannot_be_written(
    tmp_path, log_text, record
):
    if record == "not a database":
        target = tmp_path / "notifications.db"
        target.write_text("this is not a database, " * 20)
    else:
        target = tmp_path / "absent" / "notifications.db"
    build(target).ended("disk.full", NOW)
    assert "could not clear a wait for key 'disk.full'" in log_text()
    assert "the notification may stay held" in log_text()


def test_ended_refuses_a_naive_time(policies):
    for key in (None, "disk.full"):
        with pytest.raises(NaiveDatetimeError):
            policies.ended(key, datetime(2030, 1, 1, 12, 0))
