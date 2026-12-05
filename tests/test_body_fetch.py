"""逐封正文取信与失败矩阵（ADR 0018）。

每封邮件一次单 UID 的 ``BODY.PEEK[]`` 请求，按 UID 升序；失败按 missing / no_bad / malformed /
timeout 四桶计数，绝不冲抵已备份；服务器拒绝的请求重试一次；正文读超时的那封记 timeout 并在
本轮跳过，其余照常写完。假服务器，不需要凭证。
"""
import imaplib
import inspect
import logging
import mailbox
import threading
import time

import pytest

import imapbackup312 as core
from fakes import NullLog, UidFetchServer


def raw_message(uid: int) -> bytes:
    return (f"From: sender{uid}@example.com\r\nSubject: message {uid}\r\n"
            f"Message-Id: <{uid}@x>\r\n\r\nbody {uid}\r\n").encode()


def make_server(uids, sizes=None, **kwargs) -> UidFetchServer:
    return UidFetchServer({uid: raw_message(uid) for uid in uids}, sizes=sizes, **kwargs)


def make_messages(uids, sizes=None) -> dict[str, tuple[int, int]]:
    sizes = sizes or {}
    return {f"<{uid}@x>": (uid, sizes.get(uid, len(raw_message(uid)))) for uid in uids}


def run(tmp_path, server, messages, progress=None, reports=None, log=None, report=None,
        filename="INBOX.mbox", foldername="INBOX", **kwargs):
    progress = progress if progress is not None else core.DownloadProgress()
    reports = reports if reports is not None else []
    fetch_ms: list[float] = []
    core.download_messages(server, filename, messages, False, True, False,
                           tmp_path, False, False, log or NullLog(), foldername=foldername,
                           report=report or reports.append, progress=progress,
                           on_fetch=fetch_ms.append, **kwargs)
    return progress, reports, fetch_ms


def mbox_ids(path):
    mbox_path = path / "INBOX.mbox"
    if not mbox_path.exists():
        return []
    mb = mailbox.mbox(mbox_path)
    try:
        return [msg.get("Message-Id") for msg in mb]
    finally:
        mb.close()


def timeout_on(uids):
    """正文请求只要含这些 UID 就抛 TimeoutError，模拟 socket 读超时。"""
    wanted = set(uids)

    def hook(_server, uids_now):
        if wanted & set(uids_now):
            return TimeoutError("The read operation timed out")
        return None

    return hook


def run_until_stable(tmp_path, server, messages, progress=None, log=None):
    """按 download_folder_with_reconnect 的语义重跑：每轮只传剩余消息，直到不再抛 FetchTimedOut。"""
    progress = progress if progress is not None else core.DownloadProgress()
    log = log if log is not None else NullLog()
    written: set[str] = set()
    for _ in range(3):
        remaining = {msg_id: item for msg_id, item in messages.items() if msg_id not in written}
        try:
            run(tmp_path, server, remaining, progress=progress, log=log, written=written)
            return progress, written
        except core.FetchTimedOut:
            continue
    pytest.fail("FetchTimedOut kept repeating; the given-up bookkeeping never converged")


# --- 逐封请求 -------------------------------------------------------------------

def test_each_message_is_its_own_uid_request_in_uid_order(tmp_path, monkeypatch):
    monkeypatch.setattr(core.time, "sleep", lambda _s: pytest.fail("download loop must not sleep"))
    uids = list(range(1, 131))
    server = make_server(uids)
    messages = dict(reversed(list(make_messages(uids).items())))   # 插入顺序故意逆序

    progress, reports, _ = run(tmp_path, server, messages)

    assert server.body_fetches == [[uid] for uid in uids], server.body_fetches
    assert progress.backed == 130
    # report.index 是消息在传入 messages 列表中的位置，与取信顺序无关
    assert [rec["index"] for rec in reports] == list(range(130, 0, -1)), [r["index"] for r in reports]
    assert server.max_in_flight == 1, server.max_in_flight


def test_body_requests_carry_uid_and_body_peek_only(tmp_path):
    server = make_server([1, 2])
    run(tmp_path, server, make_messages([1, 2]))

    assert server.fetches == [("1", core.BODY_FETCH_ITEMS), ("2", core.BODY_FETCH_ITEMS)], server.fetches
    assert core.BODY_FETCH_ITEMS == "(UID INTERNALDATE BODY.PEEK[])"
    source = inspect.getsource(core)
    assert "1:*" not in source and "partial(" not in source
    assert "(INTERNALDATE RFC822)" not in source


