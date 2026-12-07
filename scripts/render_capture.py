#!/usr/bin/env python3
"""Turn a saved terminal output (colors included) into the image EVIDENCIES.md shows.

``rich`` replays the text into an SVG terminal window; a headless Chrome takes
the picture. Needs ``rich`` and ``playwright`` (with a Chrome installed).

Usage::

    render_capture.py <capture.txt> <image.png> [--title "window title"]
"""

import argparse
import asyncio
import pathlib
import tempfile

from playwright.async_api import async_playwright
from rich.console import Console
from rich.text import Text


def to_svg(raw: str, title: str, width: int = 112) -> str:
    """Replay ``raw`` (with ANSI colors) in a terminal ``width`` columns wide."""
    with open("/dev/null", "w") as sink:
        console = Console(
            record=True, width=width, force_terminal=True, color_system="truecolor", file=sink
        )
        console.print(Text.from_ansi(raw.rstrip()))
        return console.export_svg(title=title)


async def to_png(svg: str, target: pathlib.Path) -> None:
    """Photograph the SVG at twice the pixel density."""
    with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False) as handle:
        handle.write(svg)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome", args=["--no-sandbox"])
        page = await browser.new_page(device_scale_factor=2)
        await page.goto(pathlib.Path(handle.name).as_uri())
        await (await page.query_selector("svg")).screenshot(path=str(target))
        await browser.close()
    pathlib.Path(handle.name).unlink()


def main() -> None:
    """Parse the command line and render one capture."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("capture", type=pathlib.Path)
    parser.add_argument("image", type=pathlib.Path)
    parser.add_argument("--title", default="")
    args = parser.parse_args()
    svg = to_svg(args.capture.read_text(), args.title or args.capture.stem)
    asyncio.run(to_png(svg, args.image))
    print(f"wrote {args.image}")


if __name__ == "__main__":
    main()
