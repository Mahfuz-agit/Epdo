import re
import sys
import shutil
import zipfile
import tempfile
import urllib.request

from pathlib import Path
from urllib.parse import urlparse, unquote
from email.message import Message


OUTPUT_DIR = Path("processed_videos")


def detect_episode(filename):
    patterns = [
        r"(?<![A-Za-z0-9])S(\d{1,3})[ ._-]*E(\d{1,3})(?!\d)",
        r"\bSeason[ ._-]*(\d{1,3})\D+Episode[ ._-]*(\d{1,3})\b"
    ]

    for pattern in patterns:
        match = re.search(pattern, filename, re.IGNORECASE)

        if match:
            season = int(match.group(1))
            episode = int(match.group(2))

            return f"S{season:02d}E{episode:02d}"

    return None


def download_file(url, destination):
    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only HTTP/HTTPS URLs are supported.")

    print(f"\n[DOWNLOAD] {url}")

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        content_type = response.headers.get(
            "Content-Type", ""
        ).lower()

        disposition = response.headers.get(
            "Content-Disposition", ""
        )

        message = Message()
        message["Content-Disposition"] = disposition

        filename = message.get_filename()

        if filename:
            original_name = unquote(filename)
        else:
            original_name = Path(
                unquote(urlparse(response.geturl()).path)
            ).name

        with open(destination, "wb") as output:
            shutil.copyfileobj(
                response,
                output,
                length=1024 * 1024
            )

    print("[DOWNLOAD] Completed!")

    return original_name, content_type


def unique_filename(episode, used_names):
    filename = episode + ".mp4"
    counter = 2

    while filename.lower() in used_names:
        filename = f"{episode}_{counter}.mp4"
        counter += 1

    used_names.add(filename.lower())

    return filename


def save_video(source, original_name, used_names):
    episode = detect_episode(original_name)

    if not episode:
        print(f"[SKIP] Season/Episode not found: {original_name}")
        return False

    new_name = unique_filename(episode, used_names)
    destination = OUTPUT_DIR / new_name

    print(f"[RENAME] {original_name} -> {new_name}")

    shutil.copyfile(source, destination)

    return True


def process_zip(zip_path, used_names):
    if not zipfile.is_zipfile(zip_path):
        return False

    print("[TYPE] ZIP Archive detected")

    with zipfile.ZipFile(zip_path, "r") as archive:
        for info in archive.infolist():

            if info.is_dir():
                continue

            filename = info.filename.replace("\\", "/")
            original_name = Path(filename).name

            if not original_name.lower().endswith(".mp4"):
                continue

            episode = detect_episode(original_name)

            if not episode:
                print(f"[SKIP] {original_name}")
                continue

            new_name = unique_filename(episode, used_names)
            destination = OUTPUT_DIR / new_name

            print(f"[RENAME] {original_name} -> {new_name}")

            with archive.open(info, "r") as source:
                with open(destination, "wb") as output:
                    shutil.copyfileobj(
                        source,
                        output,
                        length=1024 * 1024
                    )

    return True


def is_mp4(path, filename, content_type):
    if filename.lower().endswith(".mp4"):
        return True

    if "video/mp4" in content_type:
        return True

    with open(path, "rb") as file:
        file.seek(4)
        return file.read(4) == b"ftyp"


def main():
    if len(sys.argv) < 2:
        print("Usage: python main.py <URL1> <URL2>")
        sys.exit(1)

    urls = []

    for argument in sys.argv[1:]:
        for line in argument.splitlines():
            line = line.strip()

            if line:
                urls.append(line)

    if not urls:
        print("[ERROR] No URLs provided.")
        sys.exit(1)

    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)

    OUTPUT_DIR.mkdir(parents=True)

    used_names = set()
    failed = 0

    with tempfile.TemporaryDirectory() as temp:
        for index, url in enumerate(urls, 1):

            print(f"\n========== LINK {index}/{len(urls)} ==========")

            try:
                downloaded = Path(temp) / f"download_{index}"

                filename, content_type = download_file(
                    url,
                    downloaded
                )

                if process_zip(downloaded, used_names):
                    print("[SUCCESS] ZIP processed")
                    continue

                if is_mp4(downloaded, filename, content_type):

                    print("[TYPE] MP4 Video detected")

                    if not save_video(
                        downloaded,
                        filename,
                        used_names
                    ):
                        failed += 1

                    continue

                print("[SKIP] Unsupported file type")
                failed += 1

            except Exception as error:
                print(f"[ERROR] {error}")
                failed += 1

    processed = len(list(OUTPUT_DIR.glob("*.mp4")))

    print("\n========== FINAL REPORT ==========")
    print(f"Total URLs: {len(urls)}")
    print(f"MP4 Videos: {processed}")
    print(f"Failed/Skipped Links: {failed}")
    print("==================================")

    if processed == 0:
        print("[ERROR] No valid MP4 videos found.")
        sys.exit(1)

    print("\n[SUCCESS] Processing completed!")
    print(f"Output: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
