"""Refresh the public Yangshipin directory and retain the CCTV.com routes."""
import os
import re
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = "https://capi.yangshipin.cn/api/oms/pc/page/PG00000004"
BASE = "https://raw.githubusercontent.com/TvWasm/cjs/main/"
GROUPS = {"yangshi": "央视频道", "weishi": "卫视频道"}
LIMIT = 1024 * 1024


def varint(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        if pos == len(data):
            break
        part = data[pos]
        pos += 1
        value |= (part & 127) << shift
        if part < 128:
            return value, pos
    raise ValueError("Invalid directory varint")


def fields(data):
    """Yield protobuf fields in wire order, including repeated channel records."""
    pos = 0
    while pos < len(data):
        tag, pos = varint(data, pos)
        key, wire = tag >> 3, tag & 7
        if not key or wire not in (0, 1, 2, 5):
            raise ValueError("Unexpected protobuf field")
        if wire == 0:
            value, pos = varint(data, pos)
            yield key, value
            continue
        if wire == 2:
            size, pos = varint(data, pos)
        else:
            size = 4 if wire == 5 else 8
        if size > len(data) - pos:
            raise ValueError("Truncated directory")
        if wire == 2:
            yield key, data[pos:pos + size]
        pos += size


def channels(data):
    if not data or len(data) > LIMIT:
        raise ValueError("Unexpected directory size")
    envelope = dict(fields(data))
    if envelope.get(1) != 200 or not isinstance(envelope.get(2), bytes):
        raise ValueError("Unsuccessful directory response")
    seen = {}
    for key, block in fields(envelope[2]):
        if key != 2:
            continue
        module = list(fields(block))
        if (2, b"tvChannel") not in module:
            continue
        for kind, item in module:
            if kind != 15:
                continue
            row = dict(fields(item))
            if row.get(1) != b"tv-channel-list":
                continue
            # The public PC directory uses field 4 for the page PID, 6 for
            # the live stream ID. Both are strings and can change independently.
            name, pid, cnlid, group = (row[i].decode().strip() for i in (2, 4, 6, 11))
            if group not in GROUPS or not name or len(name) > 96 or not name.isprintable():
                raise ValueError("Invalid channel group or name")
            if any(ch in name for ch in '"<>,#|'):
                raise ValueError("Invalid M3U channel name")
            if not all(re.fullmatch(r"[0-9]{6,16}", n) for n in (pid, cnlid)):
                raise ValueError("Invalid channel ID")
            record = (group, name, pid, cnlid)
            if pid in seen and seen[pid] != record:
                raise ValueError(f"Conflicting records for PID {pid}")
            seen[pid] = record
    return list(seen.values())


def render(rows, cctv, previous):
    counts = Counter(row[0] for row in rows)
    old_count = previous.count(BASE + "cmg.cjs?id=")
    if counts["yangshi"] < 30 or counts["weishi"] < 18 or len(rows) * 5 < old_count * 4:
        raise ValueError(f"Suspicious directory size: {dict(counts)}, previous total {old_count}")

    # Reuse the local CCTV labels and EPG IDs so both routes merge by name.
    header, _, backup = cctv.strip().partition("\n")
    backup = backup.strip()
    labels = dict(re.findall(r'tvg-id="(CCTV[0-9]+\+?)"[^\n]*?,([^\n]+)', backup))
    if header != "#EXTM3U" or not labels or BASE + "cctv.cjs?id=" not in backup:
        raise ValueError("Missing CCTV fallback playlist")
    lines = ["#EXTM3U", ""]
    for section, title in GROUPS.items():
        for group, name, pid, cnlid in rows:
            if group != section:
                continue
            key = {"CCTV16-HD": "CCTV16", "CCTV16(4K）": "CCTV16（4K）"}.get(name, name)
            epg = f' tvg-id="{key}"' if key in labels else ""
            lines.append(f'#EXTINF:-1{epg} group-title="{title}",{labels.get(key, key)}')
            lines.append(f"{BASE}cmg.cjs?id={pid}&cnlid={cnlid}")
        if section == "yangshi":
            lines.append(backup)
    return "\n".join(lines) + "\n"


def refresh(root, data):
    path = root / "cmg.m3u"
    previous = path.read_text(encoding="utf-8")
    rows = channels(data)
    content = render(rows, (root / "cctv.m3u").read_text(encoding="utf-8"), previous)
    print(f"Yangshipin: {len(rows)}. CCTV: {content.count(BASE + 'cctv.cjs?id=')}.")
    if previous == content:
        print("cmg.m3u unchanged")
        return
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
        tmp.write(content.encode("utf-8"))
    os.replace(tmp.name, path)


def main():
    for attempt in range(3):
        try:
            with urlopen(DIRECTORY, timeout=20) as response:
                data = response.read(LIMIT + 1)
            refresh(ROOT, data)
            return
        except (OSError, ValueError) as error:
            if attempt == 2:
                raise
            print(f"Update failed: {error}. Retrying.")
            time.sleep(5 * (attempt + 1))


if __name__ == "__main__":
    main()