def test_response_order_and_duplicate_uid_keep_one_write_per_message(tmp_path):
    server = make_server([1, 2, 3], reverse_responses=True, duplicate_uids={2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2, 3]))

    assert progress.backed == 3 and len(reports) == 3
    assert [rec["msg_id"] for rec in reports] == ["<1@x>", "<2@x>", "<3@x>"]
    assert mbox_ids(tmp_path) == ["<1@x>", "<2@x>", "<3@x>"]


def test_on_fetch_reports_one_duration_per_message_and_measures_fetch_only(tmp_path):
    durations: list[float] = []

    def slow_report(_record):
        time.sleep(0.05)

    server = make_server([1, 2])
    core.download_messages(server, "INBOX.mbox", make_messages([1, 2]), False, True, False,
                           tmp_path, False, False, NullLog(), foldername="INBOX",
                           report=slow_report, on_fetch=durations.append)

    assert len(durations) == 2 and all(ms >= 0 for ms in durations), durations
    assert max(durations) < 50, durations       # 报告回调里的 50 ms 不算进取信耗时


def test_the_inflight_fetch_is_published_before_the_request_and_cleared_after_it(tmp_path):
    """请求还在飞的这段时间里也要有读数可读：发出前发布声明字节，请求一终止就清空。"""
    sizes = {uid: uid * 100 for uid in range(1, 4)}
    seen: list[tuple[int, object]] = []
    progress = core.DownloadProgress()

    def watch(_server, uids):
        seen.append((uids[0], progress.inflight))

    server = make_server([1, 2, 3], sizes=sizes, body_hook=watch)
    run(tmp_path, server, make_messages([1, 2, 3], sizes), progress=progress)

    assert [uid for uid, _ in seen] == [1, 2, 3], seen
    assert [fetch.bytes for _, fetch in seen] == [100, 200, 300], seen   # 声明字节，不是实际取回的字节
    assert all(fetch.started_at <= core.time.monotonic() for _, fetch in seen)
    assert progress.inflight is None


def test_a_timed_out_fetch_leaves_no_inflight_and_is_still_the_longest(tmp_path):
    """超时结束的那封不留残值，也不该被忘掉：它没写盘，但耗时仍进最长单次取信。"""
    def time_out_slowly(_server, uids):
        time.sleep(0.2)
        return TimeoutError("The read operation timed out")

    server = make_server([1, 2], raise_body_hook=time_out_slowly)
    progress = core.DownloadProgress()

    with pytest.raises(core.FetchTimedOut):
        run(tmp_path, server, make_messages([1, 2]), progress=progress)

    assert progress.inflight is None
    # 本机 time.sleep(0.2) 在 Windows 粗时钟下只走出约 188 ms：只要求明显比正常取信慢
    assert progress.max_fetch_ms >= 100, progress.max_fetch_ms


# --- 失败矩阵 -------------------------------------------------------------------

def test_a_missing_uid_is_counted_missing_without_a_retry(tmp_path):
    server = make_server([1, 2], missing_uids={2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]))

    assert progress.backed == 1 and progress.fetch_failed == 1
    assert progress.fetch_failed_missing == 1
    assert progress.fetch_failed_no_bad == 0 and progress.fetch_failed_malformed == 0
    assert server.body_fetches == [[1], [2]], server.body_fetches
    assert [rec["index"] for rec in reports] == [1] and reports[0]["total"] == 2
    assert mbox_ids(tmp_path) == ["<1@x>"]


def test_a_rejected_request_is_retried_once_and_then_counted(tmp_path):
    server = make_server([1, 2], no_bad_uids={2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]))

    assert progress.backed == 1 and progress.fetch_failed == 1
    assert progress.fetch_failed_no_bad == 1
    assert server.body_fetches == [[1], [2], [2]], server.body_fetches
    assert mbox_ids(tmp_path) == ["<1@x>"]
    assert [rec["msg_id"] for rec in reports] == ["<1@x>"]


def test_a_rejected_request_that_succeeds_on_retry_is_backed(tmp_path):
    server = make_server([1, 2], fail_body_times=1)
    progress, _, _ = run(tmp_path, server, make_messages([1, 2]))

    assert server.body_fetches == [[1], [1], [2]], server.body_fetches
    assert progress.backed == 2 and progress.fetch_failed == 0


