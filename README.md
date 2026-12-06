# GD Quiet

Standalone Windows app (`GDQuiet.exe`) that reads your level percentage directly from Geometry Dash's window or screen (no Geode mod required), mutes or ducks **only the open windows you select**, and optionally **auto-deafens Discord** using your Discord Toggle Deafen hotkey.

## Features

- **No Geode Mod Needed:** Reads the percentage text directly from the top 10% of `GeometryDash.exe` (or drag your own box with **Pick Screen Region**).
- **Per-Window Audio Controls:** Pick exactly which open windows or audio apps are affected past your chosen threshold, leaving manually muted apps untouched.
- **Mute or Duck Audio:** Mute selected apps or lower their volume to a configurable level, restoring their previous volume when the trigger ends.
- **Audio Mixer:** A tab of vertical faders, one per selected app, for how loud each app plays while GD Quiet is muting: 0% mutes it, 100% leaves it alone, anything between turns it down. Apps you don't move follow the **Default** fader (the same as **Settings → Audio action**). Each fader shows that app's live level, and **Preview** plays your levels for a few seconds so you can hear them before a run.
- **Keep Audio in Recordings:** Muted apps go quiet in your headphones but keep playing on a second output you pick (**Settings → Recording output**, e.g. motherboard speakers or a monitor). GD Quiet mutes that output so you don't hear it, and OBS records it with an **Audio Output Capture** source. Geometry Dash stays in your headphones (unless you turn on **Hear Geometry Dash only in recordings**, below). Apps that don't support switching outputs are muted the normal way. Use **Settings → Test** with something playing to check it on your PC. **Rename** makes that output show up as "GD Quiet" in Windows and OBS. **Settings → Listening output** picks where you hear Geometry Dash and un-muted apps (your mixer, headphones...).
- **Hear Geometry Dash only in recordings (beta, off by default):** Under **Settings → Audio in recordings**. Geometry Dash plays on your muted recording output instead of your headphones, so OBS's **Audio Output Capture** of that output records its music and sounds but you don't hear them (Windows can't split music from sound effects). It needs a recording output (steps 1, 2 and 4 there), not **Keep audio in recordings**. A **Discord screen share still hears Geometry Dash**: Discord takes the sound straight from the game, and anything that silences it there silences OBS too. To keep it out of your stream, turn off **Sound** (or **Share Audio**) in Discord's screen share settings before you go live.
- **Game Memory tab (off by default):** Reads the exact %, level ID and level name straight from Geometry Dash's memory. When they're on, they overrule screen reading of the % and the Eclipse level label. Nothing is read until you accept the warning: it only reads memory and never changes the game, but lists may treat memory reading as a hack and **records made with it on may not be approved**. Ask your list's moderators first. If GD updates and it can't read something, GD Quiet goes back to reading the screen.
- **Processing Tab:** With game memory reading on, shows your FPS (read from Geometry Dash's own frame counter), a graph of the last 3 minutes, and which levels lag the most (time spent well below your usual FPS). These stats stay on your PC. Optionally times a connection to Geometry Dash's server every 30 seconds to show your ping.
- **Startpos Copies Grouped (off by default):** Turn on **Group startpos copies** on the **Levels** tab and startpos copies ("Bloodbath Startpos", "Bloodbath (SP)"...) are listed under the level they're a copy of. Click the **startpos** button on a level to show or hide them.
- **Where You Die:** The **Levels** tab charts the % of every death on full runs, shows your worst spots and suggests a mute % that only your best quarter of runs get past.
- **Practice & Start Positions:** Runs that start part-way into a level (practice checkpoints, start positions) don't mute, so only real runs from the start do. It's a setting you can turn off.
- **Run Alerts:** A sound on a new best or a completion, and pop-ups on the OBS overlay (which also shows the level's difficulty and attempts).
- **GD Font Matching:** The % is read by matching Geometry Dash's own digit shapes (loaded from your GD folder, and learned from your screen for custom fonts), with Windows OCR as the fallback. It's more accurate and about 5× faster than OCR alone.
- **Pause Music Instead of Muting:** On the **Audio mixer**, press an app's pause button and its music is paused past your % and played again after the run (through Windows' media controls). Apps without media controls are muted instead.
- **Steps Before the Mute %:** On the **Audio mixer** tab, add up to four steps that turn apps down bit by bit as you get further (for example to 75% at 25%, then 45% at 38%) before the full mute. Apps never go below their mixer level.
- **Mixer Levels per Level:** Pick a saved level at the top of the **Audio mixer** tab to give it its own levels. They're only used while you play that level and sync with your levels.
- **OBS Auto-Clips (off by default):** On the **OBS** tab, GD Quiet asks OBS (through its built-in WebSocket server) to save the Replay Buffer when you get a new best or complete a level. Turn on OBS's WebSocket server and Replay Buffer, enter the port and password, and press **Test connection**. Clips can be named after the run ("Bloodbath 87% new best ...mkv"), in a folder per level. With **Clip attempts from your recording** (beta) on, GD Quiet has OBS record while you're in a level and cuts each winning attempt out of the recording when you leave it (no Replay Buffer needed, and attempts of any length fit); a recording GD Quiet started itself is kept when it has a new best or completion in it and deleted otherwise. The original files are never changed: clips are cut into copies, so the untouched replay or recording is there for Pointercrate and AREDL raw footage.
- **OBS Overlay Look:** On the **OBS** tab, pick full or compact size, its color, background opacity and which parts show, with a live preview.
- **Fade Before Threshold:** Optionally lower selected-app volume gradually before the threshold, with slow and fast fade ranges.
- **Discord Auto-Deafen:** Record your Discord **Toggle Deafen** hotkey (one key, or a combo like `Ctrl+Alt+F5`) so Discord automatically deafens above your threshold and undeafens on death, exit, or 100%.
- **Global % Checks Toggle Keybind:** Bind a global Windows keybind (one key, or a combo like `Ctrl+Alt+F6`) on **Overview** to pause or resume `%` watching and audio muting anytime, even while Geometry Dash is focused.
- **OBS Studio Overlay:** Add a local Browser Source to show live progress, the level you're playing and your best on it, mute state, and threshold, with controls to pause watching or adjust the threshold.
- **Per-Level Profiles & Personal Bests:** Each level gets its own threshold, app selection, and capture region, and GD Quiet records your best % and attempt count on it. Profiles load automatically when GD Quiet reads the Eclipse `{levelName} ({levelID})` label, matching by level ID so levels with the same name stay separate. Manage them on the **Levels** tab: add a level by name, set its threshold, or switch it on or off.
- **OCR Diagnostics & Event Log:** Preview the captured region, recognized text, scan time, and consecutive missed reads. GD Quiet keeps a small event log (levels detected, muting on/off, sync) in `%APPDATA%\GDQuiet\gdquiet.log`; **Settings → Copy diagnostics** copies it with your settings to paste into a bug report.
- **Start with Windows (optional):** **Settings → Window & updates** can open GD Quiet minimized when you sign in.
- **System Tray Controls:** Pause watching, toggle mute, reopen the window, or exit from the tray; optionally close the window to the tray.
- **Sign in with Discord & Level Sync:** Optional Discord sign-in through Supabase. While signed in, your saved levels sync between PCs through your account (each user can only access their own levels). The session is stored on this PC, encrypted to your Windows account.
- **Setup Wizard & Self-Updating Launcher:** One installer, `GDQuiet-Setup.exe`, that never changes (like Steam's): every time you open GD Quiet it checks for updates, installs them, then starts. Plus quick `%` position presets (**Top Center**, **Top Left**, **Top Right**, **Bottom Center**) and region box picker.

## Usage

1. Get it from **[plugtopower.com/gdquiet](https://plugtopower.com/gdquiet)**, or download and run **[`GDQuiet-Setup.exe`](https://github.com/kodymcmonagle808-cmd/gdquiet/releases/download/installer/GDQuiet-Setup.exe)** to walk through the Setup Wizard (accept terms, choose install folder/shortcuts, then launch GD Quiet). You only need it once: GD Quiet updates itself every time you open it (or click **Install update** inside the app). If Windows shows **"Windows protected your PC"**, click **More info**, then **Run anyway**.
2. In Geometry Dash **Graphics** settings, use **Windowed** or **Borderless** mode and make sure **Show Percentage** is enabled.
3. In `GDQuiet.exe`:
   - Check the open windows/apps whose audio you want changed.
   - Set the audio action threshold (default `50%`).
   - *(Optional)* Set **Toggle % Checks Hotkey** to turn `%` watching on or off mid-session with one keybind.
   - *(Optional)* Pick a **Quick % Spot** preset or click **Drag Box on Screen** / **Pick with 3s Delay** if your percentage is placed somewhere else.
   - *(Optional)* Enable **Auto-Deafen Discord** and follow the built-in setup tutorial.
   - *(Optional)* On the **OBS** tab, enable the local server and add the shown URL as a 560 × 300 OBS **Browser Source**. Right-click the source and choose **Interact** to use its controls. The overlay is served only from this computer.
   - *(Optional)* In **Settings → Audio Action**, choose **Mute** or **Duck**, then set the ducked volume. The app restores only volume changes it made.
   - *(Optional)* On the **Audio mixer** tab, drag each app's fader to choose how loud it gets when muting (for example keep music at 30% while muting YouTube). Double-click a fader to go back to the default.
   - *(Optional)* Set **Fade Audio Before Threshold** to **Slow** or **Fast** to lower selected-app volume before the threshold; the configured audio action takes over at the threshold.
   - *(Optional)* Use the **Screen Capture** page's OCR diagnostics to inspect recognized text and consecutive missed reads.
   - *(Optional)* Use the system tray menu to pause/resume, toggle mute, open the window, or exit. Enable **Close to System Tray** in Settings if you want the close button to hide the window instead of exiting.
   - Per-level profiles from Eclipse (on by default):
     1. In Geometry Dash (with Geode and the Eclipse mod menu), press **Tab** to open Eclipse.
     2. Go to **Labels**, choose **Add new label**, and type `{levelName} ({levelID})`. The ID keeps levels with the same name apart: when it's shown, GD Quiet matches the level by ID only. `{levelName}` on its own also works.
     3. Open the **Levels** tab in GD Quiet, start playing a level, and press **Find automatically** under **Label box** so GD Quiet finds the label for you.
     4. Play a level: its name is read from the left 30% of the game window and its profile is created or loaded. When a level you've switched on is detected, watching turns on and that level's % and apps are used; when you move to a level that's switched off (or close the game), watching pauses again. If you turned watching on yourself, it's left alone. While you play a switched-on level, the overall % and that level's % stay in sync, and typing a level's % switches it on. Turn on **Only use each level's %** so the overall % is never used: apps are only muted on levels that are switched on and have their own % set. Turn on **Auto-add levels** to have new levels added automatically from the `{levelName} ({levelID})` label (switched off, with no % until you set one). On the **Levels** tab you can search, add levels by name and level ID, use **Test detection** to see what's being read, change each level's threshold, pick which apps each level mutes (click its app count), switch levels on or off, and drag a tighter box around the label if needed.
   - *(Optional)* Click **Sign in with Discord** in the sidebar to link your Discord account and sync your levels between PCs.

## Code signing

The installer isn't code-signed yet, so Windows may warn the first time you run it (click **More info → Run anyway**). See the [code signing policy](CODE_SIGNING_POLICY.md) for the plan, who approves releases, and what network access the app uses.

## License

GD Quiet is open source under the [MIT License](LICENSE).
