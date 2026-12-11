import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

from email.message import Message
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, unquote, urlparse


# This folder contains ONLY subtitle files. Original videos are never renamed,
# converted, or copied into the artifact.
OUTPUT_DIR = Path("processed_subtitles")
MAX_NESTED_ZIP_DEPTH = 4
WHISPER_MODEL_SIZE = "small"  # Set WHISPER_MODEL=base in the workflow for faster processing.
TRANSLATION_RETRIES = 3

_whisper_model = None


# =====================================
# DOWNLOAD FILENAME DETECTOR
# =====================================

def get_download_filename(response):
    disposition = response.headers.get("Content-Disposition", "")

    if not disposition:
        query = parse_qs(urlparse(response.geturl()).query)
        values = query.get("response-content-disposition", [])
        if values:
            disposition = values[0]

    if disposition:
        message = Message()
        message["Content-Disposition"] = disposition
        filename = message.get_filename()
        if filename:
            filename = unquote(filename).replace("\\", "/")
            return PurePosixPath(filename).name

    url_name = PurePosixPath(
        unquote(urlparse(response.geturl()).path)
    ).name
    return url_name or "downloaded_file.bin"


# =====================================
# DOWNLOAD ENGINE
# =====================================

def download_file(url, destination):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Invalid URL: only full HTTP/HTTPS links are supported")

    print(f"\n[DOWNLOAD] {url.split('?')[0]}")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; Epdo/2.0)"},
    )

    with urllib.request.urlopen(request, timeout=180) as response:
        filename = get_download_filename(response)
        content_type = response.headers.get("Content-Type", "")
        with open(destination, "wb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)

    if not destination.exists() or destination.stat().st_size == 0:
        raise ValueError("Download returned an empty file")

    print(f"[DOWNLOAD] Completed: {filename}")
    print(f"[DOWNLOAD] Content-Type: {content_type or 'unknown'}")
    print(f"[DOWNLOAD] Size: {destination.stat().st_size:,} bytes")
    return filename


# =====================================
# VIDEO DETECTION
# =====================================

def is_video_file(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        return False

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("FFprobe is not installed. Check process.yml.")

    command = [
        ffprobe,
        "-v", "error",
        "-probesize", "100M",
        "-analyzeduration", "100M",
        "-show_entries", "stream=codec_type",
        "-of", "json",
        str(path),
    ]

    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=180
        )
        if result.returncode == 0 and result.stdout.strip():
            data = json.loads(result.stdout)
            return any(
                stream.get("codec_type") == "video"
                for stream in data.get("streams", [])
            )
    except subprocess.TimeoutExpired:
        print(f"[DETECT] FFprobe timed out: {path.name}")
    except json.JSONDecodeError:
        print(f"[DETECT] FFprobe returned invalid JSON: {path.name}")

    return False


# =====================================
# WHISPER MODEL
# =====================================

def get_whisper_model():
    global _whisper_model
    if _whisper_model is None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as error:
            raise RuntimeError(
                "faster-whisper is missing. Install it in process.yml before running main.py."
            ) from error

        import os
        model_size = os.getenv("WHISPER_MODEL", WHISPER_MODEL_SIZE)
        cpu_threads = int(os.getenv("WHISPER_CPU_THREADS", "2"))
        print(f"[WHISPER] Loading model: {model_size}")
        _whisper_model = WhisperModel(
            model_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=cpu_threads,
            num_workers=1,
        )
        print("[WHISPER] Model ready")
    return _whisper_model


# =====================================
# SUBTITLE HELPERS
# =====================================

def srt_timestamp(seconds):
    milliseconds_total = max(0, int(round(float(seconds) * 1000)))
    hours, remainder = divmod(milliseconds_total, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds_part, milliseconds = divmod(remainder, 1000)
    return (
        f"{hours:02d}:{minutes:02d}:{seconds_part:02d},"
        f"{milliseconds:03d}"
    )


def write_srt(path, segments):
    with open(path, "w", encoding="utf-8-sig", newline="\n") as output:
        for index, segment in enumerate(segments, start=1):
            start = srt_timestamp(segment["start"])
            end = srt_timestamp(max(segment["end"], segment["start"] + 0.05))
            text = str(segment["text"]).strip()
            output.write(f"{index}\n{start} --> {end}\n{text}\n\n")


def safe_video_stem(original_name):
    basename = PurePosixPath(str(original_name).replace("\\", "/")).name
    stem = Path(basename).stem
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")
    return stem or "video"


def make_unique_stem(stem, used_stems):
    candidate = stem
    counter = 2
    while candidate.casefold() in used_stems:
        candidate = f"{stem}_{counter}"
        counter += 1
    used_stems.add(candidate.casefold())
    return candidate


# =====================================
# ORIGINAL-LANGUAGE TRANSCRIPTION
# =====================================

def transcribe_video(video_path):
    model = get_whisper_model()
    print(f"[TRANSCRIBE] Starting: {video_path.name}")

    segments_iter, info = model.transcribe(
        str(video_path),
        beam_size=5,
        vad_filter=True,
        condition_on_previous_text=True,
    )

    segments = []
    for segment in segments_iter:
        text = (segment.text or "").strip()
        if not text:
            continue
        start = max(0.0, float(segment.start))
        end = max(start + 0.05, float(segment.end))
        segments.append({"start": start, "end": end, "text": text})

    language = getattr(info, "language", None) or "und"
    language = re.sub(r"[^a-z0-9_-]", "", language.lower()) or "und"

    if not segments:
        raise RuntimeError("Whisper could not detect any speech in this video")

    print(
        f"[TRANSCRIBE] Done: {len(segments)} subtitle lines; "
        f"detected language={language}"
    )
    return segments, language


# =====================================
# BANGLA TRANSLATION
# =====================================

def translate_to_bangla(segments):
    try:
        from deep_translator import GoogleTranslator
    except ImportError as error:
        raise RuntimeError(
            "deep-translator is missing. Install it in process.yml before running main.py."
        ) from error

    translator = GoogleTranslator(source="auto", target="bn")
    translated_segments = []
    failed_translations = 0
    total = len(segments)

    for index, segment in enumerate(segments, start=1):
        source_text = segment["text"]
        translated_text = None

        for attempt in range(1, TRANSLATION_RETRIES + 1):
            try:
                translated_text = translator.translate(source_text)
                if translated_text and translated_text.strip():
                    break
                translated_text = None
            except Exception as error:
                print(
                    f"[TRANSLATE] Attempt {attempt}/{TRANSLATION_RETRIES} "
                    f"failed for line {index}: {error}"
                )
                time.sleep(attempt * 1.5)

        if not translated_text:
            # Keep timings and subtitle count intact; clearly report any line
            # that the translation service could not translate.
            translated_text = source_text
            failed_translations += 1

        translated_segments.append(
            {
                "start": segment["start"],
                "end": segment["end"],
                "text": translated_text.strip(),
            }
        )

        if index % 25 == 0 or index == total:
            print(f"[TRANSLATE] {index}/{total} subtitle lines processed")

        # Small pause helps reduce the chance of being rate-limited.
        time.sleep(0.15)

    return translated_segments, failed_translations


# =====================================
# PROCESS ONE VIDEO: OUTPUT SUBTITLES ONLY
# =====================================

def process_video(video_path, original_name, used_stems):
    if not is_video_file(video_path):
        print(f"[SKIP] Not a readable video: {original_name}")
        return False

    stem = make_unique_stem(safe_video_stem(original_name), used_stems)
    original_segments, language = transcribe_video(video_path)

    # The original-language file uses the detected language code, e.g. .en.srt,
    # .ja.srt or .es.srt. It is not falsely labelled English when it is not.
    original_subtitle = OUTPUT_DIR / f"{stem}.{language}.srt"
    write_srt(original_subtitle, original_segments)
    print(f"[SUCCESS] Original-language subtitle: {original_subtitle.name}")

    # If the audio is already Bengali, that file is also the Bengali subtitle.
    if language == "bn":
        print("[INFO] Source language is Bengali; no duplicate Bengali file needed")
        return True

    bangla_segments, failed = translate_to_bangla(original_segments)
    bangla_subtitle = OUTPUT_DIR / f"{stem}.bn.srt"
    write_srt(bangla_subtitle, bangla_segments)
    print(f"[SUCCESS] Bangla subtitle: {bangla_subtitle.name}")

    if failed:
        print(
            f"[WARNING] {failed} of {len(original_segments)} lines could not be "
            "translated; those lines remain in the original language."
        )

    return True


# =====================================
# ZIP PROCESSING ENGINE
# =====================================

def process_zip(zip_path, used_stems, temp_dir, stats, depth=0):
    if not zipfile.is_zipfile(zip_path):
        return False

    if depth > MAX_NESTED_ZIP_DEPTH:
        print("[SKIP] Nested ZIP depth limit reached")
        return True

    print(f"[TYPE] ZIP archive detected (level {depth + 1})")

    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            for index, info in enumerate(archive.infolist(), start=1):
                if info.is_dir():
                    continue

                member_name = info.filename.replace("\\", "/")
                suffix = Path(PurePosixPath(member_name).name).suffix[:16]
                temp_file = tempfile.NamedTemporaryFile(
                    prefix=f"epdo_member_{depth}_{index}_",
                    suffix=suffix,
                    dir=temp_dir,
                    delete=False,
                )
                member_path = Path(temp_file.name)
                temp_file.close()

                try:
                    with archive.open(info, "r") as source:
                        with open(member_path, "wb") as target:
                            shutil.copyfileobj(source, target, length=1024 * 1024)

                    if process_zip(
                        member_path, used_stems, temp_dir, stats, depth + 1
                    ):
                        continue

                    try:
                        if process_video(member_path, member_name, used_stems):
                            stats["videos"] += 1
                        else:
                            stats["skipped"] += 1
                    except Exception as error:
                        stats["failed"] += 1
                        print(f"[ERROR] Video {member_name}: {error}")

                except (
                    RuntimeError,
                    OSError,
                    zipfile.BadZipFile,
                    NotImplementedError,
                ) as error:
                    stats["failed"] += 1
                    print(f"[SKIP] {member_name}: {error}")
                finally:
                    if member_path.exists():
                        member_path.unlink()

    except zipfile.BadZipFile as error:
        print(f"[ERROR] Could not read ZIP archive: {error}")
        stats["failed"] += 1
        return False

    return True


# =====================================
# URL PARSER
# =====================================

def parse_urls(arguments):
    urls = []
    for argument in arguments:
        for line in argument.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    return urls


# =====================================
# MAIN PROCESSING ENGINE
# =====================================

def main():
    urls = parse_urls(sys.argv[1:])
    if not urls:
        print("[ERROR] No download URLs provided")
        sys.exit(1)

    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)
    OUTPUT_DIR.mkdir(parents=True)

    used_stems = set()
    stats = {"videos": 0, "failed": 0, "skipped": 0}

    with tempfile.TemporaryDirectory(prefix="epdo_") as temp:
        temp_dir = Path(temp)

        for index, url in enumerate(urls, start=1):
            print(f"\n========== LINK {index}/{len(urls)} ==========")
            downloaded = temp_dir / f"download_{index}.bin"

            try:
                filename = download_file(url, downloaded)

                if process_zip(downloaded, used_stems, temp_dir, stats):
                    continue

                try:
                    if process_video(downloaded, filename, used_stems):
                        stats["videos"] += 1
                    else:
                        stats["skipped"] += 1
                except Exception as error:
                    stats["failed"] += 1
                    print(f"[ERROR] {filename}: {error}")

            except Exception as error:
                stats["failed"] += 1
                print(f"[ERROR] Link {index}: {error}")

    subtitle_files = sorted(OUTPUT_DIR.glob("*.srt"))

    print("\n========== FINAL REPORT ==========")
    print(f"Total URLs: {len(urls)}")
    print(f"Videos with subtitles: {stats['videos']}")
    print(f"Subtitle files created: {len(subtitle_files)}")
    print(f"Failed files/links: {stats['failed']}")
    print(f"Skipped files: {stats['skipped']}")
    print("==================================")

    if not subtitle_files:
        print("[ERROR] No subtitle files were created.")
        sys.exit(1)

    print("[SUCCESS] Subtitle generation completed")
    print(f"Output folder: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
