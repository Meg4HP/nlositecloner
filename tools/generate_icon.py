"""Generate the app's copy symbol as PNG, SVG and multi-size Windows ICO."""
from pathlib import Path
from PIL import Image, ImageDraw

ASSETS = Path(__file__).resolve().parents[1] / "assets"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
COLOR = "#18181b"


def main():
    scale = 4
    image = Image.new("RGBA", (256 * scale, 256 * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 256 * scale - 1, 256 * scale - 1),
                           radius=40 * scale, fill=COLOR)
    for bounds in ((96, 48, 200, 176), (56, 88, 160, 216)):
        draw.rectangle(tuple(value * scale for value in bounds),
                       fill=COLOR, outline="white", width=16 * scale)
    master = image.resize((256, 256), Image.Resampling.LANCZOS)
    master.save(ASSETS / "sitecloner.png")
    master.save(ASSETS / "sitecloner.ico", format="ICO", sizes=[(size, size) for size in SIZES])
    (ASSETS / "sitecloner.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">'
        '<rect width="256" height="256" rx="40" fill="#18181b"/>'
        '<g fill="#18181b" stroke="#fff" stroke-width="16">'
        '<path d="M96 48H200V176H96Z"/><path d="M56 88H160V216H56Z"/>'
        '</g></svg>\n', encoding="utf-8")
    print("Copy icon generated: " + ", ".join(str(size) for size in SIZES))


if __name__ == "__main__":
    main()
