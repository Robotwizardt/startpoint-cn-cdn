"""共创者自检脚本：交付前先跑这个，退出码 0 才算能装。

检查的就是 mod-tools 构建时真正会拦的那几条（见 wf/tools/rogue/rogue_rewards.py
validate_source_assets 与 install_source_assets），再加"描边/半透明"这类上屏才
看得出来的问题。

用法：
    python check_icons.py <交付目录>                  # 只做硬门
    python check_icons.py <交付目录> --baseline png    # 顺带比对原图，提示"没改图"
    python check_icons.py <交付目录> --any             # 不校验文件名清单，目录里有什么查什么

默认模式要求交付目录里正好 15 个文件，名字是 fire_01.png … universal_03.png（不带 8000101 前缀），
对应当前构建真正会拦的那一套。第二批九把（8000116-8000124）在仓库里没有源素材目录，
交付时用 `--any` 即可只查图本身的硬门。
"""
from __future__ import annotations

import hashlib
import io
import sys
from pathlib import Path

from PIL import Image

SLUGS = [
    "fire_01", "fire_02", "water_01", "water_02", "thunder_01",
    "thunder_02", "wind_01", "wind_02", "light_01", "light_02",
    "dark_01", "dark_02", "universal_01", "universal_02", "universal_03",
]
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SIZE = (20, 20)
# 死亡使者不在 assets/abyss-equipment/ 里（它在 assets/five-boss/），单独按需检查。
EXTRA_SLUGS = ["deathbringer_final_lv0", "deathbringer_final_lv120"]
# 深渊武器这一族的描边一般不是纯黑；低于这个通道值的描边在深色 UI 上会糊。
OUTLINE_MIN_CHANNEL = 40


def find_baseline(baseline: Path, slug: str) -> Path | None:
    """原图目录可能把文件叫 `fire_01.png` 或 `8000101_fire_01.png`，两种都认。"""
    direct = baseline / f"{slug}.png"
    if direct.is_file():
        return direct
    matches = sorted(baseline.glob(f"*_{slug}.png"))
    return matches[0] if matches else None


