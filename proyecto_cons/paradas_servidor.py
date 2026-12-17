"""ZLT Report (Aluminio 5NP) - antes "MAG Paradas": servidor local que entrega a la web los CSV de la carpeta DATOS_PARADAS.
Uso: python paradas_servidor.py ["C:\\otra\\carpeta"]. Solo usa Python estándar (no hace falta instalar nada).
VERSION RED: escucha en 0.0.0.0:8081, accesible desde otros PCs de la red de planta. No conecta a PLC.

- Lee los .csv de la carpeta (también dentro de subcarpetas y de ficheros .zip).
- Cada fichero se lee una sola vez y se guarda en caché (clave: fecha de modificación + tamaño).
- /api/files?sig=<firma> responde {"unchanged":true} si la carpeta no ha cambiado.
- /api/upload?name=<fichero> guarda en la carpeta los CSV/ZIP que se arrastran a la web.
- Se actualiza solo: si cambias este .py, se reinicia en unos segundos (mismo puerto, sin echar a nadie).
  El HTML de la app se lee en cada visita, asi que basta con sustituirlo.
- Con usuarios: login con ID SEAT, roles (admin: todo; cliente: solo consulta), panel /admin y registro en ADMIN/registro.csv.
- Solicitudes de acceso: /solicitar (sin sesión) -> ADMIN/solicitudes.json + aviso por correo enviado solo con el Outlook
  de este PC (si falla, se abre el Outlook de quien lo pide con el correo escrito) -> el admin aprueba en /admin.
- Panel admin: tiempo con la app a la vista por persona (ADMIN/actividad.json) y qué consulta (eventos consulta/informe).
- Menú lateral con las secciones de la app, Mi cuenta, Cambiar contraseña y Cerrar sesión (se inyecta al servir el HTML).
- Objetivos de máquinas (piezas por turno de 8 h de MAG, ALJU, lavadoras y Elwema; los pórticos no llevan): los fija el admin en la web (/#obj),
  se guardan en ADMIN/objetivos.json con historial y la app los usa para OEE, Rendimiento y Diagnóstico.
- Versión: lista VERSIONES (más abajo). La web la enseña en el menú lateral y al hacer clic abre el registro de cambios.
"""
import csv, gzip, hashlib, io, json, re, socket, sys, threading, webbrowser, zipfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

ROOT=Path(__file__).resolve().parent
ARGS=[a for a in sys.argv[1:] if not a.startswith('--')]
FOLDER=Path(ARGS[0]).expanduser().resolve() if ARGS else ROOT/'DATOS_PARADAS'
FOLDER.mkdir(parents=True,exist_ok=True)
HTML=ROOT/'ZLT_LEGATO_PARADAS_Aplicacion.html'
HOST='0.0.0.0'
PORT=8081
# Si Windows tiene reservado/ocupado el 8081 se prueban estos en orden. Forzar uno: --port=8090
PUERTOS=[8081,80,8082,8090,8088,8080,8000,8888,9000,8766]
for a in sys.argv[1:]:
    if a.startswith('--port='): PUERTOS=[int(a.split('=',1)[1])]
IP_PLANTA='10.201.221.163'

def local_ips():
    ips=set()
    try:
        for i in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET): ips.add(i[4][0])
    except OSError: pass
    return sorted(i for i in ips if not i.startswith('127.'))

def decode(raw):
    for enc in ('utf-8-sig','cp1252','latin-1'):
        try: return raw.decode(enc)
        except UnicodeDecodeError: continue
    return raw.decode('utf-8','replace')

_cache={}            # ruta -> (firma, [ficheros])
_lock=threading.Lock()

def list_sources():
    out=[]
    for p in sorted(FOLDER.rglob('*')):
        if p.is_file() and not p.name.startswith(('~$','.')) and p.suffix.lower() in ('.csv','.zip') and not p.name.endswith('.part'):
            try: out.append((p,p.stat()))
            except OSError: pass
    return out

def read_source(p,st):
    key=(st.st_mtime_ns,st.st_size)
    hit=_cache.get(str(p))
    if hit and hit[0]==key: return hit[1]
    rel=str(p.relative_to(FOLDER))
    if p.suffix.lower()=='.zip':
        files=[]
        with zipfile.ZipFile(p) as z:
            for n in z.namelist():
                if n.lower().endswith('.csv') and not n.endswith('/'):
                    files.append({'name':Path(n).name,'src':rel,'text':decode(z.read(n))})
    else:
        files=[{'name':p.name,'src':rel,'text':decode(p.read_bytes())}]
    for f in files:          # clave única del fichero (cambia si se modifica) y días que cubre, para cargar solo lo necesario
        f['k']=hashlib.sha1(f'{rel}|{f["name"]}|{key[0]}|{key[1]}'.encode()).hexdigest()[:16]
        f['d0'],f['d1']=date_range(f['text'])
    _cache[str(p)]=(key,files)
    return files

_FECHA=re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4})')
def date_range(text):
    """Primer y último día (AAAA-MM-DD) que aparecen en el CSV de LEGATO (fechas dd/mm/aaaa)."""
    ds=set()
    for m in _FECHA.finditer(text): ds.add((m.group(3),m.group(2),m.group(1)))
    ds=sorted(f'{y}-{int(mo):02d}-{int(d):02d}' for y,mo,d in ds if 1<=int(mo)<=12 and 1<=int(d)<=31)
    return (ds[0],ds[-1]) if ds else ('','')

def collect(known_sig=None):
    with _lock:
        srcs=list_sources()
        sig='|'.join(f'{p}:{st.st_mtime_ns}:{st.st_size}' for p,st in srcs)
        files=[];errors=[]
        if known_sig is not None and known_sig==sig:
            count=sum(len(_cache.get(str(p),(None,[]))[1]) for p,_ in srcs)
            return {'ok':True,'unchanged':True,'sig':sig,'count':count}
        for p,st in srcs:
            try: files+=read_source(p,st)
            except Exception as e: errors.append(p.name+': '+str(e))
        keep={str(p) for p,_ in srcs}
        for k in [k for k in _cache if k not in keep]: del _cache[k]
    # mismo nombre en varios sitios: se queda el último (orden alfabético de ruta)
    byname={}
    for f in files: byname[f['name']]=f
    return {'ok':True,'sig':sig,'folder':str(FOLDER),'count':len(byname),'files':list(byname.values()),'errors':errors}

# Respuesta de /api/files preparada UNA vez por cada estado de la carpeta y comprimida (gzip): con varios usuarios
# no se repite el trabajo y por la red viajan ~16 veces menos datos (76 MB -> 4,7 MB con 6 exports de LEGATO).
_files_resp={'sig':None,'gz':None}
_file_gz={}               # clave de fichero -> JSON comprimido de ese fichero (para /api/file)

def manifest(known_sig=None):
    """Lista de ficheros SIN su contenido (nombre, clave, días que cubre). La web pide luego solo los que le faltan."""
    body=collect(known_sig)
    if body.get('unchanged') or not body.get('ok'): return body
    fs=body.pop('files'); keep={f['k'] for f in fs}
    with _files_lock:
        for k in [k for k in _file_gz if k not in keep]: del _file_gz[k]
    body['files']=[{'name':f['name'],'src':f['src'],'k':f['k'],'d0':f['d0'],'d1':f['d1'],'size':len(f['text'])} for f in fs]
    return body

# ---- Histórico de Valores ya "troceado" por el servidor (una vez por fichero) ----
# El CSV de LEGATO es una tabla casi vacía (pares de columnas fecha/valor por señal). Aquí se separa por columnas,
# se quitan las celdas vacías y las fechas se pasan a número. La web hace con esto exactamente los mismos cálculos
# que con el CSV, pero recibe ~4 veces menos datos y no tiene que leer el texto celda a celda.
_TS=re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4}),?\s+(\d{1,2}):(\d{2}):?(\d{2})?')
_TSCOL=re.compile(r'^(.*) \((\d+)\) timestamp$')
_DIM=[31,29,31,30,31,30,31,31,30,31,30,31]
def _dias(y,m,d):            # días desde 1970-01-01 (calendario, sin zona horaria)
    y-=m<=2; era=y//400; yoe=y-era*400; doy=(153*(m+(-3 if m>2 else 9))+2)//5+d-1
    return era*146097+yoe*365+yoe//4-yoe//100+doy-719468
def trocear(text):
    """Devuelve {'head':[...],'cols':{i:[fechas,valores]}} o None si no es un Histórico de Valores.
    fechas = segundos 'de reloj' (hora local tal cual viene en el CSV); si una fecha es rara se deja el texto."""
    t=text.lstrip('\ufeff')
    l0=next((l for l in t.split('\n',2) if not l.lower().startswith('sep=')),'')
    rows=list(csv.reader(io.StringIO(t,newline=''),delimiter='\t' if '\t' in l0 and ';' not in l0 else ';',quotechar='"',doublequote=True))
    if rows and rows[0] and rows[0][0].lower().startswith('sep='): rows.pop(0)
    head=rows.pop(0) if rows else []
    idx=[i for i,h in enumerate(head) if _TSCOL.match(h.strip()) and 'ewab' not in h.lower()]
    if not idx or any(h.strip().lower() in ('hora inicio','texto') for h in head): return None
    cols={};memo={}
    for i in idx:
        ts=[];vs=[]
        for r in rows:
            c=r[i] if i<len(r) else ''
            if not c: continue
            v=memo.get(c)
            if v is None:
                m=_TS.search(c)
                if not m: v=False
                else:
                    d,mo,y,hh,mi,ss=int(m[1]),int(m[2]),int(m[3]),int(m[4]),int(m[5]),int(m[6] or 0)
                    v=((_dias(y,mo,d)*24+hh)*60+mi)*60+ss if 1<=mo<=12 and 1<=d<=_DIM[mo-1] and hh<24 and mi<60 and ss<60 else c
                memo[c]=v
            if v is False: continue
            ts.append(v); vs.append((r[i+1] if i+1<len(r) else '').strip())
        cols[i]=[ts,vs]
    return {'head':head,'cols':cols}

def file_gz(k):
    with _files_lock:
        if k in _file_gz: return _file_gz[k]
    f=next((f for f in collect()['files'] if f['k']==k),None)
    if not f: return None
    try: pre=trocear(f['text'])
    except Exception: pre=None          # si algo no cuadra, la web lee el CSV como siempre
    obj={'name':f['name'],'src':f['src'],'k':f['k']}
    if pre: obj['pre']=pre
    else: obj['text']=f['text']
    gz=gzip.compress(json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode('utf-8'),5)
    with _files_lock: _file_gz[k]=gz
    return gz
_files_lock=threading.Lock()
def files_gz(known_sig=None):
    """Devuelve (cuerpo_pequeño, None) si no hay cambios o hay error, o (None, bytes_gzip) con todos los ficheros."""
    with _files_lock:                     # si llegan 3 a la vez, el primero prepara y los otros reutilizan
        body=collect(known_sig)
        if body.get('unchanged') or not body.get('ok'): return body,None
        if _files_resp['sig']!=body['sig']:
            raw=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode('utf-8')
            _files_resp['gz']=gzip.compress(raw,5); _files_resp['sig']=body['sig']; del raw
        return None,_files_resp['gz']


# ======================= USUARIOS, SESIONES Y REGISTRO =======================
# Todo se guarda en la carpeta ADMIN (junto a este fichero):
#   ADMIN/usuarios.json   usuarios (contraseñas cifradas con PBKDF2, nunca en claro)
#   ADMIN/sesiones.json   sesiones abiertas (para no echar a todos al reiniciar)
#   ADMIN/registro.csv    registro de accesos, subidas y cambios (se abre con Excel)
import csv, hashlib, hmac, html, os, re, secrets, subprocess, time
from datetime import datetime
from http.cookies import SimpleCookie

ADMIN_DIR=ROOT/'ADMIN'; ADMIN_DIR.mkdir(exist_ok=True)
USERS_F=ADMIN_DIR/'usuarios.json'; SESS_F=ADMIN_DIR/'sesiones.json'; LOG_F=ADMIN_DIR/'registro.csv'
ROLES={'admin':'Administrador','cliente':'Cliente (solo consulta)'}
COOKIE='zlt_sesion'
VISTA_C='zlt_vista'                  # cookie del administrador que está en «Ver como usuario»
SESION_MAX=12*3600          # sin actividad 12 h -> hay que volver a entrar
ONLINE=120                  # visto en los ultimos 2 min = conectado
_alock=threading.RLock()

def _now(): return time.time()
def _fecha(t=None): return datetime.fromtimestamp(t or _now()).strftime('%Y-%m-%d %H:%M:%S')
def _load(p,d):
    try: return json.loads(p.read_text(encoding='utf-8'))
    except Exception: return d
def _save(p,obj):
    tmp=p.with_name(p.name+'.tmp'); tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=1),encoding='utf-8'); tmp.replace(p)

USERS=_load(USERS_F,{})
ACT_F=ADMIN_DIR/'actividad.json'        # tiempo con la app abierta y a la vista: {usuario: {dia: segundos}}
ACT=_load(ACT_F,{})
SESS=_load(SESS_F,{})
FAILS={}                    # ip -> [instantes de intentos fallidos]

def hash_pw(pw,salt=None):
    salt=salt or secrets.token_hex(16)
    return salt,hashlib.pbkdf2_hmac('sha256',pw.encode('utf-8'),bytes.fromhex(salt),200_000).hex()
def check_pw(u,pw):
    if not u: hash_pw(pw); return False
    return hmac.compare_digest(hash_pw(pw,u['salt'])[1],u['hash'])
_UM=[0]
def save_users():
    with _alock:
        _save(USERS_F,USERS)
        try: _UM[0]=USERS_F.stat().st_mtime_ns
        except OSError: pass
def save_sess():
    with _alock: _save(SESS_F,SESS)

def log(usuario,ip,evento,detalle=''):
    with _alock:
        nuevo=not LOG_F.exists()
        with open(LOG_F,'a',newline='',encoding='utf-8-sig' if nuevo else 'utf-8') as f:
            w=csv.writer(f,delimiter=';')
            if nuevo: w.writerow(['fecha','usuario','ip','evento','detalle'])
            w.writerow([_fecha(),usuario or '-',ip,evento,detalle])
def log_tail(n=500):
    try:
        with open(LOG_F,encoding='utf-8-sig') as f: rows=list(csv.reader(f,delimiter=';'))[1:]
    except FileNotFoundError: return []
    return [dict(zip(['fecha','usuario','ip','evento','detalle'],r)) for r in rows[-n:]][::-1]

def sid(tok): return hashlib.sha256(tok.encode()).hexdigest()[:12]
def bloqueada(ip):
    t=_now(); FAILS[ip]=[x for x in FAILS.get(ip,[]) if t-x<600]
    return len(FAILS[ip])>=5
