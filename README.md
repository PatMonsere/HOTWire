# HOTWire

Pit laptop tool for FRC Team 67 (HOT). Plug the tether into the robot and HOTWire:

- **Logs**: finds the robot's `.wpilog` / `.hoot` files, downloads them, checks each copy against the robot's own SHA-256, and only then deletes them from the robot. Files are sorted into `<save folder>/<device>/<EVENT>/<MATCH>/`; a match's CTRE `.hoot` log goes into the same match folder (matched by its start time). Point the save folder at a Google Drive for Desktop folder and the whole team gets the logs. **Select: All / None / New practice logs** ticks files for a manual download. It also copies this laptop's **Driver Station logs** (`FIRST_DS_*.wpilog`: the robot's console output, errors and alerts, which the robot log doesn't have) into a `ds` folder next to the robot log of the same session (Auto mode, or **Copy Driver Station logs**). The originals stay where the Driver Station keeps them. For an FMS **match** log (not practice), the newest pit test run from the hour before the match started is copied into a `pit` folder next to it, since that's most likely the check for that match; the original stays in `PitTests`. **Event folder** (at a competition, on the Logs tab): tick it and type the event's name, and from then on everything HOTWire saves goes into `<save folder>/<event>/`: one folder per match (robot log, `.hoot`, Driver Station log, pit test), `misc/<date>/` for practice and other logs, `PitTests`, Jetson snapshots and camera settings backups. The window title shows it while it's on. Turn it off after the event.
- **Pit Test**: the table lists every check of the selected checks file before you start (and the robot's steps that have no checks, in grey), with status, time, result and limit; open a check to see its metrics. A banner shows the robot's step and state (running, paused: hold both triggers, done, timed out, finished, aborted). With robot code that publishes its state, recording **starts and stops with the robot** (**Auto**, on by default, while the Pit Test tab is open; **Record manually** is for older robot code). If the operator lets go of the triggers, the step restarts and HOTWire grades its last full attempt. It records robot signals from NetworkTables while you run the robot's pit test routine, then grades each step (current peaks, steady current, charge drawn in mAh, reaching and settling at speed or position). The checks live in an editable YAML file. **Learn limits from this run** suggests limits from a known-good robot. It also checks the **cameras** while recording: each camera HOTVision publishes gets a pass/fail row (connected the whole time, capture fps, no camera restarts or stalled frames, and its stream opened for 4 s to see that pictures arrive and aren't black or washed out), plus a row for HOTVision / the Jetson (heartbeat running, no new USB disconnects, not throttled, events during the test). List the robot's cameras under `cameras: expect:` in the checks file so a missing one fails; `cameras: false` turns it off. It also checks every **motor's faults** the robot publishes (newer robot code: `HOT/Motors/<name>/Faults`): an active fault (for example RotorFault1) or a motor that drops off CAN fails, a sticky fault warns. That catches a faulted motor that just sits there while its partner does the work, which the mechanism checks can't see. `motors: expect: [...]` makes a missing motor fail; `motors: false` turns it off. After each run it also saves the Jetson's camera setup into the run's `jetson` folder: every camera's calibration, transform, resolution and image settings, HOTVision's config files, the cameras' v4l2 controls and the HOTVision version. Nothing is changed on the Jetson.
- **Energy**: how much battery each part of the robot used in a match, from the pulled robot logs: energy (kJ), share (%), amp-hours, average and peak power per subsystem, split into auto and teleop (only enabled time counts), plus the battery's lowest voltage and time below 11 V / 10 V. A plot shows energy (or power, or current) per subsystem over the match, with the battery voltage below; click the plot (or drag the line) for a cursor, and the "At cursor" column shows each part's energy so far, power and current at that moment, with the time, auto/teleop and battery voltage above the plot. The list on the left has the robot logs in the save folder (newest first, by the time in the log's name) with their totals; **Show** picks today, the last 2 or 7 days, the last 10 or 25 logs, or all. Needs the robot code to log an `Energy/<part>` amp-hour meter per subsystem (2027_Biocore's `EnergyMeter`); every meter it logs shows up.
- **Signals**: a signal viewer in the style of CANape / INCA MDA, for live robot NetworkTables or a `.wpilog` / recording file. See [Signals tab](#signals-tab).
- **Cameras**: live HOTVision streams from the Jetson, with checks for stalled, frozen, dark, washed-out or blurry pictures and low capture fps. **Camera tuning**: park the robot so each camera sees 2+ tags (robot disabled, no FMS: the pits or practice setup), press **Tune all**, and HOTWire tries exposure, gain, gamma, contrast and brightness on every camera at once (about 25 s) and picks the settings that decode the most tags without losing frame rate, washing out the picture, or making it **pulse** (a short exposure under 60 Hz lights catches each frame at a different point of the lights' flicker; exposure 83 = one flicker cycle never pulses, so it's always tried). If nothing decodes clearly more tags, a camera keeps its old settings; a setting that makes no difference on a camera is left alone. **Tune all, same settings** finds one set of settings for every camera (for cameras of the same model). Compare before and now (numbers, and **Show before** for the picture), then **Keep** or **Undo**. You can also set the five values by hand with the sliders (**Apply**). Before it changes anything, HOTWire saves every camera's settings to `<save folder>\<Jetson>\camera_settings\`; **Restore from file…** puts any of those back. The score also counts how steady each camera's robot pose is (the robot stands still, so any movement is noise) and, with HOTVision 0.7 or newer (`jetson-heartbeat` branch), the tags' decision margin and the pose's reprojection error; these only decide between settings that see about the same tags.
  **Tune across spots (field)**: one spot isn't the whole field. Pick the number of spots (2-8), drive the robot to the first one (disabled, standing still) and press **Measure spot 1 of N**; every camera tries the same list of about 20 settings (exposure and gain most, a little gamma and contrast, always exposure 83) in about 25 s and goes back to its own settings. Drive to the next spot and measure again; you can stop between spots (or after a stopped spot: it's measured again). **Choose settings** then picks, per camera, the settings whose **worst spot** is best: at each spot every try gets a *shortfall*, how much lower it scored than the best try there (0 % = the best there), and the winner is the try with the smallest largest shortfall (ties: the smallest average); **Rank by: Average** picks the smallest average instead. A spot where a camera saw no tags with any setting doesn't count for it, and a washed-out, too dark or pulsing picture counts as 100 % short. A camera only changes when the winner beats its own settings by 5 points; **Same settings on all cameras** averages the cameras at each spot. Then **Keep** or **Undo** as usual. The **report** (`camera_settings\<time>_spotseport.html`, also `.csv` and `.json`; **Open report**) shows every camera at every spot: each try's settings, score, tags, shortfall and every measure, the robot's pose at each spot and why each camera got its settings. The chosen settings are also saved as a field profile, `camera_settings\<event>_field.json`, which **Restore from file…** can send again later.
