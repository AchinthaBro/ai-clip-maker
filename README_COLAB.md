# ✂️ AI Clip Maker — Google Colab version

Paste a YouTube link, the AI watches the **full** video, and you download the
best moments as vertical 9:16 clips. Nothing runs on your PC — everything
runs free in Google Colab.

## What it does

1. Downloads **audio only** (not the big video file).
2. **Whisper** (free, runs on Colab's GPU) listens to the whole audio and
   writes a timed transcript — this is the AI "watching" the full video.
3. **DeepSeek** (free trial credits for new accounts, then very cheap) or
   **Google Gemini** (free tier) reads the timed transcript and picks the
   best moments. No key? It still works — it falls back to keyword scoring.
4. Downloads **only the clip ranges** in full quality, cuts them to vertical
   9:16 MP4s (1080×1920, H.264 + AAC) with burnt-in captions.
5. You download the clips (one zip, or one by one).

## Steps — do this in order

### 1. Open Colab and upload the notebook

1. Go to **https://colab.research.google.com**
2. Click **File → Upload notebook** and choose
   `AI_Clip_Maker_Colab.ipynb` from this folder.
3. (Optional but faster for Whisper) Click **Runtime → Change runtime type →
   T4 GPU → Save**.

### 2. Get a DeepSeek API key (~2 minutes, free to create)

> DeepSeek is **NOT fully free forever** — new accounts get free trial
> credits, then it is very cheap pay-as-you-go (transcript text costs only
> a few cents per video). If you don't want any key at all, skip this step
> and set `USE_AI = "none"` in the config cell — keyword scoring works
> with no key.

1. Go to **https://platform.deepseek.com** and sign up (email / Google).
2. Click **API keys** in the left menu → **Create new API key**.
3. Copy the key — it starts with `sk-`.
4. In the notebook's **config cell**, paste it here:
   `DEEPSEEK_API_KEY = "sk-..."`

**Gemini instead (free tier):** go to **https://aistudio.google.com** →
**Get API key** → **Create API key**, paste it into `GEMINI_API_KEY`, and
set `USE_AI = "gemini"`.

### 3. Edit the config cell

In the cell labelled `CONFIG — EDIT THESE`, change:

- `VIDEO_URL` — paste **your** YouTube link (watch / `youtu.be` / live /
  Shorts all work). The IShowSpeed link in there now is only a demo.
- `NUM_CLIPS` — how many clips (1–10). Start with `3` for a first test.
- `USE_AI` — `"deepseek"`, `"gemini"`, or `"none"`.
- `INPUT_MODE` — `"link"` (default, paste a YouTube URL), `"upload"`
  (upload a video file), or `"drive"` (use a file already in Google
  Drive — easiest on a phone, no cookies needed). For `"drive"` also
  set `DRIVE_PATH` to your file, e.g.
  `"/content/drive/MyDrive/my-video.mp4"`.

### 4. Run it

Click **Runtime → Run all**, or run the cells top to bottom, one by one.
Then just wait — the cells print what they are doing:

| Cell | What happens |
|---|---|
| Setup | Installs yt-dlp, Whisper, ffmpeg |
| Config | Shows your settings |
| Helpers | Loads the clip-cutting functions |
| Video info + audio | Reads title/duration/chapters, downloads audio only |
| Whisper | Transcribes the **whole** audio (the slow step) |
| AI picks | DeepSeek/Gemini picks the best moments (or keyword fallback) |
| Cut clips | Downloads only each clip range, makes vertical MP4s + captions |
| Download | Zips the clips and downloads the zip to your computer |

### 5. Download your clips

The last cell downloads `clips.zip` with all your clips inside. If the zip
is too big for one download, the cell also prints one `files.download(...)`
line per clip — run those one by one.

## Colab free session limits — read this before the big video

- A free Colab session disconnects after **~12 hours**, and sooner if it
  goes idle. **Download your clips before closing Colab** — files in
  `/content` disappear when the runtime disconnects.
- **Whisper on a 4h52m audio takes a long time.** The demo IShowSpeed
  stream (4h52m) may not finish in one session. **Test with a short video
  you own first** (a 5–10 minute video, `NUM_CLIPS = 3`), then try longer
  ones. For a long video, use fewer/shorter clips or `WHISPER_MODEL =
  "tiny"` (already the default — fastest).
- A T4 GPU runtime makes Whisper much faster than CPU.

## 🤖 Bot error? — "Sign in to confirm you're not a bot"

YouTube sometimes blocks Colab's shared IP addresses and yt-dlp fails with
`Sign in to confirm you're not a bot` / `Audio download failed`. Try these
in order — (a) is the quickest, (c) always works:

**(a) Update yt-dlp and retry.** Re-run the **setup cell** (it installs the
latest yt-dlp), then re-run the download cell. Sometimes waiting a while
and retrying is enough.

**(b) Use cookies.txt.** In Chrome on your computer, install the extension
**"Get cookies.txt LOCALLY"**, go to **youtube.com while logged in**,
export `cookies.txt`, then in Colab upload it (left **Files** panel →
upload icon) and set in the config cell: `COOKIES_FILE = "cookies.txt"`.
Now every yt-dlp call uses your logged-in cookies. Never share
`cookies.txt` or put it on GitHub — it is like your login.

**(c) Upload your own video file instead of a link.** In the config cell
set `INPUT_MODE = "upload"`, run the **upload cell** and pick your video
file (mp4/mov/mkv/webm). This skips YouTube and yt-dlp completely — no
bot check at all. Best for your own videos.

**(d) Try a less popular / your own video.** Very popular videos (like
the IShowSpeed demo) get blocked more often. A short video you own
usually downloads fine.

## 📁 No cookies? Use Google Drive — easiest on a phone

Cookies are confusing — **ignore them completely** and use this instead:

1. **Upload the video to Google Drive from your phone.** Open the
   **Google Drive app** → **+ → Upload** → pick your video file
   (mp4 / mov / mkv / webm). Wait until it finishes uploading.
2. **In the notebook's config cell, set:**
   ```
   INPUT_MODE = "drive"
   DRIVE_PATH = "/content/drive/MyDrive/my-video.mp4"
   ```
   Replace `my-video.mp4` with your file's **exact name** (spaces and
   capitals must match). If your file is inside a folder in Drive, add
   the folder too, e.g. `"/content/drive/MyDrive/Videos/my-video.mp4"`.
