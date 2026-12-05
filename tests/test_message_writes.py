"""Interrupted output must not count as a backed-up message."""
import errno
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from test_scan_index import db_rows, open_index

import imapbackup312 as core
from fakes import UidFetchServer

LOG = logging.getLogger(__name__)
MBOX = "acct/INBOX.mbox"
EML = "acct/INBOX"
RAW = {uid: f"Message-Id: <{uid}@example.test>\r\n\r\nBody {uid}\r\n".encode() for uid in (1, 2, 3)}
REMOTE = {f"<{uid}@example.test>": (uid, len(raw)) for uid, raw in RAW.items()}
FIRST, SECOND, THIRD = REMOTE


def unexpected_reconnect():
    pytest.fail("local write error must not reconnect")


def _interrupt_write(root, phase, folder):
    """Child process only: exit without letting the writer run any cleanup."""
    patch = pytest.MonkeyPatch()
    if phase == "eml":
        def abort_publish(_source, _destination):
            os._exit(23)

        patch.setattr(Path, "replace", abort_publish)
        core.download_messages(UidFetchServer(RAW), EML, {SECOND: REMOTE[SECOND]}, False, True, False,
                               None, False, True, LOG, eml_dir=root / EML, foldername=folder)
        return

    open_file = Path.open

    class InterruptedAppend:
        def __init__(self, file):
            self.file = file

        def __getattr__(self, name):
            return getattr(self.file, name)

        def write(self, data):
            if phase == "partial":
                cutoff = data.index(b"\n\n", data.index(b"Message-Id:")) + 2
                self.file.write(data[:cutoff])
            elif phase == "complete":
                self.file.write(data)
            elif phase in {"publishing", "published"}:
                if not data.startswith(b"From nobody "):
                    return self.file.write(data)
                self.file.write(data[:6] if phase == "publishing" else data)
            os._exit(23)

    def open_with_interruption(path, mode="r", *args, **kwargs):
        file = open_file(path, mode, *args, **kwargs)
        return InterruptedAppend(file) if path == root / MBOX and mode == "r+b" else file

    patch.setattr(Path, "open", open_with_interruption)
    core.download_messages(UidFetchServer(RAW), MBOX, {SECOND: REMOTE[SECOND]}, False, True, False,
                           root, False, True, LOG)


def interrupt_write(root, phase, folder="INBOX"):
    script = "import sys; from pathlib import Path; from test_message_writes import _interrupt_write; " \
             "_interrupt_write(Path(sys.argv[1]), sys.argv[2], sys.argv[3])"
    tests_dir = Path(__file__).resolve().parent
    result = subprocess.run([sys.executable, "-c", script, str(root), phase, folder], cwd=tests_dir.parent,
                            env={**os.environ, "PYTHONPATH": str(tests_dir)}, capture_output=True, timeout=20)
    assert result.returncode == 23, result.stderr


def test_mbox_process_exit_recovers_partial_append_before_dedupe(tmp_path):
    start = {FIRST: REMOTE[FIRST]}
    core.download_messages(UidFetchServer(RAW), MBOX, start, False, True, False, tmp_path, False, True, LOG)
    target = tmp_path / MBOX
    original = target.read_bytes()
    interrupt_write(tmp_path, "partial")
    damaged = target.read_bytes()
    assert damaged.startswith(original) and b"Message-Id: <2@example.test>" in damaged and b"Body 2" not in damaged

    mbox, _ = core.local_snapshots(None, tmp_path, None, "acct", "INBOX", MBOX, EML,
                                   overwrite=False, nospinner=True, quiet=True, log=LOG)
    assert target.read_bytes() == original
    assert mbox == {FIRST: FIRST}
    assert set(core.pending_messages(REMOTE, mbox)) == {SECOND, THIRD}


