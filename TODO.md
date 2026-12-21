# Not done yet: crank phase and calibration

Status on 2026-12-18, updated 2026-12-19. The software for crank phase and calibration is written and pushed
(commit 36c90d8), but it is **not finished**: the steps that need a turning crank were
never run on the real board.

## What exists
- `src/crankimu/firmware/code.py` (`board/code.py`) sends `rpm,revs,phase` 10 times a second (phase in degrees, 0 = arm
  straight up, increasing forward). It takes commands over USB serial or Bluetooth UART:
  `cal still`, `cal spin`, `cal zero`, `cal ?`, `cal clear`. Calibration is kept in
  flash (`microcontroller.nvm`, header `CRK1`).
- CrankLink (`src/crankimu/app.py`) has a crank-phase dial beside the cadence chart and a calibration
  sheet (Cmd-K, the target button, or "Calibrate…" on the dial). It shows phase in the
  log and the CSV export.
- `receive.py` prints the phase.

## Checked
- The gravity-angle maths, in a simulation: 0.000° error at every angle. Save and
  reload also work there.
- On the board:
  - It finds the sensor and streams 3-field lines.
  - The phase holds at 0.0° for 10 s at rest.
  - `cal still` passes and survives a restart.
  - `cal zero` without spin is refused correctly.
  - Unknown commands get a clear reply.
- In the app with the demo signal, the whole calibration flow works.

## Still to do
1. Run `cal spin` with the board turning: 2 slow forward turns, which should reach 720°
   and reply `cal: spin ok`. Possible failure: "wobbled" if the straightness of the
   summed rotation is under 0.7.
2. Run `cal zero` with the arm straight up, then check the dial follows the arm and
   reads 0° at the top.
3. Check the phase at real cadence (60–120 RPM): no drift over a few minutes, and the
   rev count goes up by 1 each time the pedal passes the top.
4. Check the phase over Bluetooth as well as USB (10 Hz lines, and commands sent via
   NUS RX `6e400002-…`).
5. Possible tuning, depending on the results above:
   - gravity correction gain (0.03 per sample, only below 30 °/s, lowered 2026-12-19)
   - accel magnitude window (0.7–1.3 g; this clone reads about 1.12 g at rest)
   - rate deadband (3 °/s)
6. Add automatic drift/accuracy correction that works without manual recalibration.
   Currently: gyro bias is only sampled once on connect (and only if no `cal still` is
   stored, with no movement check), and the gravity-based phase correction only applies
   when `cal spin` + `cal zero` are set. There is no continuous/online bias tracking,
   no temperature compensation, and no automatic axis/phase-zero learning from motion
   or gravity.
7. Make device sleep/wake and reconnection work properly end to end. Firmware/device
   already sleep after 60 s idle and wake on crank motion (INT -> 022, or poll within
   ~2 s), but the app does not handle the board going away during sleep or auto-reconnect
   / resume a clean session when pedalling wakes it (USB and Bluetooth). Implement sleep
   detection and wake-up reconnection in the app, and confirm firmware sleep/wake behavior
   on real hardware.

## Found while testing
For about 0.3 s after waking, the MPU6500 clone's gyro reads wrong: up to 10 °/s. The
firmware now discards the first 0.5 s of readings.

## Checked since (2026-12-19)
- MyWhoosh finds `CrankIMU` and reads cadence and estimated power: the rider moves (70 W at 74 RPM with 60 W at 60 RPM, friction).
- The board advertises the cadence (0x1816), power (0x1818) and UART services; a Bluetooth client receives cadence and power notifications.
- CrankLink's data feed works with the demo signal (WebSocket, HTTP, UDP, OSC): not yet with the real board over Bluetooth.