def test_a_malformed_response_is_counted_malformed(tmp_path):
    server = make_server([1, 2], malformed_uids={2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]))

    assert progress.backed == 1 and progress.fetch_failed == 1
    assert progress.fetch_failed_malformed == 1
    assert server.body_fetches == [[1], [2]], server.body_fetches
    assert [rec["msg_id"] for rec in reports] == ["<1@x>"]


def test_a_response_without_a_uid_is_malformed_not_missing(tmp_path):
    server = make_server([1, 2], unattributed_uids={2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]))

    assert progress.backed == 1 and progress.fetch_failed == 1
    assert progress.fetch_failed_malformed == 1 and progress.fetch_failed_missing == 0
    assert server.body_fetches == [[1], [2]], server.body_fetches
    assert [rec["msg_id"] for rec in reports] == ["<1@x>"]


def test_every_rejected_message_is_counted_and_is_not_a_folder_failure(tmp_path):
    """逐封取信没有「整批被拒」：每封各记一次 no_bad，文件夹照常收尾。"""
    server = make_server([1, 2], no_bad_uids={1, 2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]))

    assert server.body_fetches == [[1], [1], [2], [2]], server.body_fetches
    assert progress.backed == 0 and progress.fetch_failed == 2
    assert progress.fetch_failed_no_bad == 2
    assert reports == [] and mbox_ids(tmp_path) == []
    assert (tmp_path / "INBOX.mbox").read_bytes() == b""


def test_all_missing_uids_are_counted_missing(tmp_path):
    server = make_server([1, 2], missing_uids={1, 2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]))

    assert progress.backed == 0 and progress.fetch_failed == 2
    assert progress.fetch_failed_missing == 2
    assert reports == [] and mbox_ids(tmp_path) == []
    assert server.body_fetches == [[1], [2]], server.body_fetches


def test_mixed_buckets_are_each_counted_and_the_folder_continues(tmp_path):
    server = make_server([1, 2, 3], no_bad_uids={2}, missing_uids={3})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2, 3]))

    assert progress.backed == 1 and progress.fetch_failed == 2
    assert progress.fetch_failed_no_bad == 1 and progress.fetch_failed_missing == 1
    assert [rec["msg_id"] for rec in reports] == ["<1@x>"]
    assert server.body_fetches == [[1], [2], [2], [3]], server.body_fetches


def test_a_folder_warning_reports_only_the_failures_that_call_added(tmp_path, caplog):
    log = logging.getLogger("test.body_fetch.failure_delta")
    caplog.set_level(logging.WARNING, logger=log.name)
    progress = core.DownloadProgress()          # GUI shares one per account
    server = make_server([1, 2, 3], missing_uids={2, 3})

    run(tmp_path / "inbox", server, make_messages([1, 2]), progress=progress, log=log,
        filename="INBOX.mbox", foldername="INBOX")
    run(tmp_path / "sent", server, make_messages([1, 3]), progress=progress, log=log,
        filename="Sent.mbox", foldername="Sent")
    run(tmp_path / "sent-retry", server, make_messages([1, 3]), progress=progress, log=log,
        filename="Sent.mbox", foldername="Sent")

    warnings = [rec.getMessage() for rec in caplog.records if "could not be fetched" in rec.getMessage()]
    assert warnings == [
        "INBOX: 1 message(s) could not be fetched (missing=1, no_bad=0, malformed=0, timeout=0)",
        "Sent: 1 message(s) could not be fetched (missing=1, no_bad=0, malformed=0, timeout=0)",
    ], warnings
    assert progress.fetch_failed == 2


def test_a_retried_failure_that_succeeds_is_removed_from_the_count(tmp_path):
    progress = core.DownloadProgress()
    server = make_server([1, 2], missing_uids={2})
    messages = make_messages([1, 2])

    run(tmp_path / "first", server, messages, progress=progress)
    assert (progress.fetch_failed, progress.fetch_failed_missing) == (1, 1)

    server.missing_uids.clear()
    run(tmp_path / "retry", server, messages, progress=progress, written={"<1@x>"})

    assert progress.backed == 2
    assert progress.fetch_failed == 0
    assert progress.fetch_failed_missing == 0


