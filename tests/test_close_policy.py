"""关闭行为偏好与关闭决策的纯逻辑矩阵（不需要 Tk，也不碰托盘）。

这两件事都不依赖界面：偏好只认三个已知值、其余一律回退默认；关闭动作由
「偏好 × 窗口是否已隐藏」决定。真正的对话框与托盘接线在 test_gui_background.py 里测。
"""
import json
import logging

import pytest

import imapbackup_gui as g


def settings_reader(tmp_path, monkeypatch):
    """不创建 Tk 窗口的设置读取接缝。"""
    monkeypatch.setattr(g, "COLUMN_CONFIG_PATH", tmp_path / "settings.json")
    app = g.BackupApp.__new__(g.BackupApp)
    app.log = logging.getLogger("test.settings")
    return app


def test_v2_settings_migrate_each_account_without_touching_mail(tmp_path, monkeypatch):
    app = settings_reader(tmp_path, monkeypatch)
    root = tmp_path / "existing mail"
    (root / "old@example.com").mkdir(parents=True)
    message = root / "old@example.com" / "INBOX.mbox"
    message.write_bytes(b"existing mail")
    window = {"normal_geometry": {"width": 900, "height": 700, "x": 20, "y": 30},
              "maximized": True}
    raw = {"version": 2, "backup_root": str(root), "selected_account": "second",
           "columns": {"from": 111, "subject": 222, "when": 333, "folder": 444, "size": 555},
           "window": window, "close_action": "tray", "settings_sidebar_width": 200,
           "accounts": [{"id": "first", "user": "a@example.com"},
                        {"id": "second", "user": "old@example.com", "backup_root": 42,
                         "password_dpapi": "cipher", "folders": ["INBOX", "Archive"],
                         "mbox": True, "eml": False}]}
    g.COLUMN_CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")
    warnings = []
    monkeypatch.setattr(app.log, "warning", lambda *args: warnings.append(args))
    parsed = app._read_ui_settings()
    assert parsed["version"] == 3
    assert parsed["default_backup_root"] == g.DEFAULT_BACKUP_ROOT
    assert [a["backup_root"] for a in parsed["accounts"]] == [str(root), str(root)]
    assert parsed["selected_account"] == "second"
    assert parsed["columns"] == raw["columns"] and parsed["window"] == window
    assert parsed["close_action"] == "tray" and parsed["settings_sidebar_width"] == 200
    inherited = parsed["accounts"][1]
    assert inherited["password_dpapi"] == "cipher"
    assert inherited["folders"] == ["INBOX", "Archive"]
    assert inherited["mbox"] is True and inherited["eml"] is False
    assert message.read_bytes() == b"existing mail"
    assert list(root.iterdir()) == [root / "old@example.com"]


def test_v2_missing_legacy_root_inherits_the_old_builtin_root(tmp_path, monkeypatch):
    app = settings_reader(tmp_path, monkeypatch)
    g.COLUMN_CONFIG_PATH.write_text(json.dumps({
        "version": 2, "accounts": [{"id": "old", "user": "old@example.com"}],
    }), encoding="utf-8")
    parsed = app._read_ui_settings()
    assert parsed["accounts"][0]["backup_root"] == str(g.Path.home() / "邮箱备份")
    assert parsed["default_backup_root"] == g.DEFAULT_BACKUP_ROOT


def test_v1_migration_preserves_credentials_and_account_path(tmp_path, monkeypatch):
    app = settings_reader(tmp_path, monkeypatch)
    raw = {"version": 1, "columns": {"from": 100},
           "config": {"user": "old@example.com", "server": "imap.example.com",
                      "password_dpapi": "cipher", "outdir": "E:\\legacy"}}
    g.COLUMN_CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")
    parsed = app._read_ui_settings()
    assert parsed["version"] == 3
    assert parsed["accounts"][0]["backup_root"] == "E:\\legacy"
    assert parsed["accounts"][0]["password_dpapi"] == "cipher"
    assert parsed["default_backup_root"] == g.DEFAULT_BACKUP_ROOT


def test_v3_corrupt_account_path_is_empty_not_default(tmp_path, monkeypatch):
    app = settings_reader(tmp_path, monkeypatch)
    g.COLUMN_CONFIG_PATH.write_text(json.dumps({
        "version": 3, "default_backup_root": "D:\\default",
        "accounts": [{"id": "bad", "backup_root": []}, {"id": "empty"}],
    }), encoding="utf-8")
    warnings = []
    monkeypatch.setattr(app.log, "warning", lambda *args: warnings.append(args))
    parsed = app._read_ui_settings()
    assert [a["backup_root"] for a in parsed["accounts"]] == ["", ""]
    assert warnings


