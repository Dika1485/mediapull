#!/usr/bin/env python3
"""
MediaPull - Universal Media Downloader
Supports: YouTube, Twitter/X, TikTok, Instagram, Facebook, and 1000+ sites
"""

import os
import sys
import json
import threading
import webbrowser
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import subprocess
import re
import tempfile

# ── Configuration ──────────────────────────────────────────────────────────────

PORT = 8765

def get_download_dir():
    """Get the OS default Downloads directory."""
    if sys.platform == "win32":
        import winreg
        try:
            sub_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub_key) as key:
                return winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")[0]
        except Exception:
            return str(Path.home() / "Downloads")
    elif sys.platform == "darwin":
        return str(Path.home() / "Downloads")
    else:
        xdg = os.environ.get("XDG_DOWNLOAD_DIR")
        if xdg:
            return xdg
        return str(Path.home() / "Downloads")


DOWNLOAD_DIR = get_download_dir()

# Active downloads tracker  {task_id: {status, progress, filename, error}}
downloads = {}
task_counter = 0
lock = threading.Lock()


# ── yt-dlp helpers ─────────────────────────────────────────────────────────────

COOKIES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt")


def build_ytdlp_cmd(url: str, mode: str, output_dir: str, list_file: str = "", attempt: int = 0) -> list:
    """
    attempt 0: best quality (H.264 preferred) with browser impersonation
    attempt 1: simpler format selection (works when the format filter finds nothing)
    attempt 2: no impersonation + single best file (last resort)
    """
    output_tmpl = os.path.join(output_dir, "%(title)s.%(ext)s")

    base = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--no-warnings",
        "--progress",
        "--newline",
        "--embed-metadata",
        "--no-embed-thumbnail",
        "--merge-output-format", "mp4",
        "--retries", "5",
        "--fragment-retries", "5",
        "-o", output_tmpl,
    ]
    if attempt < 2:
        # curl_cffi impersonation: fixes TikTok, Instagram, Twitter/X
        base += ["--impersonate", "chrome"]
    if os.path.exists(COOKIES_FILE):
        # Optional: needed for private / login-only / age-restricted videos
        base += ["--cookies", COOKIES_FILE]
    if list_file:
        # Write the final file path to a file so we know exactly what was saved
        base += ["--print-to-file", "after_move:filepath", list_file]

    if mode == "audio":
        base += [
            "-f", "bestaudio/best",
            "-x",
            "--audio-format", "mp3",
            "--audio-quality", "0",
        ]
    elif attempt == 0:
        # Best resolution first; among equal quality prefer H.264 + AAC,
        # which plays everywhere without extra codecs.
        base += ["-f", "bestvideo*+bestaudio/best", "-S", "res,vcodec:h264,acodec:aac"]
    elif attempt == 1:
        base += ["-f", "bv*+ba/b"]
    else:
        base += ["-f", "b"]

    base.append(url)
    return base


def explain_error(errors: list) -> str:
    """Turn raw yt-dlp errors into a clear message plus the real detail."""
    raw = " | ".join(errors[-2:]) if errors else "No error details were returned."
    low = raw.lower()
    if any(k in low for k in ("sign in", "log in", "login", "cookies", "private", "members-only", "confirm your age", "age-restricted", "age restricted")):
        hint = ("This video needs a logged-in account (private, age-restricted or login-only). "
                "Export your browser cookies to a file named cookies.txt next to app.py, then try again.")
    elif any(k in low for k in ("video unavailable", "has been removed", "been deleted", "does not exist", "no longer available", "not found", "404")):
        hint = "The video was removed, deleted or is not available."
    elif any(k in low for k in ("not available in your country", "geo", "region")):
        hint = "The video is blocked in your country/region."
    elif "unsupported url" in low:
        hint = "This link is not a direct video link. Open the video itself and copy that link."
    elif any(k in low for k in ("429", "too many requests", "rate")):
        hint = "The site is rate-limiting you. Wait a few minutes and try again."
    elif "403" in low or "forbidden" in low:
        hint = "The site blocked the request. Update yt-dlp (restart run_windows.bat) and try again."
    elif "ffmpeg" in low and ("not found" in low or "not installed" in low):
        hint = "FFmpeg is missing. Install FFmpeg and add it to PATH."
    elif "impersonate" in low:
        hint = "Run: pip install -U curl_cffi yt-dlp"
    else:
        hint = "Update yt-dlp (restart run_windows.bat) and try again."
    return f"{hint}  Detail: {raw[:350]}"


