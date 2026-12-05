[![Language grade: Python](https://img.shields.io/lgtm/grade/python/g/rcarmo/imapbackup.svg?logo=lgtm&logoWidth=18)](https://lgtm.com/projects/g/rcarmo/imapbackup/context:python)

# imapbackup

A Python script for creating full backups of IMAP mailboxes

## Background

This was first published around 2007 (probably earlier) [on my personal site][tao], and it was originally developed to work around the then rather limited (ok, inconsistent) Mac OS X Mail.app functionality and allow me to back up my old mailboxes in a fully standard `mbox` format (well, at least as much as `mbox` can be considered a standard...).

Somewhat to my surprise it was considered useful by quite a few people throughout the years, and contributions started coming in. Given that there seems to be renewed interest in this as a systems administration tool, I'm posting the source code here and re-licensing it under the MIT license.

## Features

* ZERO dependencies.
* Copies every single message from every single folder (or a subset of folders) in your IMAP server to your disk.
* Does _incremental_ copying (i.e., tries very hard to not copy messages twice).
* Tries to do everything as safely as possible (only performs read operations on IMAP).
* Generates `mbox` formatted files that can be imported into Mail.app (just choose "Other" on the import dialog).
* Optionally compresses the result files on the fly (and can append to them). Only available in Python 2.x
* Is completely and utterly free (distributed under the MIT license).

## Requirements / Versions

| Script | Target Python | Status | Notes |
|--------|---------------|--------|-------|
| `imapbackup.py` | 2.5+ (Python 2.x) | Legacy/Frozen | Includes optional gzip compression logic. No longer updated. |
| `imapbackup38.py` | 3.8+ | Maintenance | Transitional Python 3 port retaining original structure. |
| `imapbackup312.py` | 3.14+ | Experimental | Modernized: structured configuration, improved error handling, quiet mode support, enhanced SSL handling. |

The new Python 3.14+ script drops on‑the‑fly compression (you can compress the resulting `mbox` files afterward with your tool of choice) and focuses on clean, dependency‑free operation using only the standard library.

## Quick Start (Python 3.14+)

```bash
python imapbackup312.py \
  --server imap.example.com:993 \
  --ssl \
  --user your.name@example.com \
  --pass @/path/to/secret.txt \
  --mbox-dir ./mail_backup \
  --folders INBOX,Archive \
  --quiet
```

Key options (3.14 script):

* `--folders` and `--exclude-folders` are mutually exclusive. Each takes a comma-separated list of folder display names, matched either exactly or as a path prefix, so `Archive` also covers every folder nested under it (`INBOX` does not catch `INBOX/archive`). Chinese names as printed after connecting work as-is; a value that matches nothing exits with the account's folder list instead of backing up an empty selection.
* Full-message downloads always use read-only `BODY.PEEK[]`. `--icloud` remains accepted for command-line compatibility but no longer changes the fetch command.
* `--thunderbird` creates Thunderbird-style directory layout (.sbd folders instead of dotted names).
* `--eml-dir DIR` additionally writes each message as an individual `.eml` file (see Fork Notes below); combine with `--mbox-dir` to write both formats from a single fetch.
* `--yes-overwrite-mboxes` will delete existing local mbox files before writing (default is incremental append logic).
* `--nospinner` disables the TTY spinner (always disabled if stdout is not a TTY or in quiet mode).

To view all options:

```bash
python imapbackup312.py --help
```

## Quick Start — GUI (Python 3.14+)

```bash
python imapbackup_gui.py
```

A single-window front-end for people who would rather not use a terminal: manage your accounts (name, address, server, SSL, port, password, and each account's own backup location) in the Settings page, pick one in the list on the left of the backup page and connect to load that account's folder tree (collapsible, with cascade-selectable checkboxes), choose the mbox/eml output format, then start the backup and watch each message appear in the table with live server/pending/backed counts. "备份所选" runs every checked account in list order (accounts are checked by default; the row checkboxes plus 全选/反选/清空 pick the set); each account keeps its own folders, message list and progress, and one failing account does not stop the others. Stop is cooperative (it finishes the current message), reruns are incremental, and the app data goes to `%LOCALAPPDATA%\imapbackup-gui\`: daily logs under `log\`, per-user UI settings, and the rebuildable local scan index under `index\`. Passwords are stored in the settings file encrypted with the Windows DPAPI (current user, current machine only), never in plain text. It runs the same backup code as the CLI above, so the two never drift apart. The interface text is Chinese.

## What Changed in 1.5.2 (Experimental Python 3.12 modernization)

* Replaced legacy option parsing with `argparse` (adds `--help`, clearer errors).
* Introduced a dataclass-based configuration object for clarity and future extensibility.
* Switched to `pathlib` for path handling.
* Added `--quiet` mode to suppress non-essential progress output.
* Added robust SSL context creation; if both `--keyfile` and `--certfile` are supplied they are loaded explicitly.
* Removed obsolete socket monkey patch and Python 2 compatibility code.
* Normalized message download logic; added safer handling of iCloud servers via `--icloud` (uses `BODY.PEEK[]`).
* Improved folder include/exclude handling and Thunderbird naming translation.
* Added graceful KeyboardInterrupt handling (prints a clean newline instead of a traceback).
* Cleaned up and tightened error messages with consistent `SystemExit` usage and exception chaining.

## Fork Notes (imapbackup-gui)

This fork adds capabilities on top of upstream and ships as a per-user Windows installer for non-technical colleagues. The CLI remains fully usable on its own.

**Per-account backup locations and immediate manual reruns (upcoming, not yet released)**

* Backup output moves from one shared root to a per-account setting: each account carries its own backup location in the settings file (version 3), the Settings page's "账户" form gets a 当前备份位置 row (path, browse, use-default), and the "备份" category only holds the default location that prefills new accounts. The shared-root wording in the 1.6.1 notes below describes the released behavior; this model replaces it in the next release (ADR 0019).
* Migration is one-way and read-time only, v1 → v2 → v3: the old shared root is copied to every account, and the migration rewrites settings only — it never touches mail files. A corrupt account path is kept empty with a warning instead of silently falling back to the default location (the Windows known Downloads folder's 邮件备份 subfolder, falling back to `home\Downloads\邮件备份` when that cannot be resolved).
* Runs validate the path before connecting: a manual start warns on an empty path, skipped accounts are listed up front, and a backup worker creates the output directory before signing in, so an unusable location fails before any IMAP connection — with no default fallback. Each worker uses the path snapshot taken at launch, so changing a path mid-run only affects the next run. Different accounts may share one root (account sub-directories are still named by email address, so backups never mix), and changing a location never moves existing mail.
* Each account can enable one read-only previous backup root. Select the **parent directory that contains the account folder**, not the account folder itself; the app appends the sanitized email address. The path field and Browse button stay disabled until "检查旧备份位置" is checked. For each selected format, local Message-Ids are unioned across the current and previous locations; a message is pending only when an enabled format is missing from both. Missing formats are written only to the current location, each message is still fetched once, and the previous location is never modified (ADR 0020).
* An inaccessible previous location fails the account before downloading; an unreadable previous folder fails that folder instead of being treated as empty. The previous location may use the rebuildable index in the application-data directory, but gets no output writer. Matching normalized current/previous paths are scanned only once.
* After a backup completes or partially completes, a checked, idle account with complete settings can be restarted immediately via "备份所选". The green check still displays for 60 seconds as feedback only. Running or stopping accounts are not started again.
* At startup, all accounts with complete connection settings load their folder lists in the background, without prompting for passwords. Each folder tree appears as soon as its list arrives, so users can select folders or start backup without waiting for size estimates. A read-only background scan previews server-reported approximate cloud sizes for every listed folder, including unchecked folders. The summary stays blank before the preview begins and shows a spinner during the preview. Each folder row shows when its scan starts, then displays its estimate or an unknown size as soon as the result arrives. The account total uses checked folders only. Starting backup takes precedence over the preview and stops remaining preview scans. Pending backup size is calculated during the backup planning pass using dual-location/per-format dedupe. Failed scans are marked unknown/incomplete. These are message-size estimates, not mailbox quota or local disk usage; previewing does not fetch full message bodies.
* An `.eml` is published only after its temporary file closes successfully. Before checking existing backups, a backup run removes the app's abandoned `.eml` temporary files in the selected folders at the current location when it can verify that the writer has exited. Other files and uncertain cases are left alone. Previews and the read-only previous location never clean up files.
* A failed mbox append is rolled back to the recorded end of the file. If the app was force-closed, the next backup checks the pending write before deduplication: it keeps a verified complete append or removes just the tail it can confirm belongs to the interrupted write. The backup then fetches only messages that still lack a selected format, and writes only the missing formats. An unfinished mbox at a previous location is not repaired there or used for deduplication. If different paths (for example, a Windows junction) designate the same location, remove the duplicate previous location before backing up.
* If mbox recovery is uncertain, or an mbox rollback or close fails, the backup reports the file to inspect rather than trusting it. Keep the `.imapbackup-mbox` recovery directory in the backup location; do not delete its files to bypass a warning. Linked mbox files are not used as write targets. The explicit CLI overwrite option still replaces the entire current mbox and clears its recovery records. Recovery covers write errors and app termination with one writer per output, not power loss, pre-existing damage, or edits by another program.
* Automatic and scheduled backups and disk-space protection are not part of this change.

## What Changed in 1.6.1 (fork)

**Output formats and incremental scanning**

* Added `--eml-dir` for per-message `.eml` output (directory layout and file naming in ADR 0001).
* Backups now live under `<backup-root>/<account>/…` for both output formats — see the one-time migration notes below.
* IMAP modified UTF-7 folder names are decoded (e.g. `&UXZO1mWHTvZZOQ-` → `其他文件夹`) for display, mbox filenames, eml directories, and `--folders` / `--exclude-folders` matching.
* `--folders` and `--exclude-folders` match on a delimiter-aware segment boundary, so `系统文件夹` selects that folder and its whole subtree while `Archived` is not caught by the prefix `Archive`. Previously only an exact full path matched, which made a Chinese leaf name silently select nothing; a selection that still matches nothing now exits non-zero and prints the folder list.
* Mailboxes listed with `\Noselect` (QQ Mail's 其他文件夹 is one) are no longer backup targets; their children still are. QQ Mail accepts `SELECT` on that container without actually switching mailboxes, so the old code scanned the previously selected folder's messages under the container's name and left them pending forever. A folder whose `SELECT` response has no usable `UIDVALIDITY` is now skipped instead of scanned — RFC 3501 requires it, and without it the client cannot tell which mailbox was selected.

**First-run throughput**

* Folder scans ask for the full UID list (`UID SEARCH ALL`) and then read the `Message-Id` and size headers 500 UIDs at a time, so a folder with thousands of messages costs a handful of round trips instead of one per message. Messages without a `Message-Id` still get the same synthetic id as before, so existing backups keep matching.
* Bodies are fetched one message at a time (ADR 0018): one single-UID `BODY.PEEK[]` request per pending message, in UID order, written to disk as soon as it arrives. There is no batching, no halving and no shared quota — a failed request affects only its own message. Each account keeps one connection with one request in flight, and requests follow each other with no sleep or adaptive throttle. The first full backup of a large mailbox is therefore slower than with batched fetches; incremental runs only fetch what is missing, so they are barely affected.
* A request the server rejects (NO/BAD) is retried once. A message that then still comes back missing or malformed is counted as a fetch failure (取信失败) once per folder, even across reconnect retries, and left pending for the next run; if a retry does fetch it, it is no longer counted. The warning printed when a folder finishes lists only failures that folder has not reported yet, so a reconnect retry reports each message once and prints nothing when there is nothing new. A folder counts as a folder failure when it cannot be scanned or selected, or when the server renumbers it twice in one run. Either way the rest of the account keeps going. The CLI runs the same scan, fetch and reconnect code with the same flags, normal-path output and exit codes, and writes no diagnostic files.
* A body fetch that hits the 60-second socket read timeout is given up for that run: the message is counted as a fetch failure (超时), skipped until the next run, and the connection is rebuilt at once. Rebuilding after such a timeout does not consume the five-attempt reconnect budget and does not back off. Rerunning the backup retries the message. The folder warning lists all four failure buckets (`missing`, `no_bad`, `malformed`, `timeout`).

**Terminal output**

* Right after connecting, the account's folders are listed as a bulleted list — one `- ` per line, parents before the folders nested under them — and the backup then runs in that same order, so the names can be read off the list and quoted in `--folders`. `--quiet` suppresses the listing.
* Added per-message progress lines with RFC 2047-decoded senders and subjects.
* The progress lines no longer clobber the spinner: a status line with a count progress bar, downloaded bytes and transfer rate stays pinned at the bottom of the terminal; `--compact` hides the scrolling lines and shows the latest subject in the status line.
* Each folder's sync starts with a full-width separator (e.g. `── [3/8] Sent Messages ──`) so it is easy to see where one folder ends and the next begins.
* Each account's run ends with a summary line counting backed and skipped messages, fetch failures, folder failures and elapsed time; failed messages are left for the next run.
* Log level names are spelled out (`INFO` instead of `I`).
* Each run opens with a version banner (`imapbackup v1.6.1 starting`) so the version is visible before the first network attempt. `--quiet` keeps it out of the terminal but not out of the run log.

**Run log**

* The CLI now writes a daily run log to `%LOCALAPPDATA%\imapbackup-gui\log\run-YYYY-MM-DD.log` — the same file and format as the GUI (ADR 0005). Connection, folder enumeration, per-folder sync and disconnect events are recorded; failures, unexpected exceptions and user interrupts are recorded too. An unopenable log directory degrades to a warning instead of aborting the backup, so logging is never a precondition for the backup itself.
* Because the daily file holds both CLI and GUI runs, each run's version banner doubles as a delimiter marking where one run ends and the next begins.
* Added `--version` for reporting the version without starting a backup. It answers before any required flag is checked and before logging is configured, so it leaves no run log entry.

**Diagnostic sampling (GUI)**

* While a backup runs, the GUI appends a local diagnostic sample to `%LOCALAPPDATA%\imapbackup-gui\log\diag-YYYY-MM-DD.jsonl`: one line per active account every 10 seconds, plus a line at once on every phase change and at account/run end. Each line holds phases, counts, rates, ETA, per-message fetch timings, fetch/folder failure counts, index hit/rebuild counters and reconnect counters; rates and ETA use the same 120-second window as the second status line. A sample also reports the body fetch currently on the wire — how many bytes it declares and how long it has been waiting — plus the longest single fetch that account has taken this run, so a message that runs for minutes is visible while it is still in flight instead of only after it finishes. Schema version 3 (batch and quota fields were removed in ADR 0018); readers that ignore unknown or missing fields keep working on older files.
* The files never leave the machine and are never uploaded. Only a whitelist of fields is written — account address, server host, folder display names and numbers — never the account display name, subjects, senders, recipients, date headers, Message-Ids, `.eml` file names, attachment names, message bodies, passwords or tokens. Files older than 14 days are deleted on startup and at the start of each run, and only `diag-*.jsonl` is removed; `run-*.log`, settings and backups are untouched. If the file cannot be written, diagnostics are disabled for the session with one warning in the run log and the backup carries on. The CLI writes none.

**Local scan index**

* Repeated runs reuse a rebuildable index at `%LOCALAPPDATA%\imapbackup-gui\index\scan-index.sqlite3` instead of re-reading every local `.mbox`/`.eml` file: when a folder's local files still match their recorded size and modification time, the already-backed-up Message-Ids come straight from the index. The index is only a cache, never the dedupe source of truth — deleting it loses no mail and simply makes the next run rescan local files; a missing, corrupt, locked or unwritable index logs a warning and falls back to the normal content scan, so the backup itself always continues. Each account run writes to the index only after its files are on disk, committing once per fetch batch, so an interrupted run can only cause extra rescanning, never skipped mail. The uninstaller removes the index together with the UI settings when "delete settings" is checked; run logs and backups are separate.

**Bounded reconnect**

* A dropped connection no longer aborts the account (GUI) or the whole run (CLI). Socket errors, server `BYE` and reset connections are retried up to 5 consecutive times with full-jitter backoff capped at 2/8/32/128/300 seconds; each retry is written to the daily run log. LIST and folder scans simply rerun on the fresh connection, while a folder download resumes from the messages it had not finished writing, so nothing is fetched or written twice. If the folder's `UIDVALIDITY` changed while disconnected, it is rescanned once against the existing local snapshots; a second change marks that folder failed instead of rescanning forever. Authentication failures, server `NO`/`BAD`, local disk-write errors and a user stop are never retried, and a stop request wins over any pending retry.

**GUI entry point and the core seams it relies on**

* Added `imapbackup_gui.py`, the Tkinter GUI entry point (see Quick Start — GUI above).
* The per-message `report` callback seam now passes a structured dict (folder, index, total, timestamp, From, Subject, size, Message-Id) instead of a preformatted line; the refactor itself leaves terminal output byte-identical (ADR 0003).
* `download_messages` gained an optional `should_stop` callback for cooperative cancellation between messages.
* Synthetic-ID fallback header fetch now uses `BODY.PEEK` (read-only invariant).
* Console-stream guards so a future `--windowed` build cannot crash on missing stdin/stdout.

**GUI settings and recovery contract**

* UI settings are global to the Windows user, not keyed by account, folder or backup root. The versioned settings file stores normal window geometry, maximized state, mail-list column widths, the close-button preference, the account list, and the (single, shared) backup root; it restores normal geometry before maximization, keeps the last normal geometry while maximized, and falls back to the default position if a saved position is entirely off the current displays.
* A missing, corrupt, incompatible or unwritable settings file must not block the GUI, connection or backup: recover with defaults or the last successfully saved values, keep the current process state, and report a diagnostic warning through the run log (or the existing console/status fallback when logging is unavailable). Settings written by an older build (version 1, single account) are migrated on read: the old account becomes the first entry of the account list and its backup folder becomes the shared backup root.

**Multiple accounts**

* Accounts are managed in the Settings page ("账户"): add, edit and delete them there, with the password encrypted through DPAPI (current user, current machine) — the file never holds plain-text credentials. The password box shows a fixed mask once a password is stored, never the secret or its length: saving it untouched keeps the stored password, clearing it removes the password, and typing anything else stores the new one. The "备份" category holds the one backup root shared by every account; each account's output stays under `<backup-root>/<email address>/`, so backups never mix (ADR 0002).
* "Add" opens a modal form dialog with the same fields as the edit form: closing or cancelling it discards the whole new account (no half-filled entry is left behind), and a successful save flashes "已保存" beside its Save button, closes the dialog shortly after, and selects the new account. Deleting asks for confirmation in a dialog centered on the main window (the wording is unchanged; already-backed-up mail is never deleted).
* Saving in the edit form reports the result beside its Save button — a green "已保存" that clears itself after a few seconds, or red text stating the exact reason (missing address/server, bad port) — instead of popping a warning dialog.
* The backup page is a two-pane layout: the account list on the left, the selected account's detail on the right. The detail shows the connection information and the backup root as a read-only card — no text fields — and the only editable controls are the mbox/eml format checkboxes and the folder selection tree, both stored per account.
* The account list scrolls on its own once the accounts no longer fit the pane; the scrollbar only appears then, and the mouse wheel moves it one row per notch.
* Each account keeps its own folder selection (defaults to INBOX for a new account), message list, counts, progress and status; switching accounts does not interrupt a connection or a run in progress.
* "备份所选" backs up every checked account; each row carries a checkbox and 全选/反选/清空 switch the whole set; a new or restored account starts checked, and the set is UI state that is not written to the settings file. A failing account is logged and reported without stopping the rest; Stop finishes the current message and stops all accounts.
* An account that ends with fetch failures or folder failures is reported as “部分完成” instead of “完成”: the progress bar stays at the number of messages actually backed up, the status line lists 取信失败/文件夹失败, and the account row keeps a yellow warning icon. Failed messages stay pending for the next run.
* While downloading, the second status line shows the selected account's message and byte rates over a 120-second window, followed by an ETA from the same window's byte rate; the window is wide enough that messages arriving in blocks still register instead of dropping to zero between batches. Rates warm up once per uninterrupted download phase (at least three completed messages and five seconds since the first completion); after that, an empty window shows zero instead of reverting to a dash, and the next completed message updates the rate immediately. These are completed-message rates, not live network traffic: a batch still downloading contributes no samples. ETA is hidden while the window's byte rate is zero. With at least two accounts downloading it also shows their aggregate rate; connecting, scanning, reconnect backoff and stopping show only the phase status. Switching accounts restores that account's own live status line.
* The account name is a display-only label: renaming it never moves existing backups or causes messages to be downloaded again.

**Connection folded into the backup run**

* There is no separate "connect" button any more. Folder lists load silently in the background (on startup, on switching accounts, and after saving an account), so the folder tree simply fills in on its own; a failure leaves a hint in the folder pane and writes to the run log, and the ⟳ button is the retry entry.
* While a folder list is loading (including a manual reload from the ⟳ button in the pane's top-right corner), the folder pane shows an in-panel loading spinner instead of the tree and disables that button; the spinner follows the selected account only, and a failure brings back the old tree or hint as before.
* In the folder pane, the 全选/清空/仅收件箱 buttons are enabled only while the folder list is non-empty — with nothing loaded there is nothing to select; the ⟳ reload button stays always available as the only retry entry.
* Starting a backup first opens a connection-check dialog that probes each account in turn (sign in, list folders, sign out) and shows per-account status. Only after every account checks out does the dialog close on its own and the accounts sync **concurrently** — each with its own IMAP connection.
* A wrong (or missing) password opens a password prompt, but only on explicit actions — starting a backup or clicking ⟳; silent background loads never pop it, they just leave the pane hint. Type the right password and retry that account, or skip it and carry on with the rest. A "save password" checkbox (checked by default) stores it encrypted; leaving it unchecked uses the password only for this run. Closing the check dialog cancels the whole backup.
* Run log lines from concurrent accounts carry an account-name prefix so interleaved output stays readable; the mail list shows only the selected account's messages and switches with the selection.
* The mail list follows new messages only while it is scrolled to the bottom. During a run, scrolling up to read older mail keeps the view where it is — incoming rows no longer pull it down — and scrolling back to the bottom resumes following. Switching accounts still opens that account's list at its latest message.

**Resizable sidebars and capped layout**

* The backup page's account list and the settings page's left bar can each be dragged at their right edge to resize (120–320 px, default 160); each remembers its own width across sessions.
* Card values and the account form no longer stretch to fill a maximized window: values cap at 620px and the form block at 640px, long values truncate with a hover tooltip, and the two upper cards line up on a shared bottom edge.
* The settings account list's 新增/删除 buttons span the full width of the list (half each) and follow it when the list is drag-resized.
* The 新增/删除 buttons carry code-drawn icons (a green plus and a red cross, matching the green-triangle/red-square of start/stop). **Every button in the app** now uses a themed button with the native messagebox look (no classic 3-D buttons left): same-row dialog buttons share one width and sit **centred** in the dialog, the safe choice carries the default focus (Enter confirms, Esc always takes the safe way out), and disabled icon buttons show grey icon variants.

**Background backup and the tray**

* Closing the window no longer kills a running backup. The close button follows a three-way preference — ask me every time (default), hide to the tray and keep running, or quit the program — stored next to the other UI settings. The dialog has "hide to background" / "quit" plus a "remember my choice" checkbox; the Settings page can switch back to asking at any time, and it is the same stored option either way.
* The tray icon lives in the notification area for the whole session (starting with the program, removed only when it exits), so the app's presence and its right-click menu — show / stop backup / quit — are always reachable; it is also the way back in while the window is hidden. A tooltip and the greying of "stop backup" follow whether a run is in progress.
* When a run finishes, stops or fails while the window is hidden, the window stays hidden and only a tray balloon reports the result; clicking the balloon or the icon brings the results back. Quitting from the tray while a run is in progress asks for confirmation first.
* If the tray is unavailable (or the icon cannot be created), "hide to background" degrades to minimising to the taskbar so there is always a way back to the window.
* Recreating the tray host in the same process no longer reuses a stale Windows callback, which could lose commands or crash; closing its native window also removes the tray icon.
* A second launch of an already-running (possibly hidden) instance now brings that instance's window to the front instead of silently exiting.
* The window has a native menu bar with "备份" (backup) and "设置" (settings) entries that switch pages in place; the Settings page uses the usual two-pane layout — a category list on the left, the settings of the selected category on the right.
* A third menu, 帮助 → 常见问题, opens a read-only, scrollable window of static answers: servers that only expose recent mail (with the 35 Mail (35 云邮) 30-day default and its unpublished throttling called out last), failed fetches, and local backups holding more mail than the server. It is a single window that only refocuses on repeat clicks, closes with Esc or its close button, and never reads accounts, connects, or writes settings or logs.

**Windows installer**

* `packaging\build.bat` runs PyInstaller (GUI and CLI executables sharing one runtime directory) and then Inno Setup, producing `dist\installer\imapbackup-gui-setup-<version>.exe`. The wizard is in Chinese, installs per-user (no administrator), and creates Start-menu entries for both executables; the desktop icon is an optional task.
* The GUI is single-instance — a second launch brings the existing instance's window to the front instead of opening a second window; the installer and uninstaller detect a running instance through the same mutex.
* The uninstaller removes program files, shortcuts and registry entries by itself. When launched from Control Panel or Windows "Settings → Apps", it runs as a small wizard: the first page carries separate, pre-checked checkboxes for deleting run logs and UI settings (plus the local scan index) under `%LOCALAPPDATA%\imapbackup-gui\` (the logs hold server addresses and account names, never passwords) — uncheck either one to keep it, or cancel the wizard to abort the uninstall entirely; a final dialog confirms completion. (The stock confirmation and completion message boxes are suppressed by launching the uninstaller silently through a rewritten `UninstallString`; running `unins000.exe` directly keeps them.) Silent uninstalls with plain `/SILENT` (automation) stay fully unattended and delete both by default. Backups are never touched. The CLI executable is `imapbackup-gui-cli.exe`; adding it to `PATH` is deliberately not done — it is reachable from the Start menu.

### One-time migration for backups made before the account layer

Incremental scanning reads the `Message-Id` header inside each message (not the path), so moving existing backups into the account directory is seamless — nothing gets re-downloaded. Modified UTF-7 folder names decode to real names now (e.g. `&UXZO1mWHTvZZOQ-` was 其他文件夹), so the old garbled directories can simply be deleted if empty:

```powershell
New-Item "D:\data\Downloads\mail_backup\your.name@example.com" -ItemType Directory
Move-Item "D:\data\Downloads\mail_backup\INBOX", "D:\data\Downloads\mail_backup\Sent Messages" "D:\data\Downloads\mail_backup\your.name@example.com\"
Remove-Item "D:\data\Downloads\mail_backup\&UXZO1mWHTvZZOQ-"
```

## Migrating From Older Scripts

* Command-line flags are largely compatible; the biggest difference is the explicit `--mbox-dir` defaulting to the current directory.
* The incremental logic (scanning local mbox files for existing `Message-Id`) is unchanged in behavior.
* Compression is no longer built in—run `gzip` or `xz` afterward if desired.
* For Thunderbird layouts, remember to include `--thunderbird` and manually create/point to an existing profile import location if needed.

## Integrity & Safety Notes

* The script only uses read-only IMAP operations (`SELECT` in read-only mode, `FETCH` with `BODY.PEEK` when relevant).
* Synthetic `Message-Id` values are generated (with a stable UUID salt) for messages lacking a `Message-Id` header, preserving incremental behavior.
* Always test with a small subset of folders first using `--folders` before running a full backup.

## Versioning

The version number lives in `imapbackup312.py` (`__version__`) and is duplicated verbatim in `imapbackup_gui.py`: the CLI and the GUI are one project and carry one version — currently 1.6.1. Optimizations stay on 1.6.x; swapping the GUI framework would move the project to 1.7.0 or 2.0.0. `imapbackup.py` and `imapbackup38.py` are frozen/transitional and still report `1.4h`, outside this numbering. Bump the two literals together, and only when intended — never as a side effect of a feature commit. The installer carries the same number: `packaging/imapbackup-gui.iss` (`#define MyAppVersion`, which also names the setup file and the registered `AppVersion`) and the completion message in `packaging/build.bat` must move in the same change.

The Windows installer is built from `packaging/` (see Fork Notes); release tags are cut when a version line wraps up.

Bodies are fetched one message at a time, as recorded in [ADR 0018](docs/adr/0018-one-message-per-fetch.md); it supersedes the earlier batching ([ADR 0013](docs/adr/0013-fixed-batching-no-adaptive-throttle.md), [ADR 0015](docs/adr/0015-body-batch-payload-64-32mib.md)), timeout halving ([ADR 0016](docs/adr/0016-body-fetch-timeout-binary-halving.md)) and shared quota ([ADR 0017](docs/adr/0017-process-wide-fetch-quota.md)) decisions, and keeps only the give-up rule of [ADR 0014](docs/adr/0014-body-fetch-timeout-split-and-give-up.md). The [backup-throughput specification](docs/specs/backup-throughput.md) remains the record of that effort; its batching, halving and quota sections no longer describe the implementation.

## Contributing

I am accepting pull requests, but bear in mind that one of the original goals of this script was to run on _older_ Python versions, so as to save sysadmins stuck in the Dark Ages the trouble of installing a newer Python (much to my own amazement, this was originally written in Python 2.3).

I would be delighted to bring it fully up to date with Python 2.7.x/3.x, etc., and have considered adding multi-threading/multiprocessing to speed it up, but time is short enough as it is. If you feel up to the task just send me a pull request with a "new" main script with the target Python version as part of its name - something like `imapbackup27.py`, `imapbackup39.py`, etc.

If you want to contribute to the current modernized branch, focus on `imapbackup312.py` (e.g. structured logging, optional compression post‑processing, test harness, packaging). Please keep backwards compatibility for existing flags unless there is a compelling reason to change them.

## Disclaimer

For tradition's sake, here goes:

IN NO EVENT WILL I BE LIABLE FOR ANY DAMAGES WHATSOEVER (INCLUDING, WITHOUT LIMITATION, THOSE RESULTING FROM LOST PROFITS, LOST DATA, LOST REVENUE OR BUSINESS INTERRUPTION) ARISING OUT OF THE USE, INABILITY TO USE, OR THE RESULTS OF USE OF, THIS PROGRAM. WITHOUT LIMITING THE FOREGOING, I SHALL NOT BE LIABLE FOR ANY SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL DAMAGES THAT MAY RESULT FROM THE USE OF THIS SCRIPT OR ANY PORTION THEREOF WHETHER ARISING UNDER CONTRACT, NEGLIGENCE, TORT OR ANY OTHER LAW OR CAUSE OF ACTION. I WILL ALSO PROVIDE NO SUPPORT WHATSOEVER, OTHER THAN ACCEPTING FIXES AND UPDATING THE SCRIPT AS IS DEEMED NECESSARY.

[tao]: http://taoofmac.com/space/projects/imapbackup