def icon_problems(path: Path) -> tuple[list[str], list[str], bytes | None]:
    """返回 (硬门问题, 上屏建议, 像素字节)。硬门不过构建会拒收；建议只是让新图别偏离家族。"""
    problems: list[str] = []
    warnings: list[str] = []
    raw = path.read_bytes()
    if raw[:8] != PNG_SIGNATURE:
        return [f"{path.name}: 不是标准 PNG（魔数不对，可能被存成 wf 变体或改了头）"], [], None
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            if image.format != "PNG":
                problems.append(f"{path.name}: 格式 {image.format} != PNG")
            if image.size != SIZE:
                problems.append(f"{path.name}: 尺寸 {image.size[0]}x{image.size[1]} != 20x20")
            if image.mode != "RGBA":
                problems.append(f"{path.name}: 模式 {image.mode} != RGBA（不要交 P 调色板/16bit）")
            rgba = image.convert("RGBA")
    except Exception as exc:  # noqa: BLE001
        return [f"{path.name}: 无法解码（{exc}）"], [], None

    pixels = rgba.tobytes()
    alpha = rgba.getchannel("A")
    alphas = set(alpha.tobytes())
    low, high = alpha.getextrema()
    if low != 0:
        problems.append(f"{path.name}: 没有全透明像素（alpha 最小 {low}），构建会直接拒收")
    if high == 0:
        problems.append(f"{path.name}: 整张全透明")
    extra = sorted(a for a in alphas if a not in (0, 255))
    if extra:
        problems.append(
            f"{path.name}: 出现半透明值 {extra[:6]}{'…' if len(extra) > 6 else ''} —— "
            "游戏内是最近邻放大，半透明边会显示成脏边，且与家族内其余 24 张不一致"
        )
    if alpha.getbbox() is None:
        problems.append(f"{path.name}: 没有可见像素")

    opaque = [(x, y) for y in range(rgba.size[1]) for x in range(rgba.size[0])
              if rgba.getpixel((x, y))[3] == 255]
    if opaque:
        xs = [p[0] for p in opaque]
        ys = [p[1] for p in opaque]
        width, height = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if min(width, height) < 16:
            warnings.append(
                f"{path.name}: 主体包围盒 {width}x{height} 偏小 —— "
                "现有 25 张都在 18–20px 之间画满整格，缩水会让图标在同尺寸列表里显得更糊"
            )
        border = [p for p in opaque
                  if any((p[0] + dx, p[1] + dy) not in set(opaque)
                         for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))]
        if border:
            darkest = min(max(rgba.getpixel(p)[:3]) for p in border)
            if darkest < OUTLINE_MIN_CHANNEL:
                warnings.append(
                    f"{path.name}: 描边有近纯黑的像素（最大通道 {darkest} < {OUTLINE_MIN_CHANNEL}）—— "
                    "现有图里就有描到 0 的先例，不算错；但深色格子里容易糊，能压到明度 20–50% 的主体色更好"
                )
    return problems, warnings, pixels


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(argv) < 2:
        print(__doc__)
        return 2
    target = Path(argv[1])
    if not target.is_dir():
        print(f"[FAIL] 目录不存在: {target}")
        return 1
    any_mode = "--any" in argv
    baseline = None
    if "--baseline" in argv:
        baseline = Path(argv[argv.index("--baseline") + 1])
    names = sorted(p.name for p in target.iterdir() if p.is_file())

    problems: list[str] = []
    warnings: list[str] = []
    hashes: dict[str, str] = {}

    if any_mode:
        slugs = sorted(Path(name).stem for name in names if name.lower().endswith(".png"))
        others = sorted(set(names) - {f"{slug}.png" for slug in slugs})
        if others:
            warnings.append(f"目录里还有非 PNG 文件，已跳过: {others}")
        if not slugs:
            print(f"[FAIL] 目录里没有 PNG: {target}")
            return 1
    else:
        slugs = list(SLUGS)
        if "--with-deathbringer" in argv:
            slugs += [s for s in EXTRA_SLUGS if (target / f"{s}.png").is_file()]
        expected = {f"{slug}.png" for slug in slugs}
        missing = sorted(expected - set(names))
        unexpected = sorted(set(names) - expected)
        if missing:
            problems.append(f"缺文件: {missing}")
        if unexpected:
            problems.append(f"多出文件（构建要求目录里正好 15 个 PNG）: {unexpected}")

    for slug in slugs:
        path = target / f"{slug}.png"
        if not path.is_file():
            continue
        found, soft, pixels = icon_problems(path)
        problems.extend(found)
        warnings.extend(soft)
        if pixels is not None:
            digest = hashlib.sha256(pixels).hexdigest()
            if digest in hashes:
                problems.append(f"{path.name}: 像素与 {hashes[digest]} 完全相同（内容重复）")
            hashes[digest] = path.name
            base_file = find_baseline(baseline, slug) if baseline is not None else None
            if base_file is not None:
                base = Image.open(base_file).convert("RGBA").tobytes()
                changed = sum(1 for a, b in zip(base, pixels) if a != b) // 4
                if changed == 0:
                    problems.append(f"{path.name}: 与原图逐像素相同（没有改图）")
                elif changed < 8:
                    print(f"[hint] {path.name}: 只改了 {changed} 个像素，确认是刻意的")
                else:
                    print(f"[diff] {path.name}: 相对原图改了 {changed} 个像素")

    if warnings:
        print(f"[warn] {len(warnings)} 条上屏建议（不影响能否装进去）：")
        for item in warnings:
            print(f"  - {item}")
    if problems:
        print(f"[FAIL] {len(problems)} 个问题：")
        for item in problems:
            print(f"  - {item}")
        return 1
    print(f"[OK] {len(slugs)} 张全部通过硬门（20×20 / RGBA / alpha 0&255 / 内容互不重复"
          f"{'' if any_mode else ' / 命名正确'}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
