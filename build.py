import os
import subprocess
import sys


def main():
    os.chdir(os.path.dirname(os.path.abspath(__file__)))

    try:
        subprocess.run(["where", "pyinstaller"], check=False, capture_output=True)
    except FileNotFoundError:
        pass

    result = subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--version"],
        capture_output=True,
    )
    if result.returncode != 0:
        print("[INFO] PyInstaller not found, installing...")
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "pyinstaller"]
        )
        if result.returncode != 0:
            return fail()

    print("[INFO] Building parseMp4.exe ...")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onefile",
            "--noconsole",
            "--clean",
            "--noconfirm",
            "--name",
            "parseMp4",
            "--icon",
            "icon.ico",
            "--add-data",
            "icon.ico;.",
            "parseMp4.py",
        ]
    )
    if result.returncode != 0:
        return fail()

    print()
    print("[OK] Build finished: dist\\parseMp4.exe")
    return 0


def fail():
    print()
    print("[ERROR] Build failed.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
