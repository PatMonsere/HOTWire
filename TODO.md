# HOTWire TODO

## UI
- [x] Logs tab: **Select: All / None / New practice logs** buttons.
- [x] Open **maximized (full size)** on launch (also when restored from the tray).
- [x] Jetson tab: "USB errors" ignores the `fusb301` boot message; counts disconnects, over-current, descriptor read errors and resets after the first 60 s. Hover the number for the last one.
- [x] Jetson tab: heartbeat section (alive, vin / lowest vin, throttled, reboots, USB disconnects, event list) from `/HOTVision/heartbeat` and `/HOTVision/events` on NT. Shows "not published" until the `jetson-heartbeat` branch is on the Jetson.
- [x] Logs tab: "Modified (robot clock)" header fits; tabs scroll instead of being cut off on short screens (the window needed 833 px before).
- [x] Closing the window **quits the app** instead of hiding it in the tray ("minimize to tray" setting removed; "Start minimized" now minimizes to the taskbar).

## Release
- [x] Bump `hotwire/__init__.py` `__version__`: now 0.3.0 (release v0.2.0 was built from `signals-tab` with 0.1.0 in it).
- [x] Merge `signals-tab` into `main` (with release v0.3.0, 2026-11-24).

## Next up (user, 2026-12-04)
- [x] Done (2026-12-05): **event folder** checkbox + name on the Logs tab (`folders.py`): everything goes to `<save>/<event>/` (`<MATCH>/`, `misc/<date>/`, `PitTests/`, `snapshots/`, `camera_settings/`) until it's turned off (user's idea, simpler than guessing the event from file names). Earlier: a match's `.hoot` now goes into its match folder `<EVENT>/<MATCH>/` with the `.wpilog` (matched by start time, robot time zone learned from the logs) and is pulled with "only match logs" on. Layout kept as an event folder with a subfolder per match (user, 2026-12-05). Still open: logs from the event days that aren't matches (practice field, pits) still go to date folders; check `.hoot` names with a real FMS. Original note: **All of an event's logs in one folder**: today FMS match logs go to `<save>/SystemCore/<EVENT>/<MATCH>/` (`logsync.destination`), one folder per match. Put every log from the event in a single event folder instead. Create the folder when the first log from that event is pulled (not ahead of time), then save each later log from the same event into it.
- [x] Done (2026-12-05): each pit run gets a `jetson/` folder (`jetson.save_setup`: live camera list with K/D/transform/settings, `.config` files, v4l2 controls, HOTVision version). Check on the real Jetson that `git`, `v4l2-ctl` and the `.config` path work. Original note: **Save the camera calibrations after the pit test**: when a pit test finishes, save the cameras' current calibrations/settings (from HOTVision) into that pit test's folder (`<save>/PitTests/<stamp>/`), so each run records the camera setup it was tested with.
- [x] Done in 0.6.4: **Remove the Competition lock button** (user, 2026-12-05): the FMS gate already blocks everything on the field, and "Competition lock" is easy to mix up with the new Event folder. Remove the header button, `settings.competition_lock`, `AppContext.locked`/`set_lock`, the lock branch in `robotstate.gate` and the NT stop/start for it; update AGENTS.md hard rule 1, README and the tests (`test_gui_smoke` lock step, gate tests). A saved `competition_lock: true` must not leave a user locked out (ignore the old key in `Settings.load`).

