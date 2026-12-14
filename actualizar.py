#!/usr/bin/env python3
"""Build public technical catalog from Nuvola's free MAPA CSV snapshot. No credentials."""
import argparse, csv, hashlib, io, json, pathlib, re, tempfile, urllib.request, unicodedata, datetime
BASE='https://fito.nuvolastudiogroup.com/datos/'
MAPA='https://servicio.mapa.gob.es/regfiweb/Productos/Index'
def norm(s): return re.sub(r'[^a-z0-9]','',unicodedata.normalize('NFKD',str(s)).encode('ascii','ignore').decode().lower())
def field(row,*names):
    m={norm(k):v for k,v in row.items() if k is not None}
    return next((str(m[norm(k)]).strip() for k in names if m.get(norm(k)) not in (None,'')), '')
def read_csv(b):
    csv.field_size_limit(2*1024*1024)
    reader=csv.DictReader(io.StringIO(b.decode('utf-8-sig')),delimiter=';')
    rows=list(reader)
    if not reader.fieldnames or any(None in r for r in rows): raise ValueError('CSV no reconocido o filas mal formadas')
    return rows
def reg(row): return field(row,'num_registro','numero_registro','numero de registro','registro','nº registro')
def make_product(r,version):
    out={'name':field(r,'nombre','nombre comercial','nombre_producto','producto'), 'registration':reg(r),'authorizationHolder':field(r,'titular','titular autorización','titular de la autorización'), 'manufacturer':field(r,'fabricante'), 'activeIngredient':field(r,'sustancias','sustancias activas','materia activa','composicion'), 'formulation':field(r,'formulado','formulacion'), 'authorizationStatus':field(r,'estado','situacion'), 'authorizationExpiry':field(r,'fecha_caducidad','caducidad','fecha caducidad autorizacion'), 'productType':field(r,'funcion','tipo_producto','tipo'), 'concentration':field(r,'concentracion'), 'aliases':field(r,'otros_nombres','otras_denominaciones','denominaciones','otros nombres comerciales','nombres comerciales alternativos'), 'sourceUrl':MAPA,'sourceDate':version, 'raw':r}
    # Preserve distinct rows for duplicate registration IDs. Combine aliases if multiple source columns exist.
    out['aliases']=' | '.join(dict.fromkeys(x for x in [out['aliases'],field(r,'otros_nombres'),field(r,'otras_denominaciones'),field(r,'importaciones_paralelas')] if x))
    out['labelRef']=field(r,'url_etiqueta','etiqueta','enlace_ficha','url_ficha')
    if not out['labelRef'].startswith('https://'): out['labelRef']=''
    return {k:v for k,v in out.items() if v not in ('',None)}
def fetch(name):
    req=urllib.request.Request(BASE+name,headers={'User-Agent':'AGROVINADEROS-Catalogo/4.6','Accept':'*/*'})
    with urllib.request.urlopen(req,timeout=90) as r:
        data=r.read(80*1024*1024+1)
    if len(data)>80*1024*1024: raise ValueError('Descarga demasiado grande')
    return data
def verify(data,checks,name):
    m=re.search(r'^([0-9a-f]{64})\s+\*?'+re.escape(name)+r'\s*$',checks,re.M|re.I)
    if not m or hashlib.sha256(data).hexdigest()!=m.group(1).lower(): raise ValueError('SHA-256 incorrecto: '+name)
ALIAS_URL='https://www.mapa.gob.es/dam/mapa/contenido/agricultura/temas/sanidad-vegetal/medios-de-defensa-fitosanitaria/registro-productos-fitosanitarios/dc_web.pdf'
def iso_date(s):
    s = s.strip()
    if re.fullmatch(r'\d{4}/\d{4}', s):
        original = s
        s = s[:2] + '/' + s[2:]
        print(f'Fecha normalizada: {original} -> {s}')
    return datetime.datetime.strptime(s, '%d/%m/%Y').date().isoformat()
