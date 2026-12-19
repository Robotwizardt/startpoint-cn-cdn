"""导出「深渊武装·觉醒」（原「深渊武器强化」）全部候选武器的 20x20 图标原图。

数据源 = 正式服全量 store（D:/dsh-work/store-rebuild/production/upload，1.4.356 全量）。
注意：D:/dsh-work/store-131 是残缺副本（510 条 equipment，缺 8000116-8000124 九把），
不要用它做导出源；脚本末尾会把两边是否一致打出来。

store 里放的是 wf_assets 变体 PNG（魔数 \\x89png\\r\\n\\x1a\\n），必须经
wf_assets.png_decode 才是标准 PNG；导出的就是解码后的字节，与客户端实际持有、
UI 实际渲染的像素完全一致。

候选集不写死在脚本里，而是从表里读：
  - 分类表 master/equipment_enhancement/equipment_enhancement_shop_category.orderedmap
    里 key=5 → 「深渊武装·觉醒」
  - 商店表 master/equipment_enhancement/equipment_enhancement_shop.orderedmap
    里第 1 列 = 5 的行，第 4 列起是装备 id → 25 把（8000101-8000124 + 5900101）
  - 装备表 master/item/equipment.orderedmap 第 1 列名字、第 6 列图标
  - 强化表 master/equipment_enhancement/equipment_enhancement.orderedmap 第 3 列换图等级、
    第 4 列换图路径

用法（在 mod-tools 目录下）：
    python art/abyss-weapon-icons-20261118/export_abyss_icons.py
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = MOD_DIR.parent
sys.path.insert(0, str(MOD_DIR))

import wf_assets  # noqa: E402
import wf_mod_tool as core  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent

STORE = Path("D:/dsh-work/store-rebuild/production/upload")   # 正式服全量
STALE_STORE = Path("D:/dsh-work/store-131/production/upload")  # 残缺副本，仅用于比对
PREVIEW_SCALE = 10

CATEGORY_LOGICAL = "master/equipment_enhancement/equipment_enhancement_shop_category.orderedmap"
SHOP_LOGICAL = "master/equipment_enhancement/equipment_enhancement_shop.orderedmap"
EQUIPMENT_LOGICAL = "master/item/equipment.orderedmap"
ENHANCEMENT_LOGICAL = "master/equipment_enhancement/equipment_enhancement.orderedmap"
ABYSS_CATEGORY_KEY = "5"
ICON_SIZE = (20, 20)

ELEMENT_NAMES = {
    -1: "无属性", 0: "火", 1: "水", 2: "雷", 3: "风", 4: "光", 5: "暗",
}
ELEMENT_FILE = REPO_DIR / "assets" / "equipment_element.json"

FONT_PATHS = ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"]


def rows_of(logical_path: str, store: Path) -> dict[str, list[str]]:
    table = core.load_table(logical_path, store).text_rows()
    return {key: next(csv.reader(io.StringIO(text))) for key, text in table.items()}


def png_bytes(logical_path: str, store: Path = STORE) -> bytes:
    stored = core.table_path(store, logical_path).read_bytes()
    return wf_assets.png_decode(stored)


def rgba(png: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(png))
    image.load()
    return image.convert("RGBA")


def diff_px(left: bytes, right: bytes) -> int:
    a, b = rgba(left).tobytes(), rgba(right).tobytes()
    return sum(1 for x, y in zip(a, b) if x != y) // 4


def preview(image: Image.Image) -> Image.Image:
    return image.resize(
        (image.size[0] * PREVIEW_SCALE, image.size[1] * PREVIEW_SCALE),
        Image.Resampling.NEAREST,
    )


def load_font(size: int):
    for path in FONT_PATHS:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def checker(size: int, step: int = 10) -> Image.Image:
    tile = Image.new("RGBA", (size, size), (16, 17, 26, 255))
    draw = ImageDraw.Draw(tile)
    for y in range(0, size, step):
        for x in range(0, size, step):
            if (x // step + y // step) % 2 == 0:
                draw.rectangle([x, y, min(x + step, size) - 1, min(y + step, size) - 1],
                               fill=(24, 25, 38, 255))
    return tile


def title_block(draw, pad: int, title: str, subtitle: str) -> None:
    draw.text((pad, pad), title, font=load_font(24), fill=(236, 238, 248, 255))
    draw.text((pad, pad + 36), subtitle, font=load_font(14), fill=(150, 156, 180, 255))


def cell(sheet, draw, entry, x, y) -> None:
    block = checker(200, 10)
    block.alpha_composite(entry["preview"], (0, 0))
    sheet.alpha_composite(block, (x, y))
    draw.rectangle([x, y, x + 199, y + 199], outline=(46, 49, 66, 255))
    draw.text((x + 1, y + 208), entry["name"], font=load_font(15),
              fill=(228, 231, 243, 255))
    draw.text((x + 1, y + 230), f'{entry["id"]} · {entry["element"]}',
              font=load_font(12), fill=(146, 152, 176, 255))
    draw.text((x + 1, y + 246), entry["slug"], font=load_font(12),
              fill=(108, 114, 138, 255))


def build_sheet(entries, title, subtitle, path) -> None:
    cols = 8
    cell_w, cell_h = 200, 272
    gap_x, gap_y = 18, 20
    pad = 30
    rows = (len(entries) + cols - 1) // cols
    width = pad * 2 + cols * cell_w + (cols - 1) * gap_x
    height = pad * 2 + 84 + rows * cell_h + (rows - 1) * gap_y
    sheet = Image.new("RGBA", (width, height), (11, 12, 19, 255))
    draw = ImageDraw.Draw(sheet)
    title_block(draw, pad, title, subtitle)
    for index, entry in enumerate(entries):
        x = pad + (index % cols) * (cell_w + gap_x)
        y = pad + 84 + (index // cols) * (cell_h + gap_y)
        cell(sheet, draw, entry, x, y)
    sheet.convert("RGB").save(path)


def abyss_weapon_ids() -> list[str]:
    """从分类表/商店表反查「深渊武装·觉醒」里的全部装备 id，保持商店行序。"""
    categories = rows_of(CATEGORY_LOGICAL, STORE)
    label = categories.get(ABYSS_CATEGORY_KEY)
    if label is None or label[0] != "abyss_weapon":
        raise SystemExit(f"分类表里找不到 key={ABYSS_CATEGORY_KEY} 的深渊分类: {label}")

    shop = rows_of(SHOP_LOGICAL, STORE)
    seen: list[str] = []
    for key in sorted(shop, key=int):
        row = shop[key]
        if row[0] != ABYSS_CATEGORY_KEY:
            continue
        for value in row:
            if value.isdigit() and 8000100 <= int(value) <= 8000200 or value == "5900101":
                if value not in seen:
                    seen.append(value)
    if not seen:
        raise SystemExit("商店表里没有解析出深渊装备 id")
    return seen


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    png_dir = OUT_DIR / "png"
    supp_dir = OUT_DIR / "png-supplement"
    preview_dir = OUT_DIR / "preview-x10"
    for directory in (png_dir, supp_dir, preview_dir):
        for stale in directory.glob("*.png"):
            stale.unlink()
        directory.mkdir(parents=True, exist_ok=True)

    equipment = rows_of(EQUIPMENT_LOGICAL, STORE)
    enhancement = rows_of(ENHANCEMENT_LOGICAL, STORE)
    elements = json.loads(ELEMENT_FILE.read_text(encoding="utf-8")) if ELEMENT_FILE.is_file() else {}

    ids = abyss_weapon_ids()
    print(f"[info] 深渊武装·觉醒 候选武器 {len(ids)} 把: {', '.join(ids)}")

    records: list[dict] = []
    base_entries: list[dict] = []
    supp_entries: list[dict] = []
    seen: dict[str, str] = {}
    warnings: list[str] = []

    def emit(weapon_id: str, name: str, element: int, slug: str, logical: str,
             status: str, target: Path, group: str) -> dict:
        png = png_bytes(logical)
        image = rgba(png)
        if image.size != ICON_SIZE:
            raise SystemExit(f"{target.name}: 尺寸 {image.size} != {ICON_SIZE}")
        if image.mode != "RGBA":
            raise SystemExit(f"{target.name}: mode {image.mode} != RGBA")
        digest = hashlib.sha256(png).hexdigest()
        if digest in seen:
            raise SystemExit(f"图标内容重复: {seen[digest]} 与 {target.name}")
        seen[digest] = target.name
        target.write_bytes(png)
        shot = preview(image)
        shot.save(preview_dir / target.name)

        alpha = image.getchannel("A")
        bounds = alpha.getbbox()
        levels = sorted(set(alpha.getdata()))
        if levels and (levels[0] != 0 or levels[-1] != 255):
            warnings.append(f"{target.name}: alpha 极值不是 0/255 -> {levels[0]}/{levels[-1]}")
        if any(0 < v < 255 for v in levels):
            warnings.append(f"{target.name}: 含半透明值 {[v for v in levels if 0 < v < 255]}")
        record = {
            "id": weapon_id, "name": name, "element": ELEMENT_NAMES.get(element, str(element)),
            "slug": slug, "logical_path": logical, "status": status, "group": group,
            "export_file": target.relative_to(OUT_DIR).as_posix(),
            "size": f"{image.size[0]}x{image.size[1]}", "mode": image.mode,
            "bytes": len(png), "sha256": digest,
            "alpha_levels": "/".join(str(v) for v in levels),
            "bbox": list(bounds) if bounds else None,
        }
        records.append(record)
        print(f"[ok] {record['export_file']:<48} {record['size']} {record['mode']} "
              f"{record['bytes']:>4}B {digest[:12]} alpha={record['alpha_levels']}")
        return {**record, "preview": shot, "png": png}

    for weapon_id in ids:
        row = equipment.get(weapon_id)
        if row is None:
            raise SystemExit(f"装备表缺少 {weapon_id}")
        name = row[1]
        base_logical = row[6]
        slug = Path(base_logical).name
        element = int(elements.get(weapon_id, -1))

        enh = enhancement.get(weapon_id)
        if enh is None:
            raise SystemExit(f"强化表缺少 {weapon_id}")
        awaken_level, awaken_logical = enh[3], enh[4]

        base_entries.append(emit(
            weapon_id, name, element, slug, base_logical + ".png",
            "在用：装备页 / 强化页全部等级（基础图）", png_dir / f"{weapon_id}_{slug}.png",
            "base"))

        if awaken_logical == base_logical:
            awakens = f"{base_logical}_lv120"
            status = f"未接线备用：强化行 c4 也是基础图（1.4.126 回退），+{awaken_level} 不换图"
        else:
            awakens = awaken_logical
            status = f"在用：强化 +{awaken_level} 起换觉醒图"
        awakens_slug = Path(awakens).name
        supp_entries.append(emit(
            weapon_id, name, element, awakens_slug, awakens + ".png", status,
            supp_dir / f"{weapon_id}_{awakens_slug}.png", "awaken"))

    # 与残缺 store-131 对照：第一批 15 把应当逐字节一致，第二批 9 把在 131 里不存在。
    same, differ, absent = 0, [], []
    for record in records:
        if not record["logical_path"].startswith("item/equipment/mod/abyss/"):
            continue
        try:
            stale = png_bytes(record["logical_path"], STALE_STORE)
        except Exception:
            absent.append(record["logical_path"])
            continue
        if hashlib.sha256(stale).hexdigest() == record["sha256"]:
            same += 1
        else:
            differ.append(record["logical_path"])
    print(f"[note] 与 store-131 对照: 一致 {same} 张, 字节不同 {len(differ)} 张, "
          f"131 里缺失 {len(absent)} 张")

    # 仓库 assets/abyss-equipment 只有第一批 15 张，且不是线上版（像素不同）。
    drift = []
    for slug in sorted({Path(r["logical_path"]).name for r in records
                        if r["logical_path"].startswith("item/equipment/mod/abyss/")}):
        source = MOD_DIR / "assets" / "abyss-equipment" / slug
        if not source.is_file():
            continue
        live = png_bytes(f"item/equipment/mod/abyss/{Path(slug).stem}.png")
        drift.append((slug, diff_px(source.read_bytes(), live)))
    if drift:
        print(f"[note] 仓库 assets/abyss-equipment 与线上不是同一版: "
              f"{sum(1 for _, d in drift if d)}/{len(drift)} 张像素不同，"
              f"逐张差 {min(d for _, d in drift)}–{max(d for _, d in drift)} px/400")

    build_sheet(base_entries, f"深渊武装·觉醒 · 候选武器基础图 20×20（{len(base_entries)} 把）",
                "×10 最近邻放大 · 深色棋盘底（棋盘格 = 透明区）· 导出 2026-11-18",
                OUT_DIR / "contact-sheet.png")
    build_sheet(supp_entries, f"深渊武装·觉醒 · 强化 +70 觉醒图 20×20（{len(supp_entries)} 张）",
                "深色棋盘底 · 其中「在用」= 强化行 c4 真的引用它；「未接线」= 只是躺在 store 里的备用图",
                OUT_DIR / "contact-sheet-awaken.png")

    # 证据图：线上 / 仓库副本 / 仓库 lv120 三版对照（只针对仓库里有的第一批 15 张）。
    batch1 = [s for s in ("fire_01", "fire_02", "water_01", "water_02", "thunder_01",
                          "thunder_02", "wind_01", "wind_02", "light_01", "light_02",
                          "dark_01", "dark_02", "universal_01", "universal_02", "universal_03")
              if (MOD_DIR / "assets" / "abyss-equipment" / f"{s}.png").is_file()]
    if batch1:
        cols, cell_w, row_h, pad = 3, 200, 262, 26
        width = pad * 2 + cols * cell_w + (cols - 1) * 14
        height = pad * 2 + 60 + len(batch1) * row_h
        board = Image.new("RGBA", (width, height), (11, 12, 19, 255))
        draw = ImageDraw.Draw(board)
        title_block(draw, pad, "三版对照：线上基础图 / 仓库 assets 副本 / lv120",
                    "仓库副本与 lv120 只差 30–76/400，与线上差 175–270/400 → 仓库副本不是线上图")
        for index, slug in enumerate(batch1):
            y = pad + 60 + index * row_h
            live_png = png_bytes(f"item/equipment/mod/abyss/{slug}.png")
            repo_png = (MOD_DIR / "assets" / "abyss-equipment" / f"{slug}.png").read_bytes()
            lv_path = MOD_DIR / "assets" / "abyss-equipment-lv120" / f"{slug}_lv120.png"
            if lv_path.is_file():
                lv_png = lv_path.read_bytes()
                for column, png in enumerate((live_png, repo_png, lv_png)):
                    board.alpha_composite(preview(rgba(png)), (pad + column * (cell_w + 14), y))
                draw.text((pad, y + 206),
                          f"{slug}   live|repo|repo_lv120   "
                          f"live↔repo={diff_px(live_png, repo_png)}px  "
                          f"repo↔lv120={diff_px(repo_png, lv_png)}px",
                          font=load_font(13), fill=(214, 217, 232, 255))
        board.convert("RGB").save(OUT_DIR / "evidence-live-vs-repo.png")

    fields = ["id", "name", "element", "slug", "logical_path", "status", "group",
              "export_file", "size", "mode", "bytes", "sha256", "alpha_levels", "bbox"]
    with (OUT_DIR / "manifest.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for record in records:
            writer.writerow({key: record[key] for key in fields})

    (OUT_DIR / "manifest.json").write_text(
        json.dumps({
            "exported_at": "2026-11-18",
            "store": str(STORE),
            "stale_store": str(STALE_STORE),
            "category": f"{CATEGORY_LOGICAL}#{ABYSS_CATEGORY_KEY}=深渊武装·觉醒",
            "weapon_count": len(ids),
            "preview_scale": PREVIEW_SCALE,
            "counts": {"base": len(base_entries), "awaken": len(supp_entries),
                       "live": len(base_entries), "supplement": len(supp_entries),
                       "total": len(records)},
            "warnings": warnings,
            "items": records,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    archive = OUT_DIR.parent / "abyss-weapon-icons-20261118.zip"
    members = sorted(
        path for path in OUT_DIR.rglob("*")
        if path.is_file() and path.suffix.lower() != ".zip"
        and "__pycache__" not in path.parts
    )
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in members:
            bundle.write(
                path,
                f"abyss-weapon-icons-20261118/{path.relative_to(OUT_DIR).as_posix()}",
            )

    if warnings:
        print("\n[warn] " + "\n[warn] ".join(warnings))
    print(f"\n基础图 {len(base_entries)} 张 / 觉醒图 {len(supp_entries)} 张 / 共 {len(records)} 张")
    print(f"输出目录: {OUT_DIR}")
    print(f"交接包  : {archive} ({archive.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
