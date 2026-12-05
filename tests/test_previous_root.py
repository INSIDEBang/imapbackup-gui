"""只读旧备份位置：按格式跨位置联合判重，失败绝不伪装成空集合。"""
from pathlib import Path

import pytest
from test_incremental_per_format import REMOTE, download, eml_files, mbox_ids
from test_scan_index import db_rows, open_index, write_eml, write_mbox

import imapbackup312 as core
from fakes import NullLog

LOG = NullLog()


def dual_scan(current: Path, previous: Path | None = None, *, mbox=True, eml=True, index=None):
    return core.local_snapshots(
        index, current if mbox else None, current if eml else None,
        "acct", "INBOX", "acct/INBOX.mbox", "acct/INBOX", overwrite=False,
        nospinner=True, quiet=True, log=LOG,
        previous_basedir=previous if mbox and previous is not None else None,
        previous_eml_root=previous if eml and previous is not None else None)


def snapshot(root: Path):
    return {p.relative_to(root).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in root.rglob("*")}


def test_previous_eml_skips_single_format_and_writes_nothing(tmp_path):
    current, previous = tmp_path / "current", tmp_path / "previous"
    write_eml(previous / "acct/INBOX", "one.eml", "<1@x>")
    write_eml(previous / "acct/INBOX", "two.eml", "<2@x>")
    write_eml(previous / "acct/INBOX", "three.eml", "<3@x>")
    before = snapshot(previous)
    local_mbox, local_eml = dual_scan(current, previous, mbox=False)
    assert local_mbox is None and set(local_eml) == set(REMOTE)
    assert core.pending_messages(REMOTE, local_mbox, local_eml) == {}
    assert snapshot(previous) == before and not current.exists()


def test_previous_eml_dual_format_fetches_once_and_only_writes_current_mbox(tmp_path):
    current, previous = tmp_path / "current", tmp_path / "previous"
    for mid in REMOTE:
        write_eml(previous / "acct/INBOX", f"{mid.strip('<>')}.eml", mid)
    before = snapshot(previous)
    local_mbox, local_eml = dual_scan(current, previous)
    new = core.pending_messages(REMOTE, local_mbox, local_eml)
    assert set(new) == set(REMOTE)
    srv = download(current, new, local_mbox, local_eml)
    assert [uid for batch in srv.body_fetches for uid in batch] == [1, 2, 3]
    assert set(mbox_ids(current)) == set(REMOTE)
    assert eml_files(current) == []
    assert snapshot(previous) == before


def test_formats_split_across_roots_skip_without_fetch(tmp_path):
    current, previous = tmp_path / "current", tmp_path / "previous"
    for mid in REMOTE:
        write_eml(current / "acct/INBOX", f"{mid.strip('<>')}.eml", mid)
        write_mbox(previous / "acct/INBOX.mbox", [mid])
    before = snapshot(previous)
    local_mbox, local_eml = dual_scan(current, previous)
    assert core.pending_messages(REMOTE, local_mbox, local_eml) == {}
    assert snapshot(previous) == before


def test_both_roots_missing_message_fetches_once_writes_both_formats(tmp_path):
    current, previous = tmp_path / "current", tmp_path / "previous"
    write_eml(previous / "acct/INBOX", "one.eml", "<1@x>")
    write_mbox(previous / "acct/INBOX.mbox", ["<1@x>"])
    local_mbox, local_eml = dual_scan(current, previous)
    new = core.pending_messages(REMOTE, local_mbox, local_eml)
    assert set(new) == {"<2@x>", "<3@x>"}
    srv = download(current, new, local_mbox, local_eml)
    assert [uid for batch in srv.body_fetches for uid in batch] == [2, 3]
    assert set(mbox_ids(current)) == {"<2@x>", "<3@x>"}
    assert {core.folded_header(p.read_bytes(), "Message-Id") for p in eml_files(current)} == set(new)


