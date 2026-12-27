# MediaPull

A small local web app that downloads video or audio from YouTube, TikTok, X/Twitter,
Instagram, Facebook, Reddit, Vimeo, SoundCloud and 1000+ other sites, powered by
[yt-dlp](https://github.com/yt-dlp/yt-dlp).

- **Best quality:** picks the highest resolution and best audio, then merges them.
- **Plays everywhere:** output is H.264 + AAC in MP4. Streams in HEVC, VP9 or AV1 are
  converted automatically, so no extra codec is needed on Windows.
- **Audio only:** best audio as MP3 (VBR quality 0).
- **No site watermark:** files come from the original media source, not the site's share/export feature.
- **OS download folder:** files are saved to your system Downloads folder.
- **Clear errors:** shows the real reason a download failed and retries with looser settings first.

## Requirements

- Python 3.9+
- [FFmpeg](https://ffmpeg.org/download.html) on your PATH
- `yt-dlp` and `curl_cffi` (installed automatically by the launcher scripts)

## Run

**Windows:** double-click `run_windows.bat`

**macOS / Linux:**

```bash
chmod +x run_mac_linux.sh
./run_mac_linux.sh
```

**Manual:**

```bash
pip install -U -r requirements.txt
python app.py
```

Your browser opens at <http://127.0.0.1:8765>. Paste a link, choose Best Quality or
Audio Only, and click Download.

The app only listens on `127.0.0.1`, so it is reachable from your own computer only.

## Videos that need a login

Private, age-restricted or "sensitive content" posts (common on TikTok, Instagram and X)
need your logged-in session:

1. Log in to the site in your browser.
2. Export cookies in **Netscape format** with a browser extension such as
   "Get cookies.txt LOCALLY".
3. Save the file as `cookies.txt` next to `app.py` and restart the app.

> **Keep `cookies.txt` private.** It works like a key to your account. It is listed in
> `.gitignore`; never commit, share or upload it. Cookies expire, so re-export when
> logins start failing again.

## Troubleshooting

| Problem | Fix |
|---|---|
| Fails on most sites | Restart the launcher to update yt-dlp, or run `pip install -U yt-dlp curl_cffi` |
| Merge or conversion fails | Install FFmpeg and make sure `ffmpeg -version` works |
| "Needs a logged-in account" | Add `cookies.txt` as described above |
| Port 8765 busy | Change `PORT` at the top of `app.py` |

## Legal

Use MediaPull only for content you own or have permission to download, and follow the
terms of service of each platform and the copyright laws that apply to you. The authors
are not responsible for how this tool is used.

## License

[MIT](LICENSE)
