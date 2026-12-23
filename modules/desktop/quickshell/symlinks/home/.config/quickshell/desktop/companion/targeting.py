"""Visible label targeting for Pip. All positions are Hyprland logical pixels."""

import json
import re
import shutil


def words(text):
    return re.findall(r'\w+', text.casefold())


def locate(tsv, label):
    wanted = words(label)
    if not wanted or len(wanted) > 16:
        raise ValueError('Name a short visible label.')
    lines = {}
    for row in tsv.splitlines():
        fields = row.split('\t', 11)
        if len(fields) != 12 or fields[0] != '5':
            continue
        x, y, width, height = map(int, fields[6:10])
        for word in words(fields[11]):
            lines.setdefault(tuple(fields[1:5]), []).append(
                (word, float(fields[10]), x, y, x + width, y + height)
            )
    matches = []
    for line in lines.values():
        for i in range(len(line) - len(wanted) + 1):
            part = line[i : i + len(wanted)]
            if [item[0] for item in part] == wanted:
                matches.append(part)
    if len(matches) > 1:
        raise ValueError('Several matches. Say a longer label.')
    if not matches or min(item[1] for item in matches[0]) < 55:
        raise ValueError('I couldn’t read that label. Try a different visible phrase.')
    part = matches[0]
    return (min(w[2] for w in part) + max(w[4] for w in part)) // 2, (
        min(w[3] for w in part) + max(w[5] for w in part)
    ) // 2


def capture(run, rect):
    x, y, width, height = rect
    code, image, _ = run(
        ['grim', '-s', '1', '-g', f'{x},{y} {width}x{height}', '-t', 'ppm', '-']
    )
    if code or not image:
        raise ValueError('Could not capture the target.')
    return image


def find(run, label, monitor, window):
    left, top = monitor['x'], monitor['y']
    width, height = monitor['width'], monitor['height']
    if monitor['transform'] % 2:
        width, height = height, width
    width, height = round(width / monitor['scale']), round(height / monitor['scale'])
    wx, wy = window['at']
    ww, wh = window['size']
    x, y = max(left, wx), max(top, wy)
    w, h = min(left + width, wx + ww) - x, min(top + height, wy + wh) - y
    if w <= 0 or h <= 0:
        raise ValueError('Focus a visible window first.')
    image = capture(run, (x, y, w, h))
    code, tsv, _ = run(
        ['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'], data=image
    )
    if code:
        raise ValueError('Text recognition failed.')
    dx, dy = locate(tsv.decode(), label)
    px, py = x + dx, y + dy
    if not (12 <= dx < w - 12 and 8 <= dy < h - 8):
        raise ValueError('The label is too close to the window edge.')
    marker = dict(
        output=monitor['name'],
        x=round(1000 * (px - left) / width),
        y=round(1000 * (py - top) / height),
    )
    # Compare a strip inside the hollow marker against the original frame.
    header = f'P6\n{w} {h}\n255\n'.encode()
    if not image.startswith(header) or len(image) != len(header) + 3 * w * h:
        raise ValueError('Unexpected screenshot dimensions.')
    start = len(header) + 3 * ((dy - 8) * w + dx - 12)
    patch = b'P6\n24 16\n255\n' + b''.join(
        image[start + i * 3 * w : start + i * 3 * w + 72] for i in range(16)
    )
    return marker, (px, py, patch)


def click(run, target, focused):
    if not shutil.which('wlrctl'):
        raise ValueError('Install wlrctl to click.')
    x, y, patch = target
    if capture(run, (x - 12, y - 8, 24, 16)) != patch or not focused():
        raise ValueError('The target changed. No click sent.')
    code, _, _ = run(
        ['hyprctl', 'dispatch', f'hl.dsp.cursor.move({{ x = {x}, y = {y} }})']
    )
    if code:
        raise ValueError('Could not move the pointer.')

    code, raw, _ = run(['hyprctl', '-j', 'cursorpos'])
    if code or json.loads(raw) != dict(x=x, y=y) or not focused():
        raise ValueError('Pointer or focus changed. No click sent.')
    code, _, _ = run(['wlrctl', 'pointer', 'click', 'left'])
    if code:
        raise ValueError('Pointer input failed.')