@pytest.mark.parametrize("phase", ["before", "partial", "complete", "publishing", "published"])
def test_mbox_restart_checks_pending_record_before_using_index_and_retries_only_missing_format(tmp_path, phase):
    first = {FIRST: REMOTE[FIRST]}
    eml_dir = tmp_path / EML
    core.download_messages(UidFetchServer(RAW), MBOX, first, False, True, False, tmp_path, False, True, LOG,
                           eml_dir=eml_dir)
    target = tmp_path / MBOX
    original = target.read_bytes()
    complete = phase in {"complete", "publishing", "published"}
    if not complete:
        (eml_dir / "second.eml").write_bytes(RAW[2])

    index = open_index()
    try:
        assert index.local_mbox_ids(tmp_path, "acct", "INBOX", MBOX, False, True, True, LOG) == {FIRST: FIRST}
        interrupt_write(tmp_path, phase)
        interrupted = target.read_bytes()
        with pytest.raises(OSError, match="pending append"):
            index.local_mbox_ids(tmp_path, "acct", "INBOX", MBOX, False, True, True, LOG)

        mbox, eml = core.local_snapshots(index, tmp_path, tmp_path, "acct", "INBOX", MBOX, EML,
                                        overwrite=False, nospinner=True, quiet=True, log=LOG)
        restored = target.read_bytes()
        if complete:
            assert restored.startswith(original + b"From nobody ")
            assert restored[len(original) + 16:] == interrupted[len(original) + 16:]
        else:
            assert restored == original
        assert mbox == ({FIRST: FIRST, SECOND: SECOND} if complete else {FIRST: FIRST})
        assert eml == ({FIRST: FIRST} if complete else {FIRST: FIRST, SECOND: SECOND})

        server = UidFetchServer(RAW)
        pending = core.pending_messages({FIRST: REMOTE[FIRST], SECOND: REMOTE[SECOND]}, mbox, eml)
        retry = core.download_messages(server, MBOX, pending, False, True, False, tmp_path, False, True, LOG,
                                       eml_dir=eml_dir, skip_mbox=mbox, skip_eml=eml)
        assert server.body_fetches == [[2]]
        if complete:
            assert target.read_bytes() == restored and retry.mbox_bytes_written == 0
            assert retry.eml_bytes_written == len(RAW[2])
        else:
            assert target.read_bytes().startswith(original) and retry.eml_bytes_written == 0
            assert retry.mbox_bytes_written > 0
        assert target.read_bytes().count(b"Message-Id: <2@example.test>") == 1
        assert sorted(path.read_bytes() for path in eml_dir.rglob("*.eml")) == [RAW[1], RAW[2]]
        assert not list(tmp_path.glob(".imapbackup-mbox/*.mbox-pending"))
    finally:
        index.close()


@pytest.mark.parametrize(("change", "reason"), [
    ("record", "invalid append record"), ("replaced", "file identity"),
    ("extended", "size does not match"), ("corrupted", "bytes do not match"), ("stale", "tail does not match"),
])
def test_mbox_recovery_refuses_ambiguous_state_without_changing_files(tmp_path, change, reason):
    interrupt_write(tmp_path, "complete" if change == "corrupted" else "partial")
    target = tmp_path / MBOX
    (record,) = tmp_path.glob(".imapbackup-mbox/*.mbox-pending")
    if change == "record":
        record.write_bytes(b"malformed record\n")
    elif change == "replaced":
        replacement = target.with_suffix(".replacement")
        replacement.write_bytes(target.read_bytes())
        replacement.replace(target)
    elif change == "extended":
        with target.open("ab") as mailbox:
            mailbox.write(b"Unexpected bytes" * 8)
    elif change == "corrupted":
        target.write_bytes(target.read_bytes().replace(b"Body 2", b"Body ?"))
    elif change == "stale":
        target.write_bytes(b"From nobody Mon Jan  1 00:00:00 2024\nMessage-Id: <3@x>\n\nx\n\n")

    original = target.read_bytes(), record.read_bytes()
    with pytest.raises(core.BackupWriteError, match=reason):
        core.local_snapshots(None, tmp_path, None, "acct", "INBOX", MBOX, EML,
                             overwrite=False, nospinner=True, quiet=True, log=LOG)
    with pytest.raises(OSError, match="pending append"):
        core.scan_file(MBOX, False, True, tmp_path, True, LOG)
    server = UidFetchServer(RAW)
    with pytest.raises(core.BackupWriteError, match="pending append"):
        core.download_messages(server, MBOX, REMOTE, False, True, False, tmp_path, False, True, LOG)
    assert server.body_fetches == []
    assert (target.read_bytes(), record.read_bytes()) == original


