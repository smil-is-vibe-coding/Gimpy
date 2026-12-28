<p align="center">
  <img src="assets/icon.png" width="128" height="128" alt="Gimpy icon">
</p>

<h1 align="center">Gimpy</h1>

<p align="center">Copy photos and videos from your iPhone to a Windows PC, and see which ones you already have.</p>

![Gimpy in dark mode: months in the sidebar, photos in a grid, imported photos labelled](docs/screenshots/main-dark.png)

A Windows app that copies photos and videos from an iPhone over USB, with an interface modeled on Apple's macOS design guidelines. It shows your photos as soon as they're found, marks which ones you've already imported, and copies only what you pick. Each file is checked after it's copied, so a bad transfer never ends up on disk looking like a good one.

## Download

Get `Gimpy-1.1.0-win64.zip` from the [latest release](https://github.com/smil-is-vibe-coding/Gimpy/releases/latest), unzip it anywhere, and run `Gimpy.exe`. Nothing to install, and Python isn't needed.

Windows SmartScreen may warn about an unrecognised app the first time, because the release isn't code-signed. Choose **More info › Run anyway**.

## Screenshots

| Light mode | Importing |
| --- | --- |
| ![Light mode](docs/screenshots/main-light.png) | ![An import in progress, with progress, speed and time left in the status bar](docs/screenshots/importing.png) |

![The Not Imported filter with the Activity panel open](docs/screenshots/not-imported-activity.png)

*Photos in the screenshots are generated demo images.*

## Features

- **Grouped by day.** Each month is split into days (*Friday, 5 July*, *Saturday, 13 July*…), oldest first, each with its own checkbox that selects or clears that whole day. The date is when the photo was taken, in your PC's time zone.
- **Live scan.** Months, days and thumbnails appear while the iPhone is still being read. Selecting and importing unlock once every folder has been read.
- **Pick what to import.** Select single photos, a range (Shift+click), a whole day, a whole month, everything shown, or only photos that aren't imported yet.
- **Filters.** *All*, *Not imported* and *Imported*, with counts. Imported photos carry an **Imported** label. Each month in the sidebar shows how many photos aren't imported yet, or a checkmark when all of them are. Click a month to show only that month.
- **Open any photo.** Click a photo to open it in your default viewer. If it's already imported, the PC copy opens. If it's still on the iPhone, it's fetched first.
- **Skips what you already have.** A photo counts as imported when a file with the same name and size exists anywhere under the destination folder, in any subfolder and under either folder-naming option.
- **Verified copies.** Every file is checked against the size from the scan and against its file type before it's saved. See [How copying works](#how-copying-works).
- **Logs.** Each import writes `import_log_<date>.txt` in the destination, with one line per file: copied, skipped or failed, plus size, speed and the reason for any failure. The **Activity** panel in the app shows the same messages.
- **Day folders.** By default each day gets its own folder inside its month, like `2022-07\2022-07-16\`. Turn off **Put each day in its own folder** to put a whole month in one folder instead.
- **Options.** Name folders `YYYY-MM` (for example `202207_a` becomes `2022-07`), and optionally save a JPG copy of HEIC photos.
- **Follows Windows light and dark mode.** The design follows Apple's Human Interface Guidelines, using the values from [apple-design-skill](https://github.com/dickwu/apple-design-skill): system colors, one accent color, and a source-list sidebar. The sidebar shows the Windows 11 Mica material, and the toolbar is the only translucent surface; photos scroll underneath it. There are no gradients or glows. Light or dark follows the Windows setting automatically. Your destination, options and thumbnail size are saved between runs.

## Requirements

- Windows 11 (22H2 or newer) for the Mica sidebar. Windows 10 works too, with a solid sidebar.
- Microsoft Edge WebView2 Runtime. It's built into Windows 11; on Windows 10, install it from Microsoft if it's missing.
- An iPhone, a data cable, and the iPhone unlocked with **Trust This Computer** accepted.
- To run from source: Python 3.10 or newer.

## Run from source

```powershell
python -m venv .env
.env\Scripts\activate
pip install -r requirements.txt
python gimpy.py
```

The app starts scanning straight away. If the iPhone wasn't ready, unlock it, tap **Trust**, and press the refresh button next to the device name.

## Build a release

```powershell
pip install -r requirements-dev.txt
python tools/build_release.py
```

This redraws the icon, builds the app with PyInstaller, and writes `release/Gimpy-<version>-win64.zip`. The unzipped app is in `dist/Gimpy/`. The version comes from `__version__` in `gimpy.py`.

The build script bundles `win32timezone` explicitly. pywin32 imports it from C code when it converts dates, so PyInstaller can't see it, and without it every photo shows as *Date Unknown* in the packaged app.

The release is a folder rather than a single `.exe`: it starts in about a second instead of unpacking itself on every launch, and antivirus tools flag it less often.

## Using it

1. Wait for the scan to finish. The sidebar shows each month with its count of photos not imported yet.
2. Choose where to save under **Import To** with **Change…**. The marks and counts update for the new folder.
3. Pick photos. After a scan, everything not imported yet is selected for you.
   - Click the circle on a photo, or Ctrl+click it, to select or deselect it.
   - Shift+click selects a range.
   - The checkbox next to a date selects or clears every shown photo from that day. A dash means some of that day's photos are selected.
   - **Select All** / **Deselect All** next to a month title handles the whole month.
   - The **Select** menu in the toolbar has **Items Not Imported**, **All Shown Items** and **None**. Ctrl+A selects everything shown; Esc clears the selection.
4. Click **Import** at the right of the toolbar. The status bar at the bottom shows progress, speed and time left, and the result stays there when the import ends. **Stop Import** finishes cleanly; nothing half-copied is left behind. Messages and errors are also listed in **Activity** (the list button in the toolbar).

Click a photo (anywhere except its circle) to open it. The slider in the status bar sets the thumbnail size.

## How copying works

Windows' own copy (what File Explorer uses) hides errors when copying from an iPhone. A failed file just never appears, so the original version of this app waited minutes per file before giving up. The app now reads each file directly from the iPhone in 256 KB chunks and writes it itself.

Testing with a real iPhone turned up a problem in the Windows iPhone (MTP) driver that the copy engine is built around:

1. Sometimes the iPhone **refuses** a file and sends a 12-byte "Incomplete Transfer" reply (MTP code `0x2007`) instead of the file. In testing these were mostly videos (`.MOV`) and a few photos.
2. The driver hands that reply back as if it were the file's contents, and gets **out of step**. Every read after that returns the *previous* file's data, in every program, until the driver recovers. Abandoning a read halfway, for example by pressing Stop mid-file, causes the same thing.
3. The driver recovers on its own after about 10 seconds with no traffic.

So the app:

- **Verifies each copy.** A file is saved only if its size matches the size from the scan and its first bytes match its type (JPEG, PNG, HEIC, MOV, MP4 and so on). Each file is written as `.part` and renamed only after it passes.
- **Recognises refusals.** A refused file is reported as refused and not retried, because the phone refuses the same file every time.
- **Re-syncs after any bad read.** It waits about 11 seconds without touching the phone, then confirms by reading two small files with different sizes alternately. Reading one file twice isn't enough: an out-of-step read would just return its own earlier copy.
- **Checks the connection before every import**, so a mix-up left behind by an earlier run is cleared first.
- **Keeps phone reads one at a time.** Thumbnails and photo previews pause while an import runs.

Each refused file costs about 20 seconds. Everything else copies at USB speed, which was about 20–37 MB/s in testing.

## Troubleshooting

**Photos appear under "Date Unknown".** The iPhone didn't report a date for them. They're imported into the month folder rather than a day folder.


**Some files fail with "the iPhone refused the transfer".** The PC can't do anything about these; the phone won't send them as they are. Try:

- **Settings › Photos › Transfer to Mac or PC → Keep Originals.** With **Automatic**, the iPhone converts files while sending them, and that conversion fails for some videos.
- If **Optimize iPhone Storage** is on, the full-size originals may be in iCloud. Open those photos and videos in the Photos app on the iPhone so they download, then import again.

Files that were already copied are skipped next time, so only the failed ones are tried again.

**"The iPhone connection got stuck"** means the driver didn't recover. Unplug the iPhone, plug it back in, unlock it, press refresh, and import again.

**No iPhone found.** Use a data cable, not a charge-only one. Unlock the phone and accept **Trust This Computer**. Check that the iPhone shows up in File Explorer under *This PC*.

**The phone locks during a long import.** Set **Settings › Display & Brightness › Auto-Lock** to *Never* while importing.

**The sidebar is solid instead of translucent.** Mica needs Windows 11 22H2 or newer, and it switches off when *Transparency effects* is off in Windows settings. Like other Windows 11 apps, the window turns solid while it isn't the active window.

## Where things are kept

| What | Where |
| --- | --- |
| Imported photos | The **Import To** folder, as `YYYY-MM\YYYY-MM-DD\IMG_1234.JPG`, or `YYYY-MM\IMG_1234.JPG` with day folders off (or the iPhone's folder names instead of `YYYY-MM`) |
| Import logs | `import_log_<date>.txt` in the **Import To** folder |
| Settings (destination, options, thumbnail size) | `%APPDATA%\Gimpy\settings.json` |
| Photos opened straight from the iPhone | `%TEMP%\gimpy_open\` |

## Project layout

```
gimpy.py             Device access, copy engine, thumbnails, and the bridge to the UI
ui/index.html        Window layout
ui/style.css         Styling: Apple system colors, light and dark
ui/app.js            Grid, filters, selection, import progress, status bar
assets/icon.ico      App icon (16-256 px); assets/icon.png is the 1024 px version
tools/make_icon.py   Draws the icon
tools/build_release.py  Builds the release zip with PyInstaller
docs/screenshots/    Images used in this README
requirements.txt     pywin32, pillow, pillow-heif, pywebview
requirements-dev.txt Adds PyInstaller, for building releases
```

### How the pieces fit together

- **Device access.** The iPhone is reached through the Windows Shell (`Shell.Application`), like File Explorer. Each file's Shell ID is used to read it as a stream and to get its thumbnail (`IShellItemImageFactory`, through `ctypes`).
- **Threads.** Scanning, importing and a single *device reader* (thumbnails and photo previews) run on their own threads. They report back through queues. A pump thread sends updates to the page in batches through `evaluate_js`, and the page calls Python through `window.pywebview.api`.
- **Window.** pywebview shows `ui/index.html` in WebView2 with a transparent background. On Windows 11 the app turns on the Mica backdrop through `DwmSetWindowAttribute`, and the page tells Python when Windows switches between light and dark so the title bar matches. The window opens sized to fit above the taskbar. WebView2 runs in private mode: the page keeps nothing in browser storage, and a persistent profile served a cached copy of an older version's page after an update.
- **Translucency.** Only the toolbar and the Select menu use CSS `backdrop-filter`, and nothing animates behind them. Animated backgrounds under `backdrop-filter` made WebView2 drop whole frames in an earlier version.

## Changelog

**1.1.0**
- Photos are grouped by day inside each month, with a checkbox per day.
- Imports go into one folder per day (`2026-12\2026-12-21\`) by default; turn off **Put each day in its own folder** to use month folders only.
- The window fits above the taskbar, and the sidebar scrolls in short windows.
- Fixed: the packaged app showing an older cached version of the window after an update.
- Fixed: every photo showing as *Date Unknown* in the packaged app.

**1.0.0**
- First release.

## Limitations

- Windows only.
- Reads the iPhone's camera roll (`DCIM`). Shared albums and iCloud-only items that aren't on the phone aren't visible to Windows.
- "Already imported" is decided by file name and size, not by comparing contents. A different photo with the same name and exact size would be treated as already imported. In practice iPhone file names plus sizes are unique enough.
