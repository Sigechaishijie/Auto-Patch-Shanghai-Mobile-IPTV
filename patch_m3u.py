#!/usr/bin/env python3
"""
patch_m3u.py

从 Yonsm/IPTV 拉取上海移动专网 M3U8，为每个频道注入 LiteTV 兼容的 catchup 回放参数，
输出到 output/mobile.m3u8。

环境变量：
    UPSTREAM_URL  上游 m3u8 地址（可选）
    OUTPUT_FILE   输出文件路径（可选，默认 output/mobile.m3u8）
    SPECIAL_JSON  特殊频道覆盖 JSON（可选）
"""

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Dict, Optional

DEFAULT_UPSTREAM_URLS = [
    "https://raw.githubusercontent.com/Yonsm/IPTV/master/shanghai/mobile.m3u8",
    "https://yonsm.github.io/IPTV/shanghai/mobile.m3u8",
]

DEFAULT_OUTPUT = "output/mobile.m3u8"

DEFAULT_CATCHUP_MODE = "append"

# LiteTV 支持的占位符：本地时间 yyyyMMddHHmmss
# 不使用 |UTC 修饰符，LiteTV 不解析它，会导致卡顿/回看失败
# 本地
# DEFAULT_CATCHUP_SOURCE = (
#     "?starttime=${(b)yyyyMMddHHmmss}"
#     "&endtime=${(e)yyyyMMddHHmmss}"
# )

# UTC
DEFAULT_CATCHUP_SOURCE = "?starttime=${utc}&endtime=${utcend}"

DEFAULT_SPECIAL: Dict[str, Dict[str, str]] = {}

CATCHUP_RE = re.compile(r'\s+catchup="[^"]*"')
CATCHUP_SOURCE_RE = re.compile(r'\s+catchup-source="[^"]*"')
TVG_NAME_RE = re.compile(r'tvg-name="([^"]*)"')
TVG_ID_RE = re.compile(r'tvg-id="([^"]*)"')


def find_extinf_sep(line: str) -> int:
    """找到 #EXTINF 行属性区与频道名之间的第一个未加引号逗号。"""
    in_quote = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_quote = not in_quote
        elif ch == "," and not in_quote:
            return i
    return -1


def get_channel_keys(line: str) -> list:
    """提取可用于匹配特殊配置的标识。"""
    keys = []
    for m in TVG_ID_RE.finditer(line):
        keys.append(m.group(1))
    for m in TVG_NAME_RE.finditer(line):
        keys.append(m.group(1))

    sep = find_extinf_sep(line)
    if sep >= 0:
        keys.append(line[sep + 1:].strip())

    return [k for k in keys if k]


def patch_extinf(line: str, special: Dict[str, Dict[str, str]]) -> str:
    if not line.startswith("#EXTINF:"):
        return line

    catchup_mode = DEFAULT_CATCHUP_MODE
    catchup_source = DEFAULT_CATCHUP_SOURCE

    keys = get_channel_keys(line)
    for k in keys:
        if k in special:
            override = special[k]
            catchup_mode = override.get("catchup", catchup_mode)
            catchup_source = override.get("catchup-source", catchup_source)
            break

    # 先删除旧参数，避免重复
    line = CATCHUP_SOURCE_RE.sub("", line)
    line = CATCHUP_RE.sub("", line)

    sep = find_extinf_sep(line)
    if sep < 0:
        return line

    params = f' catchup="{catchup_mode}" catchup-source="{catchup_source}"'
    return line[:sep] + params + line[sep:]


def download(url: str, retries: int = 3, timeout: int = 30) -> str:
    last_err: Optional[Exception] = None

    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Yonsm-IPTV-Patcher/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()

            if raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]

            return raw.decode("utf-8")

        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(2 ** attempt)

    raise RuntimeError(f"下载失败: {url}: {last_err}")


def load_special(path: Optional[str]) -> Dict[str, Dict[str, str]]:
    if not path:
        return dict(DEFAULT_SPECIAL)

    p = Path(path)
    if not p.exists():
        print(f"[warn] 特殊配置不存在: {path}，使用默认", file=sys.stderr)
        return dict(DEFAULT_SPECIAL)

    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("特殊配置必须是 {频道标识: {catchup, catchup-source}} 形式的 JSON")

    return data


def main() -> int:
    upstream = os.environ.get("UPSTREAM_URL")
    output = os.environ.get("OUTPUT_FILE", DEFAULT_OUTPUT)
    special_path = os.environ.get("SPECIAL_JSON")

    urls = [upstream] if upstream else DEFAULT_UPSTREAM_URLS

    text: Optional[str] = None
    last_err: Optional[Exception] = None

    for u in urls:
        try:
            text = download(u)
            print(f"[info] 上游: {u}")
            break
        except Exception as e:
            last_err = e
            print(f"[warn] 失败: {u}: {e}", file=sys.stderr)

    if text is None:
        print(f"[error] 所有上游均失败: {last_err}", file=sys.stderr)
        return 1

    special = load_special(special_path)

    total_extinf = 0
    patched = 0
    overridden = 0
    out_lines = []

    for line in text.splitlines():
        if line.startswith("#EXTINF:"):
            total_extinf += 1
            new_line = patch_extinf(line, special)

            if new_line != line:
                patched += 1

            keys = get_channel_keys(line)
            if any(k in special for k in keys):
                overridden += 1

            out_lines.append(new_line)
        else:
            out_lines.append(line)

    out_text = "\n".join(out_lines)
    if not out_text.endswith("\n"):
        out_text += "\n"

    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(out_text, encoding="utf-8")

    print(
        f"[info] 完成: {output} | 频道 {total_extinf} | 改写 {patched} | 特殊覆盖 {overridden}"
    )

    if total_extinf == 0:
        print("[error] 未发现 #EXTINF 行，输出可能有误", file=sys.stderr)
        return 2

    if 'catchup="' not in out_text:
        print("[error] 输出未包含 catchup 参数", file=sys.stderr)
        return 3

    if "|UTC" in out_text:
        print("[warn] 输出仍包含 |UTC，LiteTV 可能无法解析", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
