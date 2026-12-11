"""Per-page analysis and reversible image preprocessing; originals are read-only."""
import math
import pymupdf as fitz
import numpy as np
from .schema import PageKind, Token

MAX_PAGES = 100
MAX_PIXELS = 25_000_000


def text_reasonable(text):
    nonspace = [c for c in text if not c.isspace()]
    return (len(nonspace) >= 30 and sum(c.isalnum() for c in nonspace) / len(nonspace) > .45
            and sum(c == '\ufffd' or ord(c) < 32 for c in nonspace) / len(nonspace) < .03)


def analyze_page(page):
    text = page.get_text()
    rect = page.rect
    # Union image rectangles: overlap must not inflate raster coverage.
    rects = [fitz.Rect(x['bbox']) & rect for x in page.get_image_info()]
    xs = sorted({rect.x0, rect.x1, *(r.x0 for r in rects), *(r.x1 for r in rects)})
    area = 0.0
    for left, right in zip(xs, xs[1:]):
        intervals = sorted((r.y0, r.y1) for r in rects if r.x0 < right and r.x1 > left)
        end = rect.y0
        for y0, y1 in intervals:
            area += max(0, y1 - max(y0, end)) * (right-left)
            end = max(end, y1)
    coverage = area / max(rect.get_area(), 1)
    good = text_reasonable(text)
    if good:
        kind = PageKind.MIXED if coverage > .25 else PageKind.TEXT
    elif coverage > .1:
        kind = PageKind.SCANNED
    else:
        kind = PageKind.LOW_QUALITY
    tokens = [Token(w[4], [w[0]/rect.width, w[1]/rect.height, w[2]/rect.width, w[3]/rect.height],
                    None, 'pdf-text', page.number+1) for w in page.get_text('words')]
    return kind, tokens, {'embedded_chars': len(text), 'text_reasonable': good, 'image_coverage': round(coverage, 4)}


def render(page, dpi=300):
    from PIL import Image
    scale = dpi/72
    scale = min(scale, math.sqrt(MAX_PIXELS/max(page.rect.get_area(), 1)))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes('RGB', (pix.width, pix.height), pix.samples)


def quality(image):
    import cv2
    gray = np.array(image.convert('L'))
    return {'contrast': round(float(gray.std()), 2), 'sharpness': round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2),
            'width': image.width, 'height': image.height}


def enhance(image):
    """Conservative retry only; CLAHE + light denoise. No destructive thresholding."""
    import cv2
    from PIL import Image
    gray = np.array(image.convert('L'))
    if gray.std() < 48:
        gray = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8)).apply(gray)
    gray = cv2.fastNlMeansDenoising(gray, h=3)
    return Image.fromarray(gray).convert('RGB')


def deskew(image):
    """Small-angle correction, homogeneous transform maps original to working image."""
    import cv2
    from PIL import Image
    gray = np.array(image.convert('L'))
    edges = cv2.Canny(gray, 80, 180)
    lines = cv2.HoughLinesP(edges, 1, np.pi/1800, 100, minLineLength=image.width//5, maxLineGap=20)
    angles = [] if lines is None else [math.degrees(math.atan2(y2-y1, x2-x1)) for x1,y1,x2,y2 in np.asarray(lines).reshape(-1,4) if abs(y2-y1) < abs(x2-x1)*.1]
    angle = float(np.median(angles)) if angles else 0
    matrix = np.eye(3)
    if .4 < abs(angle) <= 4:
        matrix[:2] = cv2.getRotationMatrix2D((image.width/2, image.height/2), angle, 1)
        output = cv2.warpAffine(np.array(image), matrix[:2], image.size, borderValue=(255,255,255))
        return Image.fromarray(output), matrix, angle
    return image, matrix, 0


def restore_boxes(tokens, matrix, original_size, working_size):
    inverse = np.linalg.inv(matrix)
    ow, oh = original_size
    ww, wh = working_size
    for token in tokens:
        x0,y0,x1,y1 = token.box
        points = inverse @ np.array([[x0*ww,x1*ww,x1*ww,x0*ww], [y0*wh,y0*wh,y1*wh,y1*wh], [1,1,1,1]])
        token.box = [max(0,float(points[0].min()/ow)),max(0,float(points[1].min()/oh)),
                     min(1,float(points[0].max()/ow)),min(1,float(points[1].max()/oh))]
    return tokens

