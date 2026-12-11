import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from email.message import Message
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, unquote, urlparse


OUTPUT_DIR = Path("processed_videos")
MAX_NESTED_ZIP_DEPTH = 4


# =====================================
# SEASON & EPISODE DETECTOR
# =====================================

def detect_episode(filename):

    text = str(filename).replace("\\", "/")

    patterns = [
        r"(?<![A-Za-z0-9])S(\d{1,3})[ ._-]*E(\d{1,3})(?!\d)",
        r"\bSeason[ ._-]*(\d{1,3})\D+Episode[ ._-]*(\d{1,3})\b",
        r"(?<!\d)(\d{1,3})x(\d{1,3})(?!\d)",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            text,
            re.IGNORECASE
        )

        if match:

            season = int(match.group(1))
            episode = int(match.group(2))

            return f"S{season:02d}E{episode:02d}"

    return None


# =====================================
# DOWNLOAD FILENAME DETECTOR
# =====================================

def get_download_filename(response):

    disposition = response.headers.get(
        "Content-Disposition", ""
    )

    if not disposition:

        query = parse_qs(
            urlparse(response.geturl()).query
        )

        values = query.get(
            "response-content-disposition", []
        )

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

        raise ValueError(
            "Invalid URL: only full HTTP/HTTPS links are supported"
        )

    print(f"\n[DOWNLOAD] {url.split('?')[0]}")

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; Epdo/1.0)"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=180
    ) as response:

        filename = get_download_filename(response)

        content_type = response.headers.get(
            "Content-Type", ""
        )

        with open(destination, "wb") as output:

            shutil.copyfileobj(
                response,
                output,
                length=1024 * 1024
            )

    if not destination.exists() or destination.stat().st_size == 0:

        raise ValueError("Download returned an empty file")

    print(f"[DOWNLOAD] Completed: {filename}")

    print(f"[DOWNLOAD] Content-Type: {content_type or 'unknown'}")

    print(f"[DOWNLOAD] Size: {destination.stat().st_size:,} bytes")

    return filename


# =====================================
# ADVANCED VIDEO DETECTION ENGINE
# =====================================

def is_video_file(path):

    path = Path(path)

    if not path.is_file() or path.stat().st_size == 0:

        print("[DETECT] File is missing or empty")

        return False

    ffprobe = shutil.which("ffprobe")
    ffmpeg = shutil.which("ffmpeg")

    if not ffprobe or not ffmpeg:

        raise RuntimeError(
            "FFmpeg/FFprobe is not installed. Check process.yml."
        )

    command = [
        ffprobe,
        "-v", "error",
        "-probesize", "100M",
        "-analyzeduration", "100M",
        "-show_entries", "stream=codec_type",
        "-of", "json",
        str(path)
    ]

    probe_error = ""

    try:

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=180
        )

        probe_error = result.stderr.strip()

        if result.stdout.strip():

            data = json.loads(result.stdout)

            streams = data.get("streams", [])

            if any(
                stream.get("codec_type") == "video"
                for stream in streams
            ):

                print("[DETECT] FFprobe found a video stream")

                return True

    except subprocess.TimeoutExpired:

        probe_error = "FFprobe timed out"

    except json.JSONDecodeError:

        probe_error = "FFprobe returned unreadable stream information"

    # Fallback video detection using FFmpeg

    fallback_command = [
        ffmpeg,
        "-hide_banner",
        "-v", "error",
        "-i", str(path),
        "-map", "0:v:0",
        "-frames:v", "1",
        "-f", "null",
        "-"
    ]

    try:

        fallback = subprocess.run(
            fallback_command,
            capture_output=True,
            text=True,
            timeout=180
        )

        if fallback.returncode == 0:

            print("[DETECT] FFmpeg successfully decoded a video frame")

            return True

        fallback_error = fallback.stderr.strip()

    except subprocess.TimeoutExpired:

        fallback_error = "FFmpeg video check timed out"

    if probe_error:

        print(f"[FFPROBE DETAILS] {probe_error[-1200:]}")

    if fallback_error:

        print(f"[FFMPEG DETAILS] {fallback_error[-1200:]}")

    print("[DETECT] No readable video stream found")

    return False


# =====================================
# UNIQUE OUTPUT NAME GENERATOR
# =====================================

def make_output_name(episode, used_names):

    filename = f"{episode}.mp4"

    counter = 2

    while filename.lower() in used_names:

        filename = f"{episode}_{counter}.mp4"

        counter += 1

    used_names.add(filename.lower())

    return filename


# =====================================
# VIDEO CONVERSION ENGINE
# =====================================

