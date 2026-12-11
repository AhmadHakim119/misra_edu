"""Recover a missed printed numeral with independent evidence from its answer box."""
from functools import lru_cache
from pathlib import Path
import re

import cv2
import numpy as np


REFERENCE_PATH = Path(__file__).with_name('printed_glyph_references.npz')
GLYPH_SIZE = 20
# Only reconsider OCR reads with a visible short SI unit and no usable number.
# The leading glyph may be absent or mistranscribed as a letter or symbol.
_INCOMPLETE_QUANTITY = re.compile(
    r'(?P<sign>[−–-])?\s*(?:(?:[^\d\s]|\\(?:u[0-9a-fA-F]{4}|[^\d\s]))\s+)?(?P<unit>[AJKNSTVW])'
)


def normalize_glyph(mask):
    """Keep aspect ratio as an independent cue alongside the normalized strokes."""
    rows, columns = np.nonzero(mask)
    crop = mask[rows.min():rows.max() + 1, columns.min():columns.max() + 1]
    thumb = cv2.resize(crop.astype(np.float32), (GLYPH_SIZE, GLYPH_SIZE), interpolation=cv2.INTER_LINEAR)
    return thumb, crop.shape[1] / crop.shape[0]


@lru_cache(maxsize=1)
def _references():
    with np.load(REFERENCE_PATH, allow_pickle=False) as archive:
        return archive['labels'], archive['masks'].astype(np.float32) / 255, archive['ratios']


def _read_printed_glyph(mask):
    labels, templates, ratios = _references()
    observed, ratio = normalize_glyph(mask)
    overlap = np.minimum(templates, observed).sum(axis=(1, 2))
    union = np.maximum(templates, observed).sum(axis=(1, 2))
    scores = overlap / union - .19 * np.abs(np.log(ratio / ratios))
    best = int(scores.argmax())
    label = labels[best]
    # Arabic-Indic and Persian shapes can be identical for the same value.
    if label.isdecimal():
        alternatives = np.array([not item.isdecimal() or int(item) != int(label) for item in labels])
    else:
        alternatives = labels != label
    if scores[best] < .64 or scores[best] - scores[alternatives].max() < .12:
        return None
    return str(label)


def _answer_glyphs(box, blank):
    observed = cv2.cvtColor(box, cv2.COLOR_RGB2GRAY).astype(np.int16)
    printed = cv2.cvtColor(blank, cv2.COLOR_RGB2GRAY).astype(np.int16)
    margin = cv2.dilate((printed < 240).astype(np.uint8), np.ones((7, 7), dtype=np.uint8))
    ink = (observed < 189) & (printed - observed > 50) & (margin == 0)
    red, green, blue = box.astype(np.int16).transpose(2, 0, 1)
    if np.any(ink & (red - green > 32) & (red - blue > 32)):
        return []

    height, width = ink.shape
    _, ids, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8))
    for index, (left, _, stroke_width, stroke_height, area) in enumerate(stats[1:], 1):
        at_edge = left <= .03 * width or left + stroke_width >= .97 * width
        if area < 2 or (at_edge and stroke_height >= .65 * height and stroke_width <= .20 * width):
            ink[ids == index] = False

    rows = np.flatnonzero(ink.any(axis=1))
    if not len(rows):
        return []
    line_height = rows[-1] - rows[0] + 1
    if line_height > .40 * height:
        return []
    columns = np.flatnonzero(ink.any(axis=0))
    separations = np.diff(columns)
    if np.any(separations > 1.5 * line_height):
        return []
    runs = np.split(columns, np.flatnonzero(separations > 2) + 1)
    return [ink[:, run[0]:run[-1] + 1] for run in runs]


def recover_printed_quantity(text, box, blank):
    """Require agreement on the unit and a distinct visual match for every glyph."""
    incomplete = _INCOMPLETE_QUANTITY.fullmatch(text.strip())
    if not incomplete:
        return None
    glyphs = _answer_glyphs(box, blank)
    if len(glyphs) not in (2, 3):
        return None
    unit = incomplete['unit']
    if _read_printed_glyph(glyphs[-1]) != unit:
        return None
    digit = _read_printed_glyph(glyphs[-2])
    if not digit or not digit.isdecimal():
        return None
    sign = ''
    if len(glyphs) == 3:
        if _read_printed_glyph(glyphs[0]) != '−':
            return None
        sign = '−'
    if incomplete['sign'] and not sign:
        return None
    return f'{sign}{digit} {unit}'
