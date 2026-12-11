"""Local template alignment and page accounting for scanned papers."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
from pdf2image import convert_from_bytes

from schemas.exam_template import AlignmentSettings, ConfirmedTemplate, TemplatePage
from schemas.ocr_evidence import NormalizedBoundingBox


DPI = 100
MAX_RENDER_SECONDS = 90


@dataclass
class PageMatch:
    homography: np.ndarray | None
    inliers: int = 0
    matches: int = 0
    transform_kind: str | None = None

    @property
    def fraction(self) -> float:
        return self.inliers / self.matches if self.matches else 0.0

    def eligible(self, settings: AlignmentSettings) -> bool:
        return (self.homography is not None and self.inliers >= settings.min_inliers
                and self.fraction >= settings.min_inlier_fraction)


@dataclass
class AlignedPage:
    scan_index: int
    template_index: int
    warped: np.ndarray
    transform: np.ndarray
    scan_shape: tuple[int, int]
    regions: list[dict]
    blank: np.ndarray | None = None


def hash_manifest(template: ConfirmedTemplate) -> str:
    metadata = template.model_dump(exclude={'manifest_sha256'})
    return sha256(json.dumps(metadata, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                             allow_nan=False).encode()).hexdigest()


def read_template(path: Path) -> tuple[ConfirmedTemplate, bytes]:
    with path.open('rb') as stream:
        data = stream.read(262_145)
    if len(data) > 262_144:
        raise ValueError('The template manifest exceeds its size limit.')
    template = ConfirmedTemplate.model_validate_json(data)
    if template.manifest_sha256 != hash_manifest(template):
        raise ValueError('The confirmed template manifest hash differs.')
    if Path(template.blank_pdf).name != template.blank_pdf:
        raise ValueError('The blank PDF must be beside the template manifest.')
    blank_path = path.parent / template.blank_pdf
    if blank_path.is_symlink() or blank_path.resolve().parent != path.parent.resolve():
        raise ValueError('The blank PDF path leaves the template directory.')
    with blank_path.open('rb') as stream:
        blank = stream.read(25 * 1024 * 1024 + 1)
    if len(blank) > 25 * 1024 * 1024 or sha256(blank).hexdigest() != template.blank_pdf_sha256:
        raise ValueError('The blank PDF differs from the confirmed template or exceeds its size limit.')
    return template, blank


def render_pages(pdf: bytes) -> list[np.ndarray]:
    images = convert_from_bytes(pdf, dpi=DPI, size=1500, last_page=51, timeout=MAX_RENDER_SECONDS, thread_count=1)
    try:
        if len(images) > 50:
            raise ValueError('Template alignment supports up to 50 pages per PDF.')
        return [np.array(image.convert('RGB')) for image in images]
    finally:
        for image in images:
            image.close()


def page_fingerprint(pixels: np.ndarray) -> str:
    digest = sha256(f'{pixels.shape}:'.encode('ascii'))
    digest.update(pixels.tobytes())
    return digest.hexdigest()


def _features(image, detector):
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    return detector.detectAndCompute(gray, None)


def _ruling_rows(image: np.ndarray) -> list[int]:
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    kernel = np.ones((1, max(1, round(width * .35))), np.uint8)
    strokes = cv2.morphologyEx((gray < 178).astype(np.uint8), cv2.MORPH_OPEN, kernel)
    rows = np.flatnonzero(strokes.sum(axis=1) > width * .36)
    rows = rows[(rows >= height * .21) & (rows <= height * .83)]
    return [round(float(group.mean())) for group in np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1)
            if len(group)]


def _ruling_agreement(scan: np.ndarray, expected: list[int], shape: tuple[int, int],
                      transform: np.ndarray) -> tuple[int, int]:
    height, width = shape
    warped = cv2.warpPerspective(scan, transform, (width, height), borderValue=(255, 255, 255))
    observed = _ruling_rows(warped)
    tolerance = max(2, round(height * .0055))
    residuals = []
    for row in expected:
        if not observed:
            break
        nearest = min(range(len(observed)), key=lambda index: abs(observed[index] - row))
        if abs(observed[nearest] - row) <= tolerance:
            residuals.append(abs(observed.pop(nearest) - row))
    return len(residuals), -sum(residuals)


def _match(scan, blank, scan_image, blank_image, matcher) -> PageMatch:
    scan_keys, scan_descriptors = scan
    blank_keys, blank_descriptors = blank
    if scan_descriptors is None or blank_descriptors is None or len(blank_descriptors) < 2:
        return PageMatch(None)
    good = [pair[0] for pair in matcher.knnMatch(scan_descriptors, blank_descriptors, k=2)
            if len(pair) == 2 and pair[0].distance < .75 * pair[1].distance]
    # A printed feature contributes at most one correspondence to the fit.
    by_target = {match.trainIdx: match for match in sorted(good, key=lambda match: -match.distance)}
    good = sorted(by_target.values(), key=lambda match: match.queryIdx)
    if len(good) < 4:
        return PageMatch(None, matches=len(good))
    points = np.float32([scan_keys[item.queryIdx].pt for item in good])
    targets = np.float32([blank_keys[item.trainIdx].pt for item in good])
    transform, inside = cv2.findHomography(points, targets, cv2.RANSAC, 4.0)
    inliers = int(inside.sum()) if inside is not None else 0
    if transform is None or inside is None or inliers < 4 or not np.isfinite(transform).all():
        return PageMatch(None, inliers, len(good))
    blank_area = blank_image.shape[0] * blank_image.shape[1]
    inlier_mask = inside.ravel().astype(bool)
    support = cv2.contourArea(cv2.convexHull(targets[inlier_mask]))
    transform_kind = 'homography'
    if inliers >= 8 and inliers / len(good) >= .2:
        ruling = _ruling_rows(blank_image)
    else:
        ruling = []
    if len(ruling) >= 8:
        shape = blank_image.shape[:2]
        agreement = _ruling_agreement(scan_image, ruling, shape, transform)
        if agreement != (len(ruling), 0):
            # Compare a restricted fit against the same independent printed
            # ruling. It can be steadier when text spans a narrow strip.
            affine, _ = cv2.estimateAffinePartial2D(
                points[inlier_mask], targets[inlier_mask], method=cv2.RANSAC, ransacReprojThreshold=4.0,
            )
            if affine is not None:
                restricted = np.vstack([affine, [0, 0, 1]])
                alternative = _ruling_agreement(scan_image, ruling, shape, restricted)
                if alternative > agreement:
                    transform = restricted
                    agreement = alternative
                    prediction = cv2.transform(points.reshape(-1, 1, 2), affine).reshape(-1, 2)
                    inliers = int(np.count_nonzero(np.linalg.norm(prediction - targets, axis=1) <= 4.0))
                    transform_kind = 'restricted_affine'
        if support < .04 * blank_area and agreement[0] < .75 * len(ruling):
            return PageMatch(None, inliers, len(good))
    elif support < .04 * blank_area:
        return PageMatch(None, inliers, len(good))
    height, width = scan_image.shape[:2]
    corners = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    warped = cv2.perspectiveTransform(corners.reshape(-1, 1, 2), transform).reshape(-1, 2)
    area_ratio = cv2.contourArea(warped, oriented=True) / blank_area
    if (not np.isfinite(warped).all() or not cv2.isContourConvex(warped)
            or not .4 <= area_ratio <= 1.65):
        return PageMatch(None, inliers, len(good))
    return PageMatch(transform, inliers, len(good), transform_kind)


def pair_matches(scans: list[np.ndarray], blanks: list[np.ndarray]) -> list[list[PageMatch]]:
    detector = cv2.ORB_create(nfeatures=1800)
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    scan_features = [_features(image, detector) for image in scans]
    blank_features = [_features(image, detector) for image in blanks]
    return [[_match(scan, blank, scans[i], blanks[j], matcher)
             for j, blank in enumerate(blank_features)] for i, scan in enumerate(scan_features)]


def pick_template_page(inlier_counts, minimum_margin):
    """Return a zero-based template page only when a match has a clear lead."""
    ranked = sorted(enumerate(inlier_counts), key=lambda entry: entry[1], reverse=True)
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    return ranked[0][0] if ranked[0][1] - runner_up >= minimum_margin else None


def _box_pixels(box: NormalizedBoundingBox, height: int, width: int) -> tuple[int, int, int, int]:
    left, top = round(box.x * width), round(box.y * height)
    right, bottom = round((box.x + box.width) * width), round((box.y + box.height) * height)
    right, bottom = min(right, width), min(bottom, height)
    if right <= left or bottom <= top:
        raise ValueError('One template region is too small at the selected render resolution.')
    return left, top, right, bottom


def _ink(warped: np.ndarray, blank: np.ndarray, layout: TemplatePage,
         settings: AlignmentSettings) -> tuple[list[dict], float, list[int] | None]:
    height, width = blank.shape[:2]
    copied = cv2.medianBlur(cv2.cvtColor(warped, cv2.COLOR_RGB2GRAY), 3)
    printed = cv2.cvtColor(blank, cv2.COLOR_RGB2GRAY)
    ink = (copied < 160) & (printed.astype(np.int16) - copied.astype(np.int16) > 50)
    print_margin = cv2.dilate((printed < 180).astype(np.uint8), np.ones((5, 5), dtype=np.uint8))
    ink &= print_margin == 0
    excluded = np.zeros((height, width), dtype=bool)
    # Page-edge scanner shadows and outside-sheet pixels do not count as answers.
    border = max(1, round(min(height, width) * .02))
    excluded[:border, :] = excluded[-border:, :] = True
    excluded[:, :border] = excluded[:, -border:] = True
    for box in layout.identity_regions:
        left, top, right, bottom = _box_pixels(box, height, width)
        excluded[top:bottom, left:right] = True
    regions = []
    for region in layout.regions:
        left, top, right, bottom = _box_pixels(region.box, height, width)
        crop = ink[top:bottom, left:right]
        fraction = float(crop.mean())
        missing_cells = []
        for number, box in enumerate(region.required_ink_boxes, 1):
            x1, y1, x2, y2 = _box_pixels(box, height, width)
            if float(ink[y1:y2, x1:x2].mean()) <= settings.max_blank_fraction:
                missing_cells.append(number)
        entry = {'question_number': region.question_number, 'pixels': [left, top, right, bottom],
                 'ink_fraction': fraction, 'blank': fraction <= settings.max_blank_fraction,
                 'empty_response_cells': missing_cells}
        if region.choice_rows:
            choices = []
            for number, options in region.choice_rows:
                boxes = [_box_pixels(box, height, width) for box in options]
                counts = [int(ink[y1:y2, x1:x2].sum()) for x1, y1, x2, y2 in boxes]
                for x1, y1, x2, y2 in boxes:
                    excluded[y1:y2, x1:x2] = True
                choices.append({'number': number, 'ink': counts, 'pixels': [min(r[0] for r in boxes),
                                boxes[0][1], max(r[2] for r in boxes), boxes[-1][3]]})
            entry['choice_rows'] = choices
        regions.append(entry)
        excluded[top:bottom, left:right] = True
    outside = ink & ~excluded
    fraction = float(np.count_nonzero(outside) / ink.size)
    if fraction <= settings.max_overflow_fraction:
        return regions, fraction, None
    x, y, width, height = cv2.boundingRect(outside.astype(np.uint8))
    return regions, fraction, [x, y, x + width, y + height]


def verify_pages(scans: list[np.ndarray], blanks: list[np.ndarray], layouts: list[TemplatePage],
                 settings: AlignmentSettings) -> tuple[dict, list[AlignedPage]]:
    try:
        from scipy.optimize import linear_sum_assignment
    except ImportError as error:
        raise ValueError('Template mode requires SciPy in its local environment.') from error
    if not scans or not blanks or len(blanks) != len(layouts):
        raise ValueError('Supply scan pages and a layout for each blank page.')
    started = perf_counter()
    matches = pair_matches(scans, blanks)
    candidates = np.array([[match.inliers if match.eligible(settings) else 0
                            for match in row] for row in matches])
    scan_indices, template_indices = linear_sum_assignment(candidates, maximize=True)
    selected = {int(i): int(j) for i, j in zip(scan_indices, template_indices) if candidates[i, j]}
    winners = [pick_template_page(row, settings.min_inlier_margin) for row in candidates]

    reasons = set()
    if len(scans) != len(blanks):
        reasons.add('page_count_mismatch')
    repeated = [index for index in range(len(blanks)) if winners.count(index) > 1]
    if repeated:
        reasons.add('duplicate_page')
    absent = sorted(set(range(len(blanks))) - {value for value in winners if value is not None})
    if absent:
        reasons.add('missing_page')
    if any(winner is None for winner in winners):
        reasons.add('low_or_ambiguous_alignment')
    if len(scans) == len(blanks) and not repeated and not absent and winners != list(range(len(blanks))):
        reasons.add('shuffled_pages')

    pages, aligned = [], []
    for i, winner in enumerate(winners):
        row = {'scan_page': i + 1, 'template_page': None, 'inlier_count': None,
               'alignment_score': None, 'regions': [], 'overflow_fraction': None}
        best = max(range(len(blanks)), key=lambda index: matches[i][index].inliers)
        if matches[i][best].matches:
            row['candidate_template_page'] = best + 1
            row['candidate_inliers'] = matches[i][best].inliers
            row['candidate_alignment_score'] = matches[i][best].fraction
        j = selected.get(i)
        if j is not None:
            score = matches[i][j]
            row.update(template_page=j + 1, inlier_count=score.inliers, alignment_score=score.fraction,
                       transform_kind=score.transform_kind)
        if j is not None and j == winner:
            blank = blanks[j]
            height, width = blank.shape[:2]
            warped = cv2.warpPerspective(scans[i], score.homography, (width, height),
                                         borderValue=(255, 255, 255))
            regions, overflow, pixels = _ink(warped, blank, layouts[j], settings)
            row.update(regions=regions, overflow_fraction=overflow, overflow_pixels=pixels)
            aligned.append(AlignedPage(i, j, warped, score.homography, scans[i].shape[:2], regions, blank))
            if any(region['empty_response_cells'] for region in regions):
                reasons.add('response_cell_unconfirmed')
            if overflow > settings.max_overflow_fraction:
                reasons.add('overflow_ink')
        else:
            reasons.add('low_or_ambiguous_alignment')
        pages.append(row)
    return ({'verdict': 'needs-confirm' if reasons else 'auto-pass', 'reasons': sorted(reasons),
             'pages': pages, 'missing_template_pages': [index + 1 for index in absent],
             'duplicated_template_pages': [index + 1 for index in repeated],
             'elapsed_seconds': round(perf_counter() - started, 6)}, aligned)


def source_box(page: AlignedPage, pixels: list[int]) -> dict[str, float]:
    left, top, right, bottom = pixels
    corners = np.float32([[left, top], [right, top], [right, bottom], [left, bottom]])
    inverse = np.linalg.inv(page.transform)
    scan = cv2.perspectiveTransform(corners.reshape(-1, 1, 2), inverse).reshape(-1, 2)
    if not np.isfinite(scan).all():
        raise ValueError('The projected answer region is invalid.')
    height, width = page.scan_shape
    lo = np.clip(scan.min(axis=0) / [width, height], 0, 1)
    hi = np.clip(scan.max(axis=0) / [width, height], 0, 1)
    if any(hi <= lo):
        raise ValueError('The projected answer region falls outside the original scan.')
    return {'x': float(lo[0]), 'y': float(lo[1]), 'width': float(hi[0] - lo[0]),
            'height': float(hi[1] - lo[1])}