def convert_video(source, original_name, used_names):

    if not is_video_file(source):

        print(f"[SKIP] Not a readable video: {original_name}")

        return False

    episode = detect_episode(original_name)

    if not episode:

        print(
            f"[SKIP] Video found, but Season/Episode number was not found: {original_name}"
        )

        return False

    ffmpeg = shutil.which("ffmpeg")

    if not ffmpeg:

        raise RuntimeError("FFmpeg executable not found")

    output_name = make_output_name(
        episode,
        used_names
    )

    output_path = OUTPUT_DIR / output_name

    print(f"[CONVERT] {original_name} -> {output_name}")

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",

        "-i", str(source),

        "-map", "0:v:0",
        "-map", "0:a?",

        "-sn",
        "-dn",

        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",

        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "22",
        "-pix_fmt", "yuv420p",

        "-c:a", "aac",
        "-b:a", "160k",

        "-map_metadata", "-1",
        "-map_chapters", "-1",

        "-movflags", "+faststart",

        str(output_path)
    ]

    try:

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=6 * 60 * 60
        )

        if (
            result.returncode != 0
            or not output_path.exists()
            or output_path.stat().st_size == 0
        ):

            details = (
                result.stderr or "FFmpeg failed without an error message"
            )[-3000:]

            raise RuntimeError(details)

        print(
            f"[SUCCESS] Created {output_name} "
            f"({output_path.stat().st_size:,} bytes)"
        )

        return True

    except Exception:

        if output_path.exists():

            output_path.unlink()

        used_names.discard(output_name.lower())

        raise


# =====================================
# ZIP PROCESSING ENGINE
# =====================================

def process_zip(
    zip_path,
    used_names,
    temp_dir,
    depth=0
):

    if not zipfile.is_zipfile(zip_path):

        return False

    if depth > MAX_NESTED_ZIP_DEPTH:

        print("[SKIP] Nested ZIP depth limit reached")

        return True

    print(f"[TYPE] ZIP archive detected (level {depth + 1})")

    try:

        with zipfile.ZipFile(zip_path, "r") as archive:

            for index, info in enumerate(
                archive.infolist(),
                start=1
            ):

                if info.is_dir():

                    continue

                member_name = info.filename.replace("\\", "/")

                suffix = Path(
                    PurePosixPath(member_name).name
                ).suffix[:16]

                temp_file = tempfile.NamedTemporaryFile(
                    prefix=f"epdo_member_{depth}_{index}_",
                    suffix=suffix,
                    dir=temp_dir,
                    delete=False
                )

                member_path = Path(temp_file.name)

                temp_file.close()

                try:

                    with archive.open(info, "r") as source:

                        with open(member_path, "wb") as target:

                            shutil.copyfileobj(
                                source,
                                target,
                                length=1024 * 1024
                            )

                    # Detect nested ZIP

                    if process_zip(
                        member_path,
                        used_names,
                        temp_dir,
                        depth + 1
                    ):

                        continue

                    # Process video

                    convert_video(
                        member_path,
                        member_name,
                        used_names
                    )

                except (
                    RuntimeError,
                    OSError,
                    zipfile.BadZipFile,
                    NotImplementedError
                ) as error:

                    print(
                        f"[SKIP] {member_name}: {error}"
                    )

                finally:

                    if member_path.exists():

                        member_path.unlink()

    except zipfile.BadZipFile as error:

        print(f"[ERROR] Could not read ZIP archive: {error}")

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

    used_names = set()

    failed_links = 0

    with tempfile.TemporaryDirectory(
        prefix="epdo_"
    ) as temp:

        temp_dir = Path(temp)

        for index, url in enumerate(urls, start=1):

            print(
                f"\n========== LINK {index}/{len(urls)} =========="
            )

            downloaded = temp_dir / f"download_{index}.bin"

            try:

                filename = download_file(
                    url,
                    downloaded
                )

                # ZIP Detection

                if process_zip(
                    downloaded,
                    used_names,
                    temp_dir
                ):

                    continue

                # Direct Video Detection + Conversion

                if not convert_video(
                    downloaded,
                    filename,
                    used_names
                ):

                    failed_links += 1

            except Exception as error:

                print(
                    f"[ERROR] Link {index}: {error}"
                )

                failed_links += 1

    output_files = sorted(
        OUTPUT_DIR.glob("*.mp4")
    )

    print("\n========== FINAL REPORT ==========")

    print(f"Total URLs: {len(urls)}")

    print(f"MP4 Created: {len(output_files)}")

    print(f"Failed/Skipped links or files: {failed_links}")

    print("==================================")

    if not output_files:

        print(
            "[ERROR] No MP4 files were created. "
            "Check the detection/conversion details above."
        )

        sys.exit(1)

    print("\n[SUCCESS] Processing completed")

    print(f"Output folder: {OUTPUT_DIR}")


if __name__ == "__main__":

    main()
