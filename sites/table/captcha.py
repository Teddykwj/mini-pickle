"""보안문자 그림. 숫자를 글자가 아니라 네모 점으로 그려서, 화면을 글로 읽는 에이전트에게는 보이지 않는다."""

FONT = {
    "0": "01110 10001 10011 10101 11001 10001 01110",
    "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111",
    "3": "11110 00001 00001 01110 00001 00001 11110",
    "4": "00010 00110 01010 10010 11111 00010 00010",
    "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110",
    "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110",
    "9": "01110 10001 10001 01111 00001 00010 01100",
}


def draw(code: str) -> str:
    dots = []
    for i, digit in enumerate(code):
        shapes = [
            f'<rect x="{x * 6}" y="{y * 6}" width="6" height="6"/>'
            for y, row in enumerate(FONT[digit].split())
            for x, dot in enumerate(row)
            if dot == "1"
        ]
        tilt = (-12, 9, -7, 13)[i % 4]
        dots.append(f'<g transform="translate({16 + i * 44} 14) rotate({tilt} 15 21)">{"".join(shapes)}</g>')
    width = 24 + len(code) * 44
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="70" fill="#24523a">'
        f'<rect width="{width}" height="70" fill="#eef4ef"/>{"".join(dots)}'
        f'<path d="M4 50 L{width - 4} 22 M4 18 L{width - 4} 48" stroke="#7d9c86" stroke-width="2" fill="none"/></svg>'
    )
