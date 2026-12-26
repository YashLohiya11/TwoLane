"""Makes the Windows app: dist/TwoLane.zip, which runs without Python.

    pip install pyinstaller==6.22.3
    python build.py
"""
import os
import shutil
import subprocess
import sys

from twolane import NAME, VERSION

HOME = os.path.dirname(os.path.abspath(__file__))
BUILD, DIST = os.path.join(HOME, "build"), os.path.join(HOME, "dist")
ICON = os.path.join(HOME, "twolane", "icon.ico")
ABOUT = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}),
  kids=[
    StringFileInfo([StringTable("040904B0", [
      StringStruct("ProductName", "{name}"), StringStruct("ProductVersion", "{version}"), StringStruct("FileVersion", "{version}"),
      StringStruct("FileDescription", "{name}"), StringStruct("OriginalFilename", "{name}.exe"), StringStruct("LegalCopyright", "MIT License"),
    ])]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])])
  ]
)
"""


def main():
    os.makedirs(BUILD, exist_ok=True)
    about = os.path.join(BUILD, "about.txt")
    numbers = (*map(int, VERSION.split(".")), 0)
    with open(about, "w", encoding="utf-8") as file:
        file.write(ABOUT.format(name=NAME, version=VERSION, numbers=numbers))
    # A folder instead of a single file: it starts faster, and virus scanners trust it more.
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir", "--noupx", "--name", NAME, "--icon", ICON,
        "--version-file", about, "--add-data", f"{ICON}{os.pathsep}twolane", "--distpath", DIST, "--workpath", BUILD, "--specpath", BUILD,
        os.path.join(HOME, f"{NAME}.pyw"),
    ], check=True, cwd=HOME)
    shutil.copy2(os.path.join(HOME, "LICENSE"), os.path.join(DIST, NAME))
    print("Made", shutil.make_archive(os.path.join(DIST, NAME), "zip", DIST, NAME))


if __name__ == "__main__":
    main()
