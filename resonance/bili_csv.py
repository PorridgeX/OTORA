"""Import 拾音 online lists locally. Opening videos is a separate user action."""

import csv
import io
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit

from .bili_links import _URL, _page
from .bili_source import LinkError, parse_link

_MAX_BYTES = 8 * 1024 * 1024
_MAX_FILES = 50
_MAX_ROWS = 10_000
_COLUMNS = {
    "曲名": ("曲名", "歌名", "标题"),
    "投稿人": ("投稿人", "歌手", "up主"),
    "投稿链接": ("投稿链接", "b站链接", "视频链接", "链接", "bv号", "url"),
}


class _CatalogError(ValueError):
    """Only these errors are safe to pass to the user verbatim."""


def _local(path: Path) -> Path:
    # Check each junction before following it. A local directory can lead to a share.
    for _ in range(16):
        if str(path).replace("/", "\\").startswith("\\\\"):
            break
        path = path.absolute()
        if os.name == "nt":
            import ctypes

            if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:
                break
        for part in (*reversed(path.parents), path):
            info = part.lstat()
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_OFFLINE:
                raise _CatalogError("请先将 CSV 保存到本机。")
            if stat.S_ISLNK(info.st_mode) or (
                os.name == "nt"
                and getattr(info, "st_reparse_tag", 0)
                == stat.IO_REPARSE_TAG_MOUNT_POINT
            ):
                target = os.readlink(part)
                if re.match(r"^\\\\\?\\[A-Za-z]:\\", target):
                    target = target[4:]
                path = part.parent / target / path.relative_to(part)
                break
        else:
            if stat.S_ISREG(info.st_mode) and path.suffix.casefold() == ".csv":
                return path
            break
    raise _CatalogError("请选择本机的 CSV 文件。")


def _read(path: Path) -> str:
    if path.suffix.casefold() != ".csv":
        raise _CatalogError("请选择 CSV 文件。")
    with _local(path).open("rb") as f:
        raw = f.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise _CatalogError("单份 CSV 不能超过 8 MB。")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


class _ShortLink(LinkError):
    """parse_link has validated this HTTPS short address. Defer actual resolution."""


def _defer(url):
    raise _ShortLink(url)


def _link(text):
    try:
        return parse_link(text, resolve_short=_defer).url
    except _ShortLink as short:
        # The validated address has no tracking query. Keep only an explicit p,
        # including p=1, which may override the short link's destination.
        token = _URL.search(text)[0].rstrip(".,;!)]}>\"'")
        page = _page(urlsplit(token).query)
        return str(short).rstrip("/") + (f"?p={page}" if page is not None else "")


def _rows(text):
    source = io.StringIO(text, newline="")
    for _ in range(_MAX_ROWS + 1):
        first = source.readline()
        if not first or first.strip():
            break
    if not first.strip():
        raise _CatalogError("CSV 为空。")
    if re.fullmatch(r"sep=[,;\t]", first.rstrip("\r\n"), re.IGNORECASE):
        delimiter = first[4]
    else:
        delimiter = max(",\t;", key=first.count)
        source.seek(source.tell() - len(first))

    def lines():
        for line in source:
            if len(line) > 65536:
                raise csv.Error("line too long")
            yield line

    reader = csv.reader(
        lines(), delimiter=delimiter, strict=True, skipinitialspace=True
    )
    header = [s.strip().casefold() for s in next(reader, [])]
    indexes = []
    for label, aliases in _COLUMNS.items():
        name = next((a for a in aliases if a in header), None)
        if not name:
            raise _CatalogError(
                f"缺少「{label}」列。请使用「曲名、投稿人、投稿链接」表头。"
            )
        if header.count(name) > 1:
            raise _CatalogError(f"「{label}」表头重复。")
        indexes.append(header.index(name))
    for row in reader:
        if not row or len(row) > len(header):
            yield None
            continue
        title, artist, value = (row[i].strip() if i < len(row) else "" for i in indexes)
        if (
            not title
            or not artist
            or max(len(title), len(artist)) > 512
            or "\x00" in title + artist
        ):
            yield None
            continue
        try:
            link = _link(value)
            error = ""
        except LinkError:
            link = ""
            error = "投稿链接无效，请检查网址或 BV 号。" if value else "缺少投稿链接。"
        yield {"title": title, "artist": artist, "link": link, "error": error}


def read_catalog(paths: list[str]) -> list[dict]:
    """Preserve CSV order and separate artists/parts, discarding exact duplicates."""
    if not paths:
        raise ValueError("请选择 CSV 文件。")
    if len(paths) > _MAX_FILES:
        raise ValueError(f"一次最多选择 {_MAX_FILES} 份 CSV。")
    result, seen = [], set()
    problem = ""
    count = 0
    for path in paths:
        try:
            for item in _rows(_read(Path(path))):
                count += 1
                if count > _MAX_ROWS:
                    break
                if not item:
                    continue
                key = (item["title"], item["artist"], item["link"])
                if key not in seen:
                    seen.add(key)
                    result.append(item)
        except UnicodeError:
            problem = "无法识别编码，请另存为 UTF-8 CSV。"
        except csv.Error:
            problem = "CSV 引号或字段格式有误。"
        except _CatalogError as exc:
            problem = str(exc)
        except (OSError, TypeError, ValueError):
            problem = "无法读取 CSV，请检查文件和权限。"
        if count > _MAX_ROWS:
            raise ValueError(f"一次最多导入 {_MAX_ROWS} 行，请拆分清单。")
    if not any(item["link"] for item in result):
        if result:
            raise ValueError("未找到有效的投稿链接，请检查 B 站视频网址或 BV 号。")
        raise ValueError(problem or "没有可导入的曲目，请填写曲名、投稿人和投稿链接。")
    return result