def parse_alias_pdf(data,min_rows=1000):
    import pdfplumber
    if not data.startswith(b'%PDF'): raise ValueError('MAPA no devolvió un PDF')
    rows=[]; dates=set()
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            tables=page.extract_tables()
            count=0
            for table in tables:
                for cells in table:
                    cells=[' '.join((v or '').split()) for v in cells]
                    if len(cells)!=6:
                        if any(re.fullmatch(r'(?:ES-)?\d{4,6}',v,re.I) for v in cells): raise ValueError('Fila de denominaciones irregular')
                        continue
                    reg,ref,company,name,accepted,notes=cells
                    if 'registro' in norm(reg) and 'denominacion' in norm(name):
                        d=re.search(r'\d{2}/\d{2}/\d{4}',name)
                        if d: dates.add(iso_date(d.group()))
                        continue
                    if not any(cells): continue
                    if not re.fullmatch(r'(?:ES-)?\d{4,6}',reg,re.I) or not all([ref,company,name]): raise ValueError(f'Fila de denominación no reconocida, página {page.page_number}: {cells}')
                    # A blank acceptance date must not be invented or treated as authorization.
                    if not accepted:
                        print(f'AVISO: fecha de aceptación no disponible, página {page.page_number}: {reg} / {name}')
                    row=dict(registration=reg,referenceName=ref,company=company,name=name,accepted=iso_date(accepted) if accepted else '',notes=notes,page=page.page_number)
                    for key,pattern in [('saleUntil',r'P\s*V/D\s*:\s*(\d{2}/\d{2}/\d{4})'),('useUntil',r'P\s*U/A/E\s*:\s*(\d{2}/\d{2}/\d{4})')]:
                        match=re.search(pattern,notes,re.I)
                        if match: row[key]=iso_date(match.group(1))
                    rows.append(row);count+=1
            if not count: raise ValueError(f'No se extrajeron denominaciones de página {page.page_number}')
    if len(rows)<min_rows or len(dates)!=1: raise ValueError('Listado de denominaciones incompleto o fecha ambigua')
    version=dates.pop()
    if any(r['accepted'] and r['accepted']>version for r in rows): raise ValueError('Aceptación posterior a la versión del PDF')
    return version,rows

def fetch_aliases():
    req=urllib.request.Request(ALIAS_URL,headers={'User-Agent':'AGROVINADEROS-Catalogo/4.7','Accept':'application/pdf'})
    with urllib.request.urlopen(req,timeout=90) as r: data=r.read(40*1024*1024+1)
    if len(data)>40*1024*1024: raise ValueError('PDF demasiado grande')
    return data

def build(products,uses,checks,out,min_products=1000,min_uses=10000,alias_pdf=None,min_aliases=1000):
    verify(products,checks,'productos.csv');verify(uses,checks,'usos.csv')
    m=re.search(r'fichero del MAPA del (\d{4}-\d{2}-\d{2})',checks)
    if not m: raise ValueError('No consta fecha oficial en SHA256SUMS')
    version=m.group(1); datetime.date.fromisoformat(version)
    pp=read_csv(products);uu=read_csv(uses)
    if len(pp)<min_products or len(uu)<min_uses: raise ValueError('Catálogo incompleto: '+str((len(pp),len(uu))))
    records=[make_product(r,version) for r in pp]
    if any(not r.get('name') or not r.get('registration') for r in records): raise ValueError('Faltan nombre/registro; revisar encabezados: '+str(list(pp[0])))
    alias_version,aliases=parse_alias_pdf(alias_pdf,min_aliases) if alias_pdf is not None else ('',[])
    if alias_version and abs((datetime.date.fromisoformat(version)-datetime.date.fromisoformat(alias_version)).days)>14: raise ValueError('Fechas del PDF y registro demasiado alejadas')
    alias_map={}
    for a in aliases: alias_map.setdefault(norm(a['registration']),[]).append(a)
    # Remove identical rows, never merge differences in regulatory fields.
    records=list({json.dumps(r,sort_keys=True,ensure_ascii=False):r for r in records}.values())