def valid_name(n): return bool(re.fullmatch(r'[a-z0-9._-]{2,32}',n or ''))
def valid_pw(p): return isinstance(p,str) and len(p)>=6

def crear_usuario(usuario,nombre,rol,clave,obligar=True):
    salt,h=hash_pw(clave)
    USERS[usuario]={'nombre':nombre or usuario,'rol':rol,'salt':salt,'hash':h,'activo':True,
        'cambiar_clave':obligar,'creado':_fecha(),'ultimo_acceso':'','accesos':0,'subidas':0}
    save_users()

def cerrar_sesiones(usuario=None,token_id=None):
    with _alock:
        for t in [t for t,s in SESS.items() if (usuario and s['usuario']==usuario) or (token_id and sid(t)==token_id)]: del SESS[t]
    save_sess()

def n_admins(): return sum(1 for u in USERS.values() if u['rol']=='admin' and u['activo'])

# ---------------------------- páginas HTML ----------------------------
APP_NOMBRE='ZLT Report'; APP_SUB='Aluminio 5NP'

# ---------------------------- versión y registro de cambios ----------------------------
# Al hacer un cambio: añade una entrada ARRIBA del todo con el número siguiente. La web muestra la primera.
VERSIONES=[
 ('29','17/12/2026','Los CSV se procesan en el servidor',[
   'El servidor trocea una sola vez cada Histórico de Valores (separa las señales, quita las celdas vacías y pasa las fechas a número).',
   'Cada PC recibe unas 4 veces menos datos y ya no lee el CSV celda a celda: la web tarda mucho menos en tener los datos listos.',
   'Los cálculos (paradas, OEE, piezas, diagnóstico) son los mismos.']),
 ('28','17/12/2026','Solo se descarga lo nuevo',[
   'La web descarga solo los ficheros que le faltan: cuando entra un CSV nuevo en DATOS_PARADAS ya no se vuelve a bajar todo.',
   'Cada fichero se procesa una sola vez; al llegar uno nuevo solo se procesa ese.',
   'El navegador guarda los ficheros ya descargados: al volver a abrir la web no se descargan otra vez si no han cambiado.',
   'Nuevo selector «Datos»: por defecto se cargan los últimos 14 días con datos; «Todo» carga el histórico completo de la carpeta.',
   'Los días antiguos siguen en «Día operativo» (marcados con ⤓): al elegir uno se descargan solo los ficheros de ese día.']),
 ('27','17/12/2026','Web más rápida con varios usuarios',[
   'Los datos de LEGATO viajan comprimidos: al abrir la web se descargan unas 16 veces menos datos (76 MB → 4,7 MB con 6 exports).',
   'El servidor prepara esos datos una sola vez y los comparte entre todos los usuarios conectados.',
   'El navegador guarda la página y los mapas 3D: a partir de la segunda visita solo comprueba si han cambiado.']),
 ('26','11/12/2026','MAG 1056: estados en inglés',[
   'Los estados de la MAG 1056 (Flt, ProtAreaOpn, ModMan, CycStp, Starved, EStop, Blocked) se vuelven a leer en los exports nuevos de LEGATO, que ponen delante el nombre de la máquina ("GGH_MAG1056: Flt").',
   'Antes se descartaban: la 1056 salía trabajando aunque estuviera parada, o se quedaba pintado hasta el final el último estado de un export antiguo.',
   'Una señal que deja de venir en los exports nuevos (p. ej. EStop de la 1056) ya no se alarga hasta hoy: se corta donde acaba el último fichero que la traía.']),
 ('25','10/12/2026','Número de versión y registro de cambios',[
   'Número de versión visible en el menú lateral, en la pantalla de acceso y en el pie de la app.',
   'Al hacer clic en el número se abre este registro con lo que se ha hecho en cada versión.',
   'Producción (proyecto_prod) y consolidación (proyecto_cons) quedan con la misma versión en GitHub.']),
 ('24','09/12/2026','Elwema GGH y MGH',[
   'La producción de la línea es la salida de la Elwema: piezas buenas (Producción Real) y malas (Producción NOK).',
   'Fichas «Piezas OK línea» y «Calidad línea»; tarjeta «Producción de la línea» por línea, turno y hora.',
   'Elwema en OEE (calidad real si tiene objetivo), diagnóstico (cinta llena por la Elwema), mapa 2D/3D e informe.',
   'Los contadores de la Elwema se reinician a deshoras: las piezas se cuentan por subidas del contador.',
   'La Elwema admite objetivo en Administración > Objetivos de máquinas.']),
 ('23','07/12/2026','Mapa de la línea: transporte EWAB y piezas',[
   'El EWAB llega de la ALJU a la zona de carga y sale de la de descarga; entre medias solo trabaja el pórtico.',
   'Ciclo del pórtico carga → MAG → descarga de 2 en 2 y piezas MGH/GGH con su forma, solo en el mapa 3D.',
   'El EWAB pasa recto por dentro de la celda Elwema y de la Renishaw.']),
 ('22','04/12/2026','Alarmas visuales, título fijo y vista de usuario',[
   'Alarmas: resumen, familias, ranking desplegable con barras por estado y mapa de calor máquina × hora.',
   'Título fijo con día de la semana, fecha y turno que se está viendo.',
   'Usuarios: los controles (día, turno, ◀ ▶ AHORA, máquina, informe) dentro del recuadro del día.',
   'Administración > «Ver como usuario», con botón dorado para volver a administrador.']),
 ('21','04/12/2026','Objetivos por máquina y cuello de botella',[
   'Objetivo de piezas por turno de cada MAG, ALJU y lavadora editable desde la web, con historial (ADMIN/objetivos.json).',
   'Los pórticos no llevan objetivo de producción.',
   'Diagnóstico: bloque «Flujo y cuello de botella» y piezas de MAG que vienen del pulmón o de otra granalladora.',
   'Fichas de cumplimiento y OEE con anillo y ▲▼ frente al turno anterior; ◀ ▶ AHORA y teclas; producción con objetivo por hora.']),
 ('20','03/12/2026','Diagnóstico de la línea',[
   'Sección «Diagnóstico» (solo administradores): causa-efecto por turno ALJU → pórtico → MAG → cinta → lavadora.',
   'Corregido: un único «false» inicial ya no se toma como parada desde el inicio si la máquina hizo piezas.']),
 ('19','03/12/2026','Un CSV con todas las máquinas, ALJU y lavadoras',[
   'Se puede cargar un solo export de LEGATO con todas las máquinas (se reconocen por su ID).',
   'Nuevas máquinas: granalladoras ALJU y lavadoras Bautermic (estados, alarmas y color en el 3D).',
   'Avisos de cobertura en una sola línea plegable y selección de varias máquinas a la vez.']),
 ('18','03/12/2026','ZLT Report: nuevo diseño y acceso',[
   'Nuevo nombre ZLT Report (Aluminio 5NP), menú lateral y barra superior con Mi cuenta y Cerrar sesión.',
   'Acceso con ID SEAT y «Solicitar acceso» con aviso por correo; el administrador aprueba en el panel.',
   'Línea 3D de fondo en las pantallas de acceso.',
   'Panel admin: tiempo en la app y consultas por persona.']),
 ('17','02/12/2026','Autoactualización y entornos',[
   'El servidor se reinicia solo al cambiar paradas_servidor.py (mismo puerto, sin echar a nadie) y se rearranca si se para.',
   'Repositorio ordenado en producción (proyecto_prod) y consolidación (proyecto_cons, puerto 8090).']),
 ('16','01/12/2026','Servidor en red con usuarios',[
   'Servidor en red para toda la planta (PC 10.201.221.163) con Python portable.',
   'Inicio de sesión, roles administrador / cliente (solo consulta) y Panel admin con usuarios y registro de accesos.']),
 ('15','18/11/2026','Mapa: colorear por disponibilidad y rendimiento',[
   'Colorear por Disponibilidad, Disponibilidad técnica, Disponibilidad logística entrada/salida y Rendimiento.',
   'Selector de periodo en el mapa (TM/TT/TN/Día) y aviso de turnos sin datos o en curso.']),
 ('14','18/11/2026','OEE',[
   'OEE = Disponibilidad × Rendimiento × Calidad, con objetivos MGH 123 y GGH 105 piezas por turno; Calidad 100 % en las MAG.',
   'Ficha y tarjeta de OEE por máquina y turno, también en Comparar, mapa e informe.']),
 ('13','09/11/2026','Mapa 3D nuevo',[
   'Mapa 3D con chapitas, MAG teñidas, panel «Dónde mirar» con las 4 peores y ficha al pasar el ratón.']),
 ('12','02/11/2026','Mapa de la línea',[
   'Tarjeta «Mapa de la línea» en 3D según el plano de planta, con plano 2D de respaldo; clic en una máquina para ver el detalle.']),
 ('10','02/11/2026','Señales repetidas de LEGATO',[
   'Un «false» al principio cuenta como activo desde el inicio salvo que el siguiente también sea «false».']),
 ('9','30/10/2026','CSV guardados con Excel',[
   'Se leen bien los CSV abiertos y guardados con Excel (VERDADERO/FALSO, tabuladores y acentos rotos).']),
 ('8','30/10/2026','Subir arrastrando',[
   'Los ficheros arrastrados a la web se guardan en DATOS_PARADAS.']),
 ('7','30/10/2026','Modo carpeta',[
   'INICIAR_PARADAS.bat + paradas_servidor.py: la web lee sola los CSV y ZIP de DATOS_PARADAS y avisa si faltan alarmas.']),
 ('6','30/10/2026','Informe',['Botón «Generar informe»: informe A4 imprimible / PDF.']),
 ('5','30/10/2026','Agrupar por línea y comparar',[
   'Máquinas agrupadas por línea (pórtico + sus MAG), tabla de LEGATO por instalación y Comparar línea, pórtico+MAG o MAG.']),
 ('4','30/10/2026','Producción y línea de tiempo',[
   'Tarjeta de producción, línea de tiempo con zoom y pantalla completa, y comparar dos máquinas.']),
 ('3','30/10/2026','Todas las MAG y los pórticos',['Datos de todas las MAG y de los pórticos de un día completo.']),
 ('2','30/10/2026','Alarmas',['Se carga el Histórico de Alarmas y se ordenan las alarmas por minutos de parada coincidentes.']),
 ('1','30/10/2026','MAG Paradas',['Primera versión: estados de cada máquina de LEGATO → tiempo trabajando y paradas por causa.']),
]
VERSION=VERSIONES[0][0]; VERSION_FECHA=VERSIONES[0][1]
def html_version(raw):
    m=re.search(r'<meta name="zlt-version" content="([^"]*)"',raw[:4000]); return m.group(1) if m else ''
def ver_html():
    """Pastilla con la versión + ventana con el registro de cambios (va en el menú lateral)."""
    li=''.join(f'<li><div class="zv-h"><b>v{E(v)}</b><span>{E(f)}</span><strong>{E(t)}</strong></div><ul>'+''.join(f'<li>{E(x)}</li>' for x in xs)+'</ul></li>' for v,f,t,xs in VERSIONES)
    return (f'<a class="z-ver" href="#" data-zver title="Ver los cambios de cada versión">v{VERSION} · {VERSION_FECHA}</a>'
            f'<div class="z-vmod" id="zvmod" hidden><div class="z-vbox" role="dialog" aria-label="Registro de cambios"><div class="z-vtop"><b>Registro de cambios</b><span>Versión actual: v{VERSION} · {VERSION_FECHA}</span>'
            f'<button type="button" class="z-vx" data-zverx aria-label="Cerrar">×</button></div><ol class="z-vlist">{li}</ol></div></div>')
ADMIN_MAIL='joel.alberti@seat.es'
DEPTOS=['PK-1 Fabricación','PK-2 Logística','PK-3 Ingeniería de Procesos','PK-4 Mantenimiento','PK-5 Estrategia de Producción','PK-6 Calidad']
SOL_F=ADMIN_DIR/'solicitudes.json'      # solicitudes de acceso (pendientes y resueltas)
SOLS=_load(SOL_F,{})
SOL_IP={}                                # ip -> [instantes de solicitudes enviadas]
def save_sols():
    with _alock: _save(SOL_F,SOLS)
def valid_idseat(n): return bool(re.fullmatch(r'[a-z0-9]{7}',n or ''))
def n_pendientes(): return sum(1 for s in SOLS.values() if s.get('estado')=='pendiente')

# Objetivos de cada máquina en piezas por turno de 8 h. {"hist":[{desde,valores,por,fecha,nota}], "log":[{fecha,por,desde,cambios,nota}]}
# hist ordenado por "desde" ("" = todos los días); para cada día vale el último tramo con desde <= día.
OBJ_F=ADMIN_DIR/'objetivos.json'
OBJ_ID=re.compile(r'(MGH|GGH)-(\d{4}|ALJU|LAV|ELW)')   # ELW = Elwema (salida de la línea)   # los pórticos no tienen objetivo de producción
def objetivos(): return _load(OBJ_F,{'hist':[],'log':[]})
def guardar_objetivos(usuario,o):
    """Valida y guarda. Devuelve (objetivos, error)."""
    desde=str(o.get('desde') or '').strip()
    if desde and not re.fullmatch(r'\d{4}-\d{2}-\d{2}',desde): return None,'Fecha no válida'
    vals={}
    for k,v in (o.get('valores') or {}).items():
        if re.fullmatch(r'(MGH|GGH)-P\d{4}',str(k)): continue   # pórticos: sin objetivo (se ignoran valores antiguos)
        if not OBJ_ID.fullmatch(str(k)): return None,f'Máquina desconocida: {k}'
        if v is None or v=='': continue
        try: n=int(round(float(v)))
        except (TypeError,ValueError): return None,f'{k}: valor no válido'
        if not 0<=n<=5000: return None,f'{k}: tiene que estar entre 0 y 5000 piezas por turno'
        vals[k]=n
    nota=' '.join(str(o.get('nota') or '').split())[:200]
    with _alock:
        ob=objetivos(); hist=ob.get('hist') or []
        antes=(hist[-1].get('valores') if hist else {}) or {}
        cambios={k:[antes.get(k),vals.get(k)] for k in sorted(set(antes)|set(vals)) if antes.get(k)!=vals.get(k)}
        if not cambios and (not hist or (hist[-1].get('desde') or '')==desde): return ob,None
        nuevo={'desde':desde,'valores':vals,'por':usuario,'fecha':_fecha(),'nota':nota}
        hist=[nuevo] if not desde else [h for h in hist if (h.get('desde') or '')<desde]+[nuevo]
        log_=(ob.get('log') or [])+[{'fecha':nuevo['fecha'],'por':usuario,'desde':desde,'cambios':cambios,'nota':nota}]
        ob={'hist':hist,'log':log_[-200:]}
        _save(OBJ_F,ob)
    return ob,None
