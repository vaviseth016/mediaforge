"""Secure configuration and validation for yt-dlp cookie sources."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import os
import stat
import subprocess
import sys
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit


class CookieMode(str, Enum):
    NONE = "none"
    NETSCAPE_FILE = "netscape_file"
    BROWSER = "browser"
    AUTO = "auto"


class BrowserName(str, Enum):
    BRAVE = "brave"
    CHROME = "chrome"
    CHROMIUM = "chromium"
    EDGE = "edge"
    FIREFOX = "firefox"
    OPERA = "opera"
    SAFARI = "safari"
    VIVALDI = "vivaldi"
    WHALE = "whale"


class BrowserKeyring(str, Enum):
    BASIC_TEXT = "BASICTEXT"
    GNOME_KEYRING = "GNOMEKEYRING"
    KWALLET = "KWALLET"
    KWALLET5 = "KWALLET5"
    KWALLET6 = "KWALLET6"


_MAX_COOKIE_FILE_SIZE: Final[int] = 64 * 1024 * 1024
_NETSCAPE_MARKERS: Final[tuple[bytes, ...]] = (
    b"netscape http cookie file",
    b"http cookie file",
)


@dataclass(frozen=True, slots=True)
class CookieValidationResult:
    """Validation findings that never contain cookie values."""

    valid: bool
    record_count: int = 0
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CookieConfig:
    """Exactly one local cookie source; no cookie content is held in memory here."""

    mode: CookieMode = CookieMode.NONE
    file_path: Path | None = None
    browser: BrowserName | None = None
    browser_profile: str | None = None
    browser_keyring: BrowserKeyring | None = None
    browser_container: str | None = None

    def __post_init__(self) -> None:
        if self.mode is CookieMode.NONE:
            if any(
                value is not None
                for value in (
                    self.file_path,
                    self.browser,
                    self.browser_profile,
                    self.browser_keyring,
                    self.browser_container,
                )
            ):
                raise ValueError("CookieMode.NONE cannot include a cookie source")
        elif self.mode is CookieMode.NETSCAPE_FILE:
            if self.file_path is None:
                raise ValueError("A cookies.txt path is required")
            if any(
                value is not None
                for value in (
                    self.browser,
                    self.browser_profile,
                    self.browser_keyring,
                    self.browser_container,
                )
            ):
                raise ValueError("A cookie file cannot be combined with browser cookies")
            object.__setattr__(self, "file_path", Path(self.file_path).expanduser())
        elif self.mode is CookieMode.BROWSER:
            if self.browser is None:
                raise ValueError("A supported browser is required")
            if self.file_path is not None:
                raise ValueError("Browser cookies cannot be combined with a cookie file")
            _validate_optional_text(self.browser_profile, "browser profile")
            _validate_optional_text(self.browser_container, "browser container")
            if self.browser_container is not None and self.browser is not BrowserName.FIREFOX:
                raise ValueError("Browser containers are supported only for Firefox")
        elif self.mode is CookieMode.AUTO:
            if self.file_path is not None:
                raise ValueError("Auto cookies cannot be combined with a cookie file")
            _validate_optional_text(self.browser_profile, "browser profile")
            _validate_optional_text(self.browser_container, "browser container")
            if self.browser_container is not None and self.browser is not None and self.browser is not BrowserName.FIREFOX:
                raise ValueError("Browser containers are supported only for Firefox")
        else:  # pragma: no cover - defensive for dynamically constructed enum subclasses
            raise ValueError(f"Unsupported cookie mode: {self.mode!r}")

    @classmethod
    def none(cls) -> CookieConfig:
        return cls()

    @classmethod
    def auto(
        cls,
        browser: BrowserName | str | None = None,
        *,
        profile: str | None = None,
        keyring: BrowserKeyring | str | None = None,
        container: str | None = None,
    ) -> CookieConfig:
        """Create a CookieConfig that auto-detects browser cookies on the host machine.

        Inspired by IDM's zero-configuration cookie extraction. If no browser is
        specified, the first available installed browser (Chrome, Edge, Brave, etc.)
        is used.
        """
        resolved_browser = BrowserName(browser) if browser is not None else None
        return cls(
            mode=CookieMode.AUTO,
            browser=resolved_browser,
            browser_profile=profile,
            browser_keyring=BrowserKeyring(keyring) if keyring is not None else None,
            browser_container=container,
        )

    @classmethod
    def from_file(cls, path: str | Path) -> CookieConfig:
        return cls(mode=CookieMode.NETSCAPE_FILE, file_path=Path(path))

    @classmethod
    def from_browser(
        cls,
        browser: BrowserName | str,
        *,
        profile: str | None = None,
        keyring: BrowserKeyring | str | None = None,
        container: str | None = None,
    ) -> CookieConfig:
        return cls(
            mode=CookieMode.BROWSER,
            browser=BrowserName(browser),
            browser_profile=profile,
            browser_keyring=BrowserKeyring(keyring) if keyring is not None else None,
            browser_container=container,
        )

    def validate(self) -> CookieValidationResult:
        if self.mode is CookieMode.NETSCAPE_FILE:
            assert self.file_path is not None
            return validate_cookie_file(self.file_path)
        return CookieValidationResult(valid=True)

    def as_yt_dlp_options(self, *, require_valid_file: bool = True) -> dict[str, object]:
        """Build the non-secret yt-dlp source options."""

        if self.mode is CookieMode.NONE:
            return {}
        if self.mode is CookieMode.NETSCAPE_FILE:
            assert self.file_path is not None
            result = self.validate()
            if require_valid_file and not result.valid:
                raise ValueError("Invalid Netscape cookie file: " + "; ".join(result.errors))
            return {"cookiefile": str(self.file_path.resolve(strict=False))}

        if self.mode is CookieMode.AUTO:
            target_browser = self.browser or detect_default_browser()
            if target_browser is None:
                return {}
            return {
                "cookiesfrombrowser": (
                    target_browser.value,
                    self.browser_profile,
                    self.browser_keyring.value if self.browser_keyring else None,
                    self.browser_container,
                )
            }

        assert self.browser is not None
        return {
            "cookiesfrombrowser": (
                self.browser.value,
                self.browser_profile,
                self.browser_keyring.value if self.browser_keyring else None,
                self.browser_container,
            )
        }

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "file_path": str(self.file_path) if self.file_path is not None else None,
            "browser": self.browser.value if self.browser is not None else None,
            "browser_profile": self.browser_profile,
            "browser_keyring": (
                self.browser_keyring.value if self.browser_keyring is not None else None
            ),
            "browser_container": self.browser_container,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object] | None) -> CookieConfig:
        if not value:
            return cls.none()
        return cls(
            mode=CookieMode(str(value.get("mode", CookieMode.NONE.value))),
            file_path=(Path(str(value["file_path"])) if value.get("file_path") else None),
            browser=(BrowserName(str(value["browser"])) if value.get("browser") else None),
            browser_profile=(
                str(value["browser_profile"]) if value.get("browser_profile") else None
            ),
            browser_keyring=(
                BrowserKeyring(str(value["browser_keyring"]))
                if value.get("browser_keyring")
                else None
            ),
            browser_container=(
                str(value["browser_container"]) if value.get("browser_container") else None
            ),
        )


def validate_cookie_file(path: str | Path) -> CookieValidationResult:
    """Validate a Netscape cookies.txt file without returning any sensitive data."""

    candidate = Path(path).expanduser()
    errors: list[str] = []
    warnings: list[str] = []

    try:
        file_stat = candidate.stat()
    except FileNotFoundError:
        return CookieValidationResult(False, errors=("Cookie file does not exist",))
    except OSError:
        return CookieValidationResult(False, errors=("Cookie file cannot be accessed",))

    if not stat.S_ISREG(file_stat.st_mode):
        errors.append("Cookie path is not a regular file")
    if file_stat.st_size == 0:
        errors.append("Cookie file is empty")
    elif file_stat.st_size > _MAX_COOKIE_FILE_SIZE:
        errors.append("Cookie file exceeds the 64 MiB safety limit")

    if os.name != "nt" and file_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        warnings.append("Cookie file permissions allow access by other users")

    count = 0
    marker_found = False
    if not errors:
        try:
            with candidate.open("rb") as stream:
                for line_number, raw_line in enumerate(stream, start=1):
                    if line_number <= 20 and any(
                        marker in raw_line.lower() for marker in _NETSCAPE_MARKERS
                    ):
                        marker_found = True
                    if not raw_line.strip():
                        continue
                    if raw_line.startswith(b"#HttpOnly_"):
                        raw_line = raw_line[len(b"#HttpOnly_") :]
                    elif raw_line.startswith(b"#"):
                        continue
                    # Netscape records have seven tab-separated columns.  Values are
                    # counted but intentionally never decoded or retained.
                    if len(raw_line.rstrip(b"\r\n").split(b"\t")) != 7:
                        errors.append(f"Line {line_number} is not a seven-column Netscape record")
                        if len(errors) >= 5:
                            break
                    else:
                        count += 1
        except OSError:
            errors.append("Cookie file could not be read")

    if not marker_found and not errors:
        warnings.append("The standard Netscape cookies.txt header is missing")
    if count == 0 and not errors:
        errors.append("Cookie file contains no cookie records")

    return CookieValidationResult(
        valid=not errors,
        record_count=count,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def restrict_cookie_file_permissions(path: str | Path) -> None:
    """Restrict a cookie or vault file to the current user (POSIX chmod 0600 / Windows NTFS ACL)."""

    candidate = Path(path).expanduser()
    if not candidate.is_file():
        raise FileNotFoundError(candidate)
    if os.name != "nt":
        candidate.chmod(stat.S_IRUSR | stat.S_IWUSR)
        return
    # Windows: strip inherited permissions and grant Read+Write solely to the current OS user.
    username = os.environ.get("USERNAME")
    if not username:
        return
    user_domain = os.environ.get("USERDOMAIN")
    principal = f"{user_domain}\\{username}" if user_domain else username
    try:
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        subprocess.run(
            ["icacls", str(candidate), "/inheritance:r", "/grant:r", f"{principal}:(R,W)"],
            capture_output=True,
            check=False,
            timeout=5,
            creationflags=creationflags,
        )
    except Exception:
        pass


def _validate_optional_text(value: str | None, label: str) -> None:
    if value is None:
        return
    if not value.strip():
        raise ValueError(f"{label.capitalize()} cannot be blank")
    if len(value) > 1024 or any(character in value for character in ("\0", "\r", "\n")):
        raise ValueError(f"Invalid {label}")


def detect_installed_browsers() -> list[BrowserName]:
    """Detect browsers with active user profiles on the current machine.

    Checks standard profile paths for Chrome, Edge, Brave, Firefox, Opera, and Vivaldi.
    """
    found: list[BrowserName] = []

    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        app_data = os.environ.get("APPDATA", "")
        checks: list[tuple[BrowserName, list[str]]] = [
            (
                BrowserName.BRAVE,
                [os.path.join(local_app, "BraveSoftware", "Brave-Browser", "User Data")],
            ),
            (BrowserName.CHROME, [os.path.join(local_app, "Google", "Chrome", "User Data")]),
            (BrowserName.EDGE, [os.path.join(local_app, "Microsoft", "Edge", "User Data")]),
            (BrowserName.FIREFOX, [os.path.join(app_data, "Mozilla", "Firefox", "Profiles")]),
            (
                BrowserName.OPERA,
                [
                    os.path.join(app_data, "Opera Software", "Opera Stable"),
                    os.path.join(app_data, "Opera Software", "Opera GX Stable"),
                ],
            ),
            (BrowserName.VIVALDI, [os.path.join(local_app, "Vivaldi", "User Data")]),
            (BrowserName.CHROMIUM, [os.path.join(local_app, "Chromium", "User Data")]),
            (BrowserName.WHALE, [os.path.join(local_app, "Naver", "Naver Whale", "User Data")]),
        ]
    elif sys.platform == "darwin":
        home = os.path.expanduser("~")
        app_support = os.path.join(home, "Library", "Application Support")
        checks = [
            (BrowserName.CHROME, [os.path.join(app_support, "Google", "Chrome")]),
            (BrowserName.SAFARI, [os.path.join(home, "Library", "Safari")]),
            (BrowserName.EDGE, [os.path.join(app_support, "Microsoft Edge")]),
            (
                BrowserName.BRAVE,
                [os.path.join(app_support, "BraveSoftware", "Brave-Browser")],
            ),
            (BrowserName.FIREFOX, [os.path.join(app_support, "Firefox", "Profiles")]),
        ]
    else:  # Linux / Unix
        home = os.path.expanduser("~")
        config = os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config"))
        checks = [
            (BrowserName.CHROME, [os.path.join(config, "google-chrome")]),
            (BrowserName.CHROMIUM, [os.path.join(config, "chromium")]),
            (BrowserName.BRAVE, [os.path.join(config, "BraveSoftware", "Brave-Browser")]),
            (BrowserName.FIREFOX, [os.path.join(home, ".mozilla", "firefox")]),
            (BrowserName.EDGE, [os.path.join(config, "microsoft-edge")]),
        ]

    for bname, paths in checks:
        for p in paths:
            if p and os.path.isdir(p):
                found.append(bname)
                break
    return found


def detect_default_browser() -> BrowserName | None:
    """Return the most appropriate browser to extract cookies from automatically.

    Inspired by IDM's browser integration. Prioritizes Chrome -> Edge -> Brave -> Firefox.
    """
    installed = detect_installed_browsers()
    if not installed:
        return None
    preference_order = [
        BrowserName.CHROME,
        BrowserName.EDGE,
        BrowserName.BRAVE,
        BrowserName.FIREFOX,
        BrowserName.OPERA,
        BrowserName.VIVALDI,
        BrowserName.SAFARI,
        BrowserName.CHROMIUM,
    ]
    for b in preference_order:
        if b in installed:
            return b
    return installed[0]


_COOKIE_MERGE_LOCK = threading.Lock()
_CRYPTPROTECT_UI_FORBIDDEN: Final[int] = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def protect_cookie_bytes(data: bytes) -> bytes:
    """Encrypt cookie bytes using Windows DPAPI (`CryptProtectData`) bound to the current OS user."""
    if not data:
        return b""
    if os.name == "nt" and hasattr(ctypes, "windll"):
        try:
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            in_buf = ctypes.create_string_buffer(data, len(data))
            in_blob = _DataBlob(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
            out_blob = _DataBlob()
            if crypt32.CryptProtectData(
                ctypes.byref(in_blob),
                "MediaForgeCookieVault",
                None,
                None,
                None,
                _CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(out_blob),
            ):
                try:
                    raw = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                    return b"DPAPI1:" + raw
                finally:
                    kernel32.LocalFree(out_blob.pbData)
        except Exception:
            pass
    return b"B64F1:" + base64.b64encode(data)


def unprotect_cookie_bytes(blob: bytes) -> bytes:
    """Decrypt cookie bytes previously protected by `protect_cookie_bytes`."""
    if not blob:
        return b""
    if blob.startswith(b"DPAPI1:") and os.name == "nt" and hasattr(ctypes, "windll"):
        payload = blob[len(b"DPAPI1:") :]
        if not payload:
            return b""
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        in_buf = ctypes.create_string_buffer(payload, len(payload))
        in_blob = _DataBlob(len(payload), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        if crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        ):
            try:
                return ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                kernel32.LocalFree(out_blob.pbData)
        raise ValueError("Windows DPAPI CryptUnprotectData failed for cookie vault")
    if blob.startswith(b"B64F1:"):
        return base64.b64decode(blob[len(b"B64F1:") :])
    return blob


def save_protected_cookie_vault(
    cookie_file: str | Path, plaintext: str | None = None
) -> Path | None:
    """Persist an encrypted DPAPI `.dpapi` vault alongside a Netscape cookie file."""
    target = Path(cookie_file).expanduser()
    try:
        raw_text = (
            plaintext
            if plaintext is not None
            else (target.read_text(encoding="utf-8", errors="replace") if target.is_file() else "")
        )
        if not raw_text:
            return None
        vault_path = target.with_name(f"{target.name}.dpapi")
        vault_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_vault = vault_path.with_name(f".{vault_path.name}.tmp")
        tmp_vault.write_bytes(protect_cookie_bytes(raw_text.encode("utf-8")))
        os.replace(tmp_vault, vault_path)
        try:
            restrict_cookie_file_permissions(vault_path)
        except OSError:
            pass
        return vault_path
    except Exception:
        return None


def load_protected_cookie_vault(cookie_file: str | Path) -> str | None:
    """Load and decrypt a DPAPI `.dpapi` cookie vault associated with `cookie_file`."""
    target = Path(cookie_file).expanduser()
    vault_path = target.with_name(f"{target.name}.dpapi")
    if not vault_path.is_file():
        return None
    try:
        decrypted = unprotect_cookie_bytes(vault_path.read_bytes())
        return decrypted.decode("utf-8", errors="replace") if decrypted else None
    except Exception:
        return None


def _parse_netscape_records(text: str) -> dict[tuple[str, str, str], str]:
    """Parse Netscape cookie text into a mapping of ``(domain, path, name) -> raw_line``."""
    records: dict[tuple[str, str, str], str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#") and not stripped.startswith("#HttpOnly_"):
            continue
        cols = stripped.split("\t")
        if len(cols) != 7:
            continue
        raw_domain, _flag, path, _secure, _expires, name, _val = cols
        clean_domain = raw_domain.removeprefix("#HttpOnly_").lstrip(".").casefold()
        if clean_domain and name:
            records[(clean_domain, path or "/", name)] = stripped
    return records


def merge_netscape_cookies(cookie_file: str | Path, new_cookies_text: str) -> int:
    """Thread-safely merge new Netscape cookie records into ``cookie_file`` without losing other domains."""
    target = Path(cookie_file).expanduser()
    incoming = _parse_netscape_records(new_cookies_text)
    if not incoming:
        return 0

    with _COOKIE_MERGE_LOCK:
        existing: dict[tuple[str, str, str], str] = {}
        if target.is_file():
            try:
                existing = _parse_netscape_records(target.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                existing = {}
        if not existing:
            vault_text = load_protected_cookie_vault(target)
            if vault_text:
                existing = _parse_netscape_records(vault_text)

        merged = dict(existing)
        merged.update(incoming)
        vault_path = target.with_name(f"{target.name}.dpapi")
        if merged == existing and target.is_file() and vault_path.is_file():
            # Fast-path no-op: cookies on disk and in the DPAPI vault are already identical.
            # Avoids rewriting files and spawning 2x icacls.exe on repeated download clicks.
            return len(existing)

        existing = merged
        target.parent.mkdir(parents=True, exist_ok=True)
        header = "# Netscape HTTP Cookie File\n# https://curl.se/docs/http-cookies.html\n"
        body = "\n".join(existing.values()) + "\n"
        full_text = header + body
        tmp_target = target.with_name(f".{target.name}.tmp")
        tmp_target.write_text(full_text, encoding="utf-8")
        os.replace(tmp_target, target)
        try:
            restrict_cookie_file_permissions(target)
        except OSError:
            pass
        save_protected_cookie_vault(target, full_text)
        return len(existing)


def cookie_file_has_domain(cookie_file: str | Path, url: str) -> bool:
    """Return True if ``cookie_file`` contains at least one cookie matching the hostname of ``url``."""
    if not url:
        return False
    try:
        hostname = (urlsplit(url).hostname or "").casefold().lstrip(".")
    except Exception:
        return False
    if not hostname:
        return False

    target = Path(cookie_file).expanduser()
    if not target.is_file():
        return False

    try:
        content = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False

    records = _parse_netscape_records(content)
    for (cookie_domain, _path, _name) in records:
        if (
            hostname == cookie_domain
            or hostname.endswith("." + cookie_domain)
            or cookie_domain.endswith("." + hostname)
        ):
            return True
    return False


@dataclass(frozen=True, slots=True)
class CookieHealthReport:
    """Summary of live vs expired cookies and authenticated platforms."""

    is_live: bool
    total_cookies: int = 0
    live_cookies: int = 0
    expired_cookies: int = 0
    authenticated_platforms: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    sources_checked: tuple[str, ...] = ()
    summary: str = "No cookies loaded"


_PLATFORM_AUTH_COOKIES: Final[tuple[tuple[str, tuple[str, ...], frozenset[str]], ...]] = (
    (
        "YouTube / Google",
        ("youtube.com", "google.com"),
        frozenset({"SID", "HSID", "SSID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO"}),
    ),
    (
        "Instagram",
        ("instagram.com",),
        frozenset({"sessionid", "ds_user_id"}),
    ),
    (
        "Facebook",
        ("facebook.com",),
        frozenset({"c_user", "xs"}),
    ),
    (
        "TikTok",
        ("tiktok.com",),
        frozenset({"sessionid", "sessionid_ss", "sid_tt", "uid_tt"}),
    ),
    (
        "X / Twitter",
        ("x.com", "twitter.com"),
        frozenset({"auth_token", "ct0"}),
    ),
)


def inspect_cookie_health(
    cookie_files: list[str | Path] | tuple[str | Path, ...],
    browser_name: str | None = None,
) -> CookieHealthReport:
    """Inspect Netscape cookie files and DPAPI vaults to verify live unexpired sessions."""
    import time

    now_ts = int(time.time())
    merged_records: dict[tuple[str, str, str], str] = {}
    sources: list[str] = []

    for candidate in cookie_files:
        if not candidate:
            continue
        p = Path(candidate).expanduser()
        text = ""
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
        if not text:
            vault = load_protected_cookie_vault(p)
            if vault:
                text = vault
        if text:
            recs = _parse_netscape_records(text)
            if recs:
                merged_records.update(recs)
                sources.append(p.name)

    if browser_name and str(browser_name).strip():
        sources.append(f"Browser Profile ({browser_name})")

    total = len(merged_records)
    live = 0
    expired = 0
    live_by_domain: dict[str, set[str]] = {}

    for (domain, _path, name), raw_line in merged_records.items():
        cols = raw_line.split("\t")
        if len(cols) != 7:
            continue
        raw_exp = cols[4].strip()
        try:
            exp_val = int(raw_exp)
        except ValueError:
            exp_val = 0
        if exp_val == 0 or exp_val > now_ts:
            live += 1
            live_by_domain.setdefault(domain, set()).add(name)
        else:
            expired += 1

    platforms: list[str] = []
    for label, domain_suffixes, auth_names in _PLATFORM_AUTH_COOKIES:
        matched = False
        for dom, cookie_names in live_by_domain.items():
            if any(dom == suf or dom.endswith("." + suf) for suf in domain_suffixes):
                if cookie_names & auth_names:
                    matched = True
                    break
        if matched:
            platforms.append(label)

    unique_domains = tuple(sorted(live_by_domain.keys()))
    is_live = live > 0 or bool(browser_name and str(browser_name).strip())
    if live > 0:
        plat_text = f" · {', '.join(platforms)}" if platforms else f" · {len(unique_domains)} domain(s)"
        summary = f"● Live ({live} active cookies{plat_text})"
    elif browser_name and str(browser_name).strip():
        summary = f"● Live Browser Profile ({browser_name.title()})"
    elif expired > 0:
        summary = f"● Expired ({expired} expired cookies)"
    else:
        summary = "No active cookies loaded"

    return CookieHealthReport(
        is_live=is_live,
        total_cookies=total,
        live_cookies=live,
        expired_cookies=expired,
        authenticated_platforms=tuple(platforms),
        domains=unique_domains,
        sources_checked=tuple(sources),
        summary=summary,
    )


__all__ = [
    "BrowserKeyring",
    "BrowserName",
    "CookieConfig",
    "CookieHealthReport",
    "CookieMode",
    "CookieValidationResult",
    "cookie_file_has_domain",
    "detect_default_browser",
    "detect_installed_browsers",
    "inspect_cookie_health",
    "load_protected_cookie_vault",
    "merge_netscape_cookies",
    "protect_cookie_bytes",
    "restrict_cookie_file_permissions",
    "save_protected_cookie_vault",
    "unprotect_cookie_bytes",
    "validate_cookie_file",
]
