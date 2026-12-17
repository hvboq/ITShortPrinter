import os
import random
import shutil
import stat
import zipfile
import platform
from pathlib import Path, PureWindowsPath
from urllib.parse import urlparse

from status import *
from config import *

DEFAULT_SONG_ARCHIVE_URLS = []
TEMP_MEDIA_EXTENSIONS = {
    ".aac",
    ".flac",
    ".jpeg",
    ".jpg",
    ".m4a",
    ".mp3",
    ".mp4",
    ".ogg",
    ".png",
    ".srt",
    ".wav",
    ".webp",
}


def close_running_selenium_instances() -> None:
    """
    Closes any running Selenium instances.

    Returns:
        None
    """
    try:
        info(" => Closing running Selenium instances...")

        # Kill all running Firefox instances
        if platform.system() == "Windows":
            os.system("taskkill /f /im firefox.exe")
        else:
            os.system("pkill firefox")

        success(" => Closed running Selenium instances.")

    except Exception as e:
        error(f"Error occurred while closing running Selenium instances: {str(e)}")


def build_url(youtube_video_id: str) -> str:
    """
    Builds the URL to the YouTube video.

    Args:
        youtube_video_id (str): The YouTube video ID.

    Returns:
        url (str): The URL to the YouTube video.
    """
    return f"https://www.youtube.com/watch?v={youtube_video_id}"


def rem_temp_files() -> None:
    """
    Removes top-level temporary media files in the `.mp` directory.

    Operational folders such as batch manifests, upload screenshots, script
    reviews, and queued Hermes images are kept intact.

    Returns:
        None
    """
    mp_dir = os.path.join(ROOT_DIR, ".mp")
    os.makedirs(mp_dir, exist_ok=True)

    for entry in os.scandir(mp_dir):
        if not entry.is_file():
            continue
        if Path(entry.name).suffix.lower() in TEMP_MEDIA_EXTENSIONS:
            os.remove(entry.path)


def validate_http_url(url: str) -> str:
    """Validate that a URL uses an http or https scheme with a non-empty host."""
    if not isinstance(url, str):
        raise ValueError(f"Unsupported URL (expected http or https with host): {url!r}")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Unsupported URL (expected http or https with host): {url!r}")
    return url


def _validate_zip_member(info: zipfile.ZipInfo, dest_root: Path) -> tuple[Path, bool]:
    """Validate a single ZipInfo entry against path traversal and symlink escapes."""
    name = info.filename
    if not name or not name.strip() or "\x00" in name:
        raise ValueError(f"Unsafe ZIP entry name: {name!r}")

    if stat.S_ISLNK(info.external_attr >> 16):
        raise ValueError(f"Refusing symlink in ZIP archive: {name!r}")

    if os.path.isabs(name) or name.startswith(("/", "\\")):
        raise ValueError(f"Refusing absolute path in ZIP archive: {name!r}")

    normalized = name.replace("\\", "/")
    raw_parts = normalized.split("/")
    if ".." in raw_parts:
        raise ValueError(f"Refusing path traversal in ZIP archive: {name!r}")

    is_dir = info.is_dir() or normalized.endswith("/")
    parts = [part for part in raw_parts if part not in ("", ".")]
    if not parts:
        if is_dir:
            return dest_root, True
        raise ValueError(f"Unsafe ZIP entry name: {name!r}")

    # Check both host Path.drive and PureWindowsPath.drive plus ':' so drive-prefixed
    # entries (e.g. C:evil) are rejected consistently on Linux and Windows.
    if Path(name).drive or PureWindowsPath(name).drive or ":" in parts[0]:
        raise ValueError(f"Refusing drive-prefixed path in ZIP archive: {name!r}")

    target_path = (dest_root / Path(*parts)).resolve()
    if not target_path.is_relative_to(dest_root):
        raise ValueError(f"ZIP entry escapes destination directory: {name!r}")

    if not is_dir and target_path == dest_root:
        raise ValueError(f"Unsafe ZIP entry target: {name!r}")

    return target_path, is_dir


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest_dir: str | Path,
    allowed_extensions: tuple[str, ...] | None = None,
) -> list[Path]:
    """Validate all ZIP entries before extracting safely under dest_dir."""
    dest_root = Path(dest_dir).resolve()
    validated = [
        (info, *_validate_zip_member(info, dest_root))
        for info in zf.infolist()
    ]

    extracted: list[Path] = []
    for info, target_path, is_dir in validated:
        if allowed_extensions is not None:
            if is_dir:
                continue
            if not target_path.name.lower().endswith(allowed_extensions):
                warning(f"Skipping non-audio file in archive: {info.filename}")
                continue
        elif is_dir:
            if target_path != dest_root:
                target_path.mkdir(parents=True, exist_ok=True)
            continue

        target_path.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, open(target_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
        extracted.append(target_path)

    return extracted


def fetch_songs() -> None:
    """
    Downloads songs into songs/ directory to use with geneated videos.

    Returns:
        None
    """
    try:
        info(f" => Fetching songs...")

        files_dir = os.path.join(ROOT_DIR, "Songs")
        if not os.path.exists(files_dir):
            os.mkdir(files_dir)
            if get_verbose():
                info(f" => Created directory: {files_dir}")
        else:
            existing_audio_files = [
                name
                for name in os.listdir(files_dir)
                if os.path.isfile(os.path.join(files_dir, name))
                and name.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg"))
            ]
            if len(existing_audio_files) > 0:
                return

        configured_url = get_zip_url().strip()
        download_urls = [configured_url] if configured_url else []
        download_urls.extend(DEFAULT_SONG_ARCHIVE_URLS)

        archive_path = os.path.join(files_dir, "songs.zip")
        downloaded = False

        for download_url in download_urls:
            try:
                validate_http_url(download_url)
                import requests

                response = requests.get(download_url, timeout=60)
                response.raise_for_status()

                with open(archive_path, "wb") as file:
                    file.write(response.content)

                SAFE_EXTENSIONS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")
                with zipfile.ZipFile(archive_path, "r") as zf:
                    safe_extract_zip(zf, files_dir, allowed_extensions=SAFE_EXTENSIONS)

                downloaded = True
                break
            except Exception as err:
                warning(f"Failed to fetch songs from {download_url}: {err}")
            finally:
                if os.path.exists(archive_path):
                    os.remove(archive_path)

        if not downloaded:
            raise RuntimeError(
                "Could not download a valid songs archive from any configured URL"
            )

        # Remove the zip file
        if os.path.exists(archive_path):
            os.remove(archive_path)

        success(" => Downloaded Songs to ../Songs.")

    except Exception as e:
        error(f"Error occurred while fetching songs: {str(e)}")


def choose_random_song() -> str:
    """
    Chooses a random song from the songs/ directory.

    Returns:
        str: The path to the chosen song.
    """
    try:
        songs_dir = os.path.join(ROOT_DIR, "Songs")
        songs = [
            name
            for name in os.listdir(songs_dir)
            if os.path.isfile(os.path.join(songs_dir, name))
            and name.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg"))
        ]
        if len(songs) == 0:
            raise RuntimeError("No audio files found in Songs directory")
        song = random.choice(songs)
        success(f" => Chose song: {song}")
        return os.path.join(ROOT_DIR, "Songs", song)
    except Exception as e:
        error(f"Error occurred while choosing random song: {str(e)}")
        raise