- **Jetson**: live health (temperatures, CPU/GPU, memory, disk, service restarts, USB errors after boot), HOTVision's heartbeat from NetworkTables (alive, input voltage and the lowest dip seen, throttling, reboots, camera USB disconnects, and a list of events) and one-click snapshots (HOTVision journal, kernel log, `camera_config.json`, system report).
- **Motor faults** (header): with robot code that publishes them, a green "Motors OK (n)" badge, or red "1 motor fault" with the motor and fault names when you hover it. Read-only; hidden on the field.
- **SystemCore status** (header): the SystemCore's own NetworkTables server (port 6810) runs even when robot code doesn't, so HOTWire shows the robot state (with "no robot code"), battery voltage (green from 11.5 V, yellow from 11.0 V, red below), free robot disk, CPU and temperature, and warns on a brownout, CAN bus down or no robot code. Auto log pull works without robot code too. Turn it off in **Settings** if needed.
- **Settings**: device IPs, a one-time password login that installs this laptop's SSH key, and a "via SystemCore" route to reach the Jetson when you're on the robot's Wi-Fi.

## Field safety

HOTWire never talks to the robot while it's on the field. It reads the robot's own Driver Station/FMS status from NetworkTables:

| Robot state | HOTWire |
|---|---|
| FMS attached | **Field lock**: no SSH, downloads, streams, Jetson polling or live Signals plotting. NetworkTables stays connected but only reads the robot state |
| Enabled | No downloads or deletes (streams and health OK) |
| State unknown | Auto mode waits; manual actions ask "are you in the pits?" |