def obj_js(u):
    """Objetivos y rol para la app, como <script> (va antes del script de la app)."""
    j=json.dumps(objetivos(),ensure_ascii=False,separators=(',',':')).replace('</','<\\/')
    return f'<script>window.ZLT_OBJ={j};window.ZLT_ADMIN={"true" if u["rol"]=="admin" else "false"};</script>'
# Fondo 3D de las pantallas de acceso (sin datos, solo el modelo). Para añadir otra línea productiva:
# añade su visor aquí (fichero HTML junto a este .py y el texto del rótulo). Si hay varias, se elige una al azar.
FONDOS=[('linea','LINEA_MAG_3D.html','Línea MAG · GGH + MGH')]
FONDO_CSS='''<style>body{display:block!important;background:#141920!important;overflow:hidden}aside,.l3d-bar,.l3d-help,.l3d-worst,.l3d-lab{display:none!important}
#host{position:fixed!important;inset:0!important;height:100vh!important}.l3d{background:#141920!important}.l3d canvas{cursor:default!important}.l3d[data-tip]::after{display:none!important}</style>'''
H3D={'linea':('LINEA_MAG_3D.html','Línea MAG 3D'),'specht':('MAG_SPECHT_500_DUO_3D.html','SPECHT 500 DUO 3D')}
E=html.escape

CSS='''<style>
:root{--bg:#141920;--panel:#1d232b;--panel2:#252c35;--side:#171c23;--line:#3c434d;--line2:#2a3139;--ink:#f4f4f4;--muted:#aeb4bc;--gold:#cd9b60;--gold2:#e7bd87;--goldbg:#2b241c;--ok:#9fcf9a;--bad:#ed7b77;--warn:#f1c596;--onGold:#1a1205}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:Montserrat,'Segoe UI',Arial,sans-serif;font-size:13px;line-height:1.45}
a{color:var(--gold2)}h1{font-size:20px;margin:0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin-bottom:14px}
.card h2{margin:0 0 4px;font-size:13px;letter-spacing:1px;text-transform:uppercase;color:var(--gold2);font-weight:600}
.card .sub{color:var(--muted);font-size:11px;margin-bottom:12px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px}.kpi .v{font-size:24px;font-weight:700;color:var(--gold2)}.kpi .l{color:var(--muted);font-size:12px}
.kpi.hot{border-color:var(--gold);background:var(--goldbg)}
table{width:100%;border-collapse:collapse;font-size:12px}th,td{text-align:left;padding:8px;border-bottom:1px solid var(--line2);vertical-align:middle}
th{color:var(--muted);font-weight:500;font-size:10px;text-transform:uppercase;letter-spacing:.6px;border-bottom:1px solid var(--line);white-space:nowrap}
.tbl{overflow-x:auto}td.r,th.r{text-align:right;white-space:nowrap}.tbl button{white-space:nowrap}
input,select,textarea{background:var(--panel2);color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:8px 10px;font:inherit}
input:focus,select:focus,textarea:focus{border-color:var(--gold);outline:none}
button,.btn{background:var(--gold);color:var(--onGold);border:1px solid var(--gold);border-radius:6px;padding:7px 12px;font:inherit;font-weight:600;cursor:pointer;text-decoration:none;display:inline-block}
button:hover,.btn:hover{background:var(--gold2)}
button.sec,.btn.sec{background:var(--panel2);color:var(--ink);border:1px solid var(--line);font-weight:500}button.sec:hover,.btn.sec:hover{border-color:var(--gold)}
button.bad,.btn.bad{background:transparent;color:var(--bad);border:1px solid var(--bad)}button.okb{background:transparent;color:var(--ok);border:1px solid var(--ok)}
button:disabled{opacity:.4;cursor:default}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.pill{display:inline-block;padding:2px 8px;border-radius:20px;font-size:11px;border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.pill.on{color:var(--ok);border-color:var(--ok)}.pill.off{color:var(--bad);border-color:var(--bad)}.pill.admin{color:var(--gold2);border-color:var(--gold)}
.muted{color:var(--muted)}.err{color:var(--bad);margin:4px 0}.okm{color:var(--ok);margin:4px 0}
.mono{font-family:Consolas,'Courier New',monospace;letter-spacing:1px}
.cmt{max-width:340px;color:#dcc8b0;font-style:italic}
.ev-login_ok{color:var(--ok)}.ev-login_fallido,.ev-bloqueo,.ev-subida_rechazada,.ev-solicitud_rechazada{color:var(--bad)}.ev-subida,.ev-solicitud_acceso{color:var(--gold2)}.ev-correo_enviado{color:var(--ok)}.ev-consulta{color:#9fb8cf}.ev-informe{color:var(--gold2)}.ev-correo_fallido{color:var(--warn)}.ev-objetivos{color:var(--gold2)}.ev-vista_cliente,.ev-vista_admin{color:#9fb8cf}.ev-solicitud_aprobada{color:var(--ok)}
/* acceso */
.auth{min-height:100vh;display:grid;place-items:center;padding:40px 16px;background:radial-gradient(1000px 500px at 50% -10%,#2a2219 0%,transparent 60%),var(--bg)}
.fondo3d{position:fixed;left:0;top:0;bottom:0;width:58vw;z-index:0;pointer-events:none;opacity:.42;
 -webkit-mask-image:linear-gradient(90deg,#000 0%,#000 55%,transparent 100%);mask-image:linear-gradient(90deg,#000 0%,#000 55%,transparent 100%)}
.fondo3d iframe{width:100%;height:100%;border:0;display:block;background:transparent}
.fondo-cap{position:fixed;left:24px;bottom:20px;z-index:1;pointer-events:none;font-size:10px;letter-spacing:1.6px;text-transform:uppercase;color:var(--muted);display:flex;flex-direction:column;gap:2px}
.fondo-cap b{color:var(--gold2);font-weight:600}
.auth.con3d{justify-items:end;padding-right:max(16px,8vw)}.auth .authbox{position:relative;z-index:2}
@media(max-width:1000px){.fondo3d,.fondo-cap{display:none}.auth.con3d{justify-items:center;padding-right:16px}}
.authbox{width:100%;max-width:420px;display:flex;flex-direction:column;gap:18px}.authbox.wide{max-width:560px}
.authcard{background:var(--panel);border:1px solid var(--line);border-top:3px solid var(--gold);border-radius:10px;padding:24px;display:flex;flex-direction:column;gap:14px}
.authcard h2{margin:0;font-size:15px;letter-spacing:1px;text-transform:uppercase;color:var(--gold2);font-weight:600}
.authcard .lead{margin:-6px 0 0;color:var(--muted);font-size:12px}
.field{display:flex;flex-direction:column;gap:5px}.field label{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px}.field small{color:var(--muted);font-size:11px}
.field input,.field select,.field textarea{width:100%}textarea{resize:vertical;min-height:74px}
input.idseat{font-family:Consolas,'Courier New',monospace;letter-spacing:2px;text-transform:uppercase}
.row2{display:grid;grid-template-columns:1fr 1fr;gap:12px}@media(max-width:520px){.row2{grid-template-columns:1fr}}
.full{width:100%;padding:11px;text-align:center}
.sep{display:flex;align-items:center;gap:10px;color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:1px}.sep::before,.sep::after{content:"";flex:1;height:1px;background:var(--line)}
.callout{background:var(--goldbg);border:1px solid #51453a;border-radius:8px;padding:10px 12px;font-size:12px;color:#dcc8b0}
.mailprev{background:#fff;color:#252423;border-radius:8px;padding:14px 16px;font-family:'Segoe UI',Arial,sans-serif;font-size:13px;white-space:pre-wrap;line-height:1.55}
.sign{font-size:10px;letter-spacing:1.8px;color:var(--muted);text-align:center}.sign b{color:var(--gold)}
.wrap{max-width:1300px;padding:20px 22px 50px}
.pagehead{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:end;gap:10px;margin-bottom:14px}.pagehead h1{font-size:20px}.pagehead p{margin:2px 0 0;color:var(--muted);font-size:12px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}@media(max-width:1000px){.grid2{grid-template-columns:1fr}}
.stack{display:flex;flex-direction:column;gap:12px}
</style>'''

# Menú lateral y barra superior. Clases con prefijo z- para no chocar con las de la app.
SHELL_CSS='''<style>
.z-side{position:fixed;left:0;top:0;bottom:0;width:236px;background:#171c23;border-right:1px solid #3c434d;padding:16px 12px;display:flex;flex-direction:column;gap:16px;overflow:auto;z-index:900;font-family:Montserrat,'Segoe UI',Arial,sans-serif;font-size:13px;color:#f4f4f4}
.z-brand{display:flex;align-items:center;gap:10px;padding:0 4px;text-decoration:none;color:#f4f4f4}.z-brand img{height:38px;width:auto}
.z-brand b{display:block;font-size:16px;letter-spacing:-.2px}.z-brand b span{color:#cd9b60}.z-brand small{display:block;color:#aeb4bc;font-size:11px}
.z-g{display:flex;flex-direction:column;gap:1px}.z-g h4{margin:0 0 4px 10px;font-size:10px;letter-spacing:1.4px;color:#aeb4bc;text-transform:uppercase;font-weight:600}
.z-nav{display:flex;align-items:center;gap:10px;padding:7px 10px;border-radius:6px;color:#f4f4f4!important;text-decoration:none!important;font-size:13px;cursor:pointer}
.z-nav svg{width:16px;height:16px;flex:none;stroke:#aeb4bc;fill:none;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.z-nav:hover{background:#252c35}.z-nav.on{background:#2b241c;color:#e7bd87!important;box-shadow:inset 3px 0 0 #cd9b60}.z-nav.on svg{stroke:#e7bd87}
.z-nav .z-badge{margin-left:auto;background:#cd9b60;color:#1a1205;font-size:10px;font-weight:700;border-radius:10px;padding:1px 7px}
.z-como{display:flex;align-items:center;gap:7px;font-size:12px;color:#1a1205!important;background:#cd9b60;border-radius:20px;padding:4px 13px;text-decoration:none!important;font-weight:600;white-space:nowrap}.z-como b{font-weight:800}
.z-como svg{width:15px;height:15px;stroke:#1a1205;fill:none;stroke-width:2}.z-como:hover{background:#e7bd87}.z-top-como{border-bottom:2px solid #cd9b60!important}@media(max-width:600px){.z-como-t{display:none}}
.z-nav.z-out{color:#ed7b77!important}.z-nav.z-out svg{stroke:#ed7b77}
.z-sign{margin-top:auto;padding:0 10px;font-size:10px;letter-spacing:1.6px;color:#aeb4bc;line-height:1.6}.z-sign b{color:#cd9b60}
.z-top{position:sticky;top:0;z-index:800;display:flex;align-items:center;gap:12px;padding:9px 22px;background:#141920;border-bottom:1px solid #3c434d;font-family:Montserrat,'Segoe UI',Arial,sans-serif;font-size:13px;color:#f4f4f4}
.z-crumb{font-size:12px;color:#aeb4bc}.z-crumb b{color:#f4f4f4;font-weight:600}.z-sp{flex:1}
.z-pend{font-size:11px;color:#e7bd87;border:1px solid #cd9b60;border-radius:20px;padding:2px 10px;text-decoration:none}
.z-burger{display:none;border:1px solid #3c434d;border-radius:6px;padding:5px 7px;cursor:pointer;line-height:0}.z-burger svg{width:18px;height:18px;stroke:#f4f4f4;fill:none;stroke-width:2}
.z-user{position:relative}.z-user>summary{list-style:none;display:flex;align-items:center;gap:9px;background:#1d232b;border:1px solid #3c434d;border-radius:22px;padding:4px 12px 4px 4px;cursor:pointer}
.z-user>summary::-webkit-details-marker{display:none}.z-user>summary:hover,.z-user[open]>summary{border-color:#cd9b60}
.z-av{width:28px;height:28px;border-radius:50%;background:#cd9b60;color:#1a1205;display:grid;place-items:center;font-weight:700;font-size:11px}
.z-who{display:flex;flex-direction:column;line-height:1.2}.z-who b{font-size:12px}.z-who span{font-size:10px;color:#aeb4bc}
.z-menu{position:absolute;right:0;top:calc(100% + 6px);background:#1d232b;border:1px solid #3c434d;border-radius:10px;min-width:230px;padding:6px;box-shadow:0 12px 30px #000a}
.z-mh{padding:8px 10px 10px;border-bottom:1px solid #3c434d;margin-bottom:4px}.z-mh b{display:block}.z-mh span{font-size:11px;color:#aeb4bc}
.z-hide{display:none!important}
.z-ver{align-self:flex-start;margin:-8px 0 0 52px;font-size:11px;color:#e7bd87!important;border:1px solid #6b5536;border-radius:20px;padding:1px 9px;text-decoration:none!important;cursor:pointer;white-space:nowrap}.z-ver:hover{background:#2b241c;border-color:#cd9b60}
.z-vmod{position:fixed;inset:0;background:#000b;z-index:2000;display:flex;align-items:center;justify-content:center;padding:20px}.z-vmod[hidden]{display:none}
.z-vbox{background:#1d232b;border:1px solid #3c434d;border-radius:12px;width:min(720px,100%);max-height:86vh;display:flex;flex-direction:column;box-shadow:0 20px 60px #000c;color:#f4f4f4;font-family:Montserrat,'Segoe UI',Arial,sans-serif;text-align:left}
.z-vtop{display:flex;align-items:baseline;gap:12px;padding:14px 18px;border-bottom:1px solid #3c434d}.z-vtop b{font-size:16px}.z-vtop span{font-size:12px;color:#aeb4bc;flex:1}
.z-vx{background:none;border:0;color:#aeb4bc;font-size:24px;line-height:1;cursor:pointer;padding:0 4px}.z-vx:hover{color:#fff}
.z-vlist{list-style:none;margin:0;padding:6px 18px 16px;overflow:auto}.z-vlist>li{padding:12px 0;border-bottom:1px solid #2c333c}.z-vlist>li:last-child{border:0}
.z-vlist>li:first-child .zv-h b{background:#cd9b60;color:#1a1205}
.zv-h{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}.zv-h b{font-size:12px;border:1px solid #cd9b60;color:#e7bd87;border-radius:12px;padding:0 8px}.zv-h span{font-size:11px;color:#aeb4bc}.zv-h strong{font-size:13px}
.z-vlist ul{margin:6px 0 0;padding-left:20px;font-size:12.5px;color:#d5d9de;line-height:1.5}
body.z-shell{padding-left:236px}
@media(max-width:860px){body.z-shell{padding-left:0}.z-side{transform:translateX(-100%);transition:transform .2s}body.z-open .z-side{transform:none;box-shadow:0 0 0 100vmax #0009}.z-burger{display:block}.z-top{padding:9px 14px}.z-who{display:none}.z-user>summary{padding:4px}}
@media print{.z-side,.z-top{display:none!important}body.z-shell{padding-left:0}}
</style>'''
SHELL_JS='''<script>
(function(){var b=document.querySelector('.z-burger');if(b)b.onclick=function(e){e.stopPropagation();document.body.classList.toggle('z-open')};
document.addEventListener('click',function(e){if(document.body.classList.contains('z-open')&&!e.target.closest('.z-side'))document.body.classList.remove('z-open');
 var d=document.querySelector('.z-user[open]');if(d&&!e.target.closest('.z-user'))d.removeAttribute('open')});
document.addEventListener('keydown',function(e){if(e.key==='Escape'){var d=document.querySelector('.z-user[open]');if(d)d.removeAttribute('open');var m=document.getElementById('zvmod');if(m)m.hidden=true}});
var vm=document.getElementById('zvmod');if(vm){document.body.appendChild(vm);document.addEventListener('click',function(e){if(e.target.closest('[data-zver]')){e.preventDefault();vm.hidden=false;document.body.classList.remove('z-open')}else if(e.target.closest('[data-zverx]')||e.target===vm)vm.hidden=true})}})();
</script>'''

