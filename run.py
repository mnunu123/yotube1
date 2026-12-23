"""필요한 것을 .venv에 설치하고 yt-dlp를 최신으로 맞춘 뒤 사이트를 켠다."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def main():
    if sys.version_info < (3, 11):
        sys.exit(
            "파이썬 3.11 이상이 필요합니다. 지금 버전은 {}.{}입니다.\n"
            "https://www.python.org/downloads/ 에서 새 버전을 설치하고 다시 켜 주세요.".format(*sys.version_info)
        )

    install = [str(PYTHON), "-m", "pip", "install", "--upgrade", "--disable-pip-version-check"]
    if PYTHON.exists():
        print("yt-dlp를 최신으로 맞추는 중입니다.", flush=True)
        install.append("--quiet")
    else:
        print("처음 켜는 거라 필요한 프로그램을 설치합니다. 몇 분 걸릴 수 있습니다.", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)

    if subprocess.run([*install, "-r", str(ROOT / "requirements.txt")]).returncode:
        ready = subprocess.run([str(PYTHON), "-c", "import fastapi, imageio_ffmpeg, uvicorn, yt_dlp"], stderr=subprocess.DEVNULL)
        if ready.returncode:
            sys.exit("설치하지 못했습니다. 인터넷 연결을 확인하고 다시 켜 주세요.")
        print("업데이트하지 못해서 설치돼 있는 버전으로 켭니다.", flush=True)

    sys.exit(subprocess.run([str(PYTHON), str(ROOT / "app.py")]).returncode)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