- [x] Done (2026-12-05, HOTWire side): **hold-to-run pit test** on the Pit Test tab (`pitcheck/steps.py`): one row per check before the run (Step / Check / Status / Time / Result / Limit / Note, metrics under each), robot steps without checks as grey rows, banner with the robot's step and state, start/stop recording with the robot, last full attempt graded after a pause, timed out = fail, aborted = not run, step list mismatch hint. Robot side: `2027_Biocore_Base/TODO.md` (dead-man triggers, step timeouts, `HOT/Pit/State`, `Steps`, `Held`, `StepIndex`, `StepCount`). Still to do: try it with the real robot code once it publishes these; then update `examples/pit_checks_2027.yaml`'s instructions.
## Energy tab (0.6.0, idea from 1678's PowerSlice)
- [x] Energy tab: robot logs in the save folder (newest first) with totals; the selected/newest log's per-subsystem energy (kJ, %, Ah, avg / peak W, auto / teleop), battery lowest / avg and time below 11 / 10 V, and a plot of energy / power / current per subsystem over time with the battery voltage below. Uses every `Energy/*` meter in the log.
- [x] Log list range (today / last 2 days / last 7 days / last 10 or 25 logs / all) and a plot cursor with each part's kJ / W / A at that time (0.6.1).
- [x] Pit checks: `mah_max` (charge drawn, current signal) and `rise_max` (counter growth); `pit_checks_2027.yaml` has loose `mah_max` limits (~3x the 2026-11-28 run).
- [ ] **Robot code (2027_Biocore)**: an `EnergyMeter` for every motor subsystem (today: Drive, Intake, Total). Each new one shows up on the Energy tab by itself; the "Other (not metered)" row shows what Total covers that no named meter does.
- [ ] Check on a real match log (FMS: auto + teleop split, event / match names).
- [ ] Later: battery health per battery (internal resistance from voltage sag vs current, needs a battery ID per match), Signals tab cursors showing Ah / energy between them, CSV export, energy groups (YAML) for robots without Energy/* meters.

## Pit Test tab: camera check
- [x] **Cameras alive as part of the pit test** (built 2026-11-30, `pitcheck/cameras.py`; tested on the fake robot only). Still to do on the robot: check what `status/` really publishes, set `cameras: expect:` and `min_fps` in the robot's checks file, and see whether a still scene looks "frozen" on the stream (only a warning for now). Original note (user, 2026-11-30): when recording starts, check the cameras in the background and report each one as a pass/fail row in the pit test report, next to the motor checks. Per camera:
  - alive: `/HOTVision/<cam>/connected` true and `capture_fps` near its setting (e.g. > 80 % of it) for the whole recording;
  - no recent disconnects: `/HOTVision/events/usb_disconnects` doesn't go up during the recording, and HOTVision's last event isn't a disconnect within the last few minutes; Jetson heartbeat alive (`/HOTVision/heartbeat/seq` moving), no `throttled`, `vin_min_v` OK;
  - status good: `/HOTVision/<cam>/status/...` (camera health from the `jetson-heartbeat` branch) says OK;
  - picture really arrives: open each camera's overlay stream (`/stream/<cam>/<pipeline>`, gate `manual=True`) for a few seconds and check frames come in at a sane rate and aren't black / blown out (`StreamReader` quality stats). Close the streams when done (hard rule 5 / 7: also in `PitTab.shutdown`).
  - Which cameras: the ones that have a `connected` topic (like the Cameras tab), or a list in `pit_checks.yaml` (e.g. a `cameras:` section with per-camera min fps), so a missing camera fails instead of being silently skipped.
  - Save the camera results in `report.txt` / `report.json` with the rest; drop all camera subscriptions with the FMS like the other pit subscriptions. Check first what `status/` actually publishes on the robot.

## Cameras tab: image tuning (0.5.0)
- [x] New layout: camera tiles fill the tab's height on the left (2 columns up to 4 cameras, 3 for 5-6), settings panel on the right. Click a tile to select it, double-click to stream only that one.
- [x] Settings panel: exposure, gamma, contrast, brightness (Read from camera / Apply), Tune this camera / Tune all / Stop, before/now table (settings, tags per frame, capture fps, ambiguity, picture brightness and contrast, blown highlights, crushed shadows, score), Show before (picture from before tuning in the tile), Keep / Undo / Keep all / Undo all.
- [x] Tuning runs from the laptop through HOTVision's existing API (no Jetson changes): the same four settings tuned by hand in the shop; tags first, then capture fps and ambiguity; picture limits throw out washed-out or very dark settings; exposure capped at one frame. Settings from before are kept on the laptop until Keep/Undo; quitting puts them back, a crash is offered back on the next connection.
- [x] 0.5.1: each setting has a slider next to a small number box (no up/down arrows; nothing is sent until Apply; slider ranges are the camera's real ones from v4l2-ctl, read with "Read from camera"); the before/now table shows every row without its own scrollbar.
- [x] **0.5.3**: everything marked "0.5.3" below. Tests: `test_camtune.py` (kept_before, no_effect, same-settings helpers), `test_gui_camtune.py` (backup file, single camera stays, same settings, restore), `test_gui_pit.py` (checks file on the tab, wrong-file hint, battery defaults).
- [x] **0.5.4**: pulsing measured and counted (steps 1-2 of the flicker item below), exposure 83 always tried, blank table fixed, "Camera tuning wasn't finished" right after Apply fixed (the camera is marked as this session's before the background save, and the question only covers changes saved before this session started). Checked on the robot 2026-11-28 (0.5.4, user: "all seemed to work good"): ~22-25 s per camera; LEFT 83 → 60 exposure and BACK_LEFT contrast 14 → 8 kept with the same tags (4.0, 3.2: only allowed when a picture problem was fixed), FRONT and BACK_RIGHT kept their old settings.
- [x] 0.5.4 fixed (the table keeps the measures; status says "no change — kept the old settings"). **Before/now table is blank when tuning changes nothing**: if no setting beats the old ones (`kept_before`), the table shows nothing, so you can't see what was measured. Cause: `CamerasTab._finish` drops the camera's review entry (`self.review.pop(cam)`) along with the pending entry. Keep the review (before settings + measure, "now" = same settings + the final measure, both scores) and show "No change: kept the old settings" in the status / table instead of "Keep or Undo"; only skip the pending entry, since there's nothing to Keep or Undo. Same for a "same settings" run that didn't beat the cameras' own settings (show the tried settings and scores there, then the cameras go back).
  - Checked 2026-11-28 (0.5.3): every blank table so far was this case. The log shows all three runs (BACK_LEFT once, LEFT twice) ended "no setting decoded clearly more tags, kept the old settings".
- [ ] **Flicker from 60 Hz lights (pulsing picture)**: LEFT's kept settings (exposure 18 = 1.8 ms at 100 fps) pulse under the shop's ceiling lights, while some tried settings didn't. Mains lights flicker at 120 Hz; an exposure shorter than one flicker cycle (8.33 ms = `exposure_time_absolute` 83) catches each frame at a different point of it. Tuning only looked at tags, so it can keep a pulsing setting. Do:
  1. **Measure pulsing**: frame-to-frame change of picture brightness during each try (compute a tiny brightness on every stream frame, not every 5th; the stream is ~30 fps and the pulsing shows there). Treat strong pulsing like washed out / too dark (a picture limit), so it loses even with good tags.
  2. **Try a flicker-safe exposure**: always include 83 (8.33 ms; still fits a frame at 100 and 120 fps) among the exposure tries, and prefer it when tags are about equal.
  3. **Anti-flicker control**: `power_line_frequency` is **50 Hz on the Thriftiest** (CAM1), 60 Hz on the Arducam BW-02 (LEFT). Set every camera to 60 Hz (value 2) and show/check it in the camera health. It's not one of HOTVision's settings today (HOTVision only sets brightness, contrast, exposure, saturation, sharpness, gamma, gain, white balance, hue, backlight), so HOTVision needs it added to its settings, or HOTWire sets it with `v4l2-ctl` over SSH.
  4. Event lighting may flicker differently (LED PWM): measuring (1) covers it.
- [ ] **Thriftiest swing may be flicker**: its ~0.75 s brightness swing (measured 2026-11-28) fits a beat between 120 Hz light flicker and its ~121 fps capture, with its anti-flicker set to 50 Hz. Next robot day: set `power_line_frequency` to 60 Hz (`v4l2-ctl -d <CAM1> -c power_line_frequency=2`), then measure the swing again and re-test exposure.
- [x] 0.5.3 fixed: **"Tune this camera" leaves the single-camera view**: with one camera shown alone (double-click), Tune this camera switches back to all cameras. It should stay on that camera; only **Tune all** should show all. Cause: `CamerasTab.start_tuning` always calls `_set_solo(None)` (it should only when a tuned camera isn't the one shown), and `_set_solo` refuses to go back to one camera while tuning runs.
- [x] 0.5.3 done (`<save>/<Jetson>/camera_settings/<stamp>_before-tune.json`, `_before-apply`, `_before-restore`; saved before the first change since the last Keep/Undo; **Restore from file…** shows file vs now, then sends it). Original note: **Backup file before any change**: before Tune or Apply touches a camera, save ALL cameras' full settings to `<save>/Jetson/camera_settings/<stamp>_before.json` (that folder now has a hand-made `2026-11-28_15-04-06_tuned-2026-11-28.json`). Add **Restore from file…** (pick a backup, show it next to the current values, send it). Keep/Undo only cover the last change; 2026-11-28 the originals had to be dug out of a Jetson snapshot taken 7 min before tuning.
- [ ] Results 2026-11-28 (shop by a big window, all kept, then put back to the originals): BACK_RIGHT 3.0 → 4.0 tags, LEFT 3.1 → 3.8, FRONT and BACK_LEFT no change (4.0, 2.0) but their settings still changed (tie-breakers). Exposures went very low (9–14) on the cameras facing the window.
- [x] 0.5.3 done: **Keep the old settings unless tags clearly improve**: a setting only moves when it's clearly better, and the result is kept only if it beats "before" by 0.2 tags per frame (or fixes a washed-out / dark picture); otherwise the camera ends on its old settings and the log says so.
- [x] **Crash fixed (0.5.2):** on 2026-11-28 HOTWire grew to 51 GB with 4 streams up on the Cameras tab (Windows low-memory warning at 15:05, then app hangs, VS Code died, reboot). Each stream sent every frame to the UI; with the bigger tiles (0.5.0) the UI fell behind (worse while the window was in the background) and the waiting frames queued without limit. Now at most one frame per camera waits (`StreamReader.frame_shown`, frames in between are dropped; `test_slow_ui_drops_frames_instead_of_queueing`). **Check on the laptop:** leave the Cameras tab streaming for 15+ min, switch apps a few times, and watch HOTWire's memory in Task Manager (should stay flat).
- [x] 0.5.3: **Tune all, same settings** (one set for every camera: each try goes to all cameras and is scored as their mean; it first measures each camera at its own settings and only keeps the result if it beats them, else puts every camera back). Original note: **Next year every camera is a Thriftiest Cam** (team decision 2026-11-28). The Thriftiest's gain can't be changed (the Arducams' can), so tuning exposure, gamma, contrast and brightness is the right set. With one model, the **same settings on every camera** make sense: add a "same for all cameras" tune (tune them together or average the results, apply one set to all). Today's mix (BACK_LEFT Arducam OV9281, FRONT / LEFT Arducam BW UC844xx with gains 0 / 74 / 65, BACK_RIGHT Thriftiest) is why their tuned values differed so much.
- [ ] **Tune for the room, not one direction**: uneven light (window) changes the best exposure with the robot's heading. Measure each step at 2–4 headings (turn the robot between rounds) and pick the best worst-case score. Or: point all cameras at the same tags, tune, average, apply to all (works once they're all the same model).
- [ ] HOTVision's config still has `BACK_RIGHT_orig` (the old Arducam BW-01, not connected). Remove it or keep it as a spare entry, on purpose.
- [ ] Try it on the robot: park where each camera sees 2+ tags, Tune all, compare with the shop settings (BACK_RIGHT: exposure 60, contrast 32, gamma 170, brightness 0). Check the time (target ~25 s), that v4l2-ctl ranges are read over SSH (Activity log says if not), and the picture measures with real tag images.
- [ ] **Faster tuning steps, about 0.5 s each** (user, 2026-11-28: feels much too slow). On the robot a camera took ~30 s for ~15-18 steps, about 2 s per step. **Measured 2026-11-28 on BACK_RIGHT (Thriftiest), settings restored after:**
  - Settings POST: **~0.6 s** every time (0.52-0.64 s); one setting instead of four saves only ~0.06 s. So each `v4l2-ctl` is ~20 ms and the rest (~0.5 s) is HOTVision saving its config after every change (`_save_config` reads back every setting of every camera with `v4l2-ctl`).
  - A brightness or gamma change already shows in the first stream frame after the POST returns: no settle time needed beyond stream lag.
  - Tag count steady over 0.2 s windows (4.0 every window; AprilTag detector 45-75 frames/s). Picture brightness swings ~+-18 % on a ~0.75 s cycle at every setting (stdev of the window mean: 6.2 at 0.2 s, 2.9 at 0.5 s, 0.3 at 0.8 s).
  - [x] Set `SETTLE_S` 0.3 → **0.1** and `MEASURE_S` 0.8 → **0.5** (`camtune.py`): ~1.2 s per step (0.6 POST + 0.1 + 0.5), ~20 s per camera instead of ~30. Check on the robot that scores repeat (same settings measured twice score the same).
  - [ ] To get to ~0.5 s per step, the POST has to get faster: add a "don't save" option to HOTVision's `POST /api/cameras/<cam>/settings` (save once at Keep), or set the camera with `v4l2-ctl` over one SSH session during tuning and POST only the final values.
  - Sending only the changed setting isn't worth it (~0.06 s).
- [x] 0.5.3: tuning now notices a setting that changes nothing (picture, fps and tags all flat over its coarse tries), leaves it as it was, skips its fine steps and says so in the Activity log.
- [ ] **The Thriftiest ignores exposure** (2026-11-28, BACK_RIGHT): HOTVision sets `auto_exposure` = 1 (Manual) and `exposure_time_absolute`; the camera reports back 10, 60 or 200, but the picture doesn't change and capture stays ~121 fps even at 200 (20 ms, which should limit it to ~50 fps). On 2026-11-24 exposure did change the capture rate (58 → 120 fps), so it may only work in some state. Next robot day: restart HOTVision (or replug the camera) and test exposure again first. If it stays ignored, drop exposure from tuning for the Thriftiest (saves 6 of ~16 steps) and ask the maker how to set it. Gain isn't adjustable on the Thriftiest either (it is on the Arducams).
- [ ] **The Thriftiest's picture swings on its own**: brightness goes up and down ~+-18 % on a ~0.75 s cycle at every setting. With exposure ignored, it looks like the camera's own auto exposure is still running despite "Manual Mode". It makes the picture (and maybe tags near the edge of detection) vary over time. Look for another control or a firmware setting that turns it off; ask the maker. Test scripts: the scratchpad `tune_timing.py` / `exp_check.py` / `ctrl_check.py` from this session (not in the repo; rewrite as `tools/cam_timing.py` if needed again).
- [ ] **Upgrade the Thriftiest Cam firmware and check whether gain is exposed** (user, 2026-12-08): auto tuning never changed gain, likely because the Thriftiest doesn't let us set it (see above; `camtune.TUNE_KEYS` leaves gain out). Update the firmware, then run `v4l2-ctl -d <CAM> -l` and look for a gain control (and whether exposure / the auto exposure behave now). If gain is there and works, add it to `TUNE_KEYS` (at least for the Thriftiest) and check it on the robot.
- [ ] Later: a 5th camera, or a camera on the SystemCore through PhotonVision. The tiles and panel don't care where a camera lives; add a PhotonVision source (list cameras, stream URL, get/set settings, score) when it's set up.

## Signals tab
Purpose: a quick **live** check in the pits ("look at this value while we get ready"). Match log analysis stays in AdvantageScope / CTRE Tuner X, which already load everything, so no more log-viewing features here (opening a `.wpilog` / `.csv` still works as it is).
- [x] Phase 1: pop-out/pinned signal list, strips with shared time axis and L/R Y axes, wheel / drag / right-drag box zoom, 2 cursors with Δ, colors, saved layouts, live (+ basic .wpilog/.csv opening).
- Phase 2 dropped (2026-11-24): AdvantageScope 2027 already does these, so use it instead: discrete fields (booleans, strings, enums), robot mode shading ("Show Robot Mode": auto / teleop / utility / disabled), and unit-aware graphs with conversion. AdvantageScope Lite also runs in the SystemCore web UI, with nothing to install.

## Robot test day (first test on the real robot)
Everything below has only run against `tools/fake_robot.py` so far. Write down what you see (screenshots of the Activity log help); anything that fails becomes a fix item.

### Findings (2026-11-28)
- [x] 0.5.3 done (new defaults; old saved 12.3 / 12.0 moved to 11.5 / 11.0 when HOTWire starts). **Battery badge colors**: green at 11.5 V and up, yellow from 11.0 to 11.5 V, red below 11.0 V. Today it's yellow below 12.3 and red below 12.0 (`settings.py`: `battery_warn_v` 12.3, `battery_low_v` 12.0), so a healthy battery (12.28 V on 2026-11-28) shows yellow. Change the defaults to 11.5 / 11.0. These are saved in each laptop's `settings.json`, so also move old saved values (12.3 / 12.0) to the new ones, or add them to the Settings tab.
- [x] 0.5.3 done ("Checks file" list + Browse… at the top of the tab, remembers recent files, shows the file's first comment line, "Wrong checks file?" hint). **Pit Test tab: pick the checks file right there** (a file box / Browse, or a list of recent checks files), not only in Settings → Pit checks file. Today the 2027 Pit Test ran against the 2026 `pit_checks.yaml` and every check said "missing"; switching meant going to Settings. Also show which robot the file is for (its first comment line or file name) so a wrong file is obvious, and a hint when no check finds its first signal ("wrong checks file?").
- 2027 Pit Test graded from the robot log with `pit_checks_2027.yaml`: 5 pass, "6 Turn slowly" fails (0.20 rad/s vs placeholder 0.3-0.7). Not a fault: Biocore's `driveRobotRelative` is open-loop voltage, so it reaches ~40 % of the asked turn rate and ~70 % of the asked speed. Learn limits from this run, or switch the Pit Test to closed-loop velocity in Biocore.

### Findings (2026-11-25)
- [x] Fixed: the banner and the Values strip headers use the theme's colors (`palette(alternate-base)` / `palette(text)`). Original note: Pit Test tab: the "Robot pit step" banner is unreadable in dark mode (white text on the light #eef2f7 background, seen in 0.4.0). Set the text color with the background (or use the palette's colors) so it works in light and dark themes. Check the other hard-coded light backgrounds too (Values panel strip headers use #eef2f7).
- [x] Signals tab: with the signal list collapsed, the signal names are squished. Now: a narrow list hides the Type column first, the name column keeps room for the names, long names are cut in the middle ("…"), hover for the full name. **Check on the laptop** that this is the squish you saw.
- [x] Values tab: the columns can't be resized. Now they fit their contents until you drag an edge, then keep your width (double-click an edge to fit again).
- [x] Fixed: non-`WPILIB_` files (`.hoot`) are dated by the UTC date the robot last wrote them, like the `WPILIB_` names, so they land in their session's date folder. Original note: Today's `.hoot` was saved under yesterday's folder (`SystemCore/2026-11-24/2026-11-24_18-23-02/`). CTRE names the folder from the robot clock at code start, before the DS sets the time, so the SystemCore still had about the time it was last shut down. The `.wpilog` (named after the DS set the time) went to the right day. Date `.hoot` files by their download time or the matching `.wpilog` instead of the folder name, or at least flag folders whose date doesn't match the robot's file modified time.
- [x] Pit Test tab: show the robot's current pit step. Done: banner at the top of the tab (live), recorded with every run, `robot_step` in `report.json`, and checks can use `start_step: "2/6"`. Original note: 2027_Biocore publishes `/HOT/Pit/Step` (string, e.g. `2/6 Intake deploy and roll in (running)`, or `press d-pad right to start`). Show it big at the top of the Pit Test tab, live, and save it with the recording. Then let checks start on the step name (e.g. `start_when: step == "2/6 Intake deploy and roll in"`) instead of guessing from signal edges, which fixes the "steps get mismatched" problem below. Signals tab already shows it in the topic tree, but it's a string, so it can't be plotted.
- [x] **Pit test infra for the 2027 robot**: `examples/pit_checks_2027.yaml` (6 checks on `start_step`, loose limits, HOT/Pit/... readings). **Try it on the robot.** Original note: HOTWire just needs to run with Biocore's Pit Test opmode, record the signals live and grade from a checks file. Write a starter `pit_checks.yaml` for Biocore's 6 steps (`/HOT/Pit/Step`, intake pivot / roller, `Drive/TotalCurrent`) with loose placeholder limits, only to prove the path works end to end. Note: Biocore's motor readings are in the log file only (not NT), so live grading can only use `/HOT/...` values; grading from the `.wpilog` sees everything. Planned on the robot side: during the Pit Test only, Biocore publishes intake and drive readings under `/HOT/Pit/...` (see 2027_Biocore `TESTING-2026-11-25.md`), so live grading can use those.
- [x] **Pull the Driver Station logs too**: done (`hotwire/dslogs.py`): Auto mode and the **Copy Driver Station logs** button copy them into a `ds` folder next to the robot log of the same session (by name time, within 30 s), else the day's folder; originals stay; last 14 days (setting). Deleting old ones from the laptop: not done. Original note: copy `C:\Users\Public\Documents\FIRSTDriverStation\Logs\FIRST_DS_<UTC date>_<time>.wpilog` (local files, no SSH) into the same save folder as the robot logs from that session. A DS log starts at the same second as the robot log when the DS connects to new robot code (e.g. `FIRST_DS_20261125_234634` and `WPILIB_20261125_234634`), so match them by name / time. Keep the originals on the laptop (the DS manages them), or add a setting to delete copied ones older than N days. They hold the robot's console, errors and alerts, which the robot log doesn't have.
- [ ] **One folder per session**: today a session's files are spread out: `SystemCore/<date>/` has the `.wpilog` files and one `.hoot` folder per code start, the `.hoot` can land in the wrong date (see above), and DS logs aren't pulled. Group each robot code run (`.wpilog` + its `.hoot` + its DS log + pit test recording) in one folder, e.g. `SystemCore/<date>/<HH-MM-SS>/`, named from the `.wpilog` time. Match the `.hoot` by its start time relative to the `.wpilog` (robot clock may be off before DS sync: use the file modified times on the robot).
- [ ] **Jetson data next to the robot logs**: the Jetson can't be tied to one robot run, so don't put it in the session folders. Pull the Jetson's HOTVision logs and the health snapshots per day into `Jetson/<date>/` (manual and auto, like the robot), and add a "Jetson snapshot" action that saves one into the session folder when you want it next to a run (e.g. after a match or pit test). Check what HOTVision writes on the Jetson first (log files? journal only? `journalctl -u hotvision` export?). The Jetson device today has `auto: false` and the SystemCore's log_dir (`/home/systemcore/logs`), which is wrong for it.
- [x] Settings tab: red "Unsaved settings: Save / Undo changes" bar, the tab is marked "● unsaved", quitting asks Save / Discard / Cancel. Original note: changes only apply after **Save settings**, and that's easy to miss. "Auto mode pulls only FMS match logs" was ticked but never saved (`settings.json` still had `false`), so Auto kept pulling practice logs after a robot code restart. Either save each change right away, or show a red bar at the bottom ("Unsaved settings: Save / Undo") while anything differs from the saved file, and ask before leaving the tab or quitting with unsaved changes.

### Findings (2026-11-24)
Fixed (check them on the robot next time):
- [x] Signals tab: the signal list's name column can be widened (drag its edge; double-click the edge fits the longest name; the list scrolls sideways), and the popped-out list has a drag edge to make it wider. Hover a name for the full topic.
- [x] Activity log at the bottom: half the height (drag the splitter for more).
- [x] Cameras tab: each tile is about half the window wide and as tall as the camera's picture shape allows; one camera alone fills the width.
- [x] Auto log pull with **"Auto mode pulls only FMS match logs"** unchecked: it did pull practice logs later the same day, so it works (the first try was probably still waiting for its 60 s re-check or the robot state).
- [x] Logs tab: each file's row fills green as it downloads, stays green when saved, turns red if it failed.
- [x] Signals tab: the plotted signals keep recording while you're on another tab (small send-all subscription), so the plot has no gap. The topic tree still only updates while the tab is open. Everything stops on FMS, lock, NT down or quit.
- [x] Jetson tab: health in two columns, every temperature sensor on its own row (hottest first, colored).
- [x] Settings tab: two fields per row, checkboxes two per row, device table tall enough for every device.
- [x] Competition lock: **"Competition lock while running"** removed (the DS runs in practice and the pits too). The lock is the manual button; with the FMS attached the field gate already blocks SSH, downloads, deletes, streams and Signals live.
- [x] Pit Test live view: a check is graded 0.5 s after its window ends (robot NT data arrives in ~100 ms batches), so it no longer shows **fail** for a moment before passing.
- [x] With the FMS attached, HOTWire also drops its Cameras, Jetson heartbeat and battery NT subscriptions, so only the tiny DS/FMS one stays. They come back when the FMS is gone.

### Before you start
- [ ] Laptop on the robot network (tether or radio). Note which, because download speed differs a lot.
- [ ] Settings: SystemCore and Jetson hosts correct, SSH key installed on both (**Set up key (password once)…**), **Test connection** passes.
- [ ] Note **Settings → NetworkTables client**: which backend loaded (pyntcore or built-in)? Test both if you can (force each one, restart).
- [ ] Copy `%APPDATA%\HOTWire\settings.json` somewhere first, so you can go back.

### NetworkTables (never tested on the real SystemCore)
- [ ] Header shows NT **connected** to `10.0.67.2:5810` within a few seconds. If not, copy the Activity log error.
- [ ] Unplug / replug the tether (or reboot the robot): NT reconnects by itself.
- [ ] Robot state badge: **disabled** / **enabled** follow the Driver Station. Note which table works: `/DriverStation` or `/FMSInfo` (2027 control word bit layout).
- [ ] Enable the robot: downloads and deletes are blocked; Cameras and Jetson health still work.
- [x] (removed in 0.6.4) **Competition lock** on: NT disconnects, nothing connects. Off: NT comes back and subscriptions still work (Signals values update again).
- [ ] Robot code still runs normally with HOTWire connected (HOTWire only subscribes and never publishes).
- [ ] Battery badge says "n/a" (expected until the robot publishes `/HOT/Robot/BatteryVoltage`).

### Auto log pull
- Auto only runs when NT is connected and the robot is **disabled** with no FMS (state unknown = does nothing).
- Auto pulls **only FMS match logs** by default, and there's no FMS in the pits. To test it, uncheck **"Auto mode pulls only FMS match logs"** in Settings, then check it again afterward.
- [ ] With that box unchecked: auto finds the practice logs, skips the one being written (`in_use`, robot clock), downloads, verifies the SHA-256 **on the robot**, then deletes the robot copy. Check the files in `<save>/SystemCore/<date>/` and that `download_index.json` lists them.
- [ ] `sha256sum`, `date +%s` and `df -k` work on the SystemCore (if hashing fails, nothing gets deleted: check the Activity log).
- [ ] Enable the robot during a download: it stops, and the `.part` file is cleaned up or resumed later.
- [ ] Note the download speed (tether vs radio) and that a big log doesn't stall (the earlier SFTP fix).
- [ ] `.hoot` files: names and folder layout, and do they get pulled?
- [ ] Check the box again: practice logs are skipped again.
- [ ] Later, at a real event or with FMS: match log names (`WPILIB_<date>_<time>_<EVENT>_<MATCH>.wpilog`?) are recognized by `logsync.is_match_log` and saved to `<save>/SystemCore/<EVENT>/<MATCH>/`.

### Manual logs
- [ ] Manual list, **Select All / None / New practice logs**, download and delete work.
- [ ] State unknown (NT down): manual actions ask "are you in the pits?".

### Signals tab (live)
- [ ] **Live robot** source shows the `/HOT/...` tree with values updating (0.5 s).
- [ ] Plot a few Kraken values (velocity, supply current) while running motors: smooth steps, no gaps.
- [ ] Rate of send-all samples and pit laptop CPU with ~5 and ~20 plotted signals.
- [ ] Switch to another tab: live subscriptions stop (CPU drops); come back and they resume.
- [ ] Units column blank (expected until the robot publishes `"unit"` properties).
- [ ] Open a downloaded `.wpilog` from today: signals load and plot.

### Pit test: record live, then analyze afterward
Goal: run the robot's pit test routine and grade it in HOTWire, both while it runs and from the files afterward.

Robot side:
- [ ] Deploy the `pit_test_mode` branch of `Rebuilt_Systemcore`.
- [ ] Driver Station in **Utility** mode, enable; the driver's **back** button steps through the routine. Write down the step order from the console prints: the checks are matched in order by `start_when`.
- [ ] Check that DataLogManager logs NetworkTables in that branch (`DataLogManager.start()` + NT logging on), otherwise **Analyze a log file…** on the robot's `.wpilog` won't find the signals.

HOTWire setup:
- [ ] **Pit Test → Edit checks…** starts from `examples/pit_checks.yaml`. Use **Insert at cursor** / the signal picker with the robot live to confirm every alias points at a real topic (e.g. `HOT/Drive/TotalCurrent` and the names with spaces, like `Shooter/Left Top`).
- [ ] Put the checks in the same order as the robot's steps, and set `start_when` thresholds that only trip when that step starts.
- [ ] The limits are placeholders, so expect fails or warns on the first run. That's fine.

Live:
- [ ] **Start recording**, then run the routine. During the run, each check should show `running` and then pass / warn / fail as its window finishes; the chart follows along.
- [ ] A `peak_max` breach should fail right away (live mode).
- [ ] **Stop & analyze**: report is written to `<save>/PitTests/<stamp>/` (`recording.csv`, `report.txt`, `report.json`, `pit_checks.yaml`).

After the test:
- [ ] **Learn limits from this run…** on the healthy robot: the suggestions look sensible, targets (`final`, `settle_to`, `tolerance`) are unchanged, and the YAML comments survive the save.
- [ ] Run the routine again with the learned limits: everything passes.
- [ ] **Analyze a log file…** on the saved `recording.csv`: same results as live.
- [ ] Download that session's `.wpilog` from the robot and **Analyze a log file…** on it: same checks found, similar results (timestamps come from the robot).
- [ ] Copy the learned `pit_checks.yaml` into `examples/pit_checks.yaml` (or keep the team copy) and commit it.

Pit test results (2026-11-24, two runs in `WPILIB_20261124_221123.wpilog`):
- [x] The old checks missed the shooter and load/fire steps: the old checks used Shooter **Left Top**, which never published anything but 0. `examples/pit_checks.yaml` now has one check per robot step (11 checks) using Left Bottom / Right Top, with limits from both runs. The live recording gave the same numbers as the robot log.
- [x] Learn made limits too tight (one run's 9 A roller peak became `peak_max: 11.2`, next run peaked at 47 A). Learn now suggests `peak_max` = 1.5 × peak (was 1.25).
- [x] Re-run the pit test with the new checks and confirm all 11 pass (passed).
- [x] Live view: the first check showed **fail** for a moment, then **pass**. Likely graded before the window's last NT samples arrived; live mode now waits 0.5 s past the window (see Findings). Confirm on the next run.
- [ ] For the 2027 robot: new topic names and steps, so write a new checks file (same layout: one check per routine step, start_when on a signal that only changes at that step).
- [ ] **Shooter Left Top** reads 0 the whole time (position, velocity, current). Is the motor there / on the CAN bus? `ShooterKraken.runVelocity` commands it.
- [ ] **Intake didn't fully extend in run 2's load/fire steps**: stopped at 0.17 (should be 0.065) and held ~15 A for 6 s. Something in the way (balls?). The new checks fail 4a/4b when this happens.
- [ ] The intake roller topic only has data from 2 of the 3 rollers' `update()` (`IntakeKraken.updateStats` skips `m_RollerKraken3`), on top of the shared name.

Things that may need code or robot changes (write down what you hit):
- [ ] The 3 intake "Roller" motors share one topic, so only one shows up. Rename them in the robot code.
- [ ] No setpoints or step names on NT, so checks can only use fixed targets and `start_when` edges. If steps get mismatched, publishing the step name would fix it (see Robot code below).

### Cameras and Jetson
- [ ] Cameras tab: tiles for every connected camera, overlay streams play; hide the tab or minimize: streams stop. Note fps and quality.
- [ ] "via" SystemCore (SSH `direct-tcpip` forwarding) works, if the Jetson is only reachable through the SystemCore.
- [ ] Jetson tab health polling and snapshots save to `<save>/Jetson/snapshots/<stamp>/`.
- [ ] Heartbeat section with the `jetson-heartbeat` branch running on the Jetson (fake robot only so far).
- [ ] USB error count on the real Jetson: is it 0 after a clean boot?

### Close
- [ ] Close the window: HOTWire quits, nothing keeps running on the robot (no SSH sessions, no streams).

## SystemCore system NT server, port 6810 (listed on the robot 2026-11-25)
`tools/nt_topics.py --port 6810` found 470 topics, served by the SystemCore OS (`limelightosr-2027.0.0-alpha17`) whether or not robot code runs. Read-only for HOTWire. Useful ones:
- [x] **Robot state:** done (`hotwire/systemserver.py`): decoded by hand (field 5 ControlWord; bits checked against the DS logs; FMS bit 4 unverified, so it only adds the field lock). Used when robot code's state is unknown. **Check on the robot:** stop robot code, the badge should say "Disabled (…) · no robot code" and follow enable/disable. Original note: `/Netcomm/Control/ControlData` (`proto:mrc.proto.ProtobufControlData`) and `/Netcomm/Control/MatchInfo` (empty without FMS). The schema is on the server (`/.schema/proto:MrcComm.proto`). Decode it, then check on the robot which fields are enabled / mode / FMS attached (toggle enable while watching). If it works, use it for the field gate so it works without robot code.
- [x] **Battery badge:** uses `/sys/battery` first (no robot code needed). Original note: `/sys/battery` (volts). No robot code needed, so it replaces waiting for `/HOT/Robot/BatteryVoltage` (Biocore publishes `/HOT/Robot/BatteryVolts` anyway).
- [x] **Robot disk:** free disk in the header's SystemCore label (not on the Logs tab yet). Original note: `/sys/storage`, `storageavail`, `storagetotal`, `storageutil` (bytes, %). Show it on the Logs tab without SSH.
- [ ] **SystemCore health panel:** partly: the header shows robot code, CPU, temperature, disk, and turns red on brownout / CAN bus down / no robot code / eMMC not good; tooltip has OS version and RAM. A full panel (faults struct, CAN counters) is still open. Original note: `/sys/cpu`, `ram`/`ramutil`, `temp`, `brownout`, `faults/data` (`struct:IOFaults`: brownout, io, rsl, usb, display, imu, ...), `faults/canbus_down`/`canbus_unavail` and `faultcounts/...`, `emmc/status` and lifetime, `osver`, `osslot`.
- [ ] **CAN:** `/diagnostics/canbusutil`, `canbusfps`, `canbuserr`, `canbushealth`, `canbusinfo`, and per-interface counters (`/diagnostics/can0`, `can1`, `can_s0`...). Work out the array layouts first.
- [ ] **Alerts:** `/Netcomm/Alerts/<group>/<level>/<name>/active` and `text` (WPILib, Phoenix 6, DataLogManager, Telemetry). `active` is a timestamp, 0 when not active. Show the active ones.
- [ ] **Console:** `/Netcomm/Console/ConsoleLine`, `ErrorInfo` and `ProgramCrashInfo` (protobuf): the latest error and loop overrun breakdown.
- [ ] **Other:** `/Netcomm/Status/HasUserCode`, `HasUserCodeReady` (is robot code running?), `/Netcomm/OpModeOptions` (opmode list), `/imu/data` (`struct:IMUData`).
- `/mc/...` and `/pd/...` were empty (no device), skip for now.

## Ideas from AdvantageScope 2027 (Chief Delphi post, 2026-11-24)
AdvantageScope now downloads SystemCore logs over SFTP and skips files already saved, but has no auto pull, verify-then-delete, field/enabled check or pit test grading. Those stay HOTWire's job.
- [ ] **Robot state without robot code**: the SystemCore OS runs its own NetworkTables 4 server ("Systemcore Diagnostics" in AdvantageScope) with robot state and device IO, no user code needed. From the AdvantageScope source (`NT4.ts`: `NT4_PORTS_SYSTEMCORE = [6810]`): it's plain NT4 on **port 6810** (robot code's server is 5810; the Driver Station's is 6767), so HOTWire's NT clients can read it as they are, read-only. The source doesn't list its topics (AdvantageScope shows whatever is announced). Next robot day: list the topics on `10.0.67.2:6810` with `.venv\Scripts\python tools\nt_topics.py --port 6810` and look for the control word (enabled / FMS attached / mode). If it's there, read the robot state from 6810 so the field gate works even when robot code isn't running (today: "state unknown", and manual actions ask "are you in the pits?"). Device IO could also feed health checks.
  - Where it's defined (checked 2026-11-24): the server is part of the SystemCore OS (Limelight firmware; `LimelightVision/systemcore-os-public` is only release notes and build examples, no source). WPILib's HAL connects to it as client "RobotProgram" (`allwpilib/hal/src/main/native/systemcore/SystemServer.cpp`, `ROBOT_SYSTEM_SERVER_NT_PORT 6810`), and some topics are defined in allwpilib, e.g. Expansion Hub `/rhsp/<usb>/connected` (`ExpansionHub.java`). DS data and battery voltage do **not** go over NT: the HAL gets them from **mrclib** (`org.wpilib.mrclib` maven headers, binary shipped in the OS image, source not public).
  - **Probably not usable for the field gate yet**: the SystemcoreTesting AdvantageScope notes list "Robot mode and joystick data is not available in Systemcore diagnostics mode" as a known issue, to be fixed in a future release. Check again after OS / WPILib updates. **Update 2026-11-25:** on OS alpha17 the server does have `/Netcomm/Control/ControlData` with the robot mode (that note was about AdvantageScope's view); HOTWire now reads it (see the port 6810 section).
- [ ] **More SystemCore addresses**: AdvantageScope now connects to `robot.local` by default, and its source has SystemCore's fixed addresses: USB `172.26.0.1` on Windows (`172.27.0.1` on Mac/Linux) and its own Wi-Fi access point `172.30.0.1` (`Preferences.ts: getRobotAddress`). Add `robot.local`, `172.26.0.1` and `172.30.0.1` after `10.0.67.2` in the default SystemCore addresses (they're tried in order), and check each one on the robot.
- AdvantageScope's log download (for reference): SFTP as `systemcore` with the default password `systemcore`, refreshes the file list every 5 s, never deletes. HOTWire uses a key instead of a password, verifies on the robot and can delete.
- [ ] **2027 robot code: WPILib Telemetry API**: makes it easy to publish units, setpoints and the pit test step name (the items below). With setpoints on NT, the 2027 pit checks can compare against real targets instead of fixed numbers.

## Robot code (Rebuilt_Systemcore), needed by HOTWire features
- [ ] Publish battery voltage: `RobotController.getBatteryVoltage()` to `/HOT/Robot/BatteryVoltage` (header badge shows "n/a" until then).
- [ ] Publish each motor's setpoint and the pit test step name to NT (better pit checks).
- [ ] Give the 3 intake "Roller" motors different names (they share one NT topic now).
- [ ] Publish **units** with the signals so the Signals tab can show them: set the topic's `"unit"` property (e.g. `topic.setProperty("unit", "\"amp\"")`, or use WPILib unit topics) in `Kraken.java`. HOTWire shows no unit until then.

## Notes
- Download speed: about 0.7 MB/s (6 Mbit/s) through the VH-109 practice access point (radio limit); much faster on a direct Ethernet connection (2026-11-19).
