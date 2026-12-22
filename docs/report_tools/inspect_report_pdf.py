from pathlib import Path
import json
import pypdfium2 as pdfium
from pypdf import PdfReader
from PIL import Image, ImageOps, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "work" / "product_discovery_report_20261015"
PDF = WORK / "report-word-qa.pdf"
RENDER = WORK / "render"
RENDER.mkdir(exist_ok=True)
reader = PdfReader(PDF)
pdf = pdfium.PdfDocument(str(PDF))
summaries=[]
thumbs=[]
for i,page in enumerate(pdf):
    image=page.render(scale=1.7).to_pil().convert("RGB")
    target=RENDER / ("page-%02d.png"%(i+1))
    image.save(target)
    text=reader.pages[i].extract_text() or ""
    (RENDER/("page-%02d.txt"%(i+1))).write_text(text,encoding="utf-8")
    summaries.append({"page":i+1,"chars":len(text),"start":text[:110].replace("\n"," "),"end":text[-100:].replace("\n"," ")})
    thumb=image.copy()
    thumb.thumbnail((510,660))
    tile=Image.new("RGB",(540,700),"#e8ebef")
    tile.paste(thumb,((540-thumb.width)//2,25))
    ImageDraw.Draw(tile).text((15,8),"Page "+str(i+1),fill="black")
    thumbs.append(tile)
for group in range((len(thumbs)+3)//4):
    sheet=Image.new("RGB",(1080,1400),"#d4d9df")
    for n,tile in enumerate(thumbs[group*4:group*4+4]):
        sheet.paste(tile,((n%2)*540,(n//2)*700))
    sheet.save(RENDER/("contact-%02d.png"%(group+1)))
(WORK/"page-audit.json").write_text(json.dumps(summaries,ensure_ascii=False,indent=2),encoding="utf-8")
print(json.dumps(summaries,ensure_ascii=False))
