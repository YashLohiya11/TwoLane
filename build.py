"""Makes the Windows app, which runs without Python: dist/TwoLane.zip, and dist/TwoLane-Setup.exe if Inno Setup 6 is there.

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
INNO = os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Inno Setup 6", "ISCC.exe")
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
    if os.path.exists(INNO):
        subprocess.run([INNO, "/Q", f"/DVersion={VERSION}", os.path.join(HOME, "installer.iss")], check=True, cwd=HOME)
        print("Made", os.path.join(DIST, f"{NAME}-Setup.exe"))
    else:
        print("No installer, because Inno Setup 6 isn't here. Get it from https://jrsoftware.org/isdl.php")


if __name__ == "__main__":
    main()
