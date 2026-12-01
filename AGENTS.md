# AGENTS.md: notes for coding agents working on HOTWire

HOTWire is a PySide6 desktop app for an FRC team's pit laptop (Windows). It talks to two devices on the robot network:

- **SystemCore** (robot controller, `10.0.67.2`, SSH user `systemcore`): has the WPILib `.wpilog` and CTRE `.hoot` logs in `/home/systemcore/logs`, and runs the **NetworkTables 4 server** on port 5810.
- **Jetson** (HOTVision vision coprocessor, `10.0.67.7`, SSH user `hotros`): runs `hotvision.service` (a Flask app on port 5800 with MJPEG streams) and publishes camera data to the robot's NT under `/HOTVision/<camera>/...`.

Read `README.md` for what users see. This file explains how the code fits together and which rules must not break.

## Hard rules (safety: don't weaken these without the user asking)

1. **Field gate** (`hotwire/robotstate.py: gate`). Before any SSH, file listing, download, delete, Jetson poll or camera stream, code calls `ctx.gate(manual, transfer)`:
   - FMS attached → nothing (the robot is on the field; bandwidth there is limited and shared). "FMS attached" = robot code's control word **or** the SystemCore server's (`AppContext.read_state`): the SystemCore server may only add the lock, never clear it. On the field `SystemReader.set_field_mode(True)` drops its health subscription and keeps only `/Netcomm/Control/ControlData`. The NT client stays connected (it has to, to see the FMS bit), but every NT subscription except `RobotStateReader`'s DS/FMS one is dropped on the app tick: Cameras (`_nt_sync`), Jetson heartbeat (`_nt_sync`), battery (`AppContext.update_state`), Signals and pit recording. They come back when the FMS is gone.
   - Robot enabled → no downloads or deletes (`transfer=True`). Read-only streams and health are OK.
   - State unknown → auto mode does nothing; manual actions must ask the user to confirm they're in the pits.
   - Competition lock (`settings.competition_lock`, the header button) → no connections at all, and the NT client is stopped. It's manual only: the old "lock while a program runs" (`lock_when_processes`, e.g. DriverStation.exe) was removed because the DS also runs in practice and the pits; the FMS gate covers the field.
   Long-running work must **re-check the gate** while it runs (see `LogsTab._start_sync.still_allowed`).
2. **Delete only after verification** (`hotwire/logsync.py: sync_file`). The robot file is removed only when the local SHA-256 equals the SHA-256 computed **on the robot** (`sha256sum`). If the robot can't hash, never auto-delete. On a mismatch, discard the local copy and keep the robot file.
3. **Never touch the file being written.** `in_use` = modified within `in_use_seconds`, judged by the **robot's clock** (`date +%s`), because the SystemCore clock is often wrong.
4. **Passwords are never stored.** `sshconn.install_key` uses the password once to append the laptop's public key to `~/.ssh/authorized_keys`.
5. **Streams stop** when the Cameras tab is hidden, the window is minimized, the gate fails or the app quits (closing the window quits the app). Use HOTVision's overlay stream `/stream/<cam>/<pipeline>` (capped at ~30 fps, counted as a viewer). Don't use `/stream/<cam>/raw`: it has no fps cap. The Pit Test camera check also opens each camera's overlay stream, only for `STREAM_S` (4 s) after recording starts, and stops it early on Stop, a gate failure or quitting.
6. **HOTWire never publishes to NetworkTables.** It only subscribes. Keep it that way.
7. **Quitting leaves nothing behind.** Closing the window quits the app (after asking about unsaved settings), and `MainWindow._shutdown()` (`hotwire/app.py`) stops everything HOTWire started: camera streams, Signals live plotting, pit recording, the pit step subscription and the pit camera check (its streams, camera recorder and discovery subscription), and the NT client (so the robot drops every subscription). **Any new feature that opens a stream, subscription, SSH session or background loop must be stopped there.** Never leave anything running or changed on the robot or Jetson. SSH is only for short tasks that close when done. A crash must be just as safe, so state on the robot side may only come from open connections that disappear with the process.
   **One deliberate exception (asked for by the user, 0.5.0): camera tuning** (`hotwire/camtune.py`, Cameras tab) changes camera settings through HOTVision's `POST /api/cameras/<cam>/settings`, and HOTVision saves every change in its `camera_config.json`. So the settings from **before** are written to `<data dir>/camera_tune_pending.json` on the laptop before the first change. Keep deletes the entry; Undo, Stop, a failure, the gate failing (if the Jetson is still reachable), hiding the tab, minimizing and quitting (`CamerasTab.shutdown()`, synchronous) all put the old settings back. After a crash or a lost connection, the next time HOTWire can reach the Jetson it asks to put them back (`_recovery_check`). Remaining risk, accepted: if HOTWire never comes back, the camera keeps a trial setting. Tuning and Apply need the robot disabled with no FMS and no lock (`gate(manual=True, transfer=True)`); putting old settings back is allowed while enabled (`transfer=False`), not on the field.

