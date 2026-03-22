from __future__ import annotations

import colorsys
import io
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Sequence

import numpy as np
import streamlit as st
from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
from sklearn.cluster import KMeans

try:
    import webcolors
except ImportError:  # optional dependency fallback
    webcolors = None

SUPPORTED_IMAGE_TYPES = ["png", "jpg", "jpeg", "webp", "bmp", "gif"]
MAX_IMAGE_DIMENSION = 512
PALETTE_COLUMNS = 8
SWATCH_SIZE = 32
PADDING = 16
LABEL_HEIGHT = 20
DEFAULT_PALETTE_NAME = "Extracted Palette"


@dataclass(frozen=True)
class PaletteColor:
    rgba: tuple[int, int, int, int]
    name: str = ""

    @property
    def rgb(self) -> tuple[int, int, int]:
        return self.rgba[:3]

    @property
    def alpha(self) -> int:
        return self.rgba[3]

    @property
    def hex_code(self) -> str:
        if self.alpha < 255:
            return "#{:02X}{:02X}{:02X}{:02X}".format(*self.rgba)
        return "#{:02X}{:02X}{:02X}".format(*self.rgb)


def configure_page() -> None:
    st.set_page_config(
        page_title="Aseprite Palette Creator",
        page_icon="🎨",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown(
        """
        <style>
            .stApp { background: linear-gradient(180deg, #0f1117 0%, #171b24 100%); color: #f3f4f6; }
            .block-container { padding-top: 1.5rem; }
            div[data-testid="stFileUploaderDropzone"] { background: rgba(255,255,255,0.04); border: 1px dashed rgba(255,255,255,0.18); }
            .swatch-card { text-align:center; padding:0.25rem; border-radius:12px; background: rgba(255,255,255,0.04); }
            .swatch-box { width:100%; height:72px; border-radius:10px; border:1px solid rgba(255,255,255,0.12); }
            .small-muted { color: #9ca3af; font-size: 0.9rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )


@st.cache_data(show_spinner=False)
def load_image_bytes(name: str, content: bytes) -> tuple[np.ndarray, bool, tuple[int, int]]:
    with Image.open(io.BytesIO(content)) as img:
        img = ImageOps.exif_transpose(img)
        original_size = img.size
        has_alpha = "A" in img.getbands() or img.mode in {"LA", "PA"}
        img = img.convert("RGBA")
        img.thumbnail((MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION))
        return np.array(img, dtype=np.uint8), has_alpha, original_size


@st.cache_data(show_spinner=False)
def parse_gpl_bytes(content: bytes) -> tuple[list[PaletteColor], str]:
    text = content.decode("utf-8", errors="ignore")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[0] != "GIMP Palette":
        raise ValueError("Invalid GPL file header.")

    name = DEFAULT_PALETTE_NAME
    colors: list[PaletteColor] = []
    for line in lines[1:]:
        if line.startswith("Name:"):
            name = line.split(":", 1)[1].strip() or DEFAULT_PALETTE_NAME
            continue
        if line.startswith("Columns:") or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        r, g, b = map(int, parts[:3])
        label = " ".join(parts[3:]) if len(parts) > 3 else ""
        colors.append(PaletteColor((r, g, b, 255), label))
    if not colors:
        raise ValueError("No colors found in GPL file.")
    return colors, name


@st.cache_data(show_spinner=False)
def parse_ase_bytes(content: bytes) -> tuple[list[PaletteColor], str]:
    stream = io.BytesIO(content)
    if stream.read(4) != b"ASEF":
        raise ValueError("Invalid ASE signature.")
    major, minor = struct.unpack(">HH", stream.read(4))
    if (major, minor) != (1, 0):
        raise ValueError("Unsupported ASE version.")
    block_count = struct.unpack(">I", stream.read(4))[0]
    colors: list[PaletteColor] = []
    for _ in range(block_count):
        block_type = struct.unpack(">H", stream.read(2))[0]
        block_length = struct.unpack(">I", stream.read(4))[0]
        payload = io.BytesIO(stream.read(block_length))
        if block_type != 0x0001:
            continue
        name_length = struct.unpack(">H", payload.read(2))[0]
        raw_name = payload.read(name_length * 2)
        name = raw_name[:-2].decode("utf-16-be", errors="ignore") if name_length else ""
        color_space = payload.read(4)
        if color_space != b"RGB ":
            continue
        r, g, b = struct.unpack(">fff", payload.read(12))
        payload.read(2)
        colors.append(
            PaletteColor(
                (
                    int(np.clip(round(r * 255), 0, 255)),
                    int(np.clip(round(g * 255), 0, 255)),
                    int(np.clip(round(b * 255), 0, 255)),
                    255,
                ),
                name,
            )
        )
    if not colors:
        raise ValueError("No RGB color entries found in ASE file.")
    return colors, Path("imported.ase").stem


@st.cache_data(show_spinner=False)
def extract_palette(
    images: tuple[tuple[str, bytes], ...],
    color_count: int,
    include_alpha: bool,
    use_unique_colors: bool,
) -> tuple[list[PaletteColor], bool]:
    pixel_batches: list[np.ndarray] = []
    any_transparent = False

    for name, content in images:
        pixel_data, has_alpha, _ = load_image_bytes(name, content)
        flat = pixel_data.reshape(-1, 4)
        if has_alpha and np.any(flat[:, 3] < 255):
            any_transparent = True
        pixel_batches.append(flat)

    if not pixel_batches:
        return [], False

    pixels = np.concatenate(pixel_batches, axis=0)
    channels = 4 if include_alpha and any_transparent else 3
    working_pixels = pixels[:, :channels]

    unique_pixels = np.unique(working_pixels, axis=0)
    if use_unique_colors or len(unique_pixels) <= color_count:
        palette = [
            PaletteColor(tuple(map(int, px[:3])) + ((int(px[3]),) if channels == 4 else (255,)))
            for px in unique_pixels[:256]
        ]
        return palette, any_transparent

    sample_size = min(len(working_pixels), 50000)
    if len(working_pixels) > sample_size:
        rng = np.random.default_rng(42)
        indices = rng.choice(len(working_pixels), size=sample_size, replace=False)
        sample = working_pixels[indices]
    else:
        sample = working_pixels

    kmeans = KMeans(n_clusters=color_count, random_state=42, n_init=10)
    kmeans.fit(sample)
    centers = np.rint(np.clip(kmeans.cluster_centers_, 0, 255)).astype(np.uint8)
    labels, counts = np.unique(kmeans.labels_, return_counts=True)
    order = labels[np.argsort(counts)[::-1]]

    palette: list[PaletteColor] = []
    for index in order:
        center = centers[index]
        rgba = tuple(map(int, center[:3])) + ((int(center[3]),) if channels == 4 else (255,))
        palette.append(PaletteColor(rgba))
    return palette, any_transparent


def sort_palette(colors: Sequence[PaletteColor], mode: str) -> list[PaletteColor]:
    if mode == "None (keep cluster order)":
        return list(colors)

    def hsv_key(color: PaletteColor) -> tuple[float, float, float]:
        r, g, b = [channel / 255.0 for channel in color.rgb]
        return colorsys.rgb_to_hsv(r, g, b)

    if mode == "Hue (HSV)":
        key = lambda c: (hsv_key(c)[0], hsv_key(c)[1], hsv_key(c)[2])
    elif mode == "Saturation (HSV)":
        key = lambda c: (hsv_key(c)[1], hsv_key(c)[0], hsv_key(c)[2])
    elif mode == "Brightness/Value (HSV)":
        key = lambda c: (hsv_key(c)[2], hsv_key(c)[0], hsv_key(c)[1])
    else:
        key = lambda c: hsv_key(c)
    return sorted(colors, key=key)


BASIC_COLOR_NAMES = {
    "red": (255, 0, 0),
    "orange": (255, 165, 0),
    "yellow": (255, 255, 0),
    "green": (0, 128, 0),
    "cyan": (0, 255, 255),
    "sky blue": (135, 206, 235),
    "blue": (0, 0, 255),
    "purple": (128, 0, 128),
    "magenta": (255, 0, 255),
    "pink": (255, 192, 203),
    "brown": (150, 75, 0),
    "black": (0, 0, 0),
    "gray": (128, 128, 128),
    "white": (255, 255, 255),
}


def nearest_color_name(rgb: tuple[int, int, int]) -> str:
    if webcolors:
        try:
            return webcolors.rgb_to_name(rgb, spec="css3").replace("-", " ").title()
        except ValueError:
            pass

    best_name = "Custom Color"
    best_distance = float("inf")
    for name, candidate in BASIC_COLOR_NAMES.items():
        distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(rgb, candidate)))
        if distance < best_distance:
            best_distance = distance
            best_name = name.title()
    return best_name


def with_names(colors: Sequence[PaletteColor], enabled: bool) -> list[PaletteColor]:
    if not enabled:
        return [PaletteColor(color.rgba, color.name) for color in colors]
    return [PaletteColor(color.rgba, color.name or nearest_color_name(color.rgb)) for color in colors]


@st.cache_data(show_spinner=False)
def build_gpl(colors: tuple[tuple[int, int, int, int, str], ...], palette_name: str) -> bytes:
    lines = ["GIMP Palette", f"Name: {palette_name}", f"Columns: {min(PALETTE_COLUMNS, max(1, len(colors)))}", "#"]
    for r, g, b, _a, name in colors:
        suffix = f"\t{name}" if name else ""
        lines.append(f"{r:3d} {g:3d} {b:3d}{suffix}")
    return "\n".join(lines).encode("utf-8")


@st.cache_data(show_spinner=False)
def build_ase(colors: tuple[tuple[int, int, int, int, str], ...], palette_name: str) -> bytes:
    blocks = []
    for index, (r, g, b, _a, name) in enumerate(colors, start=1):
        entry_name = name or f"{palette_name} {index}"
        encoded_name = entry_name.encode("utf-16-be") + b"\x00\x00"
        name_length = len(encoded_name) // 2
        payload = io.BytesIO()
        payload.write(struct.pack(">H", name_length))
        payload.write(encoded_name)
        payload.write(b"RGB ")
        payload.write(struct.pack(">fff", r / 255.0, g / 255.0, b / 255.0))
        payload.write(struct.pack(">H", 0))
        raw_payload = payload.getvalue()
        block = struct.pack(">HI", 0x0001, len(raw_payload)) + raw_payload
        blocks.append(block)

    header = b"ASEF" + struct.pack(">HHI", 1, 0, len(blocks))
    return header + b"".join(blocks)


@st.cache_data(show_spinner=False)
def build_palette_png(colors: tuple[tuple[int, int, int, int, str], ...], palette_name: str) -> bytes:
    if not colors:
        raise ValueError("No colors available for PNG export.")

    columns = min(PALETTE_COLUMNS, max(1, len(colors)))
    rows = math.ceil(len(colors) / columns)
    width = PADDING * 2 + columns * SWATCH_SIZE
    height = PADDING * 2 + rows * (SWATCH_SIZE + LABEL_HEIGHT + 8)
    image = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()

    for i, (r, g, b, a, _name) in enumerate(colors):
        col = i % columns
        row = i // columns
        x = PADDING + col * SWATCH_SIZE
        y = PADDING + row * (SWATCH_SIZE + LABEL_HEIGHT + 8)
        draw.rounded_rectangle((x, y, x + SWATCH_SIZE, y + SWATCH_SIZE), radius=4, fill=(r, g, b, a), outline=(220, 220, 220, 255))
        hex_code = "#{:02X}{:02X}{:02X}".format(r, g, b)
        draw.text((x, y + SWATCH_SIZE + 4), hex_code, fill=(32, 32, 32, 255), font=font)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def render_swatches(colors: Sequence[PaletteColor]) -> None:
    if not colors:
        st.info("Upload images or import a palette file to start building your palette.")
        return

    cols = st.columns(4)
    for index, color in enumerate(colors):
        target = cols[index % 4]
        text_color = "#111827" if sum(color.rgb) > 382 else "#F9FAFB"
        target.markdown(
            f"""
            <div class="swatch-card">
                <div class="swatch-box" style="background:{color.hex_code};"></div>
                <div style="margin-top:0.5rem;color:{text_color};font-weight:600;">{color.hex_code}</div>
                <div class="small-muted">{color.name or 'Unnamed'}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def render_image_gallery(items: Sequence[dict]) -> None:
    if not items:
        return
    st.subheader("Uploaded Images")
    cols = st.columns(min(4, len(items)))
    for index, item in enumerate(items):
        cols[index % len(cols)].image(item["array"], caption=f"{item['name']} • {item['original_size'][0]}×{item['original_size'][1]}", use_container_width=True)


def files_to_payload(files: Iterable) -> tuple[tuple[str, bytes], ...]:
    payload = []
    for file in files:
        payload.append((file.name, file.getvalue()))
    return tuple(payload)


def import_palette_file(upload) -> tuple[list[PaletteColor], str]:
    content = upload.getvalue()
    suffix = Path(upload.name).suffix.lower()
    if suffix == ".gpl":
        return parse_gpl_bytes(content)
    if suffix == ".ase":
        return parse_ase_bytes(content)
    raise ValueError("Unsupported palette format. Please use .gpl or .ase.")


def initialize_state() -> None:
    st.session_state.setdefault("uploaded_images", [])
    st.session_state.setdefault("palette", [])
    st.session_state.setdefault("palette_name", DEFAULT_PALETTE_NAME)
    st.session_state.setdefault("source_has_alpha", False)


def reset_state() -> None:
    st.session_state.uploaded_images = []
    st.session_state.palette = []
    st.session_state.palette_name = DEFAULT_PALETTE_NAME
    st.session_state.source_has_alpha = False


def main() -> None:
    configure_page()
    initialize_state()

    st.title("🎨 Aseprite Palette Creator")
    st.caption("Build production-ready GPL, PNG, and ASE palettes from images or existing palette files.")

    with st.sidebar:
        st.header("Settings")
        color_count = st.slider("Number of colors", 1, 256, 32, help="Extract exactly this many dominant colors with KMeans unless unique-color mode applies.")
        sort_mode = st.selectbox(
            "Sort palette by",
            [
                "Hue (HSV)",
                "Saturation (HSV)",
                "Brightness/Value (HSV)",
                "Hue → Saturation → Value (combined)",
                "None (keep cluster order)",
            ],
            help="Reorder the palette preview and exported files using HSV sorting logic.",
        )
        include_alpha = st.checkbox(
            "Include alpha channel",
            value=False,
            help="If transparency exists in the uploaded images, keep alpha values during extraction and previews.",
        )
        use_unique = st.checkbox(
            "Use all unique colors",
            value=False,
            help="Skip clustering and keep unique colors directly when possible, capped to 256 colors.",
        )
        palette_name = st.text_input(
            "Palette name",
            value=st.session_state.palette_name,
            help="Used in exported filenames and palette metadata.",
        )
        generate_names = st.checkbox(
            "Generate color names",
            value=True,
            help="Attach human-readable labels such as Red or Sky Blue to exported palette entries.",
        )

        col_a, col_b = st.columns(2)
        if col_a.button("Clear all", use_container_width=True):
            reset_state()
            st.rerun()
        col_b.button("Add more images", use_container_width=True, help="Use the upload controls below to append more images.")

    st.session_state.palette_name = palette_name or DEFAULT_PALETTE_NAME

    upload_col, import_col = st.columns([2, 1])
    with upload_col:
        image_uploads = st.file_uploader(
            "Upload images",
            type=SUPPORTED_IMAGE_TYPES,
            accept_multiple_files=True,
            help="Drag and drop one or more images. All pixels are combined before extracting the palette.",
        )
    with import_col:
        palette_upload = st.file_uploader(
            "Open / Import",
            type=["gpl", "ase"],
            accept_multiple_files=False,
            help="Import an existing GPL or ASE palette for editing and re-export.",
        )

    if image_uploads:
        known_names = {item["name"] for item in st.session_state.uploaded_images}
        for file in image_uploads:
            if file.name in known_names:
                continue
            try:
                array, has_alpha, original_size = load_image_bytes(file.name, file.getvalue())
            except UnidentifiedImageError:
                st.error(f"Unsupported or corrupted image file: {file.name}")
                continue
            except Exception as exc:  # noqa: BLE001
                st.error(f"Failed to load {file.name}: {exc}")
                continue
            st.session_state.uploaded_images.append(
                {
                    "name": file.name,
                    "bytes": file.getvalue(),
                    "array": array,
                    "has_alpha": has_alpha,
                    "original_size": original_size,
                }
            )

    if palette_upload is not None:
        try:
            imported_colors, imported_name = import_palette_file(palette_upload)
            st.session_state.palette = imported_colors
            st.session_state.palette_name = imported_name or st.session_state.palette_name
            st.success(f"Imported {len(imported_colors)} colors from {palette_upload.name}.")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Could not import palette: {exc}")

    current_palette = st.session_state.palette
    if st.session_state.uploaded_images:
        progress = st.progress(0, text="Preparing palette extraction…")
        try:
            payload = tuple((item["name"], item["bytes"]) for item in st.session_state.uploaded_images)
            progress.progress(20, text="Loading pixel data…")
            extracted, any_alpha = extract_palette(payload, color_count, include_alpha, use_unique)
            progress.progress(80, text="Sorting and naming palette…")
            current_palette = with_names(sort_palette(extracted, sort_mode), generate_names)
            st.session_state.palette = current_palette
            st.session_state.source_has_alpha = any_alpha
            progress.progress(100, text="Palette ready.")
        except ValueError as exc:
            st.error(str(exc))
        except Exception as exc:  # noqa: BLE001
            st.error(f"Palette extraction failed: {exc}")
        finally:
            progress.empty()

    preview_col, meta_col = st.columns([3, 1])
    with preview_col:
        st.subheader("Palette Preview")
        render_swatches(current_palette)
    with meta_col:
        st.subheader("Details")
        st.metric("Colors", len(current_palette))
        st.metric("Images", len(st.session_state.uploaded_images))
        st.metric("Alpha detected", "Yes" if st.session_state.source_has_alpha else "No")
        st.caption("Exports are generated from the preview order shown here.")

    render_image_gallery(st.session_state.uploaded_images)

    if current_palette:
        export_payload = tuple((color.rgba[0], color.rgba[1], color.rgba[2], color.rgba[3], color.name) for color in current_palette)
        safe_name = "_".join(st.session_state.palette_name.split()) or "palette"
        st.subheader("Export")
        btn1, btn2, btn3 = st.columns(3)
        btn1.download_button(
            "Download .gpl",
            data=build_gpl(export_payload, st.session_state.palette_name),
            file_name=f"{safe_name}.gpl",
            mime="text/plain",
            use_container_width=True,
        )
        btn2.download_button(
            "Download .png",
            data=build_palette_png(export_payload, st.session_state.palette_name),
            file_name=f"{safe_name}.png",
            mime="image/png",
            use_container_width=True,
        )
        btn3.download_button(
            "Download .ase",
            data=build_ase(export_payload, st.session_state.palette_name),
            file_name=f"{safe_name}.ase",
            mime="application/octet-stream",
            use_container_width=True,
        )


if __name__ == "__main__":
    main()
