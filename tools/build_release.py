"""Builds the Windows release: a folder with Gimpy.exe, zipped for download.

    python tools/build_release.py

Output: release/Gimpy-<version>-win64.zip (and the unzipped folder under dist/).
Needs the packages in requirements.txt plus requirements-dev.txt (PyInstaller).

A folder build (not a single .exe) starts in about a second instead of unpacking itself
to a temp folder on every launch, and antivirus tools flag it far less often.
"""
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "Gimpy"


def version():
    text = (ROOT / "gimpy.py").read_text(encoding="utf-8")
    return re.search(r'^__version__ = "([^"]+)"', text, re.M).group(1)


def version_file(ver, path):
    """Windows file properties (Details tab, Task Manager name)."""
    nums = (ver.split(".") + ["0", "0", "0"])[:4]
    tup = ", ".join(str(int(n)) for n in nums)
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({tup}), prodvers=({tup}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'Gimpy'),
      StringStruct('ProductName', 'Gimpy'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('ProductVersion', '{ver}'),
      StringStruct('InternalName', '{NAME}'),
      StringStruct('OriginalFilename', '{NAME}.exe')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")


def main():
    ver = version()
    build = ROOT / "build"
    dist = ROOT / "dist"
    release = ROOT / "release"
    for d in (build, dist / NAME):
        shutil.rmtree(d, ignore_errors=True)
    build.mkdir(exist_ok=True)
    release.mkdir(exist_ok=True)

    subprocess.run([sys.executable, str(ROOT / "tools" / "make_icon.py")], check=True)
    vfile = build / "version_info.txt"
    version_file(ver, vfile)

    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--onedir", "--windowed",
        "--name", NAME,
        "--icon", str(ROOT / "assets" / "icon.ico"),
        "--version-file", str(vfile),
        "--add-data", f"{ROOT / 'ui'};ui",
        "--add-data", f"{ROOT / 'assets' / 'icon.ico'};assets",
        "--collect-all", "webview",
        "--collect-all", "pillow_heif",
        "--hidden-import", "clr",
        # pywin32 imports this from C code when it converts COM dates; without it every
        # photo date comes back unknown in the packaged app
        "--hidden-import", "win32timezone",
        "--exclude-module", "tkinter",
        "--workpath", str(build), "--distpath", str(dist), "--specpath", str(build),
        str(ROOT / "gimpy.py"),
    ], check=True, cwd=ROOT)

    out = dist / NAME
    shutil.copy(ROOT / "README.md", out / "README.md")
    zpath = release / f"{NAME}-{ver}-win64.zip"
    zpath.unlink(missing_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                z.write(f, Path(NAME) / f.relative_to(out))
    size = zpath.stat().st_size / 1e6
    print(f"\nRelease: {zpath} ({size:.1f} MB)\nRun: {out / (NAME + '.exe')}")


if __name__ == "__main__":
    main()
