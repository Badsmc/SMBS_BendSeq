"""Print a local program identifier as a version 1-L byte QR. No networking."""
from hashlib import sha256
import json


def program_id(program, count=None):
    data = program.to_dict()
    operations = list(data["operations"][:count])
    for op in operations:
        # Diagnostic text, motion logs and contact status are not plan edits.
        for key in ("collision","gauge_sample"):
            op.pop(key,None)
        op["setup"] = {k:v for k,v in op["setup"].items() if k.startswith("folding_")}
    data["operations"] = operations
    raw = json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False)
    return "BS-"+sha256(raw.encode()).hexdigest()[:14].upper()


def _product(a,b):
    value = 0
    while b:
        if b&1:
            value ^= a
        a = (a<<1) ^ (0x11d if a&128 else 0)
        b >>= 1
    return value


def matrix(identifier):
    data = identifier.encode("ascii")
    if len(data)!=17:
        raise ValueError("Expected 17 bytes for version 1-L")
    # Mode, length, 17 bytes, 4-bit terminator, 7 parity bytes.
    bits = "0100"+"00010001"+"".join(f"{n:08b}" for n in data)+"0000"
    words = [int(bits[i:i+8],2) for i in range(0,len(bits),8)]
    parity = [0]*7
    for word in words:
        lead = word ^ parity[0]
        parity = [v ^ _product(lead,g) for v,g in
                  zip(parity[1:]+[0],(127,122,154,164,11,68,117))]
    stream = iter(int(b) for word in words+parity for b in f"{word:08b}")
    cells = [[None]*21 for _ in range(21)]
    for x,y in ((3,3),(17,3),(3,17)):
        for j in range(max(y-4,0),min(y+5,21)):
            for i in range(max(x-4,0),min(x+5,21)):
                cells[j][i] = max(abs(j-y),abs(i-x)) in (0,1,3)
    for i in range(8,13):
        cells[i][6] = cells[6][i] = not i%2
    # Error correction L, fixed mask 0.
    fmt = 0x77c4
    for i in range(15):
        bit = bool(fmt & (1<<i))
        cells[i if i<6 else i+1 if i<8 else i+6][8] = bit
        cells[8][20-i if i<8 else 7 if i==8 else 14-i] = bit
    cells[13][8] = True
    up = True
    for right in (20,18,16,14,12,10,8,5,3,1):
        for y in (range(20,-1,-1) if up else range(21)):
            for x in (right,right-1):
                if cells[y][x] is None:
                    cells[y][x] = bool(next(stream) ^ ((x+y)%2==0))
        up = not up
    return cells


def draw(painter,core,gui,x,y,size,identifier):
    painter.save()
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing,False)
        painter.fillRect(core.QRectF(x,y,size,size),gui.QColor("white"))
        scale = size/29.
        black = gui.QColor("black")
        for j,row in enumerate(matrix(identifier)):
            for i,cell in enumerate(row):
                if cell:
                    painter.fillRect(core.QRectF(x+(i+4)*scale,y+(j+4)*scale,scale,scale),black)
    finally:
        painter.restore()
