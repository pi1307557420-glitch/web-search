import asyncio
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

import yt_dlp
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

app = FastAPI(title="Aurora Scoop - 无水印视频解析引擎")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

COOKIE_FILE = "/tmp/cookies.txt"

def get_cookie_path() -> Optional[str]:
    cookies_env = os.environ.get("COOKIES_CONTENT", "").strip()
    if cookies_env:
        Path(COOKIE_FILE).write_text(cookies_env, encoding="utf-8")
        return COOKIE_FILE
    return None

def extract_url(raw_text: str) -> str:
    match = re.search(r"https?://[^\s\"'<>，。！？、]+", raw_text)
    if not match:
        raise ValueError("未在文本中检测到有效的视频链接")
    return match.group(0).rstrip(".,!?;:）)】")

def build_ydl_opts(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "geo_bypass": True,
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        },
    }
    cookie_path = get_cookie_path()
    if cookie_path:
        opts["cookiefile"] = cookie_path
    if extra:
        opts.update(extra)
    return opts

def parse_video_info(raw_text: str) -> Dict[str, Any]:
    url = extract_url(raw_text)
    opts = build_ydl_opts({"skip_download": True})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    formats_out = []
    seen = set()
    raw_formats = info.get("formats") or []
    for f in sorted(raw_formats, key=lambda x: (x.get("height") or 0, x.get("tbr") or 0), reverse=True):
        height = f.get("height")
        vcodec = f.get("vcodec", "none")
        if vcodec == "none" or not height:
            continue
        label = f"{height}P"
        if label in seen:
            continue
        seen.add(label)
        formats_out.append({
            "format_id": f.get("format_id"),
            "label": label,
            "ext": f.get("ext", "mp4"),
            "filesize": f.get("filesize") or f.get("filesize_approx"),
        })

    return {
        "url": url,
        "title": info.get("title") or "未命名视频",
        "uploader": info.get("uploader") or info.get("channel") or "未知作者",
        "platform": info.get("extractor_key") or "Video",
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "formats": formats_out[:6],
    }

class ParseRequest(BaseModel):
    text: str

@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index_path = Path(__file__).parent / "static" / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>Site running, but static/index.html missing.</h1>")
    return HTMLResponse(index_path.read_text(encoding="utf-8"))

@app.post("/api/parse")
async def api_parse_post(req: ParseRequest):
    try:
        data = await asyncio.to_thread(parse_video_info, req.text)
        return JSONResponse(data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"解析失败：{str(e)}")

@app.get("/api/parse")
async def api_parse_get(url: str = Query(..., description="视频链接或分享口令")):
    try:
        data = await asyncio.to_thread(parse_video_info, url)
        return JSONResponse(data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"解析失败：{str(e)}")

def cleanup_temp_dir(path: str):
    import shutil
    shutil.rmtree(path, ignore_errors=True)

@app.get("/api/download")
async def api_download(
    background_tasks: BackgroundTasks,
    url: str = Query(...),
    mode: str = Query("video", description="video 或 audio"),
    height: Optional[int] = Query(None, description="目标分辨率，如 1080"),
):
    tmp_dir = tempfile.mkdtemp(prefix="scoop_")
    try:
        clean_url = extract_url(url)
        out_tmpl = os.path.join(tmp_dir, "%(title).80s.%(ext)s")

        if mode == "audio":
            fmt = "bestaudio/best"
            postprocessors = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
            extra = {"format": fmt, "outtmpl": out_tmpl, "postprocessors": postprocessors}
        else:
            if height:
                fmt = f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best"
            else:
                fmt = "bestvideo+bestaudio/best"
            extra = {"format": fmt, "outtmpl": out_tmpl, "merge_output_format": "mp4"}

        def run_search_and_download():
            with yt_dlp.YoutubeDL(build_ydl_opts(extra)) as ydl:
        