def test_a_retried_failure_moves_to_its_new_bucket_without_double_counting(tmp_path):
    progress = core.DownloadProgress()
    server = make_server([1, 2], missing_uids={2})
    messages = make_messages([1, 2])

    run(tmp_path / "first", server, messages, progress=progress)
    assert (progress.fetch_failed, progress.fetch_failed_missing) == (1, 1)

    server.missing_uids.clear()
    server.no_bad_uids = {2}
    run(tmp_path / "retry", server, messages, progress=progress, written={"<1@x>"})

    assert progress.fetch_failed == 1
    assert progress.fetch_failed_missing == 0
    assert progress.fetch_failed_no_bad == 1


def test_an_aborted_attempts_failures_are_reported_once_by_the_retry(tmp_path, caplog):
    log = logging.getLogger("test.body_fetch.aborted_warning")
    caplog.set_level(logging.WARNING, logger=log.name)
    progress = core.DownloadProgress()
    aborted = False

    def drop_on_uid3(_server, uids):
        nonlocal aborted
        if 3 in uids and not aborted:
            aborted = True
            raise imaplib.IMAP4.abort("connection lost")

    server = make_server([1, 2, 3, 4, 5], missing_uids={1}, body_hook=drop_on_uid3)
    messages = make_messages([1, 2, 3, 4, 5])

    with pytest.raises(imaplib.IMAP4.abort):
        run(tmp_path / "first", server, messages, progress=progress, log=log)
    assert progress.fetch_failed == 1

    run(tmp_path / "retry", server, messages, progress=progress, log=log, written={"<2@x>"})

    warnings = [rec.getMessage() for rec in caplog.records if "could not be fetched" in rec.getMessage()]
    assert warnings == [
        "INBOX: 1 message(s) could not be fetched (missing=1, no_bad=0, malformed=0, timeout=0)",
    ], warnings
    assert progress.fetch_failed == 1 and progress.backed == 4


def test_folders_sharing_an_output_name_count_their_failures_separately(tmp_path, caplog):
    """A/B 与 A.B 都输出 A.B.mbox，但失败按文件夹身份计，不互相掩盖。"""
    log = logging.getLogger("test.body_fetch.folder_identity")
    caplog.set_level(logging.WARNING, logger=log.name)
    progress = core.DownloadProgress()
    server = make_server([1, 2], missing_uids={2})

    run(tmp_path / "a", server, make_messages([1, 2]), progress=progress, log=log,
        filename="A.B.mbox", foldername="A/B")
    run(tmp_path / "b", server, make_messages([1, 2]), progress=progress, log=log,
        filename="A.B.mbox", foldername="A.B")

    warnings = [rec.getMessage() for rec in caplog.records if "could not be fetched" in rec.getMessage()]
    assert warnings == [
        "A/B: 1 message(s) could not be fetched (missing=1, no_bad=0, malformed=0, timeout=0)",
        "A.B: 1 message(s) could not be fetched (missing=1, no_bad=0, malformed=0, timeout=0)",
    ], warnings
    assert progress.fetch_failed == 2


# --- 正文取信超时（socket 读超时）-------------------------------------------------

def test_a_message_that_times_out_is_abandoned_and_counted_as_timeout(tmp_path, caplog):
    """读超时的那封记 timeout 并本轮跳过；其余照常写完，文件夹不判失败。"""
    log = logging.getLogger("test.body_fetch.timeout_give_up")
    caplog.set_level(logging.WARNING, logger=log.name)
    messages = make_messages([1, 2])
    server = make_server([1, 2], raise_body_hook=timeout_on([2]))
    progress = core.DownloadProgress()

    progress, written = run_until_stable(tmp_path, server, messages, progress, log)

    assert server.body_fetches == [[1], [2]], server.body_fetches
    assert written == {"<1@x>"} and mbox_ids(tmp_path) == ["<1@x>"]
    assert (progress.backed, progress.fetch_failed) == (1, 1)
    assert progress.fetch_failed_timeout == 1
    assert progress.failures == {("INBOX", "<2@x>"): "timeout"}
    assert progress.gave_up == {"<2@x>"}
    warnings = [rec.getMessage() for rec in caplog.records if "could not be fetched" in rec.getMessage()]
    assert warnings == [
        "INBOX: 1 message(s) could not be fetched (missing=0, no_bad=0, malformed=0, timeout=1)",
    ], warnings