def test_pending_mbox_in_previous_location_is_not_repaired_or_used_for_dedupe(tmp_path):
    previous = tmp_path / "previous"
    interrupt_write(previous, "partial")
    target = previous / MBOX
    (record,) = previous.glob(".imapbackup-mbox/*.mbox-pending")
    contents = target.read_bytes(), record.read_bytes()
    for index in (None, open_index()):
        try:
            with pytest.raises(OSError, match="pending append"):
                core.local_snapshots(index, tmp_path / "current", None, "acct", "INBOX", MBOX, EML,
                                     overwrite=False, nospinner=True, quiet=True, log=LOG, previous_basedir=previous)
        finally:
            if index is not None:
                index.close()
    assert not (tmp_path / "current").exists()
    assert (target.read_bytes(), record.read_bytes()) == contents


def test_previous_location_alias_blocks_mutation(tmp_path, monkeypatch):
    current, previous = tmp_path / "current", tmp_path / "previous"
    previous.mkdir()
    interrupt_write(current, "partial")
    interrupt_write(current, "eml")
    mailbox = current / MBOX
    (temporary,) = (current / EML).rglob("*.tmp")
    before = mailbox.read_bytes(), temporary.read_bytes()
    samefile = Path.samefile
    monkeypatch.setattr(Path, "samefile",
                        lambda self, other: (self == current and other == previous) or samefile(self, other))

    with pytest.raises(OSError, match="同一个目录"):
        core.local_snapshots(None, current, current, "acct", "INBOX", MBOX, EML,
                             overwrite=False, nospinner=True, quiet=True, log=LOG,
                             previous_basedir=previous, previous_eml_root=previous)
    assert (mailbox.read_bytes(), temporary.read_bytes()) == before


def test_mbox_records_do_not_collide_with_thunderbird_outputs(tmp_path):
    interrupt_write(tmp_path, "partial")
    (record,) = tmp_path.glob(".imapbackup-mbox/*.mbox-pending")
    recovery = record.read_bytes()
    name = f"acct/{record.name}"
    core.download_messages(UidFetchServer(RAW), name, {FIRST: REMOTE[FIRST]}, True, True, True,
                           tmp_path, False, True, LOG)
    assert record.read_bytes() == recovery
    assert core.scan_file(name, False, True, tmp_path, True, LOG) == {FIRST: FIRST}


def test_explicit_cli_overwrite_can_replace_an_unresolved_mbox(tmp_path):
    interrupt_write(tmp_path, "partial")
    (record,) = tmp_path.glob(".imapbackup-mbox/*.mbox-pending")
    record.write_bytes(b"ambiguous\n")
    local, _ = core.local_snapshots(None, tmp_path, None, "acct", "INBOX", MBOX, EML,
                                    overwrite=True, nospinner=True, quiet=True, log=LOG)
    server = UidFetchServer(RAW)
    core.download_messages(server, MBOX, core.pending_messages({FIRST: REMOTE[FIRST]}, local), True, True, False,
                           tmp_path, False, True, LOG)
    assert server.body_fetches == [[1]] and not record.exists()
    assert core.scan_file(MBOX, False, True, tmp_path, True, LOG) == {FIRST: FIRST}


def test_mbox_write_rejects_hardlinked_output_before_fetch(tmp_path):
    core.download_messages(UidFetchServer(RAW), MBOX, {FIRST: REMOTE[FIRST]}, False, True, False,
                           tmp_path, False, True, LOG)
    mailbox = tmp_path / MBOX
    alias = mailbox.with_name("Alias.mbox")
    os.link(mailbox, alias)
    original = mailbox.read_bytes()
    server = UidFetchServer(RAW)
    with pytest.raises(core.BackupWriteError, match="single link"):
        core.download_messages(server, MBOX, {SECOND: REMOTE[SECOND]}, False, True, False,
                               tmp_path, False, True, LOG)
    assert server.body_fetches == [] and mailbox.read_bytes() == alias.read_bytes() == original


