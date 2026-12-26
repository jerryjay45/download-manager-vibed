"""Backend logic with no Qt imports: tool detection, commands, progress parsing."""
import re
import shlex
import shutil
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

TOOLS = ("yt-dlp", "aria2c", "curl", "ffmpeg", "deno")

PACKAGES = {  # manager -> (command prefix, {tool: package})
    "pacman": ("sudo pacman -S", {"aria2c": "aria2", "yt-dlp": "yt-dlp", "curl": "curl", "ffmpeg": "ffmpeg", "deno": "deno"}),
    "apt": ("sudo apt install", {"aria2c": "aria2", "yt-dlp": "yt-dlp", "curl": "curl", "ffmpeg": "ffmpeg"}),
    "dnf": ("sudo dnf install", {"aria2c": "aria2", "yt-dlp": "yt-dlp", "curl": "curl", "ffmpeg": "ffmpeg-free"}),
    "zypper": ("sudo zypper install", {"aria2c": "aria2", "yt-dlp": "yt-dlp", "curl": "curl", "ffmpeg": "ffmpeg"}),
    "winget": ("winget install", {"aria2c": "aria2.aria2", "yt-dlp": "yt-dlp.yt-dlp", "ffmpeg": "Gyan.FFmpeg", "deno": "DenoLand.Deno"}),
}

PRESETS = {
    "Best video": ["-f", "bv*+ba/b", "--merge-output-format", "mkv"],
    "MP4": ["-f", "bv*+ba/b", "-S", "ext:mp4:m4a", "--merge-output-format", "mp4"],
    "1080p": ["-f", "bv*[height<=1080]+ba/b[height<=1080]", "--merge-output-format", "mp4", "-S", "ext:mp4:m4a"],
    "720p": ["-f", "bv*[height<=720]+ba/b[height<=720]", "--merge-output-format", "mp4", "-S", "ext:mp4:m4a"],
    "MP3": ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"],
    "M4A": ["-f", "ba/b", "-x", "--audio-format", "m4a", "--audio-quality", "0"],
}

RESOLVE = "DaVinci Resolve"
PRESETS[RESOLVE] = ["-f", "bv*+ba/b", "--merge-output-format", "mkv"]

DNXHR = {  # quality -> pixel format
    "hq": "yuv422p", "sq": "yuv422p", "lb": "yuv422p", "hqx": "yuv422p10le", "444": "yuv444p10le",
}

FILE_EXTENSIONS = set(
    ".zip .7z .rar .gz .xz .zst .bz2 .tar .iso .img .exe .msi .deb .rpm .appimage .apk .dmg "
    ".pdf .epub .bin .mp4 .mkv .webm .mp3 .flac .wav .jpg .jpeg .png".split()
)


def find_tools():
    return {name: shutil.which(name) for name in TOOLS}


def install_command(missing):
    order = ["winget"] if sys.platform == "win32" else ["pacman", "apt", "dnf", "zypper"]
    for manager in order:
        if shutil.which(manager):
            prefix, names = PACKAGES[manager]
            wanted = [names[t] for t in missing if t in names]
            if not wanted:
                return None
            if manager == "winget":  # one package per command
                return "\n".join(f"{prefix} {p}" for p in wanted)
            return f"{prefix} {' '.join(wanted)}"
    return None


def aria2_options(job):
    options = {"dir": job["folder"], "continue": "true", "split": "8", "max-connection-per-server": "8",
               "auto-file-renaming": "false", "seed-time": "0"}
    if rate := job.get("opts", {}).get("rate"):
        options["max-download-limit"] = rate
    return options


def human_speed(rate):
    for unit in ("B/s", "KiB/s", "MiB/s"):
        if rate < 1024:
            return f"{rate:.0f} {unit}" if unit == "B/s" else f"{rate:.1f} {unit}"
        rate /= 1024
    return f"{rate:.1f} GiB/s"


def valid_url(url):
    parts = urlsplit(url)
    return parts.scheme == "magnet" or (parts.scheme in ("http", "https", "ftp") and bool(parts.netloc))


def pick_tool(url, tools):
    parts = urlsplit(url)
    if parts.scheme == "magnet":
        return "aria2c"
    is_file = parts.scheme == "ftp" or PurePosixPath(parts.path).suffix.lower() in FILE_EXTENSIONS
    if not is_file:
        return "yt-dlp"
    return "aria2c" if tools.get("aria2c") else "curl"


def filename_from_url(url):
    name = unquote(PurePosixPath(urlsplit(url).path).name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ")
    return name or "download"


def split_args(text):
    """Split extra arguments, keeping Windows backslashes. Raises ValueError on bad quoting."""
    if sys.platform != "win32":
        return shlex.split(text)
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split, lexer.escape, lexer.commenters = True, "", ""
    return list(lexer)


def ytdlp_options(opts):
    args = ["--yes-playlist" if opts.get("playlist") else "--no-playlist"]
    if opts.get("subs"):
        args += ["--write-subs", "--write-auto-subs", "--sub-langs", opts.get("langs") or "en", "--embed-subs"]
    if opts.get("thumbnail"):
        args.append("--embed-thumbnail")
    if opts.get("metadata"):
        args += ["--embed-metadata", "--embed-chapters"]
    if opts.get("sponsorblock"):
        args += ["--sponsorblock-remove", "sponsor"]
    if opts.get("cookies"):
        args += ["--cookies-from-browser", opts["cookies"]]
    if opts.get("rate"):
        args += ["--limit-rate", opts["rate"]]
    return args + split_args(opts.get("extra", ""))


def build_command(job, tools):
    tool, url, folder = job["tool"], job["url"], job["folder"]
    exe = tools[tool]
    opts = job.get("opts", {})
    rate = opts.get("rate")
    if tool == "curl":
        return [exe, "-L", "--fail", "-C", "-", "-#", "--create-dirs",
                *(["--limit-rate", rate] if rate else []),
                "-o", f"{folder}/{filename_from_url(url)}", "--url", url]
    args = [exe, "--newline", "--progress", "-P", folder,
            "-o", "%(title).200B [%(id)s].%(ext)s", *PRESETS[job["preset"]], *ytdlp_options(opts)]
    if tools.get("aria2c") is None:
        args += ["--concurrent-fragments", "4"]
    if job["preset"] == RESOLVE:  # record final paths for the convert step
        args += ["--print-to-file", "after_move:filepath", job["paths_file"]]
    return args + ["--", url]


def convert_output(source):
    source = Path(source)
    return source.parent / "resolve_ready" / f"{source.stem}.mov"


def convert_command(ffmpeg, source, target, quality):
    return [ffmpeg, "-hide_banner", "-nostats", "-progress", "pipe:1", "-i", str(source),
            "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "dnxhd", "-profile:v", f"dnxhr_{quality}",
            "-pix_fmt", DNXHR[quality], "-c:a", "pcm_s24le", "-ar", "48000", "-ac", "2", "-y", str(target)]


def seconds(clock):
    h, m, s = clock.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_progress(tool, line):
    """Return {percent, speed, eta} (any subset) for a line of tool output."""
    result = {}
    if tool == "curl":
        patterns = {"percent": r"(\d+(?:\.\d+)?)%"}
    else:
        if not line.startswith("[download]"):
            return result
        patterns = {"percent": r"(\d+(?:\.\d+)?)%", "speed": r"at\s+([\d.]+\w+/s)", "eta": r"ETA\s+([\d:]+)"}
    for key, pattern in patterns.items():
        if match := re.search(pattern, line):
            result[key] = match[1]
    if "percent" in result:
        result["percent"] = int(float(result["percent"]))
    return result
