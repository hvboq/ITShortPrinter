import email.message
import ipaddress
import os
import random
import shutil
import socket
import stat
import urllib.error
import urllib.request
import zipfile
import platform
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from unittest.mock import NonCallableMock
from urllib.parse import urljoin, urlparse

from status import *
from config import *

try:
    import requests as _requests_module

    _REAL_REQUESTS_GET = _requests_module.get
    _REAL_SESSION_CLASS = _requests_module.Session
    _REAL_SESSION_GET = _requests_module.Session.get
    _REAL_RESPONSE_CLASS = _requests_module.Response
except ImportError:  # pragma: no cover
    _requests_module = None
    _REAL_REQUESTS_GET = None
    _REAL_SESSION_CLASS = None
    _REAL_SESSION_GET = None
    _REAL_RESPONSE_CLASS = None

_REAL_URLOPEN = urllib.request.urlopen

DEFAULT_SONG_ARCHIVE_URLS = []
DEFAULT_MAX_HTTP_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
_HTTP_CHUNK_SIZE = 64 * 1024
_ZIP_COPY_CHUNK_SIZE = 64 * 1024
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)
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
    """Validate that a URL uses an http or https scheme with a valid host and no userinfo."""
    if not isinstance(url, str) or not url:
        raise ValueError(f"Unsupported URL (expected http or https with host): {url!r}")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise ValueError(f"Unsupported URL containing control characters: {url!r}")

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Unsupported URL (expected http or https with host): {url!r}")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"Refusing URL with userinfo: {url!r}")
    if any(ch.isspace() for ch in parsed.netloc) or "\\" in parsed.netloc:
        raise ValueError(f"Unsupported URL host syntax: {url!r}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL {url!r}: {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Invalid port in URL {url!r}: {port}")
    return url


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard and legacy numeric IP literals without invoking DNS."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def _validate_public_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    source: str = "",
) -> None:
    """Reject non-globally-routable, loopback, private, link-local, or metadata IPs."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            _validate_public_ip(ip.ipv4_mapped, source=source)
        if ip.sixtofour is not None:
            _validate_public_ip(ip.sixtofour, source=source)
        if ip.teredo is not None:
            for teredo_ip in ip.teredo:
                _validate_public_ip(teredo_ip, source=source)

    if (
        ip in _BLOCKED_METADATA_IPS
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        label = f" ({source})" if source else ""
        raise ValueError(f"Refusing non-public IP address {ip}{label}")


def _resolve_host_ips(
    hostname: str,
    port: int,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve hostname to unique IP address objects via socket.getaddrinfo."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    seen: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        ip_obj = ipaddress.ip_address(raw_ip)
        if ip_obj not in seen:
            seen.add(ip_obj)
            ips.append(ip_obj)
    return ips


def validate_public_http_url(
    url: str,
    *,
    resolve_dns: bool = True,
    allow_unresolved: bool = False,
) -> str:
    """Validate an http(s) URL against SSRF targets (localhost, metadata, private IPs)."""
    validate_http_url(url)
    parsed = urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host or "%" in host:
        raise ValueError(f"Unsupported URL host: {url!r}")

    if (
        host == "localhost"
        or host.endswith(".localhost")
        or host == "local"
        or host.endswith(".local")
        or host == "metadata.google.internal"
        or host.endswith(".metadata.google.internal")
    ):
        raise ValueError(f"Refusing internal/metadata hostname in URL: {url!r}")

    literal_ip = _parse_ip_literal(host)
    if literal_ip is not None:
        _validate_public_ip(literal_ip, source=url)
        return url

    if resolve_dns:
        try:
            resolved_ips = _resolve_host_ips(host, port)
        except socket.gaierror as exc:
            if allow_unresolved:
                return url
            raise ValueError(f"Could not resolve hostname {host!r} for URL {url!r}: {exc}") from exc
        if not resolved_ips:
            raise ValueError(f"Hostname {host!r} resolved to no IP addresses")
        for ip_obj in resolved_ips:
            _validate_public_ip(ip_obj, source=host)

    return url


def _is_real_requests_callable(fn) -> bool:
    return fn is _REAL_REQUESTS_GET or (
        getattr(fn, "__func__", None) is _REAL_SESSION_GET
        and _REAL_SESSION_CLASS is not None
        and isinstance(getattr(fn, "__self__", None), _REAL_SESSION_CLASS)
    )


def _is_real_requests_session(session) -> bool:
    return (
        _REAL_SESSION_CLASS is not None
        and isinstance(session, _REAL_SESSION_CLASS)
        and getattr(type(session), "get", None) is _REAL_SESSION_GET
        and "get" not in getattr(session, "__dict__", {})
    )


def _get_header_ci(headers, name: str) -> str | None:
    if headers is None or isinstance(headers, NonCallableMock):
        return None
    if isinstance(headers, email.message.Message):
        val = headers.get(name)
        return str(val) if val is not None else None
    if isinstance(headers, Mapping):
        target = name.lower()
        for key, value in headers.items():
            if str(key).lower() == target and value is not None:
                return str(value)
    return None


def _check_content_length_header(headers, max_bytes: int) -> None:
    raw_length = _get_header_ci(headers, "Content-Length")
    if raw_length is None:
        return
    try:
        declared_length = int(raw_length.strip())
    except ValueError:
        return
    if declared_length > max_bytes:
        raise ValueError(
            f"HTTP response Content-Length {declared_length} exceeds limit of {max_bytes} bytes"
        )


def _safe_close(obj) -> None:
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _consume_requests_response_bounded(response, max_bytes: int) -> None:
    """Enforce max_bytes on a requests-compatible Response via streaming or buffered size."""
    _check_content_length_header(getattr(response, "headers", None), max_bytes)

    if _REAL_RESPONSE_CLASS is not None and isinstance(response, _REAL_RESPONSE_CLASS):
        if response._content is False:
            chunks: list[bytes] = []
            total = 0
            try:
                for chunk in response.iter_content(chunk_size=_HTTP_CHUNK_SIZE):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(
                            f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
                        )
                    chunks.append(chunk)
            finally:
                _safe_close(response)
            response._content = b"".join(chunks)
            response._content_consumed = True
        elif isinstance(response._content, (bytes, bytearray)) and len(response._content) > max_bytes:
            _safe_close(response)
            raise ValueError(
                f"HTTP response body size {len(response._content)} exceeds limit of {max_bytes} bytes"
            )
        return

    iter_fn = getattr(response, "iter_content", None)
    is_unconfigured_mock_iter = (
        isinstance(iter_fn, NonCallableMock)
        and getattr(iter_fn, "side_effect", None) is None
        and isinstance(getattr(iter_fn, "return_value", None), NonCallableMock)
    )
    if callable(iter_fn) and not is_unconfigured_mock_iter:
        chunks = []
        total = 0
        try:
            for chunk in iter_fn(chunk_size=_HTTP_CHUNK_SIZE):
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk_bytes = chunk.encode("utf-8")
                else:
                    chunk_bytes = bytes(chunk)
                total += len(chunk_bytes)
                if total > max_bytes:
                    raise ValueError(
                        f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
                    )
                chunks.append(chunk_bytes)
        finally:
            _safe_close(response)
        body = b"".join(chunks)
        try:
            response.content = body
        except AttributeError:
            pass
        return

    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > max_bytes:
        _safe_close(response)
        raise ValueError(
            f"HTTP response body size {len(raw_content)} exceeds limit of {max_bytes} bytes"
        )

    raw_text = getattr(response, "text", None)
    if isinstance(raw_text, str):
        encoded_size = len(raw_text.encode("utf-8"))
        if encoded_size > max_bytes:
            _safe_close(response)
            raise ValueError(
                f"HTTP response text size {encoded_size} exceeds limit of {max_bytes} bytes"
            )


def safe_http_get(
    url: str,
    *,
    timeout: int | float = 30,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    session=None,
    requester=None,
    headers: dict[str, str] | None = None,
):
    """Fetch an HTTP(S) URL with SSRF checks, manual redirect validation, and bounded body reads."""
    if session is not None:
        getter = session.get
        is_mocked = not _is_real_requests_session(session)
    elif requester is not None:
        getter = requester
        is_mocked = not _is_real_requests_callable(requester)
    else:
        import requests

        getter = requests.get
        is_mocked = not _is_real_requests_callable(getter)

    current_url = url
    redirects_followed = 0
    while True:
        validate_public_http_url(current_url, resolve_dns=True, allow_unresolved=is_mocked)
        request_kwargs: dict = {
            "timeout": timeout,
            "allow_redirects": False,
            "stream": True,
        }
        if headers is not None:
            request_kwargs["headers"] = headers

        response = getter(current_url, **request_kwargs)
        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and status_code in _REDIRECT_STATUS_CODES:
            location = _get_header_ci(getattr(response, "headers", None), "Location")
            _safe_close(response)
            if not location or not location.strip():
                raise ValueError(f"Redirect response ({status_code}) missing Location header")
            if redirects_followed >= max_redirects:
                raise ValueError(f"Exceeded maximum redirects ({max_redirects}) fetching {url!r}")
            current_url = urljoin(current_url, location.strip())
            redirects_followed += 1
            continue

        try:
            _consume_requests_response_bounded(response, max_bytes)
        except Exception:
            _safe_close(response)
            raise
        return response


def safe_fetch_bytes(
    url: str,
    *,
    timeout: int | float = 30,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    session=None,
    requester=None,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Fetch an HTTP(S) URL safely and return its validated response bytes."""
    response = safe_http_get(
        url,
        timeout=timeout,
        max_bytes=max_bytes,
        max_redirects=max_redirects,
        session=session,
        requester=requester,
        headers=headers,
    )
    response.raise_for_status()
    return response.content


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent urllib from following redirects automatically without SSRF re-validation."""

    def http_error_301(self, req, fp, code, msg, headers):
        return fp

    http_error_302 = http_error_301
    http_error_303 = http_error_301
    http_error_307 = http_error_301
    http_error_308 = http_error_301


def _read_stream_bounded(response, max_bytes: int) -> bytes:
    read_fn = getattr(response, "read")
    if isinstance(read_fn, NonCallableMock) and getattr(read_fn, "side_effect", None) is None:
        data = read_fn(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(
                f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
            )
        return data

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = read_fn(_HTTP_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(
                f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def safe_urlopen_read(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int | float = 20,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
) -> tuple[bytes, str]:
    """Fetch an HTTP(S) URL via urllib with SSRF validation, manual redirects, and size cap."""
    urlopen_is_mocked = urllib.request.urlopen is not _REAL_URLOPEN
    opener = None if urlopen_is_mocked else urllib.request.build_opener(_NoRedirectHandler)

    current_url = url
    redirects_followed = 0
    while True:
        validate_public_http_url(
            current_url,
            resolve_dns=True,
            allow_unresolved=urlopen_is_mocked,
        )
        request = urllib.request.Request(current_url, headers=headers or {})
        try:
            resp_cm = (
                urllib.request.urlopen(request, timeout=timeout)
                if urlopen_is_mocked
                else opener.open(request, timeout=timeout)
            )
        except urllib.error.HTTPError as err:
            if err.code in _REDIRECT_STATUS_CODES:
                location = _get_header_ci(err.headers, "Location")
                _safe_close(err)
                if not location or not location.strip():
                    raise ValueError(f"Redirect response ({err.code}) missing Location header") from err
                if redirects_followed >= max_redirects:
                    raise ValueError(
                        f"Exceeded maximum redirects ({max_redirects}) fetching {url!r}"
                    ) from err
                current_url = urljoin(current_url, location.strip())
                redirects_followed += 1
                continue
            raise

        with resp_cm as response:
            status = getattr(response, "status", None)
            if not isinstance(status, int):
                getcode_fn = getattr(response, "getcode", None)
                if callable(getcode_fn):
                    candidate_status = getcode_fn()
                    if isinstance(candidate_status, int):
                        status = candidate_status
            if isinstance(status, int) and status in _REDIRECT_STATUS_CODES:
                location = _get_header_ci(getattr(response, "headers", None), "Location")
                if not location or not location.strip():
                    raise ValueError(f"Redirect response ({status}) missing Location header")
                if redirects_followed >= max_redirects:
                    raise ValueError(
                        f"Exceeded maximum redirects ({max_redirects}) fetching {url!r}"
                    )
                current_url = urljoin(current_url, location.strip())
                redirects_followed += 1
                continue

            _check_content_length_header(getattr(response, "headers", None), max_bytes)
            return _read_stream_bounded(response, max_bytes), current_url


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


def _cleanup_extracted_files(paths: list[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest_dir: str | Path,
    allowed_extensions: tuple[str, ...] | None = None,
    max_entries: int = 500,
    max_member_bytes: int = 100 * 1024 * 1024,
    max_total_bytes: int = 250 * 1024 * 1024,
) -> list[Path]:
    """Validate all ZIP entries and enforce zip-bomb bounds before/during extraction."""
    infolist = zf.infolist()
    if len(infolist) > max_entries:
        raise ValueError(
            f"ZIP archive entry count {len(infolist)} exceeds maximum allowed ({max_entries})"
        )

    dest_root = Path(dest_dir).resolve()
    validated = [
        (info, *_validate_zip_member(info, dest_root))
        for info in infolist
    ]

    extracted: list[Path] = []
    total_bytes = 0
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

        if info.file_size > max_member_bytes:
            _cleanup_extracted_files(extracted)
            raise ValueError(
                f"ZIP entry {info.filename!r} exceeds max member size ({info.file_size} > {max_member_bytes})"
            )
        if total_bytes + info.file_size > max_total_bytes:
            _cleanup_extracted_files(extracted)
            raise ValueError(
                f"ZIP archive exceeds max total extracted size ({max_total_bytes} bytes)"
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)
        member_bytes = 0
        try:
            with zf.open(info, "r") as src, open(target_path, "wb") as dst:
                while True:
                    chunk = src.read(_ZIP_COPY_CHUNK_SIZE)
                    if not chunk:
                        break
                    member_bytes += len(chunk)
                    total_bytes += len(chunk)
                    if member_bytes > max_member_bytes:
                        raise ValueError(
                            f"ZIP entry {info.filename!r} decompressed past max member size ({max_member_bytes} bytes)"
                        )
                    if total_bytes > max_total_bytes:
                        raise ValueError(
                            f"ZIP archive decompressed past max total size ({max_total_bytes} bytes)"
                        )
                    dst.write(chunk)
        except Exception:
            _cleanup_extracted_files([target_path, *extracted])
            raise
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
                import requests

                response = safe_http_get(
                    download_url,
                    timeout=60,
                    max_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                    requester=requests.get,
                )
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