def probe_codecs(path: str):
    """Return (video_codec, audio_codec) using ffprobe; None if missing."""
    def first(stream):
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", stream,
                 "-show_entries", "stream=codec_name",
                 "-of", "default=nw=1:nk=1", path],
                capture_output=True, text=True, timeout=60,
            ).stdout.strip().splitlines()
            return out[0] if out else None
        except Exception:
            return None
    return first("v:0"), first("a:0")


def ensure_compatible(path: str) -> str:
    """
    Make sure the file is H.264 + AAC in MP4 so it plays on any device
    (HEVC/VP9/AV1 need paid or extra codecs on Windows).
    Only the incompatible stream is re-encoded; the other is copied.
    Returns the final file path.
    """
    vcodec, acodec = probe_codecs(path)
    if vcodec is None and acodec is None:
        return path  # ffprobe unavailable or not a media file
    need_v = vcodec is not None and vcodec != "h264"
    need_a = acodec is not None and acodec not in ("aac",)
    if not need_v and not need_a:
        return path

    src = Path(path)
    tmp = src.with_name(src.stem + ".compat.mp4")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-map", "0:v:0?", "-map", "0:a:0?"]
    if need_v:
        cmd += ["-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", "copy"]
    if need_a:
        cmd += ["-c:a", "aac", "-b:a", "256k"]
    else:
        cmd += ["-c:a", "copy"]
    cmd += ["-movflags", "+faststart", str(tmp)]

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not tmp.exists():
        if tmp.exists():
            tmp.unlink()
        return path  # keep the original rather than lose it

    final = src.with_suffix(".mp4")
    src.unlink()
    tmp.replace(final)
    return str(final)


def run_once(task_id: str, cmd: list):
    """Run one yt-dlp attempt. Returns (returncode, errors)."""
    errors = []
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    for line in proc.stdout:
        line = line.strip()

        if line.startswith("ERROR:"):
            errors.append(line[6:].strip())

        pct_match = re.search(r"\[download\]\s+([\d.]+)%", line)
        if pct_match:
            with lock:
                downloads[task_id]["progress"] = float(pct_match.group(1))

        dest_match = re.search(r"\[(?:download|Merger)\] Destination:\s+(.+)", line)
        if dest_match:
            with lock:
                downloads[task_id]["filename"] = dest_match.group(1).strip()

        if "[Merger]" in line or "Merging formats" in line:
            with lock:
                downloads[task_id]["status"] = "merging"
                downloads[task_id]["progress"] = 99.0

        if "[ExtractAudio]" in line:
            with lock:
                downloads[task_id]["status"] = "converting"

    proc.wait()
    return proc.returncode, errors


def run_download(task_id: str, url: str, mode: str, output_dir: str):
    list_file = os.path.join(tempfile.gettempdir(), f"mediapull_{os.getpid()}_{task_id}.txt")

    with lock:
        downloads[task_id]["status"] = "downloading"

    try:
        all_errors = []
        returncode = 1
        for attempt in range(3):
            if os.path.exists(list_file):
                os.remove(list_file)
            with lock:
                downloads[task_id]["status"] = "downloading"
                downloads[task_id]["progress"] = 0.0
            cmd = build_ytdlp_cmd(url, mode, output_dir, list_file, attempt)
            returncode, errors = run_once(task_id, cmd)
            if returncode == 0:
                break
            all_errors = errors or all_errors
            # No point retrying when the video itself is the problem
            low = " ".join(errors).lower()
            if any(k in low for k in ("unsupported url", "has been removed", "been deleted", "private video", "sign in", "log in", "login")):
                break

        if returncode == 0:
            final_path = ""
            if os.path.exists(list_file):
                with open(list_file, encoding="utf-8", errors="ignore") as f:
                    lines = [l.strip() for l in f if l.strip()]
                if lines:
                    final_path = lines[-1]
                os.remove(list_file)

            if final_path and mode != "audio" and os.path.exists(final_path):
                with lock:
                    downloads[task_id]["status"] = "converting"
                    downloads[task_id]["progress"] = 99.0
                final_path = ensure_compatible(final_path)
            if final_path:
                with lock:
                    downloads[task_id]["filename"] = final_path

            with lock:
                downloads[task_id]["status"] = "done"
                downloads[task_id]["progress"] = 100.0
                if not downloads[task_id].get("filename"):
                    downloads[task_id]["filename"] = output_dir
        else:
            with lock:
                downloads[task_id]["status"] = "error"
                downloads[task_id]["error"] = explain_error(all_errors)

    except FileNotFoundError:
        with lock:
            downloads[task_id]["status"] = "error"
            downloads[task_id]["error"] = "yt-dlp not found. Run: pip install yt-dlp curl_cffi"
    except Exception as exc:
        with lock:
            downloads[task_id]["status"] = "error"
            downloads[task_id]["error"] = str(exc)


