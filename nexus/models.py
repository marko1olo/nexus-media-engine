from __future__ import annotations

import os
from typing import Any

from .config import EXT_ID_MAP, THUMB_MAX_SIZE, kind_code, media_kind
from .io_utils import fast_key, make_thumb_key


class MediaItem:
    """Compact slotted record (~2.5x less RAM than dict across 24k+ items)."""

    __slots__ = (
        "rel",
        "name",
        "name_l",
        "folder",
        "folder_l",
        "ext",
        "ei",
        "kind",
        "kc",
        "time",
        "size",
        "norm_key",
        "tkey",
        "row0",
    )

    def __init__(
        self,
        base_abs: str,
        cur_rel: str,
        name: str,
        ext: str,
        mtime: float,
        size: int,
        base_norm_prefix: str = "",
    ) -> None:
        if cur_rel:
            rel = f"{cur_rel}/{name}"
            cur_rel_l = cur_rel.lower()
            name_l = name.lower()
            if base_norm_prefix:
                nk = f"{base_norm_prefix}{cur_rel_l.replace('/', os.sep)}{os.sep}{name_l}"
            else:
                nk = fast_key(os.path.join(base_abs, rel.replace("/", os.sep)))
        else:
            rel = name
            cur_rel_l = ""
            name_l = name.lower()
            if base_norm_prefix:
                nk = f"{base_norm_prefix}{name_l}"
            else:
                nk = fast_key(os.path.join(base_abs, name))
        k = media_kind(ext)
        kc = kind_code(k)
        ei = EXT_ID_MAP.get(ext, 0)

        self.rel = rel
        self.name = name
        self.name_l = name_l
        self.folder = cur_rel
        self.folder_l = cur_rel_l
        self.ext = ext
        self.ei = ei
        self.kind = k
        self.kc = kc
        self.time = mtime
        self.size = size
        self.norm_key = nk
        self.tkey = make_thumb_key(nk, mtime, size, THUMB_MAX_SIZE)
        self.row0 = [rel, ei, kc, int(mtime), size, 0]

    def to_fav_row(self) -> list[Any]:
        return [self.rel, self.ei, self.kc, int(self.time), self.size, 1]

    def to_full_dict(self, is_fav: bool, group_info: tuple[str, str, int, int] | None = None) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "rel": self.rel,
            "name": self.name,
            "folder": self.folder,
            "ext": self.ext,
            "kind": self.kind,
            "time": self.time,
            "size": self.size,
            "fav": is_fav,
        }
        if group_info:
            entry["gk"] = group_info[0]
            entry["gl"] = group_info[1]
            entry["gp"] = group_info[2]
            entry["gt"] = group_info[3]
        return entry
