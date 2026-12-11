"""Build the shipped reference bitmaps from four OFL fonts supplied locally."""
import argparse
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.printed_quantity_ocr import REFERENCE_PATH, normalize_glyph


CHARACTERS = ('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹0123456789'
              'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz<>ξζηµ−+=.،؟')


def build(fonts, output):
    labels, bitmaps, ratios = [], [], []
    for path in fonts:
        for size in (14, 20, 32):
            font = ImageFont.truetype(str(path), size)
            for glyph in CHARACTERS:
                with Image.new('L', (70, 70)) as image:
                    ImageDraw.Draw(image).text((5, 5), glyph, font=font, fill=255)
                    pixels = np.array(image)
                for threshold in (72, 148):
                    mask = pixels > threshold
                    if mask.sum() >= 2:
                        bitmap, ratio = normalize_glyph(mask)
                        labels.append(glyph)
                        bitmaps.append(np.rint(bitmap * 255).astype(np.uint8))
                        ratios.append(ratio)
    np.savez_compressed(output, labels=labels, masks=bitmaps, ratios=ratios)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fonts', type=Path, nargs='+')
    parser.add_argument('--output', type=Path, default=REFERENCE_PATH)
    args = parser.parse_args()
    build(args.fonts, args.output)