# ── HTML UI ────────────────────────────────────────────────────────────────────

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>MediaPull</title>
<style>
  :root {
    --bg: #0d0f14;
    --surface: #161b26;
    --surface2: #1f2637;
    --accent: #6c8cff;
    --accent2: #a78bfa;
    --success: #34d399;
    --error: #f87171;
    --warn: #fbbf24;
    --text: #e8eaf0;
    --muted: #7a8399;
    --radius: 12px;
    --font: 'Inter', system-ui, sans-serif;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--bg);
    color: var(--text);
    font-family: var(--font);
    min-height: 100vh;
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 40px 16px 80px;
  }

  header { text-align: center; margin-bottom: 48px; }
  .logo {
    font-size: 2.4rem; font-weight: 800; letter-spacing: -1px;
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    -webkit-background-clip: text; -webkit-text-fill-color: transparent; background-clip: text;
  }
  .tagline { color: var(--muted); font-size: .95rem; margin-top: 6px; }
  .badges { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin-top: 18px; }
  .badge {
    background: var(--surface2); border: 1px solid #2a3147;
    border-radius: 999px; padding: 4px 12px; font-size: .75rem; color: var(--muted);
  }

  .card {
    background: var(--surface); border: 1px solid #1e2640;
    border-radius: var(--radius); padding: 28px;
    width: 100%; max-width: 640px; margin-bottom: 20px;
  }

  .input-row { display: flex; gap: 10px; }
  input[type="url"] {
    flex: 1; background: var(--bg); border: 1.5px solid #2a3147;
    border-radius: 8px; color: var(--text); font-size: .95rem;
    padding: 12px 16px; outline: none; transition: border-color .2s;
  }
  input[type="url"]:focus { border-color: var(--accent); }
  input[type="url"]::placeholder { color: var(--muted); }

  .mode-row { display: flex; gap: 10px; margin-top: 14px; }
  .mode-btn {
    flex: 1; cursor: pointer; background: var(--bg);
    border: 1.5px solid #2a3147; border-radius: 8px;
    color: var(--muted); font-size: .85rem; font-weight: 600;
    padding: 10px 8px; text-align: center; transition: all .2s;
  }
  .mode-btn.active { background: var(--surface2); border-color: var(--accent); color: var(--accent); }
  .mode-btn:hover:not(.active) { border-color: #3a4560; color: var(--text); }

  .dl-btn {
    margin-top: 18px; width: 100%;
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    border: none; border-radius: 8px; color: #fff; cursor: pointer;
    font-size: 1rem; font-weight: 700; padding: 14px;
    transition: opacity .2s, transform .1s;
  }
  .dl-btn:hover { opacity: .9; }
  .dl-btn:active { transform: scale(.98); }
  .dl-btn:disabled { opacity: .45; cursor: not-allowed; }

  .dir-row {
    margin-top: 14px; display: flex; align-items: center; gap: 8px;
    font-size: .8rem; color: var(--muted);
  }
  .dir-label { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  #queue { width: 100%; max-width: 640px; }
  .queue-title {
    font-size: .8rem; font-weight: 700; letter-spacing: .1em;
    text-transform: uppercase; color: var(--muted); margin-bottom: 12px;
  }
  .item {
    background: var(--surface); border: 1px solid #1e2640;
    border-radius: var(--radius); padding: 16px 20px; margin-bottom: 12px;
    position: relative; overflow: hidden;
  }
  .item-url { font-size: .8rem; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-bottom: 6px; }
  .item-status { display: flex; align-items: center; gap: 8px; font-size: .9rem; font-weight: 600; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); flex-shrink: 0; }
  .dot.downloading { background: var(--accent); animation: pulse 1s infinite; }
  .dot.merging     { background: var(--warn);   animation: pulse 1s infinite; }
  .dot.converting  { background: var(--accent2);animation: pulse 1s infinite; }
  .dot.done        { background: var(--success); }
  .dot.error       { background: var(--error); }
  @keyframes pulse { 0%,100%{opacity:1}50%{opacity:.4} }

  .progress-bar { margin-top: 10px; height: 4px; border-radius: 999px; background: #1e2640; overflow: hidden; }
  .progress-fill {
    height: 100%; border-radius: 999px;
    background: linear-gradient(90deg, var(--accent), var(--accent2));
    transition: width .4s ease;
  }
  .item-filename { font-size: .78rem; color: var(--muted); margin-top: 8px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .item-error { font-size: .8rem; color: var(--error); margin-top: 6px; line-height: 1.5; }
  .badge-mode {
    position: absolute; top: 12px; right: 14px;
    font-size: .7rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
    padding: 2px 8px; border-radius: 999px; background: var(--surface2); color: var(--muted);
  }
</style>
</head>
<body>

<header>
  <div class="logo">MediaPull</div>
  <p class="tagline">Best-quality downloads — no watermarks, no fuss.</p>
  <div class="badges">
    <span class="badge">YouTube</span>
    <span class="badge">TikTok</span>
    <span class="badge">X / Twitter</span>
    <span class="badge">Instagram</span>
    <span class="badge">Facebook</span>
    <span class="badge">Reddit</span>
    <span class="badge">Vimeo</span>
    <span class="badge">SoundCloud</span>
    <span class="badge">1000+ more</span>
  </div>
</header>

<div class="card">
  <div class="input-row">
    <input type="url" id="urlInput" placeholder="Paste link here…" autocomplete="off"/>
  </div>
  <div class="mode-row">
    <div class="mode-btn active" data-mode="best"  onclick="setMode('best')">🎬 Best Quality</div>
    <div class="mode-btn"        data-mode="audio" onclick="setMode('audio')">🎵 Audio Only (MP3)</div>
  </div>
  <button class="dl-btn" id="dlBtn" onclick="startDownload()">Download</button>
  <div class="dir-row">
    <svg width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2V7z"/></svg>
    <span class="dir-label" id="dirLabel">Loading…</span>
    <span style="font-style:italic">← saves here</span>
  </div>
</div>

<div id="queue"></div>

<script>
let mode = 'best';
let taskCount = 0;
const polls = {};

function setMode(m) {
  mode = m;
  document.querySelectorAll('.mode-btn').forEach(b => b.classList.toggle('active', b.dataset.mode === m));
}

async function startDownload() {
  const url = document.getElementById('urlInput').value.trim();
  if (!url) { alert('Please paste a URL first.'); return; }
  const btn = document.getElementById('dlBtn');
  btn.disabled = true; btn.textContent = 'Adding…';
  try {
    const res = await fetch('/api/download', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url, mode})
    });
    const data = await res.json();
    if (data.task_id) {
      addQueueItem(data.task_id, url, mode);
      document.getElementById('urlInput').value = '';
    } else {
      alert(data.error || 'Failed to start download.');
    }
  } catch(e) { alert('Server error: ' + e); }
  btn.disabled = false; btn.textContent = 'Download';
}