IC={'dg':'<circle cx="11" cy="11" r="7"/><path d="M21 21l-5-5M8 11h6M11 8v6"/>','res':'<path d="M3 13h4v8H3zM10 8h4v13h-4zM17 3h4v18h-4z"/>','tl':'<path d="M3 6h10M3 12h16M3 18h7"/>',
 'par':'<circle cx="12" cy="12" r="9"/><path d="M9 9v6M15 9v6"/>','ala':'<path d="M12 3 2 20h20zM12 10v4M12 17h.01"/>',
 'oee':'<path d="M4 18a8 8 0 1 1 16 0"/><path d="M12 18l4-6"/>','maq':'<rect x="3" y="4" width="18" height="12" rx="1"/><path d="M8 20h8M12 16v4"/>',
 'map':'<path d="M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3z"/><path d="M9 3v15M15 6v15"/>','cube':'<path d="M12 2 3 7v10l9 5 9-5V7z"/><path d="M3 7l9 5 9-5M12 12v10"/>',
 'calc':'<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7h.01"/>','doc':'<path d="M6 2h9l5 5v15H6z"/><path d="M14 2v6h6M9 13h8M9 17h6"/>',
 'up':'<path d="M12 16V4M6 10l6-6 6 6M4 20h16"/>','user':'<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6 8-6s8 2 8 6"/>',
 'key':'<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>','out':'<path d="M15 4h4v16h-4M10 8l-4 4 4 4M6 12h11"/>',
 'inbox':'<path d="M3 13h5l2 3h4l2-3h5M3 13l3-8h12l3 8v7H3z"/>','users':'<circle cx="9" cy="8" r="3.5"/><path d="M2 20c0-3.5 3-5.5 7-5.5s7 2 7 5.5M16 4.5a3.5 3.5 0 0 1 0 7M18 14.5c2.5.6 4 2.5 4 5.5"/>',
 'log':'<path d="M4 5h16M4 10h16M4 15h10M4 20h7"/>','eye':'<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>','target':'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>'}
def ic(k): return f'<svg viewBox="0 0 24 24" aria-hidden="true">{IC[k]}</svg>'
SECCIONES=[('res','Resumen','res'),('tl','Línea de tiempo','tl'),('par','Paradas y causas','par'),('ala','Alarmas','ala'),('oee','OEE y producción','oee'),('maq','Por máquina','maq')]

def logo_img(h=38): return f'<img src="/logo.png" alt="CUPRA" style="height:{h}px;width:auto">'
def fondo_html():
    hay=[(k,t) for k,f,t in FONDOS if (ROOT/f).exists()]
    if not hay: return ''
    k,t=secrets.choice(hay)
    return f'''<div class="fondo3d" aria-hidden="true"><iframe src="/fondo/{k}" tabindex="-1" title=""></iframe></div><div class="fondo-cap" aria-hidden="true"><b>{E(t)}</b><span>{APP_SUB}</span></div>'''
def brand_auth():
    return f'''<div style="display:flex;align-items:center;gap:14px">{logo_img(56)}<div><h1 style="font-size:24px;letter-spacing:-.4px">ZLT <span style="color:var(--gold)">REPORT</span></h1><div class="muted" style="font-size:12px">{APP_SUB}</div></div></div>'''

def side_html(u,actual):
    """actual: clave de la sección marcada ('res','tl'... en la app; 'cta','clave','sol','usr','reg' en las demás)."""
    def a(k,txt,icon,href,extra='',cls=''):
        return f'<a class="z-nav{" on" if k==actual else ""}{cls}" href="{href}" data-sec="{k}"{extra}>{ic(icon)}{txt}</a>'
    g=[]
    # Diagnóstico de la línea: solo administradores
    dg=a('dg','Diagnóstico','dg','/#dg') if u['rol']=='admin' else ''
    g.append('<div class="z-g"><h4>Análisis</h4>'+''.join(a(k,t,i,'/#'+k) for k,t,i in SECCIONES)+dg+'</div>')
    lin=a('map','Mapa de la línea','map','/#map')
    for k,(f,t) in H3D.items():
        if (ROOT/f).exists(): lin+=a('3d'+k,t,'cube','/3d/'+k,' target="_blank" rel="noopener"')
    g.append('<div class="z-g"><h4>Línea</h4>'+lin+'</div>')
    dat=a('inf','Generar informe','doc','/#res',' data-act="report"')
    if u['rol']=='admin': dat+=a('csv','Cargar CSV','up','/#res',' data-act="csv"')
    dat+=a('calc','Cómo se calcula','calc','/#calc')
    g.append('<div class="z-g"><h4>Datos</h4>'+dat+'</div>')
    if u['rol']=='admin':
        n=n_pendientes(); badge=f'<span class="z-badge">{n}</span>' if n else ''
        g.append('<div class="z-g"><h4>Administración</h4>'+a('obj','Objetivos de máquinas','target','/#obj')+a('vista','Ver como usuario','eye','/vista?modo=cliente')+a('sol','Solicitudes de acceso'+badge,'inbox','/admin#solicitudes')+a('usr','Usuarios','users','/admin#usuarios')+a('reg','Registro de actividad','log','/admin#registro')+'</div>')
    g.append('<div class="z-g"><h4>Cuenta</h4>'+a('cta','Mi cuenta','user','/cuenta')+a('clave','Cambiar contraseña','key','/cuenta#clave')+a('salir','Cerrar sesión','out','/salir',cls=' z-out')+'</div>')
    return f'''<nav class="z-side" aria-label="Menú"><a class="z-brand" href="/#res">{logo_img()}<span><b>ZLT <span>REPORT</span></b><small>{APP_SUB}</small></span></a>{ver_html()}{"".join(g)}
<div class="z-sign">POWERED BY <b>JOEL ALBERTI</b><br>ZLT &amp; MONITORING</div></nav>'''

def top_html(u,grupo,titulo):
    ini=''.join(w[0] for w in (u['nombre'] or u['usuario']).split()[:2]).upper() or 'U'
    rol=ROLES[u['rol']].split(' ')[0]
    pend=''
    if u['rol']=='admin' and n_pendientes(): pend=f'<a class="z-pend" href="/admin#solicitudes">{n_pendientes()} solicitud{"es" if n_pendientes()>1 else ""} de acceso</a>'
    if u.get('como'):
        pend='<a class="z-como" href="/vista?modo=admin" title="Estás viendo la web igual que un usuario sin permisos de administrador">'+ic('eye')+'<span class="z-como-t">Vista de usuario · </span><b>Volver a administrador</b></a>'+pend
    return f'''<header class="z-top{" z-top-como" if u.get("como") else ""}"><span class="z-burger" role="button" aria-label="Abrir menú"><svg viewBox="0 0 24 24"><path d="M3 6h18M3 12h18M3 18h18"/></svg></span>
<div class="z-crumb" id="zcrumb">{E(grupo)} / <b>{E(titulo)}</b></div><div class="z-sp"></div>{pend}
<details class="z-user"><summary><span class="z-av">{E(ini)}</span><span class="z-who"><b>{E(u["nombre"])}</b><span>{E(u["usuario"].upper())} · {rol}</span></span></summary>
<div class="z-menu"><div class="z-mh"><b>{E(u["nombre"])}</b><span>ID SEAT {E(u["usuario"].upper())} · {ROLES[u["rol"]]}</span></div>
<a class="z-nav" href="/cuenta">{ic('user')}Mi cuenta</a><a class="z-nav" href="/cuenta#clave">{ic('key')}Cambiar contraseña</a>
{f'<a class="z-nav" href="/admin#solicitudes">{ic("inbox")}Solicitudes de acceso</a>' if u['rol']=='admin' else ''}{f'<a class="z-nav" href="/vista?modo=admin">{ic("eye")}Volver a vista de administrador</a>' if u.get('como') else ''}<a class="z-nav z-out" href="/salir">{ic('out')}Cerrar sesión</a></div></details></header>'''

def page(title,body,extra=''):
    return f'''<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E(title)} · {APP_NOMBRE}</title>{CSS}{SHELL_CSS}</head><body{' class="z-shell"' if 'z-side' in body else ''}>{body}{SHELL_JS}{extra}</body></html>'''.encode('utf-8')
def shell(u,actual,grupo,titulo,contenido):
    return side_html(u,actual)+top_html(u,grupo,titulo)+f'<main class="wrap">{contenido}</main>'
def topbar(u,actual=''):   # compatibilidad: páginas sueltas (p. ej. sin permiso)
    return side_html(u,actual)+top_html(u,'',APP_NOMBRE) if u else ''

def login_page(msg='',user='',siguiente='/'):
    e=f'<div class="err">{E(msg)}</div>' if msg else ''
    return page('Iniciar sesión',f'''{fondo_html()}<div class="auth con3d"><div class="authbox">{brand_auth()}
<form class="authcard" method="post" action="/entrar"><input type="hidden" name="siguiente" value="{E(siguiente)}">
<h2>Iniciar sesión</h2><p class="lead">Entra con tu ID SEAT y tu contraseña.</p>
<div class="field"><label for="usuario">ID SEAT</label><input id="usuario" class="idseat" name="usuario" value="{E(user.upper())}" autofocus autocomplete="username" maxlength="32" placeholder="ABC1234"><small>7 letras o números.</small></div>
<div class="field"><label for="clave">Contraseña</label><input id="clave" name="clave" type="password" autocomplete="current-password"></div>{e}
<button class="full">Entrar</button><div class="sep">¿Eres nuevo?</div><a class="btn sec full" href="/solicitar">Solicitar acceso</a></form>
<div><div class="sign">POWERED BY <b>JOEL ALBERTI</b> · ZLT &amp; MONITORING · v{VERSION}</div><p class="muted" style="font-size:11px;margin:6px 0 0;text-align:center">¿Olvidaste la contraseña? Escribe a <span class="mono">{ADMIN_MAIL}</span></p></div></div></div>''')

SOL_JS=r'''<script>
(function(){var f=document.getElementById('fsol');if(!f||!window.fetch)return;var id=document.getElementById('idseat');
id.addEventListener('input',function(){id.value=id.value.toUpperCase().replace(/[^A-Z0-9]/g,'')});
f.addEventListener('submit',function(e){e.preventDefault();var m=document.getElementById('msg');m.textContent='';
 if(!/^[A-Z0-9]{7}$/.test(id.value)){m.textContent='El ID SEAT tiene 7 letras o números, sin espacios.';id.focus();return}
 var b=f.querySelector('button');b.disabled=true;b.textContent='Enviando…';
 fetch('/solicitar',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded','X-ZLT':'1'},body:new URLSearchParams(new FormData(f)).toString()})
 .then(function(r){return r.json()}).then(function(j){b.disabled=false;b.textContent='Solicitar acceso y notificar por correo electrónico';if(!j.ok){m.textContent=j.error;return}
  if(j.mailto)location.href=j.mailto;document.getElementById('caja').innerHTML=j.html;window.scrollTo(0,0)})
 .catch(function(){b.disabled=false;b.textContent='Solicitar acceso y notificar por correo electrónico';m.textContent='Sin conexión con el servidor. Inténtalo de nuevo.'})});})();
</script>'''
def solicitar_page(msg='',f=None):
    f=f or {}; e=f'<div class="err" id="msg">{E(msg)}</div>' if msg else '<div class="err" id="msg"></div>'
    ops=''.join(f'<option{" selected" if d==f.get("depto") else ""}>{E(d)}</option>' for d in DEPTOS)
    return page('Solicitar acceso',f'''{fondo_html()}<div class="auth con3d"><div class="authbox wide" id="caja">{brand_auth()}
<form class="authcard" id="fsol" method="post" action="/solicitar"><h2>Solicitar acceso</h2>
<p class="lead">Rellena tus datos. Al enviarlos se avisa por correo al administrador y, cuando lo apruebe, podrás entrar con la contraseña que elijas aquí.</p>
<div class="row2"><div class="field"><label for="idseat">ID SEAT *</label><input id="idseat" class="idseat" name="idseat" maxlength="7" required placeholder="ABC1234" autocomplete="off" value="{E((f.get('idseat') or '').upper())}"><small>7 letras o números.</small></div>
<div class="field"><label for="nombre">Nombre y apellidos *</label><input id="nombre" name="nombre" required maxlength="60" value="{E(f.get('nombre') or '')}"></div></div>
<div class="field"><label for="depto">Departamento *</label><select id="depto" name="depto">{ops}</select></div>
<div class="row2"><div class="field"><label for="clave">Contraseña *</label><input id="clave" name="clave" type="password" required minlength="6" autocomplete="new-password"><small>Mínimo 6 caracteres.</small></div>
<div class="field"><label for="clave2">Repite la contraseña *</label><input id="clave2" name="clave2" type="password" required minlength="6" autocomplete="new-password"></div></div>
<div class="field"><label for="comentario">Comentario (opcional)</label><textarea id="comentario" name="comentario" maxlength="500" placeholder="Añade un comentario si lo ves necesario">{E(f.get('comentario') or '')}</textarea></div>
{e}<button class="full">Solicitar acceso y notificar por correo electrónico</button><a href="/entrar" style="text-align:center;font-size:12px">Ya tengo cuenta, iniciar sesión</a></form></div></div>''',SOL_JS)

def correo_solicitud(n,s):
    asunto=f'Solicitud de acceso {APP_NOMBRE} · {n.upper()} · {s["nombre"]}'
    cuerpo=(f'Hola Joel,\n\nSolicito acceso a la aplicación {APP_NOMBRE}.\n\nID SEAT: {n.upper()}\nNombre: {s["nombre"]}\n'
            f'Departamento: {s["depto"]}\nFecha: {s["fecha"][:16]}\n\nComentario:\n{s["comentario"] or "(sin comentario)"}\n\nMuchísimas gracias,\n{s["nombre"]}')
    from urllib.parse import quote
    return asunto,cuerpo,f'mailto:{ADMIN_MAIL}?subject={quote(asunto)}&body={quote(cuerpo)}'