def test_a_given_up_message_is_not_requested_again_in_the_same_run(tmp_path):
    """本轮已放弃的那封即使再次出现在待备份里也不重发请求（imaplib 读超时后不可信）。"""
    server = make_server([1, 2], raise_body_hook=timeout_on([2]))
    progress = core.DownloadProgress()
    written: set[str] = set()

    with pytest.raises(core.FetchTimedOut):
        run(tmp_path, server, make_messages([1, 2]), progress=progress, written=written)
    server.raise_body_hook = None

    run(tmp_path, server, make_messages([1, 2]), progress=progress, written=written)

    assert server.body_fetches == [[1], [2]], server.body_fetches
    assert (progress.backed, progress.fetch_failed_timeout) == (1, 1)


def test_an_abandoned_message_that_succeeds_in_a_later_run_clears_the_timeout_bucket(tmp_path):
    """放弃只活一轮：下次运行从新的进度出发，同一封正常取回。"""
    progress = core.DownloadProgress()
    messages = make_messages([1, 2])
    server = make_server([1, 2], raise_body_hook=timeout_on([2]))

    run_until_stable(tmp_path / "first", server, messages, progress)
    assert (progress.fetch_failed, progress.fetch_failed_timeout) == (1, 1)

    server.raise_body_hook = None
    pending = {"<2@x>": messages["<2@x>"]}      # 下次运行按本地快照只算缺的那封
    fresh, written = run_until_stable(tmp_path / "retry", server, pending)

    assert written == {"<2@x>"}
    assert fresh.backed == 1 and fresh.fetch_failed == 0


@pytest.mark.parametrize("exc_type", [imaplib.IMAP4.abort, OSError])
def test_connection_error_propagates_without_writing_the_message(tmp_path, exc_type):
    server = make_server([1, 2], raise_body=exc_type("connection lost"))
    progress = core.DownloadProgress()

    with pytest.raises(exc_type):
        run(tmp_path, server, make_messages([1, 2]), progress=progress)

    assert server.body_fetches == [[1]], server.body_fetches
    assert progress.backed == 0
    assert (tmp_path / "INBOX.mbox").read_bytes() == b""


def test_write_error_is_a_backup_write_error_not_an_oserror(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    server = make_server([1])

    with pytest.raises(core.BackupWriteError) as info:
        core.download_messages(server, "INBOX.mbox", make_messages([1]), False, True, False,
                               blocker, False, True, NullLog(), foldername="INBOX")
    assert not isinstance(info.value, OSError)


def test_report_fires_once_per_written_message_and_failures_leave_gaps(tmp_path):
    server = make_server([1, 2, 3], missing_uids={2})
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2, 3]), verbose=1)

    assert [rec["index"] for rec in reports] == [1, 3], reports
    assert all(rec["total"] == 3 and rec["msg_id"] != "<2@x>" for rec in reports)
    assert all(rec["size"] > 0 for rec in reports)
    assert progress.backed == 2 and progress.fetch_failed == 1


# --- 停止 -----------------------------------------------------------------------

def test_stop_before_the_first_message_sends_no_request(tmp_path):
    server = make_server([1, 2])
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]), should_stop=lambda: True)

    assert progress.stopped and progress.fetch_failed == 0 and progress.backed == 0
    assert server.body_fetches == [] and reports == []
    assert (tmp_path / "INBOX.mbox").read_bytes() == b""


def test_stop_during_an_in_flight_fetch_discards_it(tmp_path):
    stop = threading.Event()
    server = make_server([1, 2], body_hook=lambda _srv, _uids: stop.set())
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2]), should_stop=stop.is_set)

    assert server.body_fetches == [[1]], server.body_fetches
    assert progress.stopped and progress.backed == 0 and progress.fetch_failed == 0
    assert reports == [] and (tmp_path / "INBOX.mbox").read_bytes() == b""


def test_stop_after_a_message_write_keeps_that_message(tmp_path):
    server = make_server([1, 2, 3])
    reports = []
    progress, reports, _ = run(tmp_path, server, make_messages([1, 2, 3]), reports=reports,
                               should_stop=lambda: len(reports) >= 1)

    assert server.body_fetches == [[1]], server.body_fetches
    assert progress.stopped and progress.backed == 1 and len(reports) == 1


def test_empty_messages_returns_the_caller_progress_without_requests(tmp_path):
    server = make_server([1])
    progress = core.DownloadProgress()

    result, reports, fetch_ms = run(tmp_path, server, {}, progress=progress)

    assert result is progress
    assert server.body_fetches == [] and reports == [] and fetch_ms == []
    assert not (tmp_path / "INBOX.mbox").exists()
