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
def parse_alias_pdf(data,min_rows=1000,diagnostics=None):
    """Publish only identifiable denominations; keep ambiguous fragments for review.

    Never carry registration numbers, names, dates or notes from adjacent rows.
    Any unassignable regulatory note, anomalous layout, or material loss blocks
    publication. A small number of incomplete identity rows may be quarantined.
    """
    import pdfplumber
    if not data.startswith(b'%PDF'): raise ValueError('MAPA no devolvió un PDF')
    rows=[]; dates=set(); errors=[]; quarantined=[]; observed_names=set()
    if diagnostics is None: diagnostics=[]
    def issue(kind,page,cells,**extra):
        item=dict(kind=kind,page=page,cells=list(cells),**extra)
        diagnostics.append(item)
        print(f'AVISO {kind}, página {page}: {cells}',flush=True)
    def quarantine(page,cells,reason):
        item=dict(page=page,cells=list(cells),reason=reason)
        quarantined.append(item)
        if cells[3]: observed_names.add(norm(cells[3]))
        issue('quarantinedAliasRow',page,cells,reason=reason)
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            count=0
            for table in page.extract_tables():
                for cells in table:
                    cells=[' '.join((v or '').split()) for v in cells]
                    if not any(cells): continue
                    if len(cells)!=6:
                        # Do not silently drop nonempty tables of unexpected shape.
                        errors.append(f'Página {page.page_number}: estructura de fila inesperada: {cells}')
                        continue
                    reg,ref,company,name,accepted,notes=cells
                    if 'registro' in norm(reg) and 'denominacion' in norm(name):
                        d=re.search(r'\d{2}/\d{2}/\d{4}',name)
                        if d: dates.add(iso_date(d.group()))
                        continue
                    valid_reg=bool(re.fullmatch(r'(?:ES-)?\d{4,6}',reg,re.I))
                    # A nonempty but malformed registration can signal a changed layout.
                    if reg and not valid_reg:
                        errors.append(f'Página {page.page_number}: registro inesperado: {cells}')
                        continue
                    if not valid_reg or not all([ref,company,name]):
                        if notes:
                            errors.append(f'Página {page.page_number}: notas regulatorias sin identidad inequívoca: {cells}')
                            continue
                        try: d=iso_date(accepted) if accepted else ''
                        except ValueError:
                            errors.append(f'Página {page.page_number}: fecha de fragmento no reconocida: {cells}')
                            continue
                        quarantine(page.page_number,cells,'Identidad incompleta: no se vincula a ningún registro ni se publica como denominación válida.')
                        if d: diagnostics[-1]['date']=d
                        continue
                    if not accepted:
                        issue('missingAcceptanceDate',page.page_number,cells,registration=reg,name=name)
                    try:
                        row=dict(registration=reg,referenceName=ref,company=company,name=name,accepted=iso_date(accepted) if accepted else '',notes=notes,page=page.page_number)
                        for key,pattern in [('saleUntil',r'P\s*V/D\s*:\s*(\d{2}/\d{2}/\d{4})'),('useUntil',r'P\s*U/A/E\s*:\s*(\d{2}/\d{2}/\d{4})')]:
                            match=re.search(pattern,notes,re.I)
                            if match: row[key]=iso_date(match.group(1))
                    except ValueError as exc:
                        errors.append(f'Página {page.page_number}: fecha inválida: {cells} ({exc})')
                        continue
                    rows.append(row);count+=1
            if not count: errors.append(f'No se extrajeron denominaciones identificables de página {page.page_number}')
    # An ambiguous occurrence of a commercial name must not be masked by a
    # separate complete occurrence (possibly a different registration or date).
    verified=[]
    for r in rows:
        if norm(r['name']) in observed_names:
            issue('aliasWithAmbiguousOccurrence',r['page'],[r['registration'],r['referenceName'],r['company'],r['name'],r['accepted'],r['notes']],reason='Otra fila incompleta contiene la misma denominación; revisar PDF oficial.')
        else: verified.append(r)
    omitted=len(quarantined)+len(rows)-len(verified)
    print(f'Revisión PDF: {len(verified)} denominaciones identificables, {omitted} filas en revisión, {len(errors)} incidencias bloqueantes.',flush=True)
    if errors:
        for error in errors: print('ERROR:',error,flush=True)
        raise ValueError(f'PDF con {len(errors)} incidencias bloqueantes. No se publica un catálogo dudoso; consultar los errores anteriores.')
    if len(verified)<min_rows or len(dates)!=1: raise ValueError('Listado de denominaciones incompleto o fecha ambigua')
    # A limited set of damaged rows can be isolated without stopping updates of
    # the main CSV register. Widespread damage still stops the entire deployment.
    if omitted>min(60,max(5,int((len(rows)+len(quarantined))*0.03))):
        raise ValueError('Demasiadas denominaciones en revisión (> límite del 3%, con margen mínimo de 5 y máximo de 60); revisar estructura del PDF')
    version=dates.pop()
    if any(r['accepted'] and r['accepted']>version for r in rows) or any(d.get('date','')>version for d in diagnostics): raise ValueError('Aceptación posterior a la versión del PDF')
    if omitted: print('AVISO: listado de denominaciones PARCIAL. Consultar denominaciones-avisos.json y el PDF oficial; no se han reconstruido identidades.',flush=True)
    return version,verified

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
    alias_diagnostics=[]
    alias_version,aliases=parse_alias_pdf(alias_pdf,min_aliases,alias_diagnostics) if alias_pdf is not None else ('',[])
    if alias_version and abs((datetime.date.fromisoformat(version)-datetime.date.fromisoformat(alias_version)).days)>14: raise ValueError('Fechas del PDF y registro demasiado alejadas')
    alias_map={}
    for a in aliases: alias_map.setdefault(norm(a['registration']),[]).append(a)
    # Remove identical rows, never merge differences in regulatory fields.
    records=list({json.dumps(r,sort_keys=True,ensure_ascii=False):r for r in records}.values())
    for r in records:
        r['commonNames']=alias_map.get(norm(r['registration']),[])
        r['commonNamesDate']=alias_version
    ids={norm(r['registration']) for r in records}
    grouped={}
    for r in uu:
        k=norm(reg(r))
        if not k or k not in ids: raise ValueError('Uso sin registro de producto reconocido; revisar origen')
        grouped.setdefault(k,[]).append(r)
    # Make unmatched denominations searchable without inferring authorization or uses.
    for k, entries in alias_map.items():
        if k not in ids:
            first=entries[0]
            records.append(dict(name=first['referenceName'],registration=first['registration'],authorizationStatus='Sin ficha de referencia en la copia',commonNames=entries,commonNamesDate=alias_version,sourceDate=alias_version,sourceUrl=ALIAS_URL,raw={'aviso':'Denominación sin ficha de referencia en la copia; consultar MAPA'}))
    out=pathlib.Path(out);out.mkdir(parents=True,exist_ok=True)
    # One immutable, version-specific directory; no partial deployment on error.
    stamp=hashlib.sha256(products+uses+(alias_pdf or b'')+b'v47-quarantine-4').hexdigest()[:16]
    version_dir='v-'+version+'-'+stamp
    target=out/version_dir;target.mkdir(exist_ok=True)
    details=target/'usos';details.mkdir(exist_ok=True)
    def dump(path,obj): path.write_text(json.dumps(obj,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    for k,rs in grouped.items(): dump(details/(k+'.json'),{'version':version,'rows':rs})
    for r in records:
        k=norm(r['registration']);r['usesPath']=version_dir+'/usos/'+k+'.json' if k in grouped else '';r['usesCount']=len(grouped.get(k,[]))
    dump(target/'productos.json',records)
    manifest={'schema':1,'version':version,'generatedAt':datetime.datetime.now(datetime.timezone.utc).isoformat(),'productCount':len(records),'useCount':len(uu),'productsPath':version_dir+'/productos.json','source':MAPA,'copySource':BASE,'sha256Products':hashlib.sha256(products).hexdigest(),'sha256Uses':hashlib.sha256(uses).hexdigest()}
    if alias_pdf is not None:
        manifest.update(aliasCount=len(aliases),aliasMatchedCount=sum(norm(a['registration']) in ids for a in aliases),aliasVersion=alias_version,aliasSource=ALIAS_URL,sha256Aliases=hashlib.sha256(alias_pdf).hexdigest())
        dump(target/'denominaciones.json',aliases)
        alias_quarantined=sum(d['kind'] in ('quarantinedAliasRow','aliasWithAmbiguousOccurrence') for d in alias_diagnostics)
        manifest.update(aliasWarningCount=len(alias_diagnostics),aliasWarningsPath=version_dir+'/denominaciones-avisos.json',aliasQuarantinedCount=alias_quarantined,aliasCoverage='partial' if alias_quarantined else 'identifiedRows',aliasPdfPath=version_dir+'/denominaciones.pdf')
        dump(target/'denominaciones-avisos.json',alias_diagnostics)
        (target/'denominaciones.pdf').write_bytes(alias_pdf)
    tmp=out/'catalog.tmp';dump(tmp,manifest);tmp.replace(out/'catalog.json')
    warning_html=''
    if alias_pdf is not None and alias_quarantined:
        warning_html=f'<p><strong>Listado de denominaciones parcial:</strong> {alias_quarantined} filas pendientes de revisión. <a href="{version_dir}/denominaciones-avisos.json">Consultar incidencias</a>. <a href="{version_dir}/denominaciones.pdf">PDF original</a>. No interpretar ausencias como falta de autorización.</p>'
    (out/'index.html').write_text('<!doctype html><meta charset="utf-8"><title>Catálogo AGROVINADEROS</title><p>Datos MAPA, copia Nuvola Studio. <a href="catalog.json">Catálogo técnico</a>. La etiqueta oficial es la referencia legal.</p>'+warning_html,encoding='utf-8')
    print('Catálogo preparado:',version,len(records),len(uu))
    return manifest

def main():
    p=argparse.ArgumentParser();p.add_argument('--out',default='site');p.add_argument('--local',help='Carpeta con productos.csv, usos.csv, SHA256SUMS y dc_web.pdf');a=p.parse_args()
    if a.local:
        d=pathlib.Path(a.local);read=lambda name:(d/name).read_bytes()
    else: read=fetch
    # Checks before and after downloads prevent a mixed snapshot if source updates mid-run.
    first=read('SHA256SUMS');products=read('productos.csv');uses=read('usos.csv');last=read('SHA256SUMS')
    if first!=last: raise ValueError('La versión cambió durante la descarga. Reintenta.')
    alias_pdf=(d/'dc_web.pdf').read_bytes() if a.local else fetch_aliases()
    build(products,uses,first.decode(),a.out,alias_pdf=alias_pdf)
if __name__=='__main__':main()
