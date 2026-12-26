# download-manager-vibed

A PyQt6 download queue for Linux and Windows that drives yt-dlp, aria2 and curl.

- Video and page links go to yt-dlp. Direct file and magnet links go to aria2 (segmented), or curl if aria2 is missing.
- yt-dlp options: playlists, subtitles, thumbnail, metadata, SponsorBlock, browser cookies, extra arguments. A speed limit applies to all three tools.
- DaVinci Resolve preset: converts downloads to DNxHR with PCM audio in `resolve_ready/`.
- Pause, resume, a concurrent download limit, and a queue that survives restarts.
- Missing tools are reported with an install command for your package manager.

ffmpeg is needed to merge video and audio, and Deno for full YouTube support.

```bash
pip install -r requirements.txt
python main.py
```