3. **Run all cells** (Runtime → Run all). A Google sign-in popup will
   appear once — sign in with the **same Google account** that has the
   video in its Drive, and allow Colab to access it. That's it — no
   YouTube, no yt-dlp, no bot check, no cookies.

If the file name is wrong, the notebook prints the list of files in
your Drive so you can copy the exact name and try again.

## Troubleshooting

- **HTTP 429 / "Too Many Requests"** — YouTube is rate-limiting. Wait a
  while and re-run, or re-run the setup cell to update yt-dlp
  (`!pip install -U yt-dlp`).
- **"yt-dlp could not read that video"** — the video may be private,
  deleted, age-restricted or region-blocked. Try another link.
- **"DeepSeek API call failed"** — check the key is pasted correctly
  (starts with `sk-`), that the account has credits, and that
  `USE_AI = "deepseek"`. Gemini: key starts with `AIza`.
- **No transcript / AI picks look random** — normal for streams and music
  videos. The notebook falls back to chapters / known moments /
  evenly-spaced clips, so it still returns clips.
- **Whisper too slow / out of memory** — use `WHISPER_MODEL = "tiny"` and
  a shorter video; or set `USE_AI = "none"`.
- **A clip failed but the others worked** — one bad clip is skipped, not
  fatal; the rest are still in `/content/clips`.
- **Session disconnected** — re-upload the notebook, re-run from the top.
  Nothing is saved in Colab between sessions unless you downloaded it.

## ⚠️ Rights warning — only clip videos you own or have permission to use

Downloading someone else's video and re-uploading the clips — for example
the IShowSpeed stream used as the demo link — risks a **Content ID claim
or a copyright strike** on your channel. The demo link is only an example
for the built-in fallback moments, not permission to reuse it.

## Files

| File | What it is |
|---|---|
| `AI_Clip_Maker_Colab.ipynb` | The notebook — upload this to Colab |
| `README_COLAB.md` | This file |
