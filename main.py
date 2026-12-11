import re
import sys
import shutil
import zipfile
import tempfile
import urllib.request
import subprocess

from pathlib import Path, PurePosixPath
from urllib.parse import urlparse, parse_qs, unquote
from email.message import Message


OUTPUT_DIR = Path("processed_videos")


# =====================================
# SEASON & EPISODE DETECTOR
# =====================================

def detect_episode(filename):

    patterns = [
        r"(?<![A-Za-z0-9])S(\d{1,3})[ ._-]*E(\d{1,3})(?!\d)",

        r"\bSeason[ ._-]*(\d{1,3})\D+Episode[ ._-]*(\d{1,3})\b",

        r"(?<!\d)(\d{1,3})x(\d{1,3})(?!\d)"
    ]

    for pattern in patterns:

        match = re.search(pattern, filename, re.IGNORECASE)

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

            return unquote(
                filename.replace("\\", "/").split("/")[-1]
            )

    return (
        Path(
            unquote(
                urlparse(response.geturl()).path
            )
        ).name or "downloaded_file.bin"
    )


# =====================================
# DOWNLOAD ENGINE
# =====================================

def download_file(url, destination):

    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):

        raise ValueError("Invalid download URL")

    print(f"\n[DOWNLOAD] {url.split('?')[0]}")

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=180
    ) as response:

        filename = get_download_filename(response)

        with open(destination, "wb") as output:

            shutil.copyfileobj(
                response,
                output,
                length=1024 * 1024
            )

    if not destination.exists() or destination.stat().st_size == 0:

        raise ValueError("Downloaded file is empty")

    print(f"[DOWNLOAD] Completed: {filename}")

    return filename


# =====================================
# VIDEO DETECTION ENGINE
# =====================================

def is_video_file(path):

    command = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_type",
        "-of", "csv=p=0",
        str(path)
    ]

    try:

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=90
        )

        return (
            result.returncode == 0
            and "video" in result.stdout.lower().split()
        )

    except (subprocess.TimeoutExpired, FileNotFoundError):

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

        print(f"[SKIP] Not a video: {original_name}")

        return False

    episode = detect_episode(original_name)

    if not episode:

        print(f"[SKIP] S/E not found: {original_name}")

        return False

    output_name = make_output_name(
        episode,
        used_names
    )

    output_path = OUTPUT_DIR / output_name

    print(
        f"[CONVERT] {original_name} -> {output_name}"
    )

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-y",

        "-i", str(source),

        "-map", "0:v:0",
        "-map", "0:a?",

        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",

        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "22",
        "-pix_fmt", "yuv420p",

        "-c:a", "aac",
        "-b:a", "160k",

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

            raise RuntimeError(
                (result.stderr or "FFmpeg failed")[-2500:]
            )

        print(f"[SUCCESS] {output_name}")

        return True

    except Exception:

        if output_path.exists():
            output_path.unlink()

        raise


# =====================================
# ZIP PROCESSING ENGINE
# =====================================

def process_zip(zip_path, used_names, temp_dir):

    if not zipfile.is_zipfile(zip_path):

        return False

    print("[TYPE] ZIP Archive Detected")

    video_count = 0

    with zipfile.ZipFile(zip_path, "r") as archive:

        for index, info in enumerate(
            archive.infolist(),
            start=1
        ):

            if info.is_dir():
                continue

            original_name = PurePosixPath(
                info.filename.replace("\\", "/")
            ).name

            if not original_name:
                continue

            suffix = Path(original_name).suffix[:12]

            member_path = (
                Path(temp_dir) /
                f"zip_member_{index}{suffix}"
            )

            try:

                with archive.open(info, "r") as source:

                    with open(member_path, "wb") as target:

                        shutil.copyfileobj(
                            source,
                            target,
                            length=1024 * 1024
                        )

                try:

                    # Full archive path also helps detect Season/Episode.

                    if convert_video(
                        member_path,
                        info.filename,
                        used_names
                    ):

                        video_count += 1

                finally:

                    if member_path.exists():
                        member_path.unlink()

            except (
                zipfile.BadZipFile,
                RuntimeError,
                OSError
            ) as error:

                print(
                    f"[SKIP] {original_name}: {error}"
                )

    print(
        f"[ZIP] Converted videos: {video_count}"
    )

    return True


# =====================================
# MAIN PROCESSING ENGINE
# =====================================

def main():

    if len(sys.argv) < 2:

        print("No download URLs provided")

        sys.exit(1)

    urls = []

    for argument in sys.argv[1:]:

        for line in argument.splitlines():

            line = line.strip()

            if line and not line.startswith("#"):

                urls.append(line)

    if not urls:

        print("[ERROR] Empty URL list")

        sys.exit(1)

    if OUTPUT_DIR.exists():

        shutil.rmtree(OUTPUT_DIR)

    OUTPUT_DIR.mkdir(parents=True)

    used_names = set()

    failed_links = 0

    with tempfile.TemporaryDirectory(
        prefix="epdo_"
    ) as temp:

        temp_path = Path(temp)

        for index, url in enumerate(urls, start=1):

            print(
                f"\n========== LINK {index}/{len(urls)} =========="
            )

            downloaded = temp_path / f"download_{index}.bin"

            try:

                filename = download_file(
                    url,
                    downloaded
                )

                # ZIP Detection

                if process_zip(
                    downloaded,
                    used_names,
                    temp_path
                ):

                    continue

                # Direct Video Detection + Conversion

                if convert_video(
                    downloaded,
                    filename,
                    used_names
                ):

                    continue

                print(
                    f"[SKIP] Unsupported file: {filename}"
                )

                failed_links += 1

            except Exception as error:

                print(
                    f"[ERROR] Link {index}: {error}"
                )

                failed_links += 1

    output_files = list(
        OUTPUT_DIR.glob("*.mp4")
    )

    print("\n========== FINAL REPORT ==========")

    print(f"Total URLs: {len(urls)}")

    print(f"MP4 Created: {len(output_files)}")

    print(f"Failed/Skipped: {failed_links}")

    print("==================================")

    if not output_files:

        print("[ERROR] No MP4 files created")

        sys.exit(1)

    print("\n[SUCCESS] Processing Completed!")

    print(f"Output: {OUTPUT_DIR}")


if __name__ == "__main__":

    main()
