"""Pure-Python reader for WPILib .wpilog files (DataLog format v1.0).

Used to run the pit checks on a robot log after the fact. DataLogManager
stores NetworkTables topics as entries named "NT:/HOT/...".

Format: "WPILOG" + u16 version + u32 extra-header length + extra header,
then records. Each record starts with a bitfield byte giving the byte
lengths of entry id (1-4), payload size (1-4) and timestamp (1-8).
Entry 0 holds control records (0 = start, 1 = finish, 2 = set metadata).
"""

from __future__ import annotations

import struct
from pathlib import Path

from hotwire.nt4 import norm

NUMERIC = {"double", "float", "int64", "boolean"}


def read_wpilog(
    path: str | Path,
    wanted_topics: list[str] | None = None,
    metadata: dict | None = None,
    string_topics: list[str] | None = None,
    raw_topics: list[str] | None = None,
    wanted_prefixes: list[str] | None = None,
):
    """Return ({topic: [(t_seconds, value)]}, {topic: type}) for numeric entries.

    string_topics: string entries to read too (values stay strings), e.g. the pit step name.
    raw_topics: entries of any type to read as raw bytes, e.g. "DS:controlWord" (struct:ControlWord).
    wanted_prefixes: numeric entries whose topic starts with one of these are read too
    (e.g. "/Energy/" for every energy meter the robot logs, without knowing their names).

    wanted_topics: NT topic names (with or without leading '/'). None = all numeric.
    metadata: if given, filled with {topic: entry metadata string} (for NT entries
    DataLogManager stores the topic properties there as JSON, e.g. {"unit": "meter"}).
    """
    data = Path(path).read_bytes()
    if data[:6] != b"WPILOG":
        raise ValueError("not a .wpilog file")
    (version,) = struct.unpack_from("<H", data, 6)
    if version >> 8 != 1:
        raise ValueError(f"unsupported wpilog version {version:#x}")
    (extra,) = struct.unpack_from("<I", data, 8)
    pos = 12 + extra
    wanted = {norm(t) for t in wanted_topics} if wanted_topics else None
    strings = {norm(t) for t in string_topics} if string_topics else set()
    raws = {norm(t) for t in raw_topics} if raw_topics else set()
    prefixes = tuple(norm(p) for p in wanted_prefixes) if wanted_prefixes else ()

    entries: dict[int, tuple[str, str]] = {}  # id -> (topic, type)
    out: dict[str, list[tuple[float, float]]] = {}
    types: dict[str, str] = {}
    n = len(data)
    while pos < n:
        bits = data[pos]
        id_len = (bits & 0x3) + 1
        size_len = ((bits >> 2) & 0x3) + 1
        ts_len = ((bits >> 4) & 0x7) + 1
        hdr = 1 + id_len + size_len + ts_len
        if pos + hdr > n:
            break
        p = pos + 1
        eid = int.from_bytes(data[p : p + id_len], "little")
        p += id_len
        size = int.from_bytes(data[p : p + size_len], "little")
        p += size_len
        ts = int.from_bytes(data[p : p + ts_len], "little")
        p += ts_len
        payload = data[p : p + size]
        pos = p + size
        if len(payload) < size:
            break  # truncated (file still being written)
        if eid == 0:
            if payload and payload[0] == 0 and len(payload) >= 9:
                (new_id,) = struct.unpack_from("<I", payload, 1)
                q = 5
                (ln,) = struct.unpack_from("<I", payload, q)
                name = payload[q + 4 : q + 4 + ln].decode("utf-8", "replace")
                q += 4 + ln
                (ln,) = struct.unpack_from("<I", payload, q)
                typ = payload[q + 4 : q + 4 + ln].decode("utf-8", "replace")
                q += 4 + ln
                topic = norm(name[3:]) if name.startswith("NT:") else norm(name)
                numeric_ok = typ in NUMERIC and (
                    wanted is None or topic in wanted or (prefixes and topic.startswith(prefixes))
                )
                if numeric_ok or (typ == "string" and topic in strings) or topic in raws:
                    if topic in raws:
                        typ = "raw:" + typ
                    entries[new_id] = (topic, typ)
                    types[topic] = typ
                    if metadata is not None and q + 4 <= len(payload):
                        (ln,) = struct.unpack_from("<I", payload, q)
                        metadata[topic] = payload[q + 4 : q + 4 + ln].decode("utf-8", "replace")
            elif payload and payload[0] == 1 and len(payload) >= 5:
                (fin,) = struct.unpack_from("<I", payload, 1)
                entries.pop(fin, None)
            continue
        e = entries.get(eid)
        if e is None:
            continue
        topic, typ = e
        try:
            if typ.startswith("raw:"):
                v = bytes(payload)
            elif typ == "double":
                v = struct.unpack("<d", payload)[0]
            elif typ == "float":
                v = struct.unpack("<f", payload)[0]
            elif typ == "int64":
                v = float(struct.unpack("<q", payload)[0])
            elif typ == "string":
                v = payload.decode("utf-8", "replace")
            else:
                v = 1.0 if payload[0] else 0.0
        except (struct.error, IndexError):
            continue
        out.setdefault(topic, []).append((ts / 1e6, v))
    for s in out.values():
        s.sort(key=lambda p: p[0])
    return out, types
