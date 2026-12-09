#!/usr/bin/env python3
"""Draws assets/icon.png: three stacked terminal cards (Claude, Codex, Grok)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

S = 4                      # supersampling factor
W = 1024 * S
OUT = Path(__file__).resolve().parent / 'icon.png'


def rounded(draw, box, radius, fill):
    draw.rounded_rectangle([int(v) for v in box], radius=int(radius), fill=fill)


def vertical_gradient(size, top, bottom):
    gradient = Image.new('RGB', (1, 256))
    for y in range(256):
        t = y / 255
        gradient.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return gradient.resize(size)


def main():
    canvas = Image.new('RGBA', (W, W), (0, 0, 0, 0))
    # Tile: macOS icon grid, 824 of 1024 with a soft drop shadow.
    tile = (100 * S, 100 * S, 924 * S, 924 * S)
    shadow = Image.new('RGBA', (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((tile[0], tile[1] + 18 * S, tile[2], tile[3] + 18 * S), radius=185 * S, fill=(0, 0, 0, 120))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(22 * S)))
    mask = Image.new('L', (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle(tile, radius=185 * S, fill=255)
    background = vertical_gradient((W, W), (44, 41, 38), (22, 21, 20)).convert('RGBA')
    canvas.paste(background, (0, 0), mask)
    draw = ImageDraw.Draw(canvas)

    # Three cards, back to front: Grok slate, Codex green, Claude terracotta.
    cards = [((92, 95, 108), (297, 227)), ((40, 140, 112), (232, 307)), ((214, 116, 82), (167, 387))]
    width, height, radius = 560 * S, 410 * S, 70 * S
    for index, (color, (x, y)) in enumerate(cards):
        x, y = x * S, y * S
        card_shadow = Image.new('RGBA', (W, W), (0, 0, 0, 0))
        ImageDraw.Draw(card_shadow).rounded_rectangle((x, y + 14 * S, x + width, y + height + 14 * S), radius=radius, fill=(0, 0, 0, 110))
        canvas.alpha_composite(card_shadow.filter(ImageFilter.GaussianBlur(16 * S)))
        draw = ImageDraw.Draw(canvas)
        rounded(draw, (x, y, x + width, y + height), radius, color + (255,))
        # Title-bar dots on every card, a faint top highlight for depth.
        highlight = tuple(min(255, c + 26) for c in color) + (255,)
        rounded(draw, (x, y, x + width, y + 92 * S), radius, highlight)
        draw.rectangle((x, y + 60 * S, x + width, y + 92 * S), fill=color + (255,))
        for dot in range(3):
            cx, cy = x + (62 + dot * 44) * S, y + 48 * S
            draw.ellipse((cx - 13 * S, cy - 13 * S, cx + 13 * S, cy + 13 * S), fill=(255, 255, 255, 95))
        if index == len(cards) - 1:
            # Prompt on the front card: a chevron and a cursor.
            cream = (250, 244, 234, 255)
            px, py = x + 120 * S, y + 175 * S
            draw.line([(px, py), (px + 95 * S, py + 80 * S), (px, py + 160 * S)], fill=cream, width=46 * S, joint='curve')
            for end in [(px, py), (px, py + 160 * S)]:
                draw.ellipse((end[0] - 23 * S, end[1] - 23 * S, end[0] + 23 * S, end[1] + 23 * S), fill=cream)
            rounded(draw, (px + 165 * S, py + 128 * S, px + 335 * S, py + 172 * S), 22 * S, cream)
    canvas.resize((1024, 1024), Image.LANCZOS).save(OUT)
    print(OUT)


if __name__ == '__main__':
    main()
