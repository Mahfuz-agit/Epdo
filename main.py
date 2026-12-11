import re
import sys
import shutil
import zipfile
import tempfile
import urllib.request

from pathlib import Path, PurePosixPath
from urllib.parse import urlparse


OUTPUT_DIR = Path("processed_videos")


def download_zip(url, destination):

    print("[DOWNLOAD] Starting...")

    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only HTTP and HTTPS links are supported.")

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0"
        }
    )

    with urllib.request.urlopen(request, timeout=60) as response:

        with open(destination, "wb") as file:

            shutil.copyfileobj(
                response,
                file,
                length=1024 * 1024
            )

    print("[DOWNLOAD] Completed!")


def detect_episode(filename):

    patterns = [
        r"(?<![A-Za-z0-9])S(\d{1,3})[ ._-]*E(\d{1,3})(?!\d)",
        r"\bSeason[ ._-]*(\d{1,3})\D+Episode[ ._-]*(\d{1,3})\b"
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            filename,
            re.IGNORECASE
        )

        if match:

            season = int(match.group(1))
            episode = int(match.group(2))

            return f"S{season:02d}E{episode:02d}"

    return None


def extract_videos(zip_path):

    print("[EXTRACT] Opening ZIP...")

    if not zipfile.is_zipfile(zip_path):
        raise ValueError("Downloaded file is not a valid ZIP archive.")

    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)

    OUTPUT_DIR.mkdir(parents=True)

    processed = 0
    skipped = 0
    used_names = set()

    with zipfile.ZipFile(zip_path, "r") as archive:

        for info in archive.infolist():

            if info.is_dir():
                continue

            filename = info.filename.replace("\\", "/")

            if not filename.lower().endswith(".mp4"):
                continue

            episode_name = detect_episode(filename)

            if not episode_name:

                print(f"[SKIP] Cannot detect S/E: {filename}")

                skipped += 1
                continue

            new_name = episode_name + ".mp4"

            counter = 2

            while new_name.lower() in used_names:

                new_name = f"{episode_name}_{counter}.mp4"

                counter += 1

            used_names.add(new_name.lower())

            destination = OUTPUT_DIR / new_name

            print(f"[RENAME] {filename} -> {new_name}")

            with archive.open(info, "r") as source:

                with open(destination, "wb") as target:

                    shutil.copyfileobj(
                        source,
                        target,
                        length=1024 * 1024
                    )

            processed += 1

    print("\n========== REPORT ==========")

    print(f"Processed: {processed}")
    print(f"Skipped:   {skipped}")

    print("============================")

    if processed == 0:

        raise ValueError(
            "No MP4 videos with recognizable Season/Episode numbers found."
        )

    print("\n[SUCCESS] All videos are ready!")

    print(f"Output folder: {OUTPUT_DIR}")


def main():

    if len(sys.argv) < 2:

        print("Usage: python main.py <ZIP_DOWNLOAD_URL>")

        sys.exit(1)

    url = sys.argv[1]

    try:

        with tempfile.TemporaryDirectory() as temp_dir:

            zip_path = Path(temp_dir) / "download.zip"

            download_zip(url, zip_path)

            extract_videos(zip_path)

    except Exception as error:

        print(f"\n[ERROR] {error}")

        sys.exit(1)


if __name__ == "__main__":

    main()