## Two NetworkTables backends (and Windows Smart App Control)

Windows **Smart App Control** blocks unsigned DLLs and EXEs, and it is on for some team laptops. With it on, robotpy's `pyntcore` can't load. So there are two clients with the same interface (`connected`, `connected_host`, `connect_time`, `backend`, `start/stop`, `subscribe/unsubscribe`, `add_listener`, `get`, `get_timestamped`, `topics`, `server_time_us`):

- `hotwire/nt_pyntcore.py`: `PyntcoreClient`, the official WPILib library. Preferred.
- `hotwire/nt4.py`: `NT4Client`, a pure-Python NT4 client (WebSocket via `websocket-client`, MessagePack via `msgpack`).

`nt4.make_client(settings.nt_backend, port)` chooses between them: `"auto"` uses pyntcore if it loads and falls back to built-in, or you can force `"pyntcore"` or `"builtin"`. Both clients must keep their subscriptions across `stop()`/`start()`, because the competition lock does that. The tests run against both.

Other consequences of Smart App Control:

- `hotwire/pitcheck/wpilog.py` is a pure-Python `.wpilog` reader, so it doesn't depend on robotpy.
- Two ways to ship HOTWire. `build_exe.ps1` makes a single-file PyInstaller `dist\HOTWire.exe` (unsigned, so it's blocked where Smart App Control is on). It bundles pyntcore's native DLLs with `--collect-all ntcore/wpiutil/wpinet/native`, `examples/pit_checks.yaml` and `assets/hotwire.ico`, and excludes unused Qt modules. The exe is attached to GitHub Releases and not committed. The script also makes `dist\HOTWire-<version>.zip` (exe + `examples/pit_checks.yaml` + a short README.txt); attach **both** the exe and the zip to every release, because HOTWire keeps using the `pit_checks.yaml` already in a user's save folder and the zip is how they get the new one. `install.ps1`/`install.bat` create a venv on the signed python.org Python 3.13 with `pythonw -m hotwire` shortcuts, which works everywhere. Bundled data files are found through `sys._MEIPASS` when running frozen (see `pit_tab.EXAMPLE`).
- PySide6, numpy, paramiko/cryptography, msgpack and ruamel.yaml load even with Smart App Control on. Before adding a dependency with native code, keep the app working when that dependency is blocked.

## Layout

```
hotwire/
  app.py            MainWindow: header (state badge + competition lock), tabs, activity log, tray, 1 s tick
  settings.py       Settings/Device/HostEntry dataclasses -> %APPDATA%\HOTWire\settings.json (HOTWIRE_HOME overrides)
  nt4.py            make_client() + NT4Client (built-in): background thread, reconnect, subscribe, values, time sync
  nt_pyntcore.py    PyntcoreClient: same interface on the official pyntcore library
  systemserver.py   SystemReader: 2nd read-only NT client on the SystemCore OS server (port 6810): ControlData
                    (protobuf, decoded by hand: field 5 ControlWord), /sys/ battery, disk, health, HasUserCode
  robotstate.py     RobotStateReader (/DriverStation and /FMSInfo FMSControlData bits) + gate()
  sshconn.py        Paramiko connect (key or password, tries hosts in order, "via" jump through another device),
                    trust-on-first-use known_hosts in the app data folder, ensure_key/install_key/test_key
  dslogs.py         copy the laptop's Driver Station logs next to the robot log of the same session (local only)
  logsync.py        RemoteFS protocol + SSHRemoteFS, list_logs, destination(), Index (download_index.json),
                    download (.part + speed limit + cancel), sync_file (verify -> record -> delete)
  jetson.py         snapshot commands (journalctl, camera_config.json, system report), live health script + parser
  streams.py        TcpLink (direct or via SSH channel), http_get_json/http_post_json, StreamReader (MJPEG parse +
                    quality stats: brightness, blown/crushed fractions, contrast, sharpness)
  energy.py         match energy (UI-free): analyze(log) -> EnergyReport (per Energy/* meter: Ah, kJ, %, avg/peak W,
                    auto/teleop; battery min/avg, time below 11/10 V) + EnergySeries for the plot; summary() caches
                    <log>.energy.json; find_logs()
  camtune.py        camera image tuning (UI-free): TuneRun search over exposure/gamma/contrast/brightness, score
                    (tags > fps > ambiguity, picture limits), Collector, PendingStore, v4l2-ctl range parser
  signals.py        Signals tab data (UI-free): LiveBuffer, load_file (.wpilog/.csv), value_at, window_stats,
                    topic tree, unit guesses, Layout/StripCfg/TraceCfg (saved as JSON)
  pitcheck/
    cameras.py      pit test camera checks (UI-free): config, camera discovery, analyze_cameras()
    config.py       YAML schema + validation (ruamel round-trip so comments survive "Learn")
    analyze.py      analyze() for live and final mode, Metric/CheckResult, learn(), apply_suggestions()
    recorder.py     Recorder: NT send-all subscription -> {topic: [(t, v)]}, CSV save/load
    wpilog.py       read_wpilog(): numeric entries -> recording format
  ui/
    context.py      AppContext (QObject): settings, NT client, state, gate(), log(), signals
    common.py       Job (background thread -> Qt signals), status colors, app icon (HOT 67 logo, assets/hotwire.ico)
    logs_tab.py     Auto/Manual log sync UI
    pit_tab.py      recording, live analysis, chart (QtCharts), Learn dialog, YAML editor with signal picker
    energy_tab.py   Energy tab: robot logs in the save folder (newest first, summaries filled in the background),
                    the selected log's table and a pyqtgraph plot (energy / power / current per part, battery V)
    signals_tab.py  signal viewer: list panel, values panel, live/file sources, layouts
    signal_strips.py pyqtgraph strips: shared time axis, L/R Y axes, mouse gestures, cursors, drag-drop targets
    side_panel.py   MDA-style side panels: pop out on hover over the plot, or pinned in the splitter
    cameras_tab.py  stream tiles from /HOTVision NT topics (only cameras with a 'connected' topic), sized to fill
                    the height (2 columns up to 4 cameras, 3 for 5-6); right panel: settings, Tune/Keep/Undo,
                    before/now table, "Show before" picture
    jetson_tab.py   health polling while visible, snapshots ("since last snapshot" uses the Jetson's clock)
    settings_tab.py settings form, device dialog, key setup, forget host key
tools/fake_robot.py tiny NT4 server that simulates the robot (pit test signals, cameras, FMS/enabled flags)
tools/nt_topics.py  read-only: list a server's NT topics, types and values (--port 6810 = SystemCore OS server)
docs/systemcore-diagnostics.md  every topic on the SystemCore OS server (port 6810), grouped and explained, plus the full listing
examples/pit_checks.yaml  example checks using the real robot's topic names
tests/              pytest: logsync safety (LocalFS fake), analysis, config, wpilog, gate,
                    NT4 vs fake robot, MJPEG reader vs fake server, offscreen GUI smoke test
```

## Data formats and conventions

- **Camera tuning** (`camtune.TuneRun`): settings `TUNE_KEYS` = exposure_time_absolute, gamma, contrast, brightness (gain is not tuned), one at a time in that order; coarse then refine; exposure capped at one frame (`10000 / framerate`, v4l2 units of 100 us). Each step: POST the four settings, wait `SETTLE_S`, measure `MEASURE_S` (NT `num_tags`, `capture_fps`, `ambiguity` when `has_pose`, sampled every 100 ms; picture measures from the MJPEG reader), `score()`. The first trial measures the current settings ("before"), the last re-applies the best ("after"). Ranges come from `v4l2-ctl -d <dev> -l` over SSH (read-only), else `fallback_range`. All cameras tune at the same time. `tools/fake_robot.py --web-port N` runs a fake HOTVision API whose cameras respond to these settings (best at the shop values 60/170/32/0).
  0.5.3: a setting only moves when it beats its current value by `KEY_MIN_GAIN`, and the result is kept only if it beats "before" by `MIN_GAIN` (0.2 tags/frame) or fixes a washed-out/dark picture; else `kept_before` and the camera ends on its old settings (nothing to Keep/Undo). A setting whose coarse tries change nothing (`no_effect`: picture, fps, tags all flat; the Thriftiest ignores exposure) is left alone and not refined. **Same settings** (`start_tuning(cams, same=True)`): one `CamRun` shared by all its cameras in `self.runs`; it first measures each camera at its own settings (`phase="orig"`), then each trial (from the median start, `common_start`, over `common_ranges`) is POSTed to every camera and scored as the mean; kept only if it beats the cameras' own mean by `MIN_GAIN`, else every camera is put back. **Backup**: before the first change since the last Keep/Undo (no pending entries), Tune and Apply save every camera's full settings (`GET /api/cameras`) to `<save>/<device>/camera_settings/<stamp>_before-tune.json` (`_before-apply`, `_before-restore`); **Restore from file…** shows file vs now and POSTs the file's settings (accepts `{"cameras": {...}}` or `{cam: settings}`). Measured timing (2026-11-28): POST ~0.6 s (HOTVision saves its config each time), changes show in the next frame: `SETTLE_S` 0.1, `MEASURE_S` 0.5.
  0.5.4: **pulsing** (light flicker): `StreamReader` keeps a tiny brightness for **every** frame (`brightness_since(t_wall)`), the tab hands the window's frames to `Collector.set_frames`, and `Measure.pulse` = std/mean of them. `pulse > PULSE_MAX` (10 %) is a picture problem ("pulsing", -100); below that it costs `PULSE_COST * pulse`. Mains lights flicker at 120 Hz; an exposure of one cycle (`FLICKER_SAFE_EXPOSURE` 83 = 8.33 ms) can't pulse, so it's always among the exposure tries (when it fits the frame). Measuring (not assuming 60 Hz) covers other lighting. A camera that tuning leaves on its old settings keeps its review (`"unchanged": True`) so the before/now table still shows what was measured. The crash-recovery question only covers pending entries saved **before** this session started (`_session_start`); `apply_settings` marks the camera `owned` before writing the pending entry in the background.
- **Energy** (`energy.py`, Energy tab; idea from 1678's PowerSlice): the robot logs one amp-hour counter per part, `Energy/<name>` (2027_Biocore `first.lib.EnergyMeter`, log file only, Ah since robot code started; `Energy/Total` = all). **Every** `/Energy/*` entry is used, so a new meter on the robot needs no HOTWire change. Current = d(Ah)/dt, power = current x battery voltage (`BATTERY_TOPICS`, first found; else 12 V), energy = sum(V dAh 3600). Only **enabled** time counts, from `DS:controlWord` (`struct:ControlWord`, uint64: robotMode bits 56-57 1 auto / 2 teleop / 3 utility, enabled bit 58; read with `read_wpilog(raw_topics=...)`); no control word = the whole log. "Other (not metered)" = Total minus the named meters when that's > 2 %. Summaries are cached next to each log as `<log>.energy.json` (`CACHE_VERSION`). Log list: `find_logs` sorts by `log_time` (UTC time in a `WPILIB_`/`FRC_` name, else file mtime, also for a pre-2000 name), the tab's **Show** combo filters with `pick_logs(logs, RANGES key)` (local calendar days or a count) and only the shown logs get summaries. Cursor: click / drag on either plot; the parts table's "At cursor" column = kJ so far, W, A interpolated at that time. `read_wpilog` got `raw_topics` (bytes values) and `wanted_prefixes`. Local files only: no gate.
- **Pit check charge keys**: `mah_max` (integral of a current signal over the window, mAh) and `rise_max` (last - first of a counter, e.g. `Energy/Intake`); Learn suggests 1.5x the measured value.
- **Pit test camera checks** (`pitcheck/cameras.py`, `PitTab._camera_*`): on Start recording, a topics-only prefix subscription on `/HOTVision/` finds the cameras (`cameras_in_topics`: only those with a `connected` topic); after `DISCOVER_S` (1 s) it's dropped and a 2nd `Recorder` records `CAM_KEYS` per camera + `JETSON_KEYS` (merged into the recording, saved in recording.csv), and one `StreamReader` per camera watches its overlay stream (`stream_pipeline`: apriltag first, never /raw) for `STREAM_S` (4 s), then stops. `_camera_stop()` (Stop, gate failure via `_live_update`, `PitTab.shutdown`) closes streams, the recorder and the discovery subscription. `analyze_cameras` adds one `CheckResult` per camera + `JETSON_NAME` after the motor checks (the wrong-file hint only looks at the motor ones). `status/` and heartbeat topics (jetson-heartbeat branch) are optional. YAML: `cameras: {expect, min_fps, max_frame_age_s, stream}` or `cameras: false`. A saved recording.csv is re-checked without the stream line.
- **Pit checks file**: `settings.pit_config` (empty = `<save>/pit_checks.yaml`), picked in Settings or on the Pit Test tab (`PitTab.use_config`: saves settings, remembers `settings.pit_recent`, emits `settings_changed`; the Settings tab follows via `_sync_pit_config`). The tab shows the file's first comment line (`config_description`) and a "wrong checks file?" hint when none of the file's signals are in a recording.
- **Battery badge**: green ≥ `battery_warn_v` (11.5 V), yellow ≥ `battery_low_v` (11.0 V), red below. `Settings.load` moves the old saved defaults (12.3 / 12.0) to the new ones.
- **Recording**: `dict[topic, list[(t_seconds, value)]]`, sorted, values sample-and-hold. Topics always start with `/` (`nt4.norm()`). Live recordings use the robot's (server) timestamps.
- **Robot NT topics** (from the robot repo `Rebuilt_Systemcore`, `frc/util/Kraken.java`): `/HOT/<Subsystem>/<Device>/<Subsystem><Device>{Position,Velocity,Supply Current}`. Setpoints are **not** published, so checks use fixed targets in YAML. The pit test routine (`RobotContainer.getPitTestRoutine`, branch `pit_test_mode`) runs in Utility mode, and the driver's *back* button moves to the next step. The step names are only `System.out` prints, so checks find their start with `start_when` rising edges, in order.
- **2027 robot code** (`2027_Biocore`): the Pit Test opmode (Utility, d-pad right = next step) publishes its step name as a **string** at `/HOT/Pit/Step` (`"2/6 Intake deploy and roll in (running)"`), and, only while it runs, readings under `/HOT/Pit/Intake/...` and `/HOT/Pit/Drive/...` (every other motor reading is in the robot log only). Checks can start with `start_step: "2/6"` (prefix of the step name, rising edge, in order) instead of `start_when`; `step_signal` sets the topic (default `/HOT/Pit/Step`). The Pit Test tab subscribes to the step topic only while visible or recording (dropped with the FMS, stopped in `PitTab.shutdown`), and every recording includes it. Recordings may hold string values for that topic: `recording.csv` stores them as text, `read_wpilog(..., string_topics=[...])` reads them. Starter checks: `examples/pit_checks_2027.yaml`.
- **HOTVision NT**: `/HOTVision/<cam>/{connected,capture_fps}`, `/HOTVision/<cam>/<pipeline>/{fps,latency,num_tags,...}`. `BACK` is a merged entry of BACK_LEFT and BACK_RIGHT and has no stream. From the HOTVision `jetson-heartbeat` branch: `/HOTVision/heartbeat/{seq,jetson_uptime_s,app_uptime_s,vin_v,vin_min_v,throttled,...}`, `/HOTVision/events/{last_event (sendAll),event_count,usb_disconnects}` and `/HOTVision/<cam>/status/...` (camera health, **not** a pipeline: `cameras_tab.NOT_PIPELINES`). The Jetson tab subscribes to heartbeat/events only while visible.
- **USB errors** (`jetson.count_usb_errors`): kernel lines from this boot; the `fusb301` probe message is ignored, and resets count only after `USB_BOOT_SETTLE_S` of uptime.
- **Analysis**: a check starts at the first **rising edge** of `start_when` after the previous check's start (`in_order`). `final=False` is live mode: incomplete windows are `running`, but a `peak_max` breach fails immediately. `learn()` never changes targets (`final`, `settle_to`, `tolerance`).
- **SystemCore OS server** (port 6810, `settings.system_server`): runs without robot code. `/Netcomm/Control/ControlData` is `proto:mrc.proto.ProtobufControlData` (schema: `/.schema/proto:MrcComm.proto`, also in every DS log). Field 5 `ControlWord` uint32: bit 0 enabled, bits 1-2 mode (1 auto, 2 teleop, 3 utility), bit 3 e-stop, bit 4 FMS attached, bit 5 DS attached, 0x8000 always set. Bits 0-3 and 5 were checked against the DS logs of 2026-11-04..25; **bit 4 (FMS) has not been seen with a real FMS**, which is why it only adds the field lock. When robot code's state is unknown, `read_state` uses this one (`RobotState.robot_code = False`), so the badge works and auto log pull can run without robot code. Battery: `/sys/battery` first, then `settings.battery_topic`. The fake server: `tools/fake_robot.py --system [--fms] [--enabled] [--no-code]`.
- **Saved files**: logs go to `<save>/<device>/<EVENT>/<MATCH>/` for FRC_…_EVENT_MATCH.wpilog, otherwise `<save>/<device>/<date>/<relative path>`. `<date>` is UTC: the date in a `WPILIB_`/`FRC_` name, else the UTC date the robot last wrote the file (a `.hoot` folder name comes from the robot clock before the DS sets it and can be a day old), else a date in the path, else today. Pit runs go to `<save>/PitTests/<stamp>/{recording.csv, report.txt, report.json, pit_checks.yaml}`. Jetson snapshots go to `<save>/<device>/snapshots/<stamp>/`. Driver Station logs (`FIRST_DS_<UTC>.wpilog` from `settings.ds_log_dir`) are **copied, never moved or deleted** from the DS folder, to `<folder of the robot .wpilog whose name time is within 30 s>/ds/`, else `<save>/<device>/<date>/ds/`; a copy in a date folder moves next to its robot log once that arrives. Files modified within `in_use_seconds` are skipped (the DS is writing them). The same job (`LogsTab.copy_ds_logs`, also when DS copying is off) runs `dslogs.copy_pit_tests`: for each FMS match log (event + match in the name), the **newest** `PitTests/<stamp>` (laptop local time, `PIT_STAMP`) within `PIT_WINDOW_S` (1 h) before the log's name time is copied to `<match folder>/pit/<stamp>/` (copy only, skipped if there). This is local disk work, so it needs no gate.
- **Signals tab**: live subscriptions: `"/"` at 0.5 s for the tree values only while the tab is visible, plus send-all for the plotted topics, which keeps running while the tab is hidden so the plot has no hole (`SignalsTab._background_check` on the app tick). All of them stop when the FMS is attached, NT is down, the lock is on, a file is opened or the app quits. Plot time is seconds from the live session start (`live_t0`, server clock) or from the file's first sample. Values are drawn as steps (sample-and-hold, `stepMode="left"`). **Units are never guessed**: only the topic's `"unit"` property (`nt4.unit_of`; `Topic.properties` on both NT clients, the entry metadata in a `.wpilog`), else blank. Upper strips keep their time axis with `showValues=False`, because pyqtgraph draws the vertical grid from the axis. State: `<data dir>/signals_state.json`; named layouts: `<data dir>/signal_layouts/*.json`. pyqtgraph needs `QtOpenGL`, `QtOpenGLWidgets`, `QtSvg` and `QtTest`: don't exclude them in `build_exe.ps1`.
- **Window**: opens maximized; each tab sits in a `QScrollArea` (`MainWindow.show_tab(tab)` selects one) so small laptop screens scroll instead of cutting off the bottom.
- **UI threading**: all network or disk work runs in `Job` (a background thread). Results come back through Qt signals to the UI thread. Never block the UI thread on SSH or HTTP. A `Job` keeps itself alive until its done/failed callback has run on the UI thread (`Job._release`), so fire-and-forget `Job(...).start(cb)` is safe (before 0.5.0 the callback could be lost).

## Testing

```
.venv\Scripts\python -m pytest
```

All tests run without hardware. Tests use fixed local ports in the 158xx range (fake robot, fake MJPEG server). Things the tests **can't** prove, which need a check on the real robot:

- the real SystemCore NT4 server accepts this client (subprotocol, subscribe options, time sync);
- 2027 control word bit layout and the `/DriverStation` vs `/FMSInfo` table name (both are read);
- `sha256sum`, `date +%s` and `df -k` output on the SystemCore (BusyBox);
- SSH `direct-tcpip` forwarding through the SystemCore for "via" hosts;
- hoot file naming and folder layout.

## Style

Python 3.13, type hints, dataclasses, small modules. Keep user-facing messages plain and specific: students read them in the pits. When you change a safety rule or a data format, update this file and `README.md`.
