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
def build(products,uses,checks,out,min_products=1000,min_uses=10000):
    verify(products,checks,'productos.csv');verify(uses,checks,'usos.csv')
    m=re.search(r'fichero del MAPA del (\d{4}-\d{2}-\d{2})',checks)
    if not m: raise ValueError('No consta fecha oficial en SHA256SUMS')
    version=m.group(1); datetime.date.fromisoformat(version)
    pp=read_csv(products);uu=read_csv(uses)
    if len(pp)<min_products or len(uu)<min_uses: raise ValueError('Catálogo incompleto: '+str((len(pp),len(uu))))
    records=[make_product(r,version) for r in pp]
    if any(not r.get('name') or not r.get('registration') for r in records): raise ValueError('Faltan nombre/registro; revisar encabezados: '+str(list(pp[0])))
    ids={norm(r['registration']) for r in records}
    grouped={}
    for r in uu:
        k=norm(reg(r))
        if not k or k not in ids: raise ValueError('Uso sin registro de producto reconocido; revisar origen')
        grouped.setdefault(k,[]).append(r)
    out=pathlib.Path(out);out.mkdir(parents=True,exist_ok=True)
    # One immutable, version-specific directory; no partial deployment on error.
    stamp=hashlib.sha256(products+uses).hexdigest()[:16]
    version_dir='v-'+version+'-'+stamp
    target=out/version_dir;target.mkdir(exist_ok=True)
    details=target/'usos';details.mkdir(exist_ok=True)
    def dump(path,obj): path.write_text(json.dumps(obj,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    for k,rs in grouped.items(): dump(details/(k+'.json'),{'version':version,'rows':rs})
    for r in records:
        k=norm(r['registration']);r['usesPath']=version_dir+'/usos/'+k+'.json' if k in grouped else '';r['usesCount']=len(grouped.get(k,[]))
    dump(target/'productos.json',records)
    manifest={'schema':1,'version':version,'generatedAt':datetime.datetime.now(datetime.timezone.utc).isoformat(),'productCount':len(records),'useCount':len(uu),'productsPath':version_dir+'/productos.json','source':MAPA,'copySource':BASE,'sha256Products':hashlib.sha256(products).hexdigest(),'sha256Uses':hashlib.sha256(uses).hexdigest()}
    tmp=out/'catalog.tmp';dump(tmp,manifest);tmp.replace(out/'catalog.json')
    (out/'index.html').write_text('<!doctype html><meta charset="utf-8"><title>Catálogo AGROVINADEROS</title><p>Datos MAPA, copia Nuvola Studio. <a href="catalog.json">Catálogo técnico</a>. La etiqueta oficial es la referencia legal.</p>',encoding='utf-8')
    print('Catálogo preparado:',version,len(records),len(uu))
    return manifest

def main():
    p=argparse.ArgumentParser();p.add_argument('--out',default='site');p.add_argument('--local',help='Carpeta con productos.csv, usos.csv y SHA256SUMS');a=p.parse_args()
    if a.local:
        d=pathlib.Path(a.local);read=lambda name:(d/name).read_bytes()
    else: read=fetch
    # Checks before and after downloads prevent a mixed snapshot if source updates mid-run.
    first=read('SHA256SUMS');products=read('productos.csv');uses=read('usos.csv');last=read('SHA256SUMS')
    if first!=last: raise ValueError('La versión cambió durante la descarga. Reintenta.')
    build(products,uses,first.decode(),a.out)
if __name__=='__main__':main()