def test_mbox_record_cleanup_failure_counts_bytes_and_retries_without_duplication(tmp_path, monkeypatch):
    failure = PermissionError("could not remove append record")
    real_unlink = Path.unlink
    progress = core.DownloadProgress()

    def fail_pending_unlink(path, *args, **kwargs):
        if path.suffix == ".mbox-pending":
            raise failure
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_pending_unlink)
        with pytest.raises(core.BackupWriteError) as caught:
            core.download_messages(UidFetchServer(RAW), MBOX, {FIRST: REMOTE[FIRST]}, False, True, False,
                                   tmp_path, False, True, LOG, progress=progress)
    assert caught.value.__cause__ is failure
    mailbox = tmp_path / MBOX
    written = mailbox.read_bytes()
    assert progress.mbox_bytes_written == len(written)
    local, _ = core.local_snapshots(None, tmp_path, None, "acct", "INBOX", MBOX, EML,
                                    overwrite=False, nospinner=True, quiet=True, log=LOG)
    assert local == {FIRST: FIRST} and mailbox.read_bytes() == written


def test_backup_preparation_cleans_only_abandoned_eml_in_selected_current_folder(tmp_path):
    current = tmp_path / "current"
    previous = tmp_path / "previous"
    interrupt_write(current, "eml")
    (temporary,) = (current / EML).rglob("*.tmp")
    interrupt_write(current, "eml", folder="Another folder with the same mapped path")
    (other_folder_temp,) = set((current / EML).rglob("*.tmp")) - {temporary}
    bucket = temporary.parent.name
    kept = [temporary.parent / "my-draft.tmp",
            temporary.parent / ".imapbackup-abcd1234.tmp",
            temporary.with_name(temporary.name.rsplit("-", 1)[0] + "-draft.tmp"),
            current / "acct/Unselected" / bucket / temporary.name,
            previous / EML / bucket / temporary.name]
    for path in kept:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(RAW[1])
    published = temporary.parent / "first.eml"
    published.write_bytes(RAW[1])

    assert core.scan_eml_dir(current / EML, False, True, True, LOG) == {FIRST: FIRST}
    assert temporary.is_file()
    _, eml = core.local_snapshots(None, None, current, "acct", "INBOX", MBOX, EML,
                                  overwrite=False, nospinner=True, quiet=True, log=LOG, previous_eml_root=previous)
    assert eml == {FIRST: FIRST}
    assert not temporary.exists()
    assert all(path.read_bytes() == RAW[1] for path in [published, *kept])
    assert other_folder_temp.read_bytes() == RAW[2]


def test_eml_cleanup_leaves_an_active_writer_alone(tmp_path, monkeypatch):
    eml_dir = tmp_path / EML
    real_replace = Path.replace

    def scan_before_publish(temporary, target):
        _, eml = core.local_snapshots(None, None, tmp_path, "acct", "INBOX", MBOX, EML,
                                      overwrite=False, nospinner=True, quiet=True, log=LOG)
        assert eml == {}
        assert temporary.read_bytes() == RAW[1]
        return real_replace(temporary, target)

    monkeypatch.setattr(Path, "replace", scan_before_publish)
    core.download_messages(UidFetchServer(RAW), EML, {FIRST: REMOTE[FIRST]}, False, True, False,
                           None, False, True, LOG, eml_dir=eml_dir, foldername="INBOX")
    (saved,) = eml_dir.rglob("*.eml")
    assert saved.read_bytes() == RAW[1]