function addQueueItem(id, url, m) {
  const q = document.getElementById('queue');
  if (taskCount === 0) {
    const t = document.createElement('p');
    t.className = 'queue-title'; t.textContent = 'Downloads';
    q.prepend(t);
  }
  taskCount++;
  const el = document.createElement('div');
  el.className = 'item'; el.id = 'task-' + id;
  el.innerHTML = `
    <div class="badge-mode">${m === 'audio' ? 'MP3' : 'Video'}</div>
    <div class="item-url">${url}</div>
    <div class="item-status">
      <span class="dot downloading"></span>
      <span class="status-text">Queued…</span>
    </div>
    <div class="progress-bar"><div class="progress-fill" style="width:0%"></div></div>
    <div class="item-filename"></div>
    <div class="item-error"></div>
  `;
  const title = q.querySelector('.queue-title');
  title ? title.after(el) : q.prepend(el);
  polls[id] = setInterval(() => pollTask(id), 800);
}

async function pollTask(id) {
  try {
    const res = await fetch('/api/status?id=' + id);
    const d = await res.json();
    const el = document.getElementById('task-' + id);
    if (!el) return;
    const dot  = el.querySelector('.dot');
    const txt  = el.querySelector('.status-text');
    const bar  = el.querySelector('.progress-fill');
    const fnEl = el.querySelector('.item-filename');
    const errEl= el.querySelector('.item-error');

    const labels = {
      queued:      'Queued…',
      downloading: `Downloading… ${(d.progress||0).toFixed(1)}%`,
      merging:     'Merging video + audio…',
      converting:  'Converting…',
      done:        'Done ✓',
      error:       'Error'
    };
    dot.className  = 'dot ' + (d.status || 'queued');
    txt.textContent = labels[d.status] || d.status;
    bar.style.width = (d.progress || 0) + '%';

    if (d.filename) {
      const name = d.filename.split(/[\\\/]/).pop();
      fnEl.textContent = '📁 ' + name;
    }
    if (d.error) errEl.textContent = d.error;

    if (d.status === 'done' || d.status === 'error') {
      clearInterval(polls[id]); delete polls[id];
    }
  } catch(e) { /* server busy */ }
}

