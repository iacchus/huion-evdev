The script acts as a **background bridge** between your **Huion Kamvas 13 (Gen 3)**, **OpenTabletDriver (OTD)**, **Krita**, and **Waybar** using Linux's input subsystem (`evdev`/`UInput`) and `asyncio`.

Here is a breakdown of how each part works from top to bottom.

---

### 1. Configuration & Mode Tables (Top Section)
* **Device Names & Pipes:** Defines the virtual device to intercept (`OpenTabletDriver Virtual Keyboard`), the physical hardware name to monitor (`HUION Huion Tablet_GS1333`), the named pipe to Krita (`/tmp/krita_pipe`), and the command pipe from Waybar (`/tmp/tablet_binder_cmd`).
* **`TOP_WHEEL_MODES` & `BOTTOM_WHEEL_MODES`:** Lists of dictionaries defining every mode each wheel can cycle through (`Brush`, `Eraser`, `Zoom`, `Rotate`, `Opacity`). Each mode stores:
  * Its Waybar display label, icon, and CSS class.
  * The exact keystrokes (`up` / `down`) emitted when turning the wheel.
  * An optional action triggered when entering that mode (`pipe` command for Krita, or a `script` to execute).
* **`SCRIPT_BINDINGS` & `INTERCEPTED_KEYS`:** Maps `F15`–`F19` (your 5 express keys) to shell scripts, and builds a fast lookup set of every key the script should intercept rather than pass through.

---

### 2. Helper Functions (Middle Section)
* **`setup_cmd_pipe()`:** Creates `/tmp/tablet_binder_cmd` as a Linux FIFO (named pipe) and opens it in non-blocking read/write mode so Waybar clicks can send commands without ever freezing the script.
* **`setup_udev_socket()`:** Opens a raw kernel `NETLINK_KOBJECT_UEVENT` socket so Linux notifies the script instantaneously whenever a USB or input device is plugged in or unplugged.
* **`is_physical_tablet_connected()` & `find_otd_keyboard()`:** Scans `/dev/input/event*` devices to check whether the physical Huion hardware is plugged in and to locate OTD's virtual keyboard.
* **`write_waybar_payload()`, `update_waybar()`, `hide_waybar()`:** Atomically writes JSON state files (`/tmp/waybar_wheel_top.json` and `/tmp/waybar_wheel_bottom.json`) using a `.tmp` file rename (preventing Waybar from ever reading a half-written file) and sends `SIGRTMIN+8` / `SIGRTMIN+9` via `pkill` so Waybar updates immediately.
* **`send_combo()`:** Emits key press (`1`) and key release (`0`) events through `UInput` with `syn()` calls for zero-latency shortcuts.
* **`send_krita_pipe()` & `run_script()`:** Sends commands like `eraser:on` to Krita's plugin pipe without blocking, or launches external `.sh`/`.py` scripts in detached background sessions (`start_new_session=True`).

---

### 3. `TabletBinder` Class (State & Event Handlers)
This class keeps your active wheel modes (`top_idx`, `bottom_idx`) in memory across USB unplugs and OTD restarts:
* **`sync_visibility()` & `schedule_sync()`:** Checks if the physical Huion USB cable is connected. When you plug the tablet in, the kernel fires several `input` events at once (`Pen`, `Pad`, `Keyboard`); `schedule_sync()` debounces them by `0.15s` so Waybar only updates once. When you unplug the USB cable, it immediately calls `hide_waybar()`.
* **`cycle_top(step)` & `cycle_bottom(step)`:** Advances (`+1`) or rewinds (`-1`) the active mode index, triggers any Krita pipe command or script tied to that mode, and refreshes the corresponding Waybar widget.
* **`on_pipe_readable()`:** Triggered automatically by `asyncio` whenever you left-click or right-click either Waybar widget (`cycle_top`, `cycle_top_prev`, `cycle_bottom`, `cycle_bottom_prev`).
* **`on_udev_readable()`:** Triggered by `asyncio` whenever the kernel emits a USB/input hardware event, scheduling a visibility check.
* **`handle_evdev()`:** Asynchronously reads every button and wheel event from OTD's virtual keyboard:
  * **Unmapped keys:** Forwarded untouched to `UInput` so normal OTD shortcuts still work.
  * **`F13` / `F14`:** Cycles the Top or Bottom wheel modes.
  * **Top Wheel (`[` / `]`) & Bottom Wheel (`PageUp` / `PageDown`):** Emits the key combo of whichever mode is currently active.
  * **`F15`–`F19`:** Launches your 5 express key shell scripts.

---

### 4. Session & Process Lifecycle (`run_session()` & `main()`)
* **`run_session(binder)`:**
  1. Hides the Waybar widgets and waits asynchronously until `OpenTabletDriver Virtual Keyboard` appears.
  2. Creates a `UInput` virtual keyboard supporting all OTD keys plus your wheel shortcut keys, then exclusively **grabs** (`tablet_kbd.grab()`) OTD's virtual keyboard so raw `F13`–`F19`, `[`, `]`, and `PageUp`/`PageDown` events never leak into Krita or your terminal.
  3. Registers the `evdev` device, Waybar command pipe, and `udev` socket onto the `asyncio` event loop.
  4. Runs until OTD disconnects or stops, then cleans up (`finally:` block) by hiding Waybar, removing readers, closing file descriptors, ungrabbing the device, and closing `UInput`.
* **`main()`:** Sets up graceful `SIGINT` (`Ctrl+C`) and `SIGTERM` (`systemctl --user stop`) handlers so stopping the service cleanly cancels the active session, hides the Waybar widgets, and exits—or automatically reconnects in a loop if OTD restarts.
