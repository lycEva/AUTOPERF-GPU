"""Build an intermediate DOCX from a trusted, locally generated GPU report."""
import sys, io, re, base64
from pathlib import Path
from lxml import html
from docx import Document
from docx.shared import Mm, Pt, RGBColor
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT

src, dst = map(Path,sys.argv[1:3])
if dst.exists() or dst.suffix.lower()!='.docx':
    raise ValueError('Use a new .docx intermediate path')
tree=html.fromstring(src.read_text(encoding='utf-8-sig'))
doc=Document()
sec=doc.sections[0]
sec.page_height,sec.page_width=Mm(297),Mm(210)
sec.top_margin=sec.bottom_margin=Mm(18)
sec.left_margin=sec.right_margin=Mm(16)
normal=doc.styles['Normal']
normal.font.name='Times New Roman'
normal.font.size=Pt(12)
normal.paragraph_format.space_after=Pt(0)
normal.paragraph_format.line_spacing=1
def node(tagname,**attrs):
    el=OxmlElement('w:'+tagname)
    for k,v in attrs.items():el.set(qn('w:'+k),str(v))
    return el

def text(e):
    return (e.text or '')+''.join(('\n' if c.tag=='br' else '' if c.get('class')=='back' else text(c))+(c.tail or '') for c in e)

ids={e.get('id'):i+1 for i,e in enumerate(tree.xpath('//*[@id]'))}
def font(p,t,size=12,bold=False,face='宋体',anchor=None):
    r=p.add_run(t)
    r.font.name='Times New Roman'
    r.font.size=Pt(size)
    r.font.bold=bold
    r._element.rPr.rFonts.set(qn('w:eastAsia'),face)
    r.font.color.rgb=RGBColor.from_string('164D8B' if anchor else '000000')
    if anchor:
        link=node('hyperlink',anchor='gpum'+str(ids[anchor]))
        link.append(r._r)
        p._p.append(link)
    return r
def para(t,size=12,b=False,face='宋体',line=17,before=2,indent=0,center=False,keep=False):
    p=doc.add_paragraph()
    f=p.paragraph_format
    f.space_before=Pt(before)
    f.line_spacing=Pt(line)
    f.keep_with_next=keep
    if keep:f.keep_together=True
    f.first_line_indent=Pt(indent)
    p.alignment=1 if center else 0
    font(p,t,size,b,face)
    return p
def table(el):
    rows=el.xpath('./thead/tr|./tbody/tr|./tr')
    n=len(rows[0])
    widths=[float(c.get('style').split(':')[1].strip('%; ')) for c in el.xpath('./colgroup/col')] or [100/n]*n
    t=doc.add_table(rows=len(rows),cols=n)
    t.autofit=False
    props=t._tbl.tblPr
    borders=node('tblBorders')
    for side in ['top','bottom','left','right','insideH','insideV']:
        borders.append(node(side,val='single',sz=4,color='4874CB'))
    props.append(borders)
    mar=node('tblCellMar')
    for side in ['top','bottom','left','right']:mar.append(node(side,w=28,type='dxa'))
    props.append(mar)
    for j,x in enumerate(widths):t.columns[j].width=Mm(177*x/100)
    cells=t._cells
    skip=set()
    for i,row in enumerate(rows):
        rp=t.rows[i]._tr.get_or_add_trPr()
        rp.append(node('cantSplit'))
        if i==0:rp.append(node('tblHeader'))
        j=0
        for c in row:
            while (i,j) in skip:j+=1
            cell=cells[i*n+j]
            cell.width=Mm(177*widths[j]/100)
            cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if c.tag=='th':cell._tc.get_or_add_tcPr().append(node('shd',fill='91ABDF'))
            p=cell.paragraphs[0]
            p.alignment=1
            p.paragraph_format.line_spacing=Pt(12 if n>=9 else 15)
            links=c.xpath('.//a[starts-with(@href,"#")]')
            anchor=links[0].get('href')[1:] if links else None
            font(p,text(c).strip(),8.5 if n>=9 else 10.5,i==0,anchor=anchor)
            span=int(c.get('rowspan','1'))
            if span>1:
                cell.merge(cells[(i+span-1)*n+j])
                for k in range(1,span):skip.add((i+k,j))
            j+=1
def walk(e,page=False):
    tag=e.tag
    classes=e.get('class','').split()
    page=page or 'newpage' in classes
    if tag=='table':
        table(e)
        return
    if tag=='img':
        prefix,raw=e.get('src','').split(',',1)
        if prefix!='data:image/png;base64':raise ValueError('Expected embedded PNG')
        p=doc.add_paragraph()
        p.alignment=1
        p.paragraph_format.line_spacing=1
        blob=base64.b64decode(raw,validate=True)
        pic=p.add_run().add_picture(io.BytesIO(blob),width=Mm(143))
        if pic.height>Mm(51):
            pic.width=round(pic.width*Mm(51)/pic.height)
            pic.height=Mm(51)
        return
    if tag in ['h2','h3','h4','h5','p']:
        s=text(e).strip()
        if not s:return
        if tag.startswith('h'):
            sz={'h2':16,'h3':14}.get(tag,12)
            bullet='bullet' in classes
            p=para(('■　' if bullet else '')+s,sz,False,'黑体',sz+6,5,24 if bullet else 0,keep=True)
            p._p.get_or_add_pPr().append(node('outlineLvl',val=int(tag[1])-2))
            parent=e.getparent()
            if parent.get('id') and parent[0] is e:
                k=ids[parent.get('id')]
                p._p.insert(1,node('bookmarkStart',id=k,name='gpum'+str(k)))
                p._p.append(node('bookmarkEnd',id=k))
        elif e.getparent().tag=='figure' or 'params' in classes:
            p=para(s,10.5,line=14,before=2,keep=True)
        else:
            p=para(s,indent=24)
        if page:p.paragraph_format.page_break_before=True
        return
    if tag not in ['main','section','div','figure']:raise ValueError('Unsupported report element '+str(tag))
    for i,c in enumerate(e):
        walk(c,page and i==0)
para(text(tree.xpath('//header/h1')[0]),26,True,line=43,before=185,center=True)
para(text(tree.xpath('//header/div[@class="date"]')[0]),15,True,line=25,before=245,center=True)
walk(tree.xpath('//main')[0],True)
if len(doc.inline_shapes)!=len(tree.xpath('//main//img')):raise ValueError('Image mismatch')
doc.save(dst)
print('tables',len(doc.tables),'images',len(doc.inline_shapes))