def test_new_account_prefills_supplied_default_root():
    account = g.new_account("D:\\department")
    assert account["backup_root"] == "D:\\department"
    assert g.account_record(account)["backup_root"] == "D:\\department"
    assert g.new_account()["backup_root"] == g.DEFAULT_BACKUP_ROOT


def test_previous_root_defaults_and_round_trip():
    account = g.new_account("D:\\current")
    assert account["check_previous_root"] is False
    assert account["previous_backup_root"] == ""
    account.update({"check_previous_root": True, "previous_backup_root": " E:\\old "})
    record = g.account_record(account)
    assert record["check_previous_root"] is True
    assert g.parse_account(record)["previous_backup_root"] == "E:\\old"


def test_corrupt_previous_root_fields_disable_the_source(tmp_path, monkeypatch, caplog):
    app = settings_reader(tmp_path, monkeypatch)
    g.COLUMN_CONFIG_PATH.write_text(json.dumps({
        "version": 3, "accounts": [{"id": "bad", "backup_root": "D:\\current",
                                    "check_previous_root": "yes", "previous_backup_root": 42}],
    }), encoding="utf-8")
    account = app._read_ui_settings()["accounts"][0]
    assert account["check_previous_root"] is False
    assert account["previous_backup_root"] == ""
    assert len(caplog.records) == 2


def test_downloads_known_folder_is_preferred(monkeypatch):
    import ctypes
    from pathlib import Path
    pointer = ctypes.c_wchar_p("D:\\redirected")

    def fake_dll(name, **_kwargs):
        assert name in {"shell32", "ole32"}
        class Shell:
            @staticmethod
            def SHGetKnownFolderPath(rfid, flags, token, out):
                out._obj.value = ctypes.cast(pointer, ctypes.c_void_p).value
                return 0

            @staticmethod
            def CoTaskMemFree(_pointer):
                pass
        return Shell()

    monkeypatch.setattr(ctypes, "WinDLL", fake_dll)
    monkeypatch.setattr(g.sys, "platform", "win32")
    monkeypatch.setattr(Path, "home", lambda: Path("C:\\home"))
    assert g.default_backup_root() == str(Path("D:\\redirected") / "邮件备份")


def test_downloads_known_folder_failure_uses_home(monkeypatch):
    import ctypes
    from pathlib import Path

    monkeypatch.setattr(g.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: (_ for _ in ()).throw(OSError("unavailable")))
    monkeypatch.setattr(Path, "home", lambda: Path("C:\\home"))
    assert g.default_backup_root() == str(Path("C:\\home") / "Downloads" / "邮件备份")


@pytest.mark.parametrize("raw", [value for value, _label in g.CLOSE_ACTION_LABELS])
def test_parse_close_action_keeps_every_known_value(raw):
    assert g.parse_close_action(raw) == raw


@pytest.mark.parametrize("raw", [None, "", "ASK", "always", "hide", 0, 1, True, False, [], {}])
def test_parse_close_action_falls_back_to_ask(raw):
    """缺失、大小写不符、类型不对（含 bool）都按「每次询问」处理。"""
    assert g.parse_close_action(raw) == g.CLOSE_ACTION_ASK


def test_parse_close_action_default_is_ask():
    assert g.DEFAULT_CLOSE_ACTION == g.CLOSE_ACTION_ASK


@pytest.mark.parametrize("preference", [value for value, _label in g.CLOSE_ACTION_LABELS])
def test_hidden_window_always_exits_for_real(preference):
    """窗口已隐藏时收到的关闭请求来自外部程序（安装器/卸载器），一律真退出。

    否则升级安装会被后台驻留的实例挡住，用户除了任务管理器没有别的出路。
    """
    assert g.decide_close(preference, hidden=True) == "force_exit"


def test_visible_window_follows_the_preference():
    assert g.decide_close(g.CLOSE_ACTION_TRAY, hidden=False) == "hide"
    assert g.decide_close(g.CLOSE_ACTION_EXIT, hidden=False) == "exit"
    assert g.decide_close(g.CLOSE_ACTION_ASK, hidden=False) == "ask"