fetch('/api/config').then(r => r.json()).then(d => {
  document.getElementById('dirLabel').textContent = d.download_dir;
});

document.getElementById('urlInput').addEventListener('keydown', e => {
  if (e.key === 'Enter') startDownload();
});
</script>
</body>
</html>
"""


# ── HTTP handler ───────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass

    def send_json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(body))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)

        if parsed.path == "/":
            body = HTML_PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)

        elif parsed.path == "/api/config":
            self.send_json({"download_dir": DOWNLOAD_DIR})

        elif parsed.path == "/api/status":
            qs  = parse_qs(parsed.query)
            tid = qs.get("id", [None])[0]
            with lock:
                data = downloads.get(tid, {"status": "unknown", "progress": 0})
            self.send_json(dict(data))

        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == "/api/download":
            length = int(self.headers.get("Content-Length", 0))
            body   = self.rfile.read(length)
            try:
                payload = json.loads(body)
            except Exception:
                self.send_json({"error": "Invalid JSON"}, 400)
                return

            url  = payload.get("url", "").strip()
            mode = payload.get("mode", "best")

            if not url:
                self.send_json({"error": "No URL provided"}, 400)
                return

            global task_counter
            with lock:
                task_counter += 1
                tid = str(task_counter)
                downloads[tid] = {
                    "status":   "queued",
                    "progress": 0.0,
                    "filename": "",
                    "error":    "",
                    "url":      url,
                    "mode":     mode,
                }

            threading.Thread(
                target=run_download,
                args=(tid, url, mode, DOWNLOAD_DIR),
                daemon=True,
            ).start()
            self.send_json({"task_id": tid})
        else:
            self.send_response(404)
            self.end_headers()


# ── Entry point ────────────────────────────────────────────────────────────────

def main():
    print("=" * 56)
    print("  MediaPull — Universal Media Downloader")
    print("=" * 56)
    print(f"  Download folder : {DOWNLOAD_DIR}")
    print(f"  Local server    : http://127.0.0.1:{PORT}")
    print("  Press Ctrl+C to stop.")
    print("=" * 56)

    server = HTTPServer(("127.0.0.1", PORT), Handler)

    def open_browser():
        import time; time.sleep(0.8)
        webbrowser.open(f"http://127.0.0.1:{PORT}")

    threading.Thread(target=open_browser, daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nMediaPull stopped.")


if __name__ == "__main__":
    main()