def test_eml_cleanup_leaves_hardlinks_and_warns_without_blocking_on_unlink_failure(tmp_path, monkeypatch, caplog):
    interrupt_write(tmp_path, "eml")
    (temporary,) = (tmp_path / EML).rglob("*.tmp")
    bucket = temporary.parent
    other_bucket = bucket.with_name("2000-01")
    other_bucket.mkdir()
    protected = other_bucket / temporary.name
    harmless = tmp_path / "untouched"
    harmless.write_bytes(RAW[1])
    os.link(harmless, protected)
    real_unlink = Path.unlink

    def deny_cleanup(path, *args, **kwargs):
        if path == temporary:
            raise PermissionError("injected cleanup failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny_cleanup)
    _, eml = core.local_snapshots(None, None, tmp_path, "acct", "INBOX", MBOX, EML,
                                  overwrite=False, nospinner=True, quiet=True, log=LOG)
    assert eml == {} and temporary.read_bytes() == RAW[2]
    assert protected.read_bytes() == harmless.read_bytes() == RAW[1]
    assert any(str(temporary) in record.message and "injected cleanup failure" in record.message for record in caplog.records)


@pytest.mark.parametrize(("phase", "failed_message"), [
    ("write", FIRST), ("write", SECOND), ("short-write", SECOND), ("flush", SECOND), ("rollback", SECOND),
])
def test_mbox_failure_keeps_complete_outputs(tmp_path, monkeypatch, caplog, phase, failed_message):
    target = tmp_path / MBOX
    eml_dir = tmp_path / EML
    eml_dir.mkdir(parents=True)
    existing_eml = eml_dir / "second.eml"
    existing_eml.write_bytes(RAW[2])
    server = UidFetchServer(RAW)
    real_open = Path.open
    failure = OSError(errno.ENOSPC, f"injected {phase} failure")
    rollback_failure = PermissionError(errno.EACCES, "injected truncate failure")
    fail_uid = REMOTE[failed_message][0]
    prefix = []
    reports = []
    progress = core.DownloadProgress()

    class FailingAppend:
        def __init__(self, file):
            self.file = file

        def __getattr__(self, name):
            return getattr(self.file, name)

        def write(self, data):
            if phase != "flush" and f"Message-Id: {failed_message}".encode() in data:
                cutoff = data.index(b"\n\n", data.index(b"Message-Id:")) + 2
                count = self.file.write(data[:cutoff])
                if phase == "short-write":
                    return count
                raise failure
            return self.file.write(data)

        def flush(self):
            self.file.flush()
            if phase == "flush" and len(server.body_fetches) == fail_uid:
                raise failure

        def truncate(self, offset):
            if phase == "rollback":
                raise rollback_failure
            return self.file.truncate(offset)

    def open_file(path, mode="r", *args, **kwargs):
        file = real_open(path, mode, *args, **kwargs)
        return FailingAppend(file) if path == target and mode == "r+b" else file

    index = open_index()

    def download(conn):
        return core.download_messages(conn, MBOX, REMOTE, False, True, False, tmp_path, False, False, LOG,
                                      eml_dir=eml_dir, skip_eml={SECOND}, report=reports.append,
                                      on_fetch=lambda _: prefix.append(target.read_bytes()), progress=progress,
                                      index_mbox=index.writer("mbox", tmp_path, "acct", "INBOX", MBOX))

    try:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", open_file)
            with pytest.raises(core.BackupWriteError) as caught:
                core.run_with_reconnect(server, unexpected_reconnect, download, should_stop=None, log=LOG)

        if phase == "short-write":
            assert "Short write" in str(caught.value)
        else:
            assert caught.value.__cause__ is failure
        assert server.body_fetches == [[uid] for uid in range(1, fail_uid + 1)]
        backed = [FIRST] if fail_uid == 2 else []
        assert len(prefix) == len(backed)
        original = prefix[0] if prefix else b""
        assert [record["msg_id"] for record in reports] == backed
        assert progress.backed == len(backed) and progress.mbox_bytes_written == len(original)
        assert progress.eml_bytes_written == (len(RAW[1]) if backed else 0)
        assert db_rows("SELECT msg_id FROM message") == [(mid,) for mid in backed]
        assert existing_eml.read_bytes() == RAW[2]
        if phase == "rollback":
            assert target.read_bytes().startswith(original) and SECOND.encode() in target.read_bytes()
            assert any(record.levelno == logging.CRITICAL and str(target) in record.message
                       and str(rollback_failure) in record.message for record in caplog.records)
            fresh = open_index()
            try:
                with pytest.raises(OSError, match="needs repair"):
                    fresh.local_mbox_ids(tmp_path, "acct", "INBOX", MBOX, False, True, True, LOG)
                with pytest.raises(OSError, match="needs repair"):
                    core.scan_file(MBOX, False, True, tmp_path, True, LOG)
                server = UidFetchServer(RAW)
                with pytest.raises(core.BackupWriteError, match="needs repair"):
                    download(server)
                assert server.body_fetches == []
            finally:
                fresh.close()
        else:
            assert target.read_bytes() == original
            mbox = index.local_mbox_ids(tmp_path, "acct", "INBOX", MBOX, False, True, True, LOG)
            eml = index.local_eml_ids(tmp_path, "acct", "INBOX", EML, False, True, True, LOG)
            assert mbox == {mid: mid for mid in backed}
            assert eml == {mid: mid for mid in [*backed, SECOND]}
            server = UidFetchServer(RAW)
            retry = core.download_messages(server, MBOX, core.pending_messages(REMOTE, mbox, eml),
                                           False, True, False, tmp_path, False, True, LOG,
                                           eml_dir=eml_dir, skip_mbox=mbox, skip_eml=eml)
            assert server.body_fetches == [[uid] for uid in range(fail_uid, 4)]
            assert len(list(eml_dir.rglob("*.eml"))) == 3
            assert existing_eml.read_bytes() == RAW[2]
            assert retry.eml_bytes_written == sum(len(RAW[REMOTE[mid][0]]) for mid in (FIRST, THIRD) if mid not in backed)
            assert retry.mbox_bytes_written == target.stat().st_size - len(original)
            assert core.scan_file(MBOX, False, True, tmp_path, True, LOG) == {mid: mid for mid in REMOTE}
    finally:
        index.close()


@pytest.mark.parametrize("cannot_save_flag", [False, True])
def test_mbox_close_failure_blocks_cached_dedupe(tmp_path, monkeypatch, cannot_save_flag):
    target = tmp_path / MBOX
    real_open = Path.open
    failure = OSError(errno.EIO, "deferred write error on close")

    def open_file(path, mode="r", *args, **kwargs):
        file = real_open(path, mode, *args, **kwargs)
        if path == target and mode == "r+b":
            close = file.close

            def fail_close():
                close()
                raise failure

            monkeypatch.setattr(file, "close", fail_close)
        return file

    monkeypatch.setattr(Path, "open", open_file)
    real_touch = Path.touch

    def fail_flag(path, *args, **kwargs):
        if cannot_save_flag and path.suffix == ".mbox-repair":
            raise PermissionError("injected repair flag failure")
        return real_touch(path, *args, **kwargs)

    monkeypatch.setattr(Path, "touch", fail_flag)
    index = open_index()
    try:
        with pytest.raises(core.BackupWriteError) as caught:
            core.download_messages(UidFetchServer(RAW), MBOX, {FIRST: REMOTE[FIRST]}, False, True, False,
                                   tmp_path, False, True, LOG,
                                   index_mbox=index.writer("mbox", tmp_path, "acct", "INBOX", MBOX))
        assert caught.value.__cause__ is failure
        with pytest.raises(OSError, match="pending append" if cannot_save_flag else "needs repair"):
            index.local_mbox_ids(tmp_path, "acct", "INBOX", MBOX, False, True, True, LOG)
    finally:
        index.close()


@pytest.mark.parametrize("phase", ["write", "close", "publish", "cleanup"])
def test_eml_failure_preserves_mbox_and_retries_only_eml(tmp_path, monkeypatch, caplog, phase):
    failure = OSError(errno.ENOSPC, f"injected eml {phase} failure")
    create_temporary_file = tempfile.NamedTemporaryFile
    real_replace = Path.replace
    real_unlink = Path.unlink
    eml_dir = tmp_path / EML
    only_first = {FIRST: REMOTE[FIRST]}

    class FailingTemporaryFile:
        def __init__(self, file):
            self.file = file
            self.name = file.name

        def __enter__(self):
            self.file.__enter__()
            return self

        def __exit__(self, *exc_info):
            self.file.__exit__(*exc_info)
            if phase == "close":
                raise failure

        def write(self, data):
            if phase in {"write", "cleanup"}:
                self.file.write(data.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n")
                raise failure
            return self.file.write(data)

    def temporary_file(*args, **kwargs):
        file = create_temporary_file(*args, **kwargs)
        return FailingTemporaryFile(file) if Path(file.name).is_relative_to(eml_dir) else file

    def fail_publish(source, destination):
        if destination.suffix != ".eml":
            return real_replace(source, destination)
        assert source.parent == destination.parent
        assert source.read_bytes() == RAW[1]
        raise failure

    def deny_temporary_cleanup(path, *args, **kwargs):
        if path.is_relative_to(eml_dir) and path.suffix == ".tmp":
            raise PermissionError("injected temporary file lock")
        return real_unlink(path, *args, **kwargs)

    index = open_index()
    progress = core.DownloadProgress()
    server = UidFetchServer(RAW)
    reports = []

    def download(conn):
        return core.download_messages(conn, MBOX, only_first, False, True, False, tmp_path, False, False, LOG,
                                      eml_dir=eml_dir, progress=progress, report=reports.append,
                                      index_mbox=index.writer("mbox", tmp_path, "acct", "INBOX", MBOX),
                                      index_eml=index.writer("eml", tmp_path, "acct", "INBOX", EML))

    try:
        with monkeypatch.context() as patch:
            if phase == "publish":
                patch.setattr(Path, "replace", fail_publish)
            else:
                patch.setattr(tempfile, "NamedTemporaryFile", temporary_file)
            if phase == "cleanup":
                patch.setattr(Path, "unlink", deny_temporary_cleanup)
            with pytest.raises(core.BackupWriteError) as caught:
                core.run_with_reconnect(server, unexpected_reconnect, download, should_stop=None, log=LOG)

        assert caught.value.__cause__ is failure
        assert server.body_fetches == [[1]]
        files = [path for path in eml_dir.rglob("*") if path.is_file()]
        if phase == "cleanup":
            (abandoned,) = files
            assert abandoned.suffix == ".tmp"
            assert any("injected temporary file lock" in record.message and str(abandoned) in record.message
                       for record in caplog.records)
        else:
            assert files == []
        assert db_rows("SELECT msg_id FROM eml_file") == []
        assert not reports and progress.backed == 0
        mbox_bytes = (tmp_path / MBOX).read_bytes()
        assert b"Body 1\n\n" in mbox_bytes
        assert (progress.mbox_bytes_written, progress.eml_bytes_written) == (len(mbox_bytes), 0)

        mbox = index.local_mbox_ids(tmp_path, "acct", "INBOX", MBOX, False, True, True, LOG)
        eml = index.local_eml_ids(tmp_path, "acct", "INBOX", EML, False, True, True, LOG)
        assert mbox == {FIRST: FIRST} and eml == {}
        server = UidFetchServer(RAW)
        retry = core.download_messages(server, MBOX, core.pending_messages(only_first, mbox, eml),
                                       False, True, False, tmp_path, False, True, LOG,
                                       eml_dir=eml_dir, skip_mbox=mbox, skip_eml=eml)
        assert server.body_fetches == [[1]]
        assert (tmp_path / MBOX).read_bytes() == mbox_bytes
        (saved,) = eml_dir.rglob("*.eml")
        assert saved.read_bytes() == RAW[1]
        assert (retry.mbox_bytes_written, retry.eml_bytes_written) == (0, len(RAW[1]))
        assert retry.backed == 1 and retry.done_bytes == len(RAW[1])
    finally:
        index.close()


@pytest.mark.parametrize("strict", [False, True])
def test_eml_scans_and_index_ignore_abandoned_temporary_file(tmp_path, strict):
    folder = tmp_path / EML / "2024-05"
    folder.mkdir(parents=True)
    (folder / "first.eml").write_bytes(RAW[1])
    temporary = folder / ".imapbackup-abcd1234.tmp"
    temporary.write_bytes(b"Message-Id: <2@example.test>\r\n\r\nPartial body")

    stats = core.IndexStats()
    index = open_index(stats)
    try:
        expected = {FIRST: FIRST}
        assert core.scan_eml_dir(tmp_path / EML, False, True, True, LOG, strict=strict) == expected
        assert index.local_eml_ids(tmp_path, "acct", "INBOX", EML, False, True, True, LOG, strict=strict) == expected
        assert db_rows("SELECT relpath FROM eml_file") == [("2024-05/first.eml",)]

        temporary.write_bytes(b"Message-Id: <2@example.test>\r\n\r\nStill not published")
        assert index.local_eml_ids(tmp_path, "acct", "INBOX", EML, False, True, True, LOG, strict=strict) == expected
        assert stats.hits == 1
        assert temporary.is_file()
    finally:
        index.close()
