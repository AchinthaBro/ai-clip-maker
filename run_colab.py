#!/usr/bin/env python3
"""AI Clip Maker — command-line runner (same pipeline as the Colab notebook).

Use it from a fresh Google Colab notebook with one command (see README_COLAB.md),
or on any computer with ffmpeg + yt-dlp installed:

    python run_colab.py "https://www.youtube.com/watch?v=VIDEO_ID" --clips 3
    python run_colab.py --input-mode drive --drive-path /path/to/video.mp4 --clips 3

What it does, in order: download audio only (or use a local file), transcribe
the FULL audio with Whisper (if installed), ask DeepSeek to pick the best
moments (falls back to keyword scoring with no key), cut vertical 9:16 MP4
clips with burnt-in captions, and write clips.zip in the output folder.

Needs: ffmpeg on PATH, yt-dlp (for link mode), openai-whisper (optional —
without it the transcript step is skipped and the keyword fallback is used),
requests (only for the DeepSeek call). No API key is stored anywhere.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

# --- Config (overridden by command-line arguments) ---
COOKIES_FILE = ""   # only if YouTube blocks with "Sign in to confirm you're not a bot"
CLIP_MIN, CLIP_MAX = 30, 60
PRE_ROLL = 5
MIN_GAP = 50

# Known moments — fallback for ONE specific video, used ONLY when the
# transcript/AI path yields too few moments.
# Video: IShowSpeed — GTA 6 trailer / challenge stream
# https://www.youtube.com/live/91c96JtcIFg  (about 4h 52m long)
KNOWN_MOMENTS = {
    "91c96JtcIFg": [
        {"start": 1, "title": "Challenge intro", "score": 95},
        {"start": 552, "title": "Trailer reaction", "score": 94},
        {"start": 1902, "title": "Heist begins", "score": 90},
        {"start": 2940, "title": "Countdown", "score": 88},
        {"start": 3710, "title": "$66k moment", "score": 92},
        {"start": 4140, "title": "$88k moment", "score": 91},
        {"start": 7620, "title": "Kai PS crash", "score": 89},
        {"start": 8685, "title": "$425k moment", "score": 93},
        {"start": 8859, "title": "$500k moment", "score": 96},
        {"start": 9388, "title": "Victory", "score": 97},
    ],
}

YOUTUBE_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?"
    r"(?:youtube\.com/(?:watch\?[^#]*v=|live/|shorts/|embed/|v/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})"
)

EXCITEMENT_WORDS = {
    "wow", "amazing", "insane", "crazy", "unbelievable", "incredible",
    "oh my god", "omg", "let's go", "lets go", "no way", "what",
    "win", "won", "winning", "money", "dollar", "thousand", "million",
    "challenge", "heist", "trailer", "victory", "celebrat", "scream",
    "shocked", "impossible", "record", "first time", "finally",
    "look at this", "here we go", "come on", "yes", "goal",
}
MONEY_RE = re.compile(r"\$\s?\d|k\b.*(?:dollar|bucks)|\d+k\b", re.IGNORECASE)

AI_PROMPT = (
    "You are a short-form video editor. Below is a timed transcript of a YouTube video "
    "(each line starts with [H:MM:SS]). Pick the {n} most exciting, viral-worthy moments "
    "for 30-60 second vertical clips (Reels / Shorts / TikTok): big reactions, wins, "
    "money moments, funny or shocking lines, strong hooks in the first 3 seconds. "
    "Each clip must be {clen} seconds long, starting a few seconds BEFORE the exciting line. "
    "Reply with JSON ONLY, no other text, in exactly this shape:\n"
    '{"clips": [{"start": <seconds from video start>, "end": <start + ' + str(45) + '>, '
    '"score": <0-100>, "title": "<short title>", "hook": "<first-3-seconds hook line>", '
    '"caption": "<one-line caption>", "reason": "<why this moment>"}]}'
)


def ytdlp_cmd():
    """Return the yt-dlp command (binary, or python -m yt_dlp), or None."""
    if shutil.which("yt-dlp"):
        return ["yt-dlp"]
    try:
        import yt_dlp  # noqa: F401
        return [sys.executable, "-m", "yt_dlp"]
    except ImportError:
        return None


def ytdlp_args():
    cf = (COOKIES_FILE or "").strip() if isinstance(COOKIES_FILE, str) else ""
    return ["--cookies", cf] if cf else []


def ffprobe_duration(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                           capture_output=True, text=True, timeout=60)
        return float(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


def extract_video_id(url):
    if not url or not isinstance(url, str):
        return None
    m = YOUTUBE_RE.search(url.strip())
    return m.group(1) if m else None


def format_time(secs):
    secs = int(round(secs))
    h, r = divmod(secs, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _segment_score(text):
    low = text.lower()
    score = 0.0
    for word in EXCITEMENT_WORDS:
        if word in low:
            score += 3.0
    if MONEY_RE.search(text):
        score += 4.0
    if "!" in text:
        score += 2.0
    if "?" in text:
        score += 1.0
    caps = sum(1 for c in text if c.isupper())
    if len(text) > 3 and caps / len(text) > 0.5:
        score += 2.0
    if len(text.split()) >= 4:
        score += 0.5
    return score


def find_moments(transcript, chapters, duration, video_id, num_clips):
    """Keyword/chapter fallback: up to num_clips moments, best first. No key needed."""
    moments = []
    if transcript:
        chapter_titles = {round(c["start"]): c["title"] for c in chapters}
        candidates = []
        for seg in transcript:
            s = _segment_score(seg["text"])
            if s <= 0:
                continue
            title = seg["text"][:70].strip()
            for cs, ct in chapter_titles.items():
                if abs(seg["start"] - cs) <= 5:
                    s += 5.0
                    title = ct
                    break
            candidates.append({"start": float(seg["start"]), "title": title,
                               "score": round(min(99.0, 55.0 + s), 1),
                               "source": "transcript"})
        candidates.sort(key=lambda c: -c["score"])
        for cand in candidates:
            if len(moments) >= num_clips:
                break
            if all(abs(cand["start"] - m["start"]) >= MIN_GAP for m in moments):
                moments.append(cand)
    if len(moments) < num_clips and chapters:
        for ch in chapters:
            if len(moments) >= num_clips:
                break
            if all(abs(ch["start"] - m["start"]) >= MIN_GAP for m in moments):
                moments.append({"start": float(ch["start"]), "title": ch["title"],
                                "score": 70.0, "source": "chapter"})
    if len(moments) < num_clips and video_id in KNOWN_MOMENTS:
        for km in KNOWN_MOMENTS[video_id]:
            if len(moments) >= num_clips:
                break
            if all(abs(km["start"] - m["start"]) >= MIN_GAP for m in moments):
                moments.append({"start": float(km["start"]), "title": km["title"],
                                "score": float(km.get("score", 85)),
                                "source": "known_moment"})
    if len(moments) < num_clips and duration and duration > 10:
        # Evenly-spaced fallback. Note: this must NOT require duration > CLIP_MAX
        # or a short (<=60s) video with no transcript returns zero moments.
        # The 5s gap here (not MIN_GAP) is deliberate: positions are already
        # spread by construction, and a short video cannot fit MIN_GAP apart.
        n = num_clips - len(moments)
        for i in range(n):
            start = duration * (0.05 + 0.90 * (i + 1) / (n + 1))
            if all(abs(start - m["start"]) >= 5 for m in moments):
                moments.append({"start": round(start, 1),
                                "title": f"Moment {len(moments) + 1}",
                                "score": 50.0, "source": "even_spaced"})
    elif len(moments) < num_clips and not duration and not moments:
        moments.append({"start": 0.0, "title": "Opening",
                        "score": 50.0, "source": "fallback"})
    moments.sort(key=lambda m: -m["score"])
    return moments[:num_clips]


def clip_window(moment_start, duration, clip_len=45):
    length = max(CLIP_MIN, min(CLIP_MAX, int(clip_len)))
    if duration and duration < length:
        length = max(10, min(CLIP_MAX, int(duration)))
    start = max(0.0, moment_start - PRE_ROLL)
    if duration:
        if start + length > duration:
            start = max(0.0, duration - length)
        length = min(length, duration - start) if duration - start > 0 else length
    return round(start, 1), round(float(length), 1)


def _srt_ts(secs):
    ms = int(round(secs * 1000))
    h, r = divmod(ms, 3600000)
    m, r = divmod(r, 60000)
    s, ms = divmod(r, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_captions_srt(transcript, clip_start, clip_end, path):
    lines, idx = [], 1
    for seg in transcript:
        seg_end = seg["start"] + (seg.get("duration") or 4.0)
        if seg_end <= clip_start or seg["start"] >= clip_end:
            continue
        words = seg["text"].split()
        if not words:
            continue
        span = max(0.5, min(seg_end, clip_end) - max(seg["start"], clip_start))
        group = 3 if len(words) > 6 else 2
        chunks = [" ".join(words[i:i + group]) for i in range(0, len(words), group)]
        per = span / max(1, len(chunks))
        t = max(seg["start"], clip_start)
        for chunk in chunks:
            rel_start = max(0.0, t - clip_start)
            rel_end = min(clip_end - clip_start, rel_start + per)
            if rel_end - rel_start < 0.15:
                continue
            lines.append(f"{idx}\n{_srt_ts(rel_start)} --> {_srt_ts(rel_end)}\n{chunk}\n")
            idx += 1
            t += per
    if not lines:
        return False
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    return True


def _ffmpeg_filter(with_subtitles, srt_path):
    base = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30"
    if with_subtitles and srt_path:
        p = str(srt_path).replace("\\", "/").replace(":", "\\:").replace("'", "")
        style = ("force_style='FontSize=30,PrimaryColour=&HFFFFFF&,"
                 "OutlineColour=&H000000&,BorderStyle=1,Outline=2,"
                 "Bold=1,Alignment=2,MarginV=140'")
        return f"{base},subtitles='{p}':{style}"
    return base


def cut_vertical_clip(source, start, length, out_path, srt_path=None, timeout=600):
    for with_caps in ([True, False] if srt_path else [False]):
        filt = _ffmpeg_filter(with_caps, srt_path if with_caps else None)
        cmd = ["ffmpeg", "-y", "-v", "error",
               "-ss", str(start), "-i", str(source), "-t", str(length),
               "-vf", filt, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out_path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"ffmpeg timed out cutting {Path(out_path).name}.") from exc
        if proc.returncode == 0 and Path(out_path).exists() and Path(out_path).stat().st_size > 0:
            return
        if with_caps:
            continue
        raise RuntimeError(f"ffmpeg failed cutting {Path(out_path).name}: "
                           f"{(proc.stderr or '').strip()[-300:]}")


def download_section(url, start, end, out_path, timeout=1800):
    cmd0 = ytdlp_cmd()
    if not cmd0:
        raise RuntimeError("yt-dlp is not installed. Run: pip install -U yt-dlp")
    section = f"*{format_time(start)}-{format_time(end)}"
    cmd = cmd0 + ytdlp_args() + ["-f", "bv*[height<=720]+ba/b[height<=720]/b",
           "--merge-output-format", "mp4", "--download-sections", section,
           "--force-keyframes-at-cuts", "--no-playlist", "--no-warnings",
           "-o", str(out_path), url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Download of the clip at {format_time(start)} timed out.") from exc
    if proc.returncode != 0 or not Path(out_path).exists():
        err = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(f"Section download failed at {format_time(start)}: "
                           + (err[-1][:300] if err else "yt-dlp error"))
    return Path(out_path)


def _parse_ai_json(text):
    if not text:
        return None
    text = re.sub(r"```(?:json)?", "", text).strip()
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        return json.loads(text[a:b + 1])
    except Exception:
        return None


def _call_deepseek(chunk_text, n, clip_len, api_key):
    import requests
    url = "https://api.deepseek.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key.strip()}",
               "Content-Type": "application/json"}
    payload = {"model": "deepseek-chat", "temperature": 0.2,
               "messages": [{"role": "user",
                             "content": AI_PROMPT.format(n=n, clen=clip_len) + "\n\n" + chunk_text}]}
    r = requests.post(url, headers=headers, json=payload, timeout=120)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def _validate_ai_clips(raw_clips, duration, clip_len):
    clean = []
    for c in raw_clips or []:
        try:
            start = float(c.get("start", 0))
            end = float(c.get("end") or (start + clip_len))
        except (TypeError, ValueError):
            continue
        if duration:
            start = max(0.0, min(start, max(0.0, duration - 10)))
            end = min(end, duration)
        if end - start < 10:
            end = start + clip_len
        if all(abs(start - m["start"]) >= MIN_GAP for m in clean):
            clean.append({"start": round(start, 1), "end": round(end, 1),
                          "title": str(c.get("title") or "Best moment")[:80],
                          "score": float(c.get("score") or 80),
                          "hook": str(c.get("hook") or ""),
                          "caption": str(c.get("caption") or ""),
                          "reason": str(c.get("reason") or ""),
                          "source": "ai_deepseek"})
    clean.sort(key=lambda m: -m["score"])
    return clean


def transcribe_audio(audio_path, whisper_model):
    """Transcribe with Whisper if installed, else return [] (fallback is used)."""
    try:
        import whisper
    except ImportError:
        print("Whisper is not installed — skipping transcription "
              "(pip install openai-whisper to enable it).")
        return []
    print(f"Transcribing with Whisper model '{whisper_model}'...")
    model = whisper.load_model(whisper_model)
    try:
        result = model.transcribe(str(audio_path), fp16=False, word_timestamps=True, verbose=False)
    except TypeError:
        result = model.transcribe(str(audio_path), fp16=False, verbose=False)
    transcript = []
    for seg in result.get("segments", []):
        txt = (seg.get("text") or "").strip()
        if not txt:
            continue
        transcript.append({"start": float(seg.get("start", 0)),
                           "duration": float(seg.get("end", 0) - seg.get("start", 0)),
                           "text": txt})
    print(f"Whisper: {len(transcript)} segments")
    return transcript


def main(argv=None):
    ap = argparse.ArgumentParser(description="AI Clip Maker — make vertical clips from a video.")
    ap.add_argument("url", nargs="?", default="",
                    help="YouTube link (not needed for --input-mode drive/upload)")
    ap.add_argument("--clips", type=int, default=3, help="how many clips (default: 3)")
    ap.add_argument("--clip-len", type=int, default=45, help="seconds per clip (default: 45)")
    ap.add_argument("--api-key", default="", help="DeepSeek API key (optional)")
    ap.add_argument("--input-mode", default="link", choices=["link", "upload", "drive"],
                    help="link = YouTube URL, upload/drive = a local video file")
    ap.add_argument("--drive-path", default="", help="local video file (for drive/upload mode)")
    ap.add_argument("--out", default="clips", help="output folder (default: clips)")
    ap.add_argument("--whisper-model", default="tiny", help="Whisper model (default: tiny)")
    args = ap.parse_args(argv)

    if not shutil.which("ffmpeg"):
        print("ERROR: ffmpeg is not installed. Install it first "
              "(Colab: !apt-get install -y ffmpeg | Windows: winget install Gyan.FFmpeg).")
        return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    audio_path = out_dir / "audio.mp3"
    local_src = None
    duration = None
    title = ""
    chapters = []
    video_id = None

    # --- STEP: get the video / audio ---
    if args.input_mode in ("upload", "drive"):
        if not args.drive_path or not Path(args.drive_path).exists():
            print("ERROR: --drive-path must point to an existing video file "
                  "for drive/upload mode.")
            return 2
        local_src = Path(args.drive_path)
        duration = ffprobe_duration(local_src)
        title = local_src.stem
        video_id = "local_file"
        print(f"Using local file: {local_src} ({format_time(duration) if duration else 'unknown'})")
        print("Extracting audio with ffmpeg...")
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(local_src),
                            "-vn", "-c:a", "libmp3lame", "-q:a", "4", str(audio_path)],
                           capture_output=True, text=True, timeout=7200)
        if r.returncode != 0 or not audio_path.exists():
            print("ERROR: could not extract audio from that file.")
            return 1
    else:
        video_id = extract_video_id(args.url)
        if not video_id:
            print("ERROR: that is not a valid YouTube link. Paste a watch / youtu.be / "
                  "live / Shorts link, or use --input-mode drive --drive-path <video file>.")
            return 2
        cmd0 = ytdlp_cmd()
        if not cmd0:
            print("ERROR: yt-dlp is not installed. Run: pip install -U yt-dlp")
            return 2
        print("Reading video info with yt-dlp...")
        try:
            r = subprocess.run(cmd0 + ytdlp_args() + ["--dump-json", "--no-playlist",
                                "--no-download", "--no-warnings", args.url],
                               capture_output=True, text=True, timeout=90)
            info = json.loads(r.stdout)
            title = info.get("title") or f"YouTube video {video_id}"
            duration = float(info["duration"]) if info.get("duration") else None
            chapters = [{"start": float(c.get("start_time") or 0),
                         "title": str(c.get("title") or "Chapter")}
                        for c in (info.get("chapters") or [])]
            print(f"Title: {title} | Duration: {format_time(duration) if duration else 'unknown'}")
        except Exception as e:
            print(f"WARNING: could not read video info via yt-dlp: {e}")
            print("YouTube may be blocking this IP as a bot — continuing with the video id only. "
                  "Use --input-mode drive with a video file to avoid this completely.")
            title = f"YouTube video {video_id}"
        print("Downloading audio only...")
        r = subprocess.run(cmd0 + ytdlp_args() + ["-f", "bestaudio/best", "--extract-audio",
                            "--audio-format", "mp3", "--no-playlist", "--no-warnings",
                            "-o", str(audio_path), args.url],
                           capture_output=True, text=True, timeout=7200)
        if r.returncode != 0 or not audio_path.exists():
            print("ERROR: audio download failed — YouTube blocked this IP as a bot "
                  "('Sign in to confirm you're not a bot'). Fix: use --input-mode drive "
                  "with a video file from Google Drive, or try a less popular video.")
            return 1
    print(f"Audio saved: {audio_path} ({audio_path.stat().st_size / 1e6:.1f} MB)")

    # --- STEP: transcribe the full audio ---
    transcript = transcribe_audio(audio_path, args.whisper_model)
    (out_dir / "transcript.json").write_text(
        json.dumps({"video_id": video_id, "title": title, "duration": duration,
                    "segments": transcript}, indent=2, ensure_ascii=False), encoding="utf-8")

    # --- STEP: pick the best moments (DeepSeek, else keyword fallback) ---
    picked = []
    if args.api_key.strip() and transcript:
        try:
            text = "\n".join(f"[{format_time(s['start'])}] {s['text']}" for s in transcript)
            raw = _call_deepseek(text, args.clips, args.clip_len, args.api_key)
            parsed = _parse_ai_json(raw)
            picked = _validate_ai_clips((parsed or {}).get("clips") or [],
                                        duration, args.clip_len)[:args.clips]
            print(f"DeepSeek picked {len(picked)} moment(s).")
        except Exception as e:
            print(f"WARNING: DeepSeek call failed ({e}) — falling back to keyword scoring.")
    if not picked:
        print("Using keyword/chapter scoring (no key needed).")
        fb = find_moments(transcript, chapters, duration, video_id, args.clips)
        picked = []
        for m in fb:
            s, ln = clip_window(m["start"], duration, args.clip_len)
            picked.append({"start": s, "end": round(s + ln, 1), "title": m["title"],
                           "score": m["score"], "hook": "", "caption": "",
                           "reason": "", "source": m["source"]})
    print("\nPicked moments (best first):")
    for i, m in enumerate(picked, 1):
        print(f"  {i:2d}. [{format_time(m['start'])} - {format_time(m['end'])}] "
              f"score {m['score']:.0f} ({m['source']}) — {m['title']}")

    # --- STEP: cut the clips ---
    clips_meta = []
    for i, m in enumerate(picked, 1):
        start, length = clip_window(m["start"], duration, args.clip_len)
        end = round(start + length, 1)
        out_path = out_dir / f"clip_{i:02d}.mp4"
        print(f"\nClip {i}/{len(picked)}: [{format_time(start)} - {format_time(end)}] {m['title']}")
        try:
            if local_src is not None:
                section_file, cut_from = local_src, start
            else:
                section_file = out_dir / f"_section_{i:02d}.mp4"
                download_section(args.url, start, end, section_file)
                cut_from = 0
            srt_path = None
            cand = out_dir / f"clip_{i:02d}.srt"
            if transcript and write_captions_srt(transcript, start, end, cand):
                srt_path = cand
            cut_vertical_clip(section_file, cut_from, length, out_path, srt_path)
            if section_file.name.startswith("_section_"):
                try:
                    section_file.unlink()
                except OSError:
                    pass
            print(f"  OK {out_path.name} — {out_path.stat().st_size / 1e6:.1f} MB")
            clips_meta.append({"n": i, "file": out_path.name, "title": m["title"],
                               "score": m["score"], "source": m["source"],
                               "start": start, "end": end})
        except Exception as e:
            print(f"  skipped — {e}")
            if out_path.exists():
                try:
                    out_path.unlink()
                except OSError:
                    pass
    if not clips_meta:
        print("ERROR: all clips failed.")
        return 1

    (out_dir / "clips.json").write_text(json.dumps(
        {"url": args.url, "video_id": video_id, "title": title, "duration": duration,
         "num_clips": len(clips_meta), "clips": clips_meta}, indent=2, ensure_ascii=False),
        encoding="utf-8")
    zip_file = out_dir / "clips.zip"
    with zipfile.ZipFile(zip_file, "w", zipfile.ZIP_DEFLATED) as z:
        for row in clips_meta:
            z.write(out_dir / row["file"], arcname=row["file"])
    print(f"\nDONE — {len(clips_meta)} clip(s) in {out_dir} | zip: {zip_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