def enviar_outlook(asunto,cuerpo):
    """Envía el aviso con el Outlook de este PC (el del servidor), sin que lo vea quien pide acceso.
    Usa PowerShell + Outlook de Windows; no hace falta instalar nada. Devuelve (ok, detalle)."""
    if os.name!='nt': return False,'no es Windows'
    f=ADMIN_DIR/f'.correo_{secrets.token_hex(6)}.json'
    try:
        f.write_text(json.dumps({'to':ADMIN_MAIL,'subject':asunto,'body':cuerpo},ensure_ascii=False),encoding='utf-8')
        ps=("$ErrorActionPreference='Stop';$d=Get-Content -Raw -Encoding UTF8 -LiteralPath '"+str(f).replace("'","''")+"'|ConvertFrom-Json;"
            "$o=New-Object -ComObject Outlook.Application;$m=$o.CreateItem(0);$m.To=$d.to;$m.Subject=$d.subject;$m.Body=$d.body;$m.Send();'OK'")
        r=subprocess.run(['powershell','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-Command',ps],capture_output=True,text=True,timeout=40,
                         creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        out=(r.stdout or '').strip()
        if r.returncode==0 and out.endswith('OK'): return True,''
        return False,((r.stderr or out or f'código {r.returncode}').strip().splitlines() or [''])[0][:250]
    except Exception as e: return False,str(e)[:250]
    finally:
        try: f.unlink()
        except OSError: pass
def solicitud_enviada_html(n,s,auto=True):
    mailto=correo_solicitud(n,s)[2]
    aviso=('<p class="lead" style="margin:0">Tu solicitud ha llegado al administrador. No tienes que hacer nada más.</p>' if auto else
           f'<p class="lead" style="margin:0">Se ha abierto Outlook con el correo ya escrito para el administrador. Solo tienes que pulsar <b>Enviar</b>.</p><p class="muted" style="font-size:11px;margin:0">¿No se ha abierto Outlook? <a href="{E(mailto)}">Ábrelo aquí</a>.</p>')
    return f'''{brand_auth()}<div class="authcard"><h2>Solicitud enviada</h2>{aviso}
<p class="muted" style="font-size:12px;margin:0">Cuando la apruebe podrás entrar con tu ID SEAT <b class="mono">{E(n.upper())}</b> y la contraseña que has elegido.</p>
<a class="btn sec full" href="/entrar">Volver a iniciar sesión</a></div>'''

def setup_page(msg=''):
    e=f'<div class="err">{E(msg)}</div>' if msg else ''
    return page('Primer arranque',f'''<div class="auth"><div class="authbox">{brand_auth()}<form class="authcard" method="post" action="/primer-arranque"><h2>Primer arranque</h2>
<p class="lead">Crea el usuario <b>administrador</b>. Con él podrás aprobar solicitudes y dar de alta al resto desde el Panel admin.</p>
<div class="field"><label>ID SEAT</label><input name="usuario" class="idseat" autofocus></div><div class="field"><label>Nombre</label><input name="nombre"></div>
<div class="field"><label>Contraseña (mín. 6)</label><input name="clave" type="password"></div><div class="field"><label>Repite la contraseña</label><input name="clave2" type="password"></div>{e}
<button class="full">Crear administrador</button></form></div></div>''')

def cuenta_page(u,msg='',ok=False,obligatorio=False):
    m=f'<div class="{"okm" if ok else "err"}">{E(msg)}</div>' if msg else ''
    form=f'''<form class="card stack" id="clave" method="post" action="/cuenta"><h2>Cambiar contraseña</h2><div class="sub" style="margin:0">Mínimo 6 caracteres.</div>
<div class="field"><label>Contraseña actual</label><input name="actual" type="password" autocomplete="current-password"></div>
<div class="field"><label>Nueva contraseña</label><input name="nueva" type="password" autocomplete="new-password"></div><div class="field"><label>Repite la nueva</label><input name="nueva2" type="password" autocomplete="new-password"></div>{m}
<button>Guardar contraseña</button></form>'''
    if obligatorio:
        return page('Mi cuenta',f'''<div class="auth"><div class="authbox">{brand_auth()}<div class="callout">Tienes una contraseña provisional: cámbiala para continuar.</div>{form}<a href="/salir" style="text-align:center;font-size:12px">Cerrar sesión</a></div></div>''')
    d=USERS.get(u['usuario'],{}); otras=sum(1 for s in SESS.values() if s['usuario']==u['usuario'])-1
    datos=f'''<div class="card"><h2>Datos</h2><div class="sub">Para cambiarlos, habla con el administrador</div><div class="tbl"><table>
<tr><td class="muted">ID SEAT</td><td class="mono">{E(u["usuario"].upper())}</td></tr><tr><td class="muted">Nombre</td><td>{E(u["nombre"])}</td></tr>
<tr><td class="muted">Departamento</td><td>{E(d.get("depto") or "—")}</td></tr><tr><td class="muted">Rol</td><td><span class="pill admin">{ROLES[u["rol"]]}</span></td></tr>
<tr><td class="muted">Último acceso</td><td>{E(d.get("ultimo_acceso") or "—")}</td></tr><tr><td class="muted">Alta</td><td>{E(d.get("creado") or "—")}</td></tr></table></div>
<div class="row" style="margin-top:14px"><form method="post" action="/cuenta/cerrar-otras" style="margin:0"><button class="sec" {"disabled" if otras<1 else ""}>Cerrar sesión en los demás equipos{f" ({otras})" if otras>0 else ""}</button></form><a class="btn bad" href="/salir">Cerrar sesión</a></div></div>'''
    return page('Mi cuenta',shell(u,'cta','Cuenta','Mi cuenta',f'<div class="pagehead"><div><h1>Mi cuenta</h1><p>Tus datos, tu contraseña y tus sesiones abiertas</p></div></div><div class="grid2">{datos}{form}</div>'))

ADMIN_JS=r'''<script>
const H={'Content-Type':'application/json','X-ZLT':'1'};let ST=null;
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ROL={admin:'Administrador',cliente:'Cliente'};
function dur(s){s=Math.round(s||0);if(s<60)return s?'<1 min':'—';let m=Math.round(s/60);return m<60?m+' min':Math.floor(m/60)+' h '+String(m%60).padStart(2,'0')+' min'}
function verReg(u){let f=document.getElementById('fu');if(![...f.options].some(o=>o.value==u))f.innerHTML+=`<option>${esc(u)}</option>`;f.value=u;document.getElementById('fe').value='';filtrar();location.hash='registro';document.getElementById('registro').scrollIntoView()}
function hace(seg){if(seg==null)return '';seg=Math.round(seg);if(seg<60)return 'hace '+seg+' s';if(seg<3600)return 'hace '+Math.round(seg/60)+' min';return 'hace '+(seg/3600).toFixed(1)+' h'}
async function cargar(){try{let r=await fetch('/api/admin/estado',{cache:'no-store'});if(r.status==401||r.status==403){location.href='/entrar';return}ST=await r.json();pintar()}catch(e){document.getElementById('msg').textContent='Sin conexión con el servidor'}}
async function acc(o,conf){if(conf&&!confirm(conf))return;let r=await fetch('/api/admin/accion',{method:'POST',headers:H,body:JSON.stringify(o)});let j=await r.json();let m=document.getElementById('msg');m.className=j.ok?'okm':'err';m.textContent=j.ok?(j.msg||'Hecho'):j.error;if(j.clave)prompt('Contraseña provisional (cópiala y pásasela al usuario):',j.clave);cargar()}
function pintar(){const s=ST;
 if(s.version)document.getElementById('ver').innerHTML=`<b>Versión v${esc(s.version.version)}</b>`+(s.version.version_app&&s.version.version_app!==s.version.version?` <span style="color:#ed7b77">(la app HTML es la v${esc(s.version.version_app)}: copia también ZLT_LEGATO_PARADAS_Aplicacion.html)</span>`:'')+` · Servidor en marcha desde <b>${esc(s.version.iniciado)}</b> · programa (paradas_servidor.py) del <b>${esc(s.version.programa)}</b> · app (HTML) del <b>${esc(s.version.app)}</b> · puerto ${s.version.puerto}`;
 document.getElementById('kpis').innerHTML=[[s.solicitudes.length,'Solicitudes pendientes',s.solicitudes.length?'hot':''],[s.usuarios.length,'Usuarios'],[s.conectados.length,'Conectados ahora'],[s.hoy.accesos,'Accesos hoy'],[s.hoy.personas,'Personas hoy'],[s.hoy.subidas,'CSV subidos hoy'],[s.hoy.fallidos,'Intentos fallidos hoy']].map(([v,l,c])=>`<div class="kpi ${c||''}"><div class="v">${v}</div><div class="l">${l}</div></div>`).join('');
 document.querySelectorAll('.z-badge').forEach(b=>{b.textContent=s.solicitudes.length;b.classList.toggle('z-hide',!s.solicitudes.length)});
 document.getElementById('sol').innerHTML=s.solicitudes.length?s.solicitudes.map(x=>`<tr><td class="mono"><b>${esc(x.id.toUpperCase())}</b></td><td>${esc(x.nombre)}</td><td>${esc(x.depto)}</td><td>${esc(x.fecha.slice(0,16))}</td>
 <td class="cmt">${x.comentario?'“'+esc(x.comentario)+'”':'<span class="muted" style="font-style:normal">sin comentario</span>'}</td>
 <td><select id="rol_${esc(x.id)}"><option value="cliente">Cliente (solo consulta)</option><option value="admin">Administrador</option></select></td>
 <td><div class="row" style="justify-content:flex-end"><button class="okb" onclick="acc({accion:'aprobar',usuario:'${esc(x.id)}',rol:document.getElementById('rol_${esc(x.id)}').value})">✓ Aprobar</button>
 <button class="bad" onclick="acc({accion:'rechazar',usuario:'${esc(x.id)}'},'¿Rechazar la solicitud de ${esc(x.nombre)}?')">✕ Rechazar</button></div></td></tr>`).join(''):'<tr><td colspan="7" class="muted">No hay solicitudes pendientes.</td></tr>';
 document.getElementById('solr').innerHTML=s.resueltas.length?s.resueltas.map(x=>`<tr><td class="mono">${esc(x.id.toUpperCase())}</td><td>${esc(x.nombre)}</td><td>${esc(x.depto)}</td><td><span class="pill ${x.estado=='aprobada'?'on':'off'}">${x.estado}</span></td><td>${esc(x.rol?ROL[x.rol]:'—')}</td><td>${esc((x.resuelta||'').slice(0,16))}</td><td class="muted">${esc(x.por||'')}</td></tr>`).join(''):'<tr><td colspan="7" class="muted">Ninguna todavía</td></tr>';
 document.getElementById('con').innerHTML=s.conectados.length?s.conectados.map(c=>`<tr><td><b>${esc(c.nombre)}</b> <span class="muted">${esc(c.usuario.toUpperCase())}</span></td><td>${esc(c.desde.slice(11,16))}</td><td>${dur(c.activo)}</td><td>${esc(c.viendo)||'<span class="muted">—</span>'}</td><td>${hace(c.visto)}</td><td class="muted" title="${esc(c.navegador)}">${esc(c.ip)}</td><td>${c.yo?'<span class="pill">tú</span>':`<button class="bad" onclick="acc({accion:'expulsar',id:'${c.id}'},'¿Cerrar la sesión de ${esc(c.nombre)}?')">Cerrar sesión</button>`}</td></tr>`).join(''):'<tr><td colspan="7" class="muted">Nadie conectado ahora mismo</td></tr>';
 document.getElementById('usoT').innerHTML=(s.uso||[]).map(x=>`<tr><td><b>${esc(x.nombre)}</b> <span class="muted">${esc(x.usuario.toUpperCase())}</span></td><td class="r">${dur(x.hoy)}</td><td class="r"><b>${dur(x.semana)}</b></td><td class="r">${dur(x.total)}</td><td class="r">${x.dias}</td><td class="r">${x.consultas}</td><td class="r">${x.informes}</td>
 <td>${x.top.length?esc(x.top.join(', ')):'<span class="muted">—</span>'}</td><td class="muted" style="max-width:320px">${esc(x.ultima)||'—'}</td><td><button class="sec" onclick="verReg('${esc(x.usuario)}')">Ver consultas</button></td></tr>`).join('')||'<tr><td colspan="10" class="muted">Sin datos todavía</td></tr>';
 document.getElementById('usr').innerHTML=s.usuarios.map(u=>`<tr><td><b>${esc(u.nombre)}</b><br><span class="muted mono">${esc(u.usuario.toUpperCase())}</span>${u.depto?`<br><span class="muted">${esc(u.depto)}</span>`:''}</td>
 <td><select onchange="acc({accion:'rol',usuario:'${u.usuario}',rol:this.value})">${Object.keys(ROL).map(r=>`<option value="${r}" ${r==u.rol?'selected':''}>${ROL[r]}</option>`).join('')}</select></td>
 <td>${u.activo?(u.online?'<span class="pill on">conectado</span>':'<span class="pill">activo</span>'):'<span class="pill off">desactivado</span>'}${u.cambiar_clave?' <span class="pill" title="Aún no ha cambiado la contraseña provisional">clave prov.</span>':''}</td>
 <td>${esc(u.ultimo_acceso||'nunca')}</td><td>${u.accesos}</td><td>${u.subidas}</td><td class="muted">${esc(u.creado)}</td>
 <td class="row"><button class="sec" onclick="acc({accion:'reset',usuario:'${u.usuario}'},'¿Generar contraseña provisional para ${esc(u.nombre)}? Se cerrarán sus sesiones.')">Nueva clave</button>
 <button class="sec" onclick="acc({accion:'activo',usuario:'${u.usuario}',activo:${!u.activo}})">${u.activo?'Desactivar':'Activar'}</button>
 <button class="bad" onclick="acc({accion:'borrar',usuario:'${u.usuario}'},'¿Borrar el usuario ${esc(u.nombre)}? El registro se conserva.')">Borrar</button></td></tr>`).join('');
 filtrar()}
function filtrar(){if(!ST)return;let fu=document.getElementById('fu').value,fe=document.getElementById('fe').value,ft=document.getElementById('ft').value.toLowerCase();
 let us=[...new Set(ST.registro.map(r=>r.usuario))].sort(),sel=document.getElementById('fu');if(sel.options.length-1!=us.length){sel.innerHTML='<option value="">Todos los usuarios</option>'+us.map(u=>`<option>${esc(u)}</option>`).join('');sel.value=fu}
 let ev=[...new Set(ST.registro.map(r=>r.evento))].sort(),se=document.getElementById('fe');if(se.options.length-1!=ev.length){se.innerHTML='<option value="">Todos los eventos</option>'+ev.map(u=>`<option>${esc(u)}</option>`).join('');se.value=fe}
 let rows=ST.registro.filter(r=>(!fu||r.usuario==fu)&&(!fe||r.evento==fe)&&(!ft||(r.detalle+' '+r.ip+' '+r.fecha).toLowerCase().includes(ft)));
 document.getElementById('reg').innerHTML=rows.slice(0,300).map(r=>`<tr><td>${esc(r.fecha)}</td><td>${esc(r.usuario)}</td><td>${esc(r.ip)}</td><td class="ev-${esc(r.evento)}">${esc(r.evento)}</td><td>${esc(r.detalle)}</td></tr>`).join('')||'<tr><td colspan="5" class="muted">Sin registros</td></tr>';
 document.getElementById('nreg').textContent=rows.length>300?`(mostrando 300 de ${rows.length})`:`(${rows.length})`}
function nuevo(f){acc({accion:'crear',usuario:f.usuario.value,nombre:f.nombre.value,rol:f.rol.value,clave:f.clave.value});f.reset();return false}
function marcar(){let h=location.hash.slice(1)||'solicitudes',k={solicitudes:'sol',usuarios:'usr',registro:'reg'}[h]||'sol';document.querySelectorAll('.z-nav[data-sec]').forEach(a=>a.classList.toggle('on',a.dataset.sec==k));
 let t={sol:'Solicitudes de acceso',usr:'Usuarios',reg:'Registro de actividad'}[k];document.getElementById('zcrumb').innerHTML='Administración / <b>'+t+'</b>'}
window.addEventListener('hashchange',marcar);marcar();
cargar();setInterval(cargar,15000);
</script>'''
def admin_page(u):
    body='''<div class="pagehead"><div><h1>Panel de administración</h1><p id="ver"></p></div><span id="msg"></span></div>
<div class="kpis" id="kpis"></div>
<div class="card" id="solicitudes"><h2>Solicitudes de acceso</h2><div class="sub">Llegan desde la pantalla «Solicitar acceso» (y por correo). Elige el rol y pulsa Aprobar: la persona entra con su ID SEAT y la contraseña que eligió.</div>
<div class="tbl"><table><thead><tr><th>ID SEAT</th><th>Nombre</th><th>Departamento</th><th>Recibida</th><th>Comentario</th><th>Rol</th><th></th></tr></thead><tbody id="sol"></tbody></table></div>
<h2 style="margin-top:16px;font-size:11px;color:var(--muted)">Resueltas recientemente</h2><div class="tbl"><table><thead><tr><th>ID SEAT</th><th>Nombre</th><th>Departamento</th><th>Resultado</th><th>Rol</th><th>Fecha</th><th>Por</th></tr></thead><tbody id="solr"></tbody></table></div></div>
<div class="card"><h2>Conectados ahora</h2><div class="tbl"><table><thead><tr><th>Usuario</th><th>Entró</th><th>Tiempo en la app</th><th>Viendo ahora</th><th>Última actividad</th><th>IP</th><th></th></tr></thead><tbody id="con"></tbody></table></div></div>
<div class="card" id="uso"><h2>Uso por persona</h2><div class="sub">Tiempo con la app abierta y a la vista (la pestaña en segundo plano no cuenta) y qué ha consultado en los últimos 7 días. El detalle de cada consulta está en el Registro de actividad (eventos «consulta» e «informe»).</div>
<div class="tbl"><table><thead><tr><th>Usuario</th><th class="r">Hoy</th><th class="r">Últimos 7 días</th><th class="r">Total</th><th class="r">Días (7)</th><th class="r">Consultas (7)</th><th class="r">Informes (7)</th><th>Lo más consultado</th><th>Última consulta</th><th></th></tr></thead><tbody id="usoT"></tbody></table></div></div>
<div class="card" id="usuarios"><h2>Usuarios</h2><div class="tbl"><table><thead><tr><th>Usuario</th><th>Rol</th><th>Estado</th><th>Último acceso</th><th>Accesos</th><th>CSV subidos</th><th>Creado</th><th></th></tr></thead><tbody id="usr"></tbody></table></div>
<h2 style="margin-top:18px">Nuevo usuario</h2><form class="row" onsubmit="return nuevo(this)"><input name="usuario" placeholder="ID SEAT (p. ej. SCANO04)" required pattern="[a-zA-Z0-9._-]{2,32}">
<input name="nombre" placeholder="Nombre y apellido"><select name="rol"><option value="cliente">Cliente (solo consulta)</option><option value="admin">Administrador</option></select>
<input name="clave" placeholder="Contraseña (vacío = generar)" ><button>Crear</button></form>
<p class="muted" style="font-size:12px">La contraseña inicial es provisional: el usuario tendrá que cambiarla la primera vez que entre.</p></div>
<div class="card" id="registro"><div class="row" style="margin-bottom:10px"><h2 style="margin:0">Registro de actividad <span class="muted" id="nreg"></span></h2><span style="flex:1"></span>
<select id="fu" onchange="filtrar()"><option value="">Todos los usuarios</option></select><select id="fe" onchange="filtrar()"><option value="">Todos los eventos</option></select>
<input id="ft" placeholder="Buscar…" oninput="filtrar()"><a class="btn" href="/api/admin/registro.csv">Descargar CSV</a></div>
<div class="tbl"><table><thead><tr><th>Fecha</th><th>Usuario</th><th>IP</th><th>Evento</th><th>Detalle</th></tr></thead><tbody id="reg"></tbody></table></div></div>'''
    return page('Panel admin',shell(u,'sol','Administración','Solicitudes de acceso',body),ADMIN_JS)

# Menú dentro de la app: cada sección muestra solo sus tarjetas (Resumen = todo, como antes).
APP_JS=r'''<script>
(function(){
var SEC={tl:['Línea de tiempo'],par:['Reparto del tiempo','Paradas por causa','Paradas, de más larga'],ala:['Alarmas'],oee:['OEE','Producción','Indicadores de LEGATO'],maq:['Resumen por máquina','Comparar'],map:['Mapa de la línea'],calc:['Cómo se calcula'],dg:['Diagnóstico de la línea'],obj:['Objetivos de máquinas']};
var IDS={tlcard:'tl',mapcard:'map',cmpcard:'maq'};
var TIT={res:['Análisis','Resumen'],tl:['Análisis','Línea de tiempo'],par:['Análisis','Paradas y causas'],ala:['Análisis','Alarmas'],oee:['Análisis','OEE y producción'],maq:['Análisis','Por máquina'],map:['Línea','Mapa de la línea'],calc:['Datos','Cómo se calcula'],dg:['Análisis','Diagnóstico'],obj:['Administración','Objetivos de máquinas']};
function cur(){var h=location.hash.slice(1);return SEC[h]&&(h!=='obj'||window.ZLT_ADMIN)?h:'res'}
function secOf(c){if(IDS[c.id])return IDS[c.id];var h=c.querySelector('h2');if(!h)return null;var t=h.textContent.trim();for(var k in SEC)if(SEC[k].some(function(p){return t.indexOf(p)===0}))return k;return '?'}
var pend=0;
function apply(){pend=0;var k=cur(),out=document.getElementById('out');if(!out)return;
 out.querySelectorAll('.card').forEach(function(c){if(c.parentElement.closest('.card'))return;var s=secOf(c);c.classList.toggle('z-hide',k!=='res'&&s!==null&&s!==k||k==='res'&&s==='dg')});
 out.querySelectorAll('.grid2').forEach(function(g){var cs=[].filter.call(g.children,function(x){return x.classList.contains('card')});g.classList.toggle('z-hide',cs.length>0&&cs.every(function(x){return x.classList.contains('z-hide')}))});
 document.querySelectorAll('.z-nav[data-sec]').forEach(function(a){a.classList.toggle('on',a.dataset.sec===k)});
 var t=TIT[k],z=document.getElementById('zcrumb');if(z)z.innerHTML=t[0]+' / <b>'+t[1]+'</b>';
 document.title=t[1]+' · ZLT Report';if(window.zConsulta)zConsulta()}
function later(){if(!pend){pend=1;requestAnimationFrame(apply)}}
var out=document.getElementById('out');if(out)new MutationObserver(later).observe(out,{childList:true,subtree:true});
window.addEventListener('hashchange',function(){apply();window.scrollTo(0,0);setTimeout(function(){window.dispatchEvent(new Event('resize'))},30)});
document.querySelectorAll('.z-nav[data-act]').forEach(function(a){a.addEventListener('click',function(e){e.preventDefault();document.body.classList.remove('z-open');
 var x=a.dataset.act;if(x==='report'){var r=document.getElementById('report');if(r)r.click()}else if(x==='csv'){var f=document.getElementById('file');if(f)f.click()}})});
// registro de uso: qué se consulta (sección + día/turno/máquina) y tiempo con la app a la vista
var ZH={'Content-Type':'application/json','X-ZLT':'1'},lastQ='',qT=0;
function sel(id){var e=document.getElementById(id);return e&&e.selectedIndex>=0?e.options[e.selectedIndex].text:''}
function que(){return [TIT[cur()][1],sel('day'),sel('shift'),sel('mach')].filter(Boolean).join(' · ')}
function post(u,o){return fetch(u,{method:'POST',headers:ZH,body:JSON.stringify(o)}).then(function(r){if(r.status==401)location.href='/entrar';return r}).catch(function(){})}
window.zConsulta=function(){clearTimeout(qT);qT=setTimeout(function(){if(!sel('day'))return;var q=que();if(q===lastQ)return;lastQ=q;post('/api/consulta',{que:q})},2000)};
var rb=document.getElementById('report');if(rb)rb.addEventListener('click',function(){post('/api/consulta',{que:que(),informe:1})});
setInterval(function(){post('/api/latido',{visible:document.visibilityState==='visible'})},30000);
apply();})();
</script>'''
CLIENTE_JS='''<style>#drop,#file,#folderToggle,#clear,#files,.card.dg{display:none!important}</style>
<script>["dragover","drop"].forEach(t=>window.addEventListener(t,e=>{e.preventDefault();e.stopPropagation()},true));</script>'''
def app_html(u):
    """La app (HTML) tal cual, con el menú lateral, la barra superior y el nombre nuevo inyectados."""
    raw=HTML.read_text(encoding='utf-8')
    for a,b in (('<title>MAG Paradas · Control</title>',f'<title>{APP_NOMBRE}</title>'),('<h1>MAG <span>PARADAS</span></h1>','<h1>ZLT <span>REPORT</span></h1>'),
                ('<p>ZLT LEGATO · GGH + MGH ·',f'<p>{APP_SUB} · GGH + MGH ·'),('<footer>MAG Paradas ·',f'<footer>{APP_NOMBRE} v{VERSION} ·')):
        raw=raw.replace(a,b,1)
    css=SHELL_CSS+'<style>.head .brand img{display:none}</style>'+obj_js(u)
    i=raw.find('</head>'); raw=raw[:i]+css+raw[i:] if i>=0 else css+raw
    i=raw.find('<body'); j=raw.find('>',i)+1 if i>=0 else -1
    if j>0: raw=raw[:i]+'<body class="z-shell">'+side_html(u,'res')+top_html(u,'Análisis','Resumen')+raw[j:]
    tail=SHELL_JS+APP_JS+('' if u['rol']=='admin' else CLIENTE_JS)
    i=raw.rfind('</body>')
    return raw[:i]+tail+raw[i:] if i>=0 else raw+tail


# Logo de CUPRA (PNG) para el menú y las pantallas de acceso
LOGO_PNG=__import__('base64').b64decode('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')

# ---------------------------- servidor ----------------------------
class Handler(BaseHTTPRequestHandler):
    server_version='ZLT'
    sys_version=''
    def ip(self): return self.client_address[0]
    def local(self): return self.ip() in ('127.0.0.1','::1')
    def gzip_ok(self): return 'gzip' in (self.headers.get('Accept-Encoding') or '').lower()
    def send(self,payload,mime,code=200,headers=(),cache='no-store',gz=None):
        """Envía la respuesta. Textos grandes van comprimidos (gzip) si el navegador lo acepta (todos lo hacen).
        gz: el payload ya comprimido (se usa tal cual)."""
        enc=None
        if gz is not None:
            if self.gzip_ok(): payload,enc=gz,'gzip'
            else: payload=gzip.decompress(gz)
        elif len(payload)>2048 and self.gzip_ok() and mime.split(';')[0] in ('text/html','application/json','text/csv','text/plain'):
            payload,enc=gzip.compress(payload,5),'gzip'
        self.send_response(code);self.send_header('Content-Type',mime);self.send_header('Cache-Control',cache)
        self.send_header('X-Frame-Options','SAMEORIGIN');self.send_header('X-Content-Type-Options','nosniff')
        if enc: self.send_header('Content-Encoding',enc)
        if enc or gz is not None or mime.startswith(('text/','application/json')): self.send_header('Vary','Accept-Encoding')
        for k,v in headers: self.send_header(k,v)
        self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
    def send_etag(self,payload,mime):
        """Páginas grandes (app, 3D, logo): el navegador las guarda y solo pregunta si han cambiado.
        Si no han cambiado responde 304 (sin contenido) y el navegador usa su copia."""
        etag='"'+hashlib.sha1(payload).hexdigest()[:20]+'"'
        if etag in (self.headers.get('If-None-Match') or ''):
            self.send_response(304);self.send_header('ETag',etag);self.send_header('Cache-Control','private, no-cache')
            self.send_header('Vary','Accept-Encoding');self.end_headers();return
        self.send(payload,mime,cache='private, no-cache',headers=[('ETag',etag)])
    def js(self,obj,code=200): self.send(json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode('utf-8'),'application/json; charset=utf-8',code)
    def go(self,loc,headers=()):
        self.send_response(303);self.send_header('Location',loc);self.send_header('Content-Length','0')
        for k,v in headers: self.send_header(k,v)
        self.end_headers()
    def token(self):
        c=SimpleCookie()
        try: c.load(self.headers.get('Cookie',''))
        except Exception: return None
        return c[COOKIE].value if COOKIE in c else None
    def user(self,touch=True):
        """Devuelve (token, datos_usuario) o (None, None)."""
        t=self.token()
        with _alock:
            s=SESS.get(t) if t else None
            if not s: return None,None
            u=USERS.get(s['usuario'])
            if not u or not u['activo'] or _now()-s['visto']>SESION_MAX:
                del SESS[t]; save_sess(); return None,None
            if touch: s['visto']=_now(); s['ip']=self.ip()
            return t,dict(u,usuario=s['usuario'])
    def form(self):
        n=int(self.headers.get('Content-Length','0') or 0)
        if n>100_000: return {}
        return {k:v[0] for k,v in parse_qs(self.rfile.read(n).decode('utf-8','replace')).items()}
    def body_json(self):
        n=int(self.headers.get('Content-Length','0') or 0)
        if n>100_000: return {}
        try: return json.loads(self.rfile.read(n) or b'{}')
        except Exception: return {}
    def vista_cliente(self):
        c=SimpleCookie()
        try: c.load(self.headers.get('Cookie',''))
        except Exception: return False
        return VISTA_C in c and c[VISTA_C].value=='cliente'
    def cookie_hdr(self,tok,max_age=SESION_MAX):
        return ('Set-Cookie',f'{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}')

    # ----------------------------- GET -----------------------------
    def do_GET(self):
        url=urlsplit(self.path); p=url.path
        if p=='/logo.png': return self.send_etag(LOGO_PNG,'image/png')
        if p.startswith('/fondo/'):
            f=next((f for k,f,t in FONDOS if k==p[7:]),None)
            if not f or not (ROOT/f).exists(): return self.send_error(404)
            raw=(ROOT/f).read_text(encoding='utf-8'); i=raw.find('</head>')
            return self.send_etag((raw[:i]+FONDO_CSS+raw[i:] if i>=0 else FONDO_CSS+raw).encode('utf-8'),'text/html; charset=utf-8')
        if not USERS:                                   # primer arranque: crear administrador
            if p=='/primer-arranque' and self.local(): return self.send(setup_page(),'text/html; charset=utf-8')
            if self.local(): return self.go('/primer-arranque')
            return self.send(page('Sin configurar','<div class="auth"><div class="authbox"><div class="authcard">El administrador todavía no ha creado los usuarios. Vuelve a intentarlo más tarde.</div></div></div>'),'text/html; charset=utf-8',503)
        if p=='/entrar':
            sig=parse_qs(url.query).get('siguiente',['/'])[0]
            return self.send(login_page(siguiente=sig if sig.startswith('/') and not sig.startswith('//') else '/'),'text/html; charset=utf-8')
        if p=='/solicitar': return self.send(solicitar_page(),'text/html; charset=utf-8')
        if p=='/salir':
            t,u=self.user(False)
            if t:
                with _alock: SESS.pop(t,None)
                save_sess(); log(u['usuario'],self.ip(),'logout')
            return self.go('/entrar',[self.cookie_hdr('x',0)])
        t,u=self.user(p!='/api/yo')
        if not u:
            if p.startswith('/api/'): return self.js({'ok':False,'error':'Sesión caducada: recarga la página y vuelve a entrar'},401)
            return self.go('/entrar' + ('?siguiente='+p if p not in ('/','/index.html') else ''))
        if u.get('cambiar_clave') and p!='/cuenta':
            if p.startswith('/api/'): return self.js({'ok':False,'error':'Cambia tu contraseña provisional (Mi cuenta)'},403)
            return self.go('/cuenta')
        if p=='/api/version': return self.js({'ok':True,'version':VERSION,'fecha':VERSION_FECHA,'cambios':[{'version':v,'fecha':f,'titulo':t,'cambios':xs} for v,f,t,xs in VERSIONES]})
        if p=='/api/yo': return self.js({'ok':True,'usuario':u['usuario'],'nombre':u['nombre'],'rol':u['rol']})
        if p=='/cuenta': return self.send(cuenta_page(u,obligatorio=u.get('cambiar_clave')),'text/html; charset=utf-8')
        if p=='/api/objetivos': return self.js({'ok':True,'obj':objetivos()})
        if p=='/api/manifest':                          # qué ficheros hay (sin contenido)
            sig=parse_qs(url.query).get('sig',[None])[0]
            try: body=manifest(sig)
            except Exception as e: body={'ok':False,'error':str(e)}
            return self.js(body)
        if p=='/api/file':                              # un fichero; la clave cambia si el fichero cambia -> el navegador lo guarda
            k=parse_qs(url.query).get('k',[''])[0]
            gz=file_gz(k) if re.fullmatch(r'[0-9a-f]{16}',k) else None
            if gz is None: return self.js({'ok':False,'error':'Fichero no encontrado (la carpeta ha cambiado): recarga'},404)
            return self.send(b'','application/json; charset=utf-8',cache='private, max-age=31536000, immutable',gz=gz)
        if p=='/api/files':                             # todos los ficheros (versiones anteriores de la web)
            sig=parse_qs(url.query).get('sig',[None])[0]
            try: body,gz=files_gz(sig)
            except Exception as e: body,gz={'ok':False,'error':str(e)},None
            if gz is not None: return self.send(b'','application/json; charset=utf-8',gz=gz)
            return self.js(body)
        if p=='/vista':                                 # administrador: ver la web como un usuario (cliente) y volver
            if u['rol']!='admin': return self.go('/')
            cli=parse_qs(url.query).get('modo',[''])[0]=='cliente'
            log(u['usuario'],self.ip(),'vista_cliente' if cli else 'vista_admin')
            return self.go('/#res',[('Set-Cookie',f'{VISTA_C}={"cliente" if cli else "x"}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESION_MAX if cli else 0}')])
        if p in ('/','/index.html'):
            if u['rol']=='admin' and self.vista_cliente(): u=dict(u,rol='cliente',como=True)
            return self.send_etag(app_html(u).encode('utf-8'),'text/html; charset=utf-8')
        if p.startswith('/3d/') and p[4:] in H3D and (ROOT/H3D[p[4:]][0]).exists():
            return self.send_etag((ROOT/H3D[p[4:]][0]).read_bytes(),'text/html; charset=utf-8')
        if p.startswith('/admin') or p.startswith('/api/admin/'):
            if u['rol']!='admin':
                return self.js({'ok':False,'error':'Solo administradores'},403) if p.startswith('/api/') else self.send(page('Sin permiso',shell(u,'','Administración','Sin permiso','<div class="card">Esta página es solo para administradores.</div>')),'text/html; charset=utf-8',403)
            if p=='/admin': return self.send(admin_page(u),'text/html; charset=utf-8')
            if p=='/api/admin/estado': return self.js(self.estado(t))
            if p=='/api/admin/registro.csv':
                data=LOG_F.read_bytes() if LOG_F.exists() else b''
                return self.send(data,'text/csv; charset=utf-8',headers=[('Content-Disposition','attachment; filename="registro_mag_paradas.csv"')])
        self.send_error(404)

    def estado(self,mi_tok):
        t=_now(); hoy=_fecha()[:10]
        with _alock:
            vivos={}
            con=[]
            for tok,s in SESS.items():
                if t-s['visto']<ONLINE and s['usuario'] in USERS:
                    vivos[s['usuario']]=1
                    con.append({'id':sid(tok),'usuario':s['usuario'],'nombre':USERS[s['usuario']]['nombre'],'ip':s.get('ip',''),'desde':_fecha(s['creada']),'visto':t-s['visto'],'navegador':s.get('ua',''),'yo':tok==mi_tok,'activo':round(s.get('activo',0)),'viendo':s.get('viendo','')})
            us=[{k:v for k,v in dict(d,usuario=n,online=n in vivos).items() if k not in ('salt','hash')} for n,d in sorted(USERS.items())]
            sol=[dict({k:v for k,v in d.items() if k not in ('salt','hash')},id=n) for n,d in SOLS.items()]
        reg=log_tail(2000)
        rh=[r for r in reg if r['fecha'].startswith(hoy)]
        from datetime import timedelta
        d7=[(datetime.now()-timedelta(days=i)).strftime('%Y-%m-%d') for i in range(7)]; d7m=d7[-1]
        uso=[]
        with _alock: act={k:dict(v) for k,v in ACT.items()}
        for n,d in sorted(USERS.items()):
            a=act.get(n,{}); cs=[r for r in reg if r['usuario']==n and r['evento'] in ('consulta','informe') and r['fecha'][:10]>=d7m]
            secs={}
            for r in cs: k=r['detalle'].split(' · ')[0]; secs[k]=secs.get(k,0)+1
            top=sorted(secs.items(),key=lambda x:-x[1])[:3]
            uso.append({'usuario':n,'nombre':d['nombre'],'hoy':a.get(hoy,0),'semana':sum(a.get(x,0) for x in d7),'total':sum(a.values()),
                'dias':sum(1 for x in d7 if a.get(x)),'consultas':sum(r['evento']=='consulta' for r in cs),'informes':sum(r['evento']=='informe' for r in cs),
                'top':[f'{k} ({v})' for k,v in top],'ultima':(cs[0]['fecha'][:16]+' · '+cs[0]['detalle']) if cs else ''})
        uso.sort(key=lambda x:(-x['semana'],x['nombre']))
        return {'ok':True,'version':version_info(),'usuarios':us,'uso':uso,
            'solicitudes':sorted([x for x in sol if x.get('estado')=='pendiente'],key=lambda x:x.get('fecha',''),reverse=True),
            'resueltas':sorted([x for x in sol if x.get('estado')!='pendiente'],key=lambda x:x.get('resuelta',''),reverse=True)[:10],'conectados':sorted(con,key=lambda c:c['visto']),'registro':reg,
            'hoy':{'accesos':sum(r['evento']=='login_ok' for r in rh),'personas':len({r['usuario'] for r in rh if r['evento']=='login_ok'}),
                   'subidas':sum(r['evento']=='subida' for r in rh),'fallidos':sum(r['evento']=='login_fallido' for r in rh)}}

    # ----------------------------- POST -----------------------------
    def do_POST(self):
        url=urlsplit(self.path); p=url.path; ip=self.ip()
        if p=='/primer-arranque':
            if USERS or not self.local(): return self.send_error(403)
            f=self.form(); n=(f.get('usuario') or '').strip().lower()
            if not valid_name(n): return self.send(setup_page('Usuario no válido: 2-32 letras minúsculas, números, punto o guion'),'text/html; charset=utf-8')
            if not valid_pw(f.get('clave')) or f.get('clave')!=f.get('clave2'): return self.send(setup_page('Las contraseñas no coinciden o tienen menos de 6 caracteres'),'text/html; charset=utf-8')
            with _alock: crear_usuario(n,(f.get('nombre') or n).strip(),'admin',f['clave'],obligar=False)
            log(n,ip,'usuario_creado','administrador inicial')
            return self.go('/entrar')
        if p=='/entrar':
            f=self.form(); n=(f.get('usuario') or '').strip().lower(); sig=f.get('siguiente') or '/'
            if not sig.startswith('/') or sig.startswith('//'): sig='/'
            if bloqueada(ip):
                log(n,ip,'bloqueo','demasiados intentos fallidos')
                return self.send(login_page('Demasiados intentos fallidos. Espera 10 minutos.',n,sig),'text/html; charset=utf-8',429)
            u=USERS.get(n)
            if not check_pw(u,f.get('clave') or '') or not u['activo']:
                FAILS.setdefault(ip,[]).append(_now()); log(n,ip,'login_fallido','usuario desactivado' if u and not u['activo'] and check_pw(u,f.get('clave') or '') else ('usuario no existe' if not u else 'contraseña incorrecta'))
                return self.send(login_page('Usuario o contraseña incorrectos' if not (u and not u['activo']) else 'Usuario o contraseña incorrectos o usuario desactivado',n,sig),'text/html; charset=utf-8',401)
            FAILS.pop(ip,None)
            tok=secrets.token_urlsafe(32)
            with _alock:
                SESS[tok]={'usuario':n,'creada':_now(),'visto':_now(),'ip':ip,'ua':self.headers.get('User-Agent','')[:200]}
                u['ultimo_acceso']=_fecha(); u['accesos']=u.get('accesos',0)+1
            save_sess(); save_users(); log(n,ip,'login_ok',self.headers.get('User-Agent','')[:120])
            return self.go('/cuenta' if u.get('cambiar_clave') else sig,[self.cookie_hdr(tok)])
        if p=='/solicitar': return self.solicitar()
        t,u=self.user()
        if not u: return self.js({'ok':False,'error':'Sesión caducada: recarga la página y vuelve a entrar'},401)
        if p=='/cuenta/cerrar-otras':
            with _alock:
                otras=[k for k,s in SESS.items() if s['usuario']==u['usuario'] and k!=t]
                for k in otras: del SESS[k]
            save_sess(); log(u['usuario'],ip,'sesiones_cerradas',f'{len(otras)} en otros equipos')
            return self.send(cuenta_page(u,f'Sesiones cerradas en otros equipos: {len(otras)}',ok=True),'text/html; charset=utf-8')
        if p=='/cuenta':
            f=self.form()
            if not check_pw(USERS[u['usuario']],f.get('actual') or ''): return self.send(cuenta_page(u,'La contraseña actual no es correcta',obligatorio=u.get('cambiar_clave')),'text/html; charset=utf-8')
            if not valid_pw(f.get('nueva')) or f.get('nueva')!=f.get('nueva2'): return self.send(cuenta_page(u,'Las contraseñas nuevas no coinciden o tienen menos de 6 caracteres',obligatorio=u.get('cambiar_clave')),'text/html; charset=utf-8')
            if f['nueva']==f['actual']: return self.send(cuenta_page(u,'La nueva contraseña tiene que ser distinta',obligatorio=u.get('cambiar_clave')),'text/html; charset=utf-8')
            era=u.get('cambiar_clave')
            with _alock:
                d=USERS[u['usuario']]; d['salt'],d['hash']=hash_pw(f['nueva']); d['cambiar_clave']=False
            save_users(); log(u['usuario'],ip,'cambio_clave','')
            if era: return self.go('/')
            return self.send(cuenta_page(dict(u,cambiar_clave=False),'Contraseña cambiada',ok=True),'text/html; charset=utf-8')
        if u.get('cambiar_clave'): return self.js({'ok':False,'error':'Cambia tu contraseña provisional (Mi cuenta)'},403)
        if p in ('/api/latido','/api/consulta'):
            if self.headers.get('X-ZLT')!='1': return self.js({'ok':False},400)
            o=self.body_json(); ahora=_now()
            with _alock:
                s=SESS.get(t)
                if p=='/api/latido':
                    dt=min(35,max(0,ahora-s.get('hb',ahora-30))); s['hb']=ahora
                    if o.get('visible'):
                        s['activo']=s.get('activo',0)+dt
                        d=ACT.setdefault(u['usuario'],{}); dia=_fecha()[:10]; d[dia]=round(d.get(dia,0)+dt)
                        try: _save(ACT_F,ACT)
                        except OSError: pass
                    return self.js({'ok':True})
                que=' '.join(str(o.get('que') or '').split())[:160]
                if not que: return self.js({'ok':False})
                inf=bool(o.get('informe'))
                if not inf and s.get('viendo')==que: return self.js({'ok':True})
                s['viendo']=que
            log(u['usuario'],ip,'informe' if inf else 'consulta',que)
            return self.js({'ok':True})
        if p=='/api/upload': return self.upload(u)
        if p=='/api/admin/objetivos':
            if u['rol']!='admin': return self.js({'ok':False,'error':'Solo administradores'},403)
            if self.headers.get('X-ZLT')!='1': return self.js({'ok':False,'error':'petición no válida'},400)
            ob,err=guardar_objetivos(u['usuario'],self.body_json())
            if err: return self.js({'ok':False,'error':err})
            ult=(ob.get('log') or [{}])[-1]
            log(u['usuario'],ip,'objetivos',(('desde '+ult.get('desde')) if ult.get('desde') else 'todos los días')+' · '+', '.join(f"{k} {a if a is not None else 'def'}→{b if b is not None else 'def'}" for k,(a,b) in (ult.get('cambios') or {}).items())[:300])
            return self.js({'ok':True,'obj':ob})
        if p=='/api/admin/accion':
            if u['rol']!='admin': return self.js({'ok':False,'error':'Solo administradores'},403)
            if self.headers.get('X-ZLT')!='1': return self.js({'ok':False,'error':'petición no válida'},400)
            return self.js(self.accion(u,self.body_json()))
        self.send_error(404)

    def solicitar(self):
        """Solicitud de acceso (sin sesión). Queda pendiente en ADMIN/solicitudes.json hasta que un admin la apruebe."""
        ip=self.ip(); f=self.form(); aj=self.headers.get('X-ZLT')=='1'
        n=re.sub(r'\s','',f.get('idseat') or '').lower(); nombre=' '.join((f.get('nombre') or '').split())[:60]
        dep=f.get('depto') or ''; com=(f.get('comentario') or '').strip()[:500]; c1=f.get('clave') or ''
        def mal(m):
            return self.js({'ok':False,'error':m}) if aj else self.send(solicitar_page(m,f),'text/html; charset=utf-8')
        if not valid_idseat(n): return mal('El ID SEAT tiene 7 letras o números, sin espacios.')
        if not nombre: return mal('Escribe tu nombre y apellidos.')
        if dep not in DEPTOS: return mal('Elige un departamento de la lista.')
        if not valid_pw(c1) or c1!=f.get('clave2'): return mal('Las contraseñas no coinciden o tienen menos de 6 caracteres.')
        if n in USERS: return mal('Ese ID SEAT ya tiene usuario. Inicia sesión o pide al administrador una contraseña nueva.')
        t=_now(); SOL_IP[ip]=[x for x in SOL_IP.get(ip,[]) if t-x<3600]
        if len(SOL_IP[ip])>=5: return mal('Demasiadas solicitudes desde este equipo. Espera una hora.')
        SOL_IP[ip].append(t)
        salt,h=hash_pw(c1)
        with _alock:
            SOLS[n]={'nombre':nombre,'depto':dep,'comentario':com,'fecha':_fecha(),'ip':ip,'salt':salt,'hash':h,'estado':'pendiente'}
            s=dict(SOLS[n])
        save_sols(); log(n,ip,'solicitud_acceso',f'{nombre} · {dep}'+(' · con comentario' if com else ''))
        asunto,cuerpo,mailto=correo_solicitud(n,s)
        ok,det=enviar_outlook(asunto,cuerpo)
        log(n,ip,'correo_enviado' if ok else 'correo_fallido',f'aviso a {ADMIN_MAIL}'+('' if ok else f': {det}'))
        if aj: return self.js({'ok':True,'mailto':None if ok else mailto,'html':solicitud_enviada_html(n,s,ok)})
        return self.send(page('Solicitud enviada','<div class="auth"><div class="authbox wide">'+solicitud_enviada_html(n,s,ok)+'</div></div>'),'text/html; charset=utf-8')

    def upload(self,u):
        # Ficheros arrastrados a la web: se guardan en DATOS_PARADAS (solo .csv y .zip, sin rutas)
        url=urlsplit(self.path); ip=self.ip()
        name=Path(parse_qs(url.query).get('name',[''])[0]).name
        if u['rol']!='admin':
            log(u['usuario'],ip,'subida_rechazada',name+' (usuario cliente)')
            return self.js({'ok':False,'error':'Solo el administrador puede subir archivos'})
        try:
            if not name or Path(name).suffix.lower() not in ('.csv','.zip'): raise ValueError('solo se admiten .csv y .zip')
            n=int(self.headers.get('Content-Length','0'))
            if n<=0 or n>200*1024*1024: raise ValueError('tamaño no válido')
            data=self.rfile.read(n)
            if Path(name).suffix.lower()=='.zip': zipfile.ZipFile(io.BytesIO(data)).testzip()
            dest=FOLDER/name; existia=dest.exists()
            tmp=dest.with_name(dest.name+'.part');tmp.write_bytes(data);tmp.replace(dest)
            with _alock: USERS[u['usuario']]['subidas']=USERS[u['usuario']].get('subidas',0)+1
            save_users(); log(u['usuario'],ip,'subida',f'{name} ({round(n/1024)} KB){" - sustituye al anterior" if existia else ""}')
            body={'ok':True,'saved':str(dest)}
        except Exception as e:
            log(u['usuario'],ip,'subida_rechazada',f'{name}: {e}'); body={'ok':False,'error':str(e)}
        self.js(body)

    def accion(self,yo,o):
        a=o.get('accion'); n=(o.get('usuario') or '').strip().lower(); ip=self.ip(); me=yo['usuario']
        with _alock:
            if a in ('aprobar','rechazar'):
                s=SOLS.get(n)
                if not s or s.get('estado')!='pendiente': return {'ok':False,'error':'Esa solicitud ya no está pendiente'}
                if a=='aprobar':
                    if n in USERS: return {'ok':False,'error':'Ese ID SEAT ya tiene usuario'}
                    rol=o.get('rol') if o.get('rol') in ROLES else 'cliente'
                    USERS[n]={'nombre':s['nombre'],'rol':rol,'salt':s['salt'],'hash':s['hash'],'activo':True,'cambiar_clave':False,'depto':s.get('depto',''),
                        'creado':_fecha(),'ultimo_acceso':'','accesos':0,'subidas':0}
                    save_users()
                s.update(estado='aprobada' if a=='aprobar' else 'rechazada',resuelta=_fecha(),por=me,rol=rol if a=='aprobar' else '')
                s.pop('salt',None); s.pop('hash',None); save_sols()
                log(me,ip,'solicitud_aprobada' if a=='aprobar' else 'solicitud_rechazada',f'{n} ({s["nombre"]})'+(f' como {rol}' if a=='aprobar' else ''))
                return {'ok':True,'msg':f'{n.upper()} aprobado como {ROLES[rol]}: ya puede entrar' if a=='aprobar' else f'Solicitud de {n.upper()} rechazada'}
            if a=='crear':
                if not valid_name(n): return {'ok':False,'error':'Usuario no válido: 2-32 caracteres, minúsculas, números, punto o guion'}
                if n in USERS: return {'ok':False,'error':'Ese usuario ya existe'}
                rol=o.get('rol') if o.get('rol') in ROLES else 'cliente'
                clave=o.get('clave') or ''; gen=not clave
                if gen: clave=secrets.token_urlsafe(6)
                if not valid_pw(clave): return {'ok':False,'error':'La contraseña debe tener al menos 6 caracteres'}
                crear_usuario(n,(o.get('nombre') or n).strip()[:60],rol,clave)
                log(me,ip,'usuario_creado',f'{n} ({rol})')
                return {'ok':True,'msg':f'Usuario {n} creado','clave':clave if gen else None}
            if n not in USERS and a!='expulsar': return {'ok':False,'error':'Ese usuario no existe'}
            if a=='rol':
                rol=o.get('rol')
                if rol not in ROLES: return {'ok':False,'error':'Rol no válido'}
                if USERS[n]['rol']=='admin' and rol!='admin' and n_admins()<=1: return {'ok':False,'error':'Tiene que quedar al menos un administrador'}
                USERS[n]['rol']=rol; save_users(); log(me,ip,'rol_cambiado',f'{n} -> {rol}'); return {'ok':True,'msg':f'{n}: ahora es {ROLES[rol]}'}
            if a=='activo':
                act=bool(o.get('activo'))
                if not act and n==me: return {'ok':False,'error':'No puedes desactivarte a ti mismo'}
                if not act and USERS[n]['rol']=='admin' and n_admins()<=1: return {'ok':False,'error':'Tiene que quedar al menos un administrador activo'}
                USERS[n]['activo']=act; save_users()
                if not act: cerrar_sesiones(usuario=n)
                log(me,ip,'usuario_activado' if act else 'usuario_desactivado',n); return {'ok':True,'msg':f'{n} {"activado" if act else "desactivado"}'}
            if a=='reset':
                clave=secrets.token_urlsafe(6); d=USERS[n]; d['salt'],d['hash']=hash_pw(clave); d['cambiar_clave']=True; save_users()
                if n!=me: cerrar_sesiones(usuario=n)
                log(me,ip,'clave_reiniciada',n); return {'ok':True,'msg':f'Nueva contraseña provisional para {n}','clave':clave}
            if a=='borrar':
                if n==me: return {'ok':False,'error':'No puedes borrarte a ti mismo'}
                if USERS[n]['rol']=='admin' and n_admins()<=1: return {'ok':False,'error':'Tiene que quedar al menos un administrador'}
                del USERS[n]; save_users(); cerrar_sesiones(usuario=n); log(me,ip,'usuario_borrado',n); return {'ok':True,'msg':f'Usuario {n} borrado'}
            if a=='expulsar':
                tid=o.get('id'); quien=next((s['usuario'] for tk,s in SESS.items() if sid(tk)==tid),None)
                if not quien: return {'ok':False,'error':'Esa sesión ya no existe'}
                cerrar_sesiones(token_id=tid); log(me,ip,'sesion_cerrada',quien); return {'ok':True,'msg':f'Sesión de {quien} cerrada'}
        return {'ok':False,'error':'Acción desconocida'}
    def log_message(self,*args): pass

# ---------------------- actualizacion automatica ----------------------
import os, py_compile
SELF=Path(__file__).resolve()
REINICIO_F=ADMIN_DIR/'.reinicio.json'
INICIO=_now()
def _mt(p):
    try: return p.stat().st_mtime
    except OSError: return 0
def version_info():
    try: hv=html_version(HTML.read_text(encoding='utf-8'))
    except OSError: hv=''
    return {'iniciado':_fecha(INICIO),'programa':_fecha(_mt(SELF)),'app':_fecha(_mt(HTML)),'puerto':PORT,'version':VERSION,'version_app':hv}
def vigilar(server):
    """Cada 3 s: si cambia este .py (p. ej. sincronizado desde OneDrive) se reinicia solo;
    si alguien edita ADMIN/usuarios.json a mano, se recarga."""
    base=_mt(SELF); visto=None; fallido=None
    try: _UM[0]=USERS_F.stat().st_mtime_ns
    except OSError: pass
    while True:
        time.sleep(3)
        try:
            um=USERS_F.stat().st_mtime_ns if USERS_F.exists() else 0
            if um and um!=_UM[0]:
                time.sleep(2); nuevo=_load(USERS_F,None)
                if isinstance(nuevo,dict):
                    with _alock: USERS.clear(); USERS.update(nuevo)
                    _UM[0]=um; print(_fecha(),'usuarios.json recargado'); log('-','servidor','usuarios_recargados','usuarios.json editado a mano')
        except Exception as e: print('Aviso usuarios.json:',e)
        m=_mt(SELF)
        if m==base or m==fallido: visto=None; continue
        if visto!=m: visto=m; continue            # esperar a que deje de cambiar (OneDrive copia por partes)
        try: py_compile.compile(str(SELF),cfile=str(ADMIN_DIR/'.check.pyc'),doraise=True)
        except Exception as e:
            fallido=m; print(_fecha(),'ACTUALIZACION NO APLICADA: el nuevo paradas_servidor.py tiene un error. Sigue la version anterior.\n',e)
            log('-','servidor','actualizacion_fallida',str(e)[:300]); continue
        print('\n'+_fecha(),'Nueva version de paradas_servidor.py: reiniciando...')
        log('-','servidor','servidor_actualizado',f'programa del {_fecha(m)}')
        with _alock:
            REINICIO_F.write_text(json.dumps({'puerto':PORT,'t':_now()}),encoding='utf-8')
        save_sess()
        RESTART[0]=True; server.shutdown(); return
RESTART=[False]

if __name__=='__main__':
    reinicio=_load(REINICIO_F,{}) if REINICIO_F.exists() else {}
    try: REINICIO_F.unlink()
    except OSError: pass
    if reinicio and _now()-reinicio.get('t',0)<120 and reinicio.get('puerto') in PUERTOS:
        PUERTOS=[reinicio['puerto']]+[x for x in PUERTOS if x!=reinicio['puerto']]
    server=None; fallos=[]
    for PORT in PUERTOS:
        for intento in range(5 if reinicio else 1):       # tras actualizar, el puerto puede tardar un momento en liberarse
            try: server=ThreadingHTTPServer((HOST,PORT),Handler); break
            except OSError as e:
                if intento==(4 if reinicio else 0): fallos.append(f'{PORT} ({e.strerror or e})')
                else: time.sleep(1)
        if server: break
    if server is None:
        print('ERROR: Windows no deja abrir ninguno de estos puertos:')
        for f in fallos: print('   ',f)
        print('Ejecuta DIAGNOSTICO_PUERTO.bat y manda una captura.')
        sys.exit(1)
    if fallos: print('Aviso: puertos no disponibles en este PC:',', '.join(fallos),'-> se usa el',PORT,'\n')
    print('=== ZLT Report (Aluminio 5NP) - SERVIDOR EN RED ===')
    print('#'*62)
    print(f'  Companeros (otros PCs):  http://{IP_PLANTA}:{PORT}')
    print('#'*62)
    otras=[i for i in local_ips() if i!=IP_PLANTA]
    if IP_PLANTA not in local_ips() and local_ips(): print('  AVISO: este PC no tiene la IP',IP_PLANTA,'- usa:',', '.join(f'http://{i}:{PORT}' for i in local_ips()))
    elif otras: print('  Otras IPs de este PC:',', '.join(f'http://{i}:{PORT}' for i in otras))
    print(f'En este mismo PC:        http://127.0.0.1:{PORT}')
    print('Carpeta de lectura:',FOLDER)
    print('Copia ahi los CSV (o los ZIP) de LEGATO. La web comprueba cambios cada 30 segundos.')
    print('NO cierres esta ventana: si se cierra, la web deja de funcionar para todos.')
    if not USERS: print('\nPRIMER ARRANQUE: en el navegador de ESTE PC crea el usuario administrador.')
    else: print(f'Usuarios: {len(USERS)} - Panel admin: http://127.0.0.1:{PORT}/admin')
    print('Actualizacion automatica: si sustituyes paradas_servidor.py se reinicia solo; el HTML se usa al momento.')
    if reinicio: print(_fecha(),'Servidor actualizado y en marcha de nuevo.')
    elif '--no-browser' not in sys.argv: webbrowser.open(f'http://127.0.0.1:{PORT}')
    threading.Thread(target=vigilar,args=(server,),daemon=True).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    with _alock: save_sess()
    server.server_close()
    sys.exit(3 if RESTART[0] else 0)
