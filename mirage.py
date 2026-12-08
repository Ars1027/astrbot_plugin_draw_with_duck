from pathlib import Path

from PIL import Image


COVER = Path(__file__).with_name("assets") / "mirage-cover.png"


def save_mirage(decoded: str, output: Path) -> None:
    """Play the cover briefly, then leave the decoded image on screen."""
    with Image.open(decoded) as source, Image.open(COVER) as label:
        width, height = source.size
        frame = source.convert("RGBA")
        cover = Image.new("RGBA", frame.size, "white")
        # Scale the printed label uniformly, leaving margins even on narrow canvases.
        bounds = (max(1, width * 3 // 4), max(1, height // 3))
        scale = min(bounds[0] / label.width, bounds[1] / label.height)
        size = (max(1, round(label.width * scale)), max(1, round(label.height * scale)))
        label = label.resize(size, Image.Resampling.LANCZOS)
        cover.paste(label, ((width - size[0]) // 2, (height - size[1]) // 2))
        output.parent.mkdir(parents=True, exist_ok=True)
        cover.save(
            output, format="PNG", save_all=True, append_images=[frame],
            duration=[50, 9900], loop=1,
        )