The robot state comes from robot code's Driver Station topics and from the SystemCore's own server. The SystemCore server fills in when robot code isn't running, but it can only **add** the field lock: if either one says the FMS is attached, HOTWire treats the robot as on the field.

Robot files are never deleted unless the downloaded copy matches the robot's own checksum, and the log file currently being written is never touched.

**Closing HOTWire leaves nothing running on the robot.** Closing the window quits the app. Camera streams stop (HOTVision stops encoding them), and the NetworkTables connection and all its subscriptions go away. HOTWire never publishes to NetworkTables or changes robot settings, and SSH is only used for short tasks, so this holds even if the app crashes. The one exception is camera tuning: HOTVision saves camera settings as soon as they change, so HOTWire remembers the old ones on the laptop. Quitting before **Keep** puts them back, and if HOTWire crashed, it offers to put them back the next time it connects. If you close it during a log download, the robot's file is kept and only a partial `.part` file is left on the laptop.

## Install (Windows)

**Easiest:** download `HOTWire.exe` from [Releases](https://github.com/PatMonsere/HOTWire/releases) and run it. You don't need to install anything. Windows may show "Windows protected your PC" because the exe isn't signed: click **More info → Run anyway**. If the laptop has **Smart App Control** on, Windows blocks the exe completely. Use the Python install below instead.

**From source (works even with Smart App Control on):**

1. Install **Python 3.13** from python.org (or `winget install Python.Python.3.13`).
2. Clone this repo, then double-click **`install.bat`**. Or run `powershell -ExecutionPolicy Bypass -File install.ps1`: running `install.ps1` directly fails if Windows blocks scripts, which it does by default.
3. Start **HOTWire** from the Start menu or the desktop.

HOTWire uses the official WPILib NetworkTables library (`pyntcore`). If Windows **Smart App Control** is on, it blocks pyntcore's DLLs, so HOTWire switches automatically to its own pure-Python NetworkTables client. **Settings → NetworkTables client** shows which one is in use and lets you force either one. For the same reason the unsigned `.exe` won't run on those laptops.

On a programming laptop, we recommend turning Smart App Control off (Windows Security → App & browser control). It also blocks other robot tools.

## First-time setup

1. **Settings → Save logs to**: choose a folder, ideally inside the team's Google Drive (Drive for Desktop).
2. **Settings → Devices**: check the IPs (SystemCore `10.0.67.2`, Jetson `10.0.67.7`).
3. Select each device and click **Set up key (password once)…**. The password is used once to install this laptop's key and is never saved.
4. **Pit Test → Edit checks…** starts from `examples/pit_checks.yaml` (the 2026 robot). For the 2027 robot code, use `examples/pit_checks_2027.yaml`: pick it with **Checks file** at the top of the Pit Test tab (or **Settings → Pit checks file**). The tab remembers the files you used, shows which robot a file is for, and warns "Wrong checks file?" when none of the file's signals are in a recording. Run the pit test on a healthy robot, then **Learn limits from this run…**.

## Signals tab

Three panes: the **signal list** on the left, **strips** (plots that share one time axis) in the middle, and the **values** table on the right.

- **Signal list**: hover over the **Signals** tab at the left edge and it slides out over the plot. It folds away when the mouse leaves. Click the tab (or 📌) to pin it open. The box at the top picks the source: **Live robot**, a recent file, or **Open log file…** (`.wpilog` or a HOTWire `recording.csv`). Search with words in any order (`shoot curr`). Drag signals onto a strip, onto the dashed bar for a new strip, or double-click to add them to the selected strip.
- **Values**: each signal's unit (only when the robot publishes one: the NT topic's `"unit"` property, which WPILib unit topics set and DataLogManager stores in the `.wpilog`. Otherwise it's left blank, never guessed), value at cursor C1 and C2, Δ (C2−C1), and min/max over the visible time. Click ■ to change a color, untick to hide, right-click for the right Y axis / move / remove, drag a row onto another strip.

| Mouse / key | Does |
|---|---|
| Wheel | Zoom time around the mouse |
| Ctrl + wheel | Zoom this strip's Y axes |
| Left drag | Pan time |
| Right drag | Box zoom |
| Click / Shift + click | Cursor C1 / C2. Ticking **2 cursors** puts both on screen (Δt, 1/Δt and value deltas); drag the lines to move them |
| ← / → | Step the last-placed cursor one sample (of the signal selected in Values) |
| Double-click, Home | Fit everything |
| Backspace | Undo zoom |
| Ctrl+B / Ctrl+F | Pin the signal list / search |
| Right-click a strip | Fit Y, add strip below, clear, remove |

**Live**: the view follows the last 10 s – 10 min (**Window**). Zooming, panning or placing a cursor pauses it; **Resume** jumps back to now. Only the plotted signals are subscribed at full rate. They keep recording while you look at another tab, so the plot has no gap when you come back (the full topic list only updates while the tab is open). Live plotting stops when the FMS is attached.

**Layouts**: strips, signals, colors and axes. **Save as…** stores a named layout (e.g. "Shooter tuning") to reuse with any live session or log. The last view comes back when HOTWire starts.

## Pit checks file

```yaml
signals:
  shooter_vel:  HOT/Shooter/Left Top/ShooterLeft TopVelocity
  shooter_amps: HOT/Shooter/Left Top/ShooterLeft TopSupply Current
checks:
  - name: Shooter Batter preset
    start_when: shooter_vel > 5          # when this step starts
    window: 3.0                          # seconds analyzed
    expect:
      shooter_vel:  { settle_to: 55, tolerance: 2, within: 1.5 }
      shooter_amps: { peak_max: 80, steady: [2, 30] }
```

Keys: `peak_max`, `peak_min`, `steady: [lo, hi]`, `final` + `tolerance`, `settle_to` + `tolerance` + `within`, `overshoot_max`, `min`, `max`. See the comments in [`examples/pit_checks.yaml`](examples/pit_checks.yaml).

**Robot pit step.** The 2027 robot code publishes the step its Pit Test is on (`HOT/Pit/Step`, e.g. `2/6 Intake deploy and roll in (running)`). The Pit Test tab shows it live at the top, records it with every run (`recording.csv`, and `robot_step` in `report.json`), and a check can start on it instead of a signal edge:

```yaml
step_signal: HOT/Pit/Step     # optional, this is the default
checks:
  - name: Intake deploy
    start_step: "2/6"          # starts when the step name begins with "2/6"
    window: 4.0
    expect: ...
```

The 2027 robot also sends a few readings to NetworkTables **only while its Pit Test runs** (`HOT/Pit/Intake/...`, `HOT/Pit/Drive/...`), so live grading uses those. See [`examples/pit_checks_2027.yaml`](examples/pit_checks_2027.yaml).

**Analyze a log file…** runs the same checks on a downloaded `.wpilog` (DataLogManager records NetworkTables) or on a saved HOTWire recording.

## Development

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest            # unit, fake-robot and offscreen GUI tests
.\.venv\Scripts\python tools\fake_robot.py  # fake robot NT4 server on 127.0.0.1:5810
.\.venv\Scripts\python -m hotwire
powershell -ExecutionPolicy Bypass -File build_exe.ps1   # -> dist\HOTWire.exe
```

To try the GUI without a robot: run `tools/fake_robot.py`, then in Settings set the SystemCore address to `127.0.0.1`. `--fms` and `--enabled` simulate a robot on the field or enabled.

See [AGENTS.md](AGENTS.md) for how the code is organized.