def test_previous_mbox_dual_format_only_adds_eml_to_current(tmp_path):
    current, previous = tmp_path / "current", tmp_path / "previous"
    write_mbox(previous / "acct/INBOX.mbox", list(REMOTE))
    before = snapshot(previous)
    local_mbox, local_eml = dual_scan(current, previous)
    srv = download(current, core.pending_messages(REMOTE, local_mbox, local_eml), local_mbox, local_eml)
    assert [uid for batch in srv.body_fetches for uid in batch] == [1, 2, 3]
    assert not (current / "acct/INBOX.mbox").exists()
    assert len(eml_files(current)) == 3
    assert snapshot(previous) == before


def test_missing_previous_root_fails_instead_of_empty(tmp_path):
    with pytest.raises(OSError):
        dual_scan(tmp_path / "current", tmp_path / "missing")


def test_unreadable_previous_eml_file_fails_folder(tmp_path, monkeypatch):
    previous = tmp_path / "previous"
    write_eml(previous / "acct/INBOX", "one.eml", "<1@x>")
    original = Path.open

    def denied(self, *args, **kwargs):
        if self == previous / "acct/INBOX/one.eml":
            raise PermissionError("denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(OSError):
        dual_scan(tmp_path / "current", previous)


def test_previous_mbox_disappearing_during_scan_is_a_read_failure(tmp_path, monkeypatch):
    previous = tmp_path / "previous"
    write_mbox(previous / "acct/INBOX.mbox", ["<1@x>"])

    def disappeared(*_args, **_kwargs):
        raise core.mailbox.NoSuchMailboxError("disappeared")

    monkeypatch.setattr(core.mailbox, "mbox", disappeared)
    with pytest.raises(OSError, match="旧 mbox 输出不可读取"):
        dual_scan(tmp_path / "current", previous, eml=False)


def test_same_normalized_root_is_scanned_once(tmp_path, monkeypatch):
    root = tmp_path / "backup"
    write_mbox(root / "acct/INBOX.mbox", ["<1@x>"])
    calls = []
    original = core.scan_file

    def counted(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "scan_file", counted)
    local_mbox, _ = dual_scan(root, Path(str(root).upper()), eml=False)
    assert set(local_mbox) == {"<1@x>"} and len(calls) == 1


def test_previous_index_invalid_rows_and_cache_write_failure_fall_back_to_content(tmp_path, monkeypatch):
    current, previous = tmp_path / "current", tmp_path / "previous"
    write_mbox(previous / "acct/INBOX.mbox", ["<1@x>"])
    before = snapshot(previous)
    index = open_index()
    try:
        assert set(dual_scan(current, previous, mbox=True, eml=False, index=index)[0]) == {"<1@x>"}
        monkeypatch.setattr(index, "_load_mbox_messages", lambda _sink: None)
        assert set(dual_scan(current, previous, mbox=True, eml=False, index=index)[0]) == {"<1@x>"}

        def fail_write(*_args):
            raise OSError("cache unavailable")

        monkeypatch.setattr(index, "_write_mbox_snapshot", fail_write)
        assert set(dual_scan(current, previous, mbox=True, eml=False, index=index)[0]) == {"<1@x>"}
        assert index._disabled
    finally:
        index.close()
    assert snapshot(previous) == before


def test_previous_index_hit_and_rebuild_match_and_never_write_previous(tmp_path):
    current, previous = tmp_path / "current", tmp_path / "previous"
    write_mbox(previous / "acct/INBOX.mbox", ["<1@x>"])
    write_eml(previous / "acct/INBOX", "one.eml", "<1@x>")
    before = snapshot(previous)
    index = open_index()
    try:
        cold = dual_scan(current, previous, index=index)
        assert set(cold[0]) == set(cold[1]) == {"<1@x>"}
        assert dual_scan(current, previous, index=index) == cold
        roots = {row[0] for row in db_rows("SELECT root FROM sink")}
        assert roots == {core._normalized_index_root(previous)}
    finally:
        index.close()
    assert snapshot(previous) == before
