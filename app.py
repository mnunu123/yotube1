"""유튜브 주소를 넣으면 최고 화질로 받아 주는 사이트. start.bat이나 run.py로 켠다."""

import http.client
import os
import socket
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import downloader

INDEX = Path(__file__).with_name("index.html")
PORT = int(os.environ.get("PORT", 8420))
PORT_FILE = downloader.WORK_DIR / "port"  # 지금 켜져 있는 사이트의 포트. 두 번 켜는 것을 알아채는 데 쓴다.

app = FastAPI(title="yotube1", docs_url=None, redoc_url=None, openapi_url=None)


class FindRequest(BaseModel):
    url: str = Field(max_length=2000)


class DownloadRequest(BaseModel):
    video_id: str = Field(pattern=r"^[A-Za-z0-9_-]{11}$")
    format_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")


@app.exception_handler(downloader.UserError)
def show_user_error(_request, error):
    return JSONResponse({"error": str(error)}, status_code=400)


@app.get("/")
def index():
    return FileResponse(INDEX, headers={"Cache-Control": "no-cache"})


@app.get("/api/ping")
def ping():
    return "yotube1"


@app.post("/api/find")
def find(body: FindRequest):
    return downloader.find_video(body.url)


@app.post("/api/jobs")
def start(body: DownloadRequest):
    return {"id": downloader.start_job(body.video_id, body.format_id).id}


@app.get("/api/jobs/{job_id}")
def status(job_id: str):
    return get_job(job_id).status()


@app.delete("/api/jobs/{job_id}")
def cancel(job_id: str):
    get_job(job_id).cancel()


@app.get("/api/jobs/{job_id}/file")
def file(job_id: str):
    job = get_job(job_id)
    if job.state != "done" or not job.file.exists():
        raise HTTPException(404)
    return FileResponse(job.file, filename=job.file_name)


def get_job(job_id):
    if job_id not in downloader.jobs:
        raise HTTPException(404)
    return downloader.jobs[job_id]


def is_running(port):
    """그 포트에서 이 사이트가 돌고 있는지 물어본다."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/api/ping")
        return b"yotube1" in connection.getresponse().read()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def running_port():
    """사이트가 이미 켜져 있으면 그 포트를, 아니면 None을 돌려준다."""
    try:
        port = int(PORT_FILE.read_text())
    except (OSError, ValueError):
        return None
    return port if is_running(port) else None


def open_when_ready(port):
    while not is_running(port):
        time.sleep(0.2)
    webbrowser.open(f"http://127.0.0.1:{port}")


def free_port():
    """PORT를 다른 프로그램이 쓰고 있으면 비어 있는 번호를 받는다."""
    for port in (PORT, 0):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return probe.getsockname()[1]
            except OSError:
                continue
    raise SystemExit("비어 있는 포트가 없어서 사이트를 켜지 못했습니다.")


def main():
    port = running_port()
    if port:
        print("이미 켜져 있어서 브라우저만 엽니다.", flush=True)
        webbrowser.open(f"http://127.0.0.1:{port}")
        return
    downloader.clear_work_dir()
    port = free_port()
    PORT_FILE.write_text(str(port))
    print(f"\n사이트를 켰습니다: http://127.0.0.1:{port}\n끄려면 이 창을 닫으세요.\n", flush=True)
    threading.Thread(target=open_when_ready, args=[port], daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
