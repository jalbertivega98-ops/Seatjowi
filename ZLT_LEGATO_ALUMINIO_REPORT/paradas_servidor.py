"""ZLT LEGATO - MAG Paradas: servidor local que entrega a la web los CSV de la carpeta DATOS_PARADAS.
Uso: python paradas_servidor.py ["C:\\otra\\carpeta"]. Solo usa Python estándar (no hace falta instalar nada).
VERSION RED: escucha en 0.0.0.0:8081, accesible desde otros PCs de la red de planta. No conecta a PLC.

- Lee los .csv de la carpeta (también dentro de subcarpetas y de ficheros .zip).
- Cada fichero se lee una sola vez y se guarda en caché (clave: fecha de modificación + tamaño).
- /api/files?sig=<firma> responde {"unchanged":true} si la carpeta no ha cambiado.
- /api/upload?name=<fichero> guarda en la carpeta los CSV/ZIP que se arrastran a la web.
- Se actualiza solo: si cambias este .py, se reinicia en unos segundos (mismo puerto, sin echar a nadie).
  El HTML de la app se lee en cada visita, asi que basta con sustituirlo.
- Con usuarios: login, roles (admin: todo; cliente: solo consulta), panel /admin y registro en ADMIN/registro.csv.
"""
import io, json, socket, sys, threading, webbrowser, zipfile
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
    _cache[str(p)]=(key,files)
    return files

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


# ======================= USUARIOS, SESIONES Y REGISTRO =======================
# Todo se guarda en la carpeta ADMIN (junto a este fichero):
#   ADMIN/usuarios.json   usuarios (contraseñas cifradas con PBKDF2, nunca en claro)
#   ADMIN/sesiones.json   sesiones abiertas (para no echar a todos al reiniciar)
#   ADMIN/registro.csv    registro de accesos, subidas y cambios (se abre con Excel)
import csv, hashlib, hmac, html, re, secrets, time
from datetime import datetime
from http.cookies import SimpleCookie

ADMIN_DIR=ROOT/'ADMIN'; ADMIN_DIR.mkdir(exist_ok=True)
USERS_F=ADMIN_DIR/'usuarios.json'; SESS_F=ADMIN_DIR/'sesiones.json'; LOG_F=ADMIN_DIR/'registro.csv'
ROLES={'admin':'Administrador','cliente':'Cliente (solo consulta)'}
COOKIE='zlt_sesion'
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
CSS='''<style>
:root{--bg:#141920;--panel:#1d232b;--panel2:#252c35;--line:#3c434d;--ink:#f4f4f4;--muted:#aeb4bc;--gold:#cd9b60;--gold2:#e7bd87;--ok:#9fcf9a;--bad:#ed7b77;--warn:#f1c596}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:'Segoe UI',Arial,sans-serif;font-size:14px}
a{color:var(--gold2)}h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 12px;color:var(--gold2);font-weight:600}
.top{display:flex;align-items:center;gap:16px;padding:14px 22px;background:var(--panel);border-bottom:1px solid var(--line);flex-wrap:wrap}
.top .sp{flex:1}.brand{font-weight:700;letter-spacing:.5px}.brand b{color:var(--gold)}
.wrap{max-width:1250px;margin:0 auto;padding:20px 16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin-bottom:16px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:16px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 16px}.kpi .v{font-size:26px;font-weight:700;color:var(--gold2)}.kpi .l{color:var(--muted);font-size:12px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
th{color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.4px}
.tbl{overflow-x:auto}
input,select{background:var(--panel2);color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:7px 9px;font:inherit}
button,.btn{background:var(--gold);color:#1a1205;border:0;border-radius:6px;padding:7px 12px;font:inherit;font-weight:600;cursor:pointer;text-decoration:none;display:inline-block}
button.sec{background:var(--panel2);color:var(--ink);border:1px solid var(--line)}button.bad{background:transparent;color:var(--bad);border:1px solid var(--bad)}
button:disabled{opacity:.4;cursor:default}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.pill{display:inline-block;padding:2px 8px;border-radius:20px;font-size:12px;border:1px solid var(--line);color:var(--muted)}
.pill.on{color:var(--ok);border-color:var(--ok)}.pill.off{color:var(--bad);border-color:var(--bad)}.pill.admin{color:var(--gold2);border-color:var(--gold)}
.muted{color:var(--muted)}.err{color:var(--bad);margin:8px 0}.okm{color:var(--ok);margin:8px 0}
.login{max-width:360px;margin:10vh auto}.login input{width:100%;margin:6px 0 12px}.login button{width:100%;padding:10px}
.ev-login_ok{color:var(--ok)}.ev-login_fallido,.ev-bloqueo,.ev-subida_rechazada{color:var(--bad)}.ev-subida{color:var(--gold2)}
</style>'''
def page(title,body,extra=''):
    return f'''<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>{CSS}</head><body>{body}{extra}</body></html>'''.encode('utf-8')
def topbar(u,actual=''):
    links=[('/','Aplicación'),('/cuenta','Mi cuenta')]+([('/admin','Panel admin')] if u and u['rol']=='admin' else [])
    nav=' · '.join(f'<a href="{h}"' + (' style="color:var(--ink);text-decoration:none;font-weight:600"' if h==actual else '') + f'>{t}</a>' for h,t in links)
    who=f'<span class="muted">{html.escape(u["nombre"])} ({ROLES[u["rol"]].split(" ")[0]})</span> <a href="/salir">Salir</a>' if u else ''
    return f'<div class="top"><div class="brand">ZLT LEGATO · <b>MAG Paradas</b></div><div>{nav}</div><div class="sp"></div>{who}</div>'

def login_page(msg='',user='',siguiente='/'):
    e=f'<div class="err">{html.escape(msg)}</div>' if msg else ''
    return page('Entrar · MAG Paradas',f'''<div class="login card"><div class="brand" style="font-size:18px;margin-bottom:14px">ZLT LEGATO · <b>MAG Paradas</b></div>
<form method="post" action="/entrar"><input type="hidden" name="siguiente" value="{html.escape(siguiente)}">
<label class="muted">Usuario</label><input name="usuario" value="{html.escape(user)}" autofocus autocomplete="username">
<label class="muted">Contraseña</label><input name="clave" type="password" autocomplete="current-password">{e}
<button>Entrar</button></form><p class="muted" style="font-size:12px">¿Sin usuario? Pídeselo al administrador.</p></div>''')

def setup_page(msg=''):
    e=f'<div class="err">{html.escape(msg)}</div>' if msg else ''
    return page('Primer arranque',f'''<div class="login card"><h1 style="margin-bottom:8px">Primer arranque</h1>
<p class="muted">Crea el usuario <b>administrador</b>. Con él podrás dar de alta al resto desde el Panel admin.</p>
<form method="post" action="/primer-arranque"><label class="muted">Usuario (minúsculas, sin espacios)</label><input name="usuario" autofocus>
<label class="muted">Nombre</label><input name="nombre"><label class="muted">Contraseña (mín. 6)</label><input name="clave" type="password">
<label class="muted">Repite la contraseña</label><input name="clave2" type="password">{e}<button>Crear administrador</button></form></div>''')

def cuenta_page(u,msg='',ok=False,obligatorio=False):
    m=f'<div class="{"okm" if ok else "err"}">{html.escape(msg)}</div>' if msg else ''
    aviso='<p class="okm" style="color:var(--warn)">Tienes una contraseña provisional: cámbiala para continuar.</p>' if obligatorio else ''
    return page('Mi cuenta',topbar(None if obligatorio else u,'/cuenta')+f'''<div class="login card" style="margin-top:6vh"><h1 style="margin-bottom:8px">Mi cuenta</h1>
<p class="muted">{html.escape(u["nombre"])} · {ROLES[u["rol"]]}</p>{aviso}
<form method="post" action="/cuenta"><label class="muted">Contraseña actual</label><input name="actual" type="password">
<label class="muted">Nueva contraseña (mín. 6)</label><input name="nueva" type="password"><label class="muted">Repite la nueva</label><input name="nueva2" type="password">{m}
<button>Cambiar contraseña</button></form></div>''')

ADMIN_JS=r'''<script>
const H={'Content-Type':'application/json','X-ZLT':'1'};let ST=null;
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ROL={admin:'Administrador',cliente:'Cliente'};
function hace(seg){if(seg==null)return '';seg=Math.round(seg);if(seg<60)return 'hace '+seg+' s';if(seg<3600)return 'hace '+Math.round(seg/60)+' min';return 'hace '+(seg/3600).toFixed(1)+' h'}
async function cargar(){try{let r=await fetch('/api/admin/estado',{cache:'no-store'});if(r.status==401||r.status==403){location.href='/entrar';return}ST=await r.json();pintar()}catch(e){document.getElementById('msg').textContent='Sin conexión con el servidor'}}
async function acc(o,conf){if(conf&&!confirm(conf))return;let r=await fetch('/api/admin/accion',{method:'POST',headers:H,body:JSON.stringify(o)});let j=await r.json();let m=document.getElementById('msg');m.className=j.ok?'okm':'err';m.textContent=j.ok?(j.msg||'Hecho'):j.error;if(j.clave)prompt('Contraseña provisional (cópiala y pásasela al usuario):',j.clave);cargar()}
function pintar(){const s=ST;
 if(s.version)document.getElementById('ver').innerHTML=`Servidor en marcha desde <b>${esc(s.version.iniciado)}</b> · programa (paradas_servidor.py) del <b>${esc(s.version.programa)}</b> · app (HTML) del <b>${esc(s.version.app)}</b> · puerto ${s.version.puerto}`;
 document.getElementById('kpis').innerHTML=[[s.usuarios.length,'Usuarios'],[s.conectados.length,'Conectados ahora'],[s.hoy.accesos,'Accesos hoy'],[s.hoy.personas,'Personas hoy'],[s.hoy.subidas,'CSV subidos hoy'],[s.hoy.fallidos,'Intentos fallidos hoy']].map(([v,l])=>`<div class="kpi"><div class="v">${v}</div><div class="l">${l}</div></div>`).join('');
 document.getElementById('con').innerHTML=s.conectados.length?s.conectados.map(c=>`<tr><td><b>${esc(c.nombre)}</b> <span class="muted">${esc(c.usuario)}</span></td><td>${esc(c.ip)}</td><td>${esc(c.desde)}</td><td>${hace(c.visto)}</td><td class="muted" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(c.navegador)}</td><td>${c.yo?'<span class="pill">tú</span>':`<button class="bad" onclick="acc({accion:'expulsar',id:'${c.id}'},'¿Cerrar la sesión de ${esc(c.nombre)}?')">Cerrar sesión</button>`}</td></tr>`).join(''):'<tr><td colspan="6" class="muted">Nadie conectado ahora mismo</td></tr>';
 document.getElementById('usr').innerHTML=s.usuarios.map(u=>`<tr><td><b>${esc(u.nombre)}</b><br><span class="muted">${esc(u.usuario)}</span></td>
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
cargar();setInterval(cargar,15000);
</script>'''
def admin_page(u):
    body=topbar(u,'/admin')+'''<div class="wrap"><div class="row" style="margin-bottom:14px"><h1>Panel de administración</h1><span class="sp" style="flex:1"></span><span id="msg"></span></div><div class="muted" id="ver" style="margin:-6px 0 14px;font-size:12px"></div>
<div class="kpis" id="kpis"></div>
<div class="card"><h2>Conectados ahora</h2><div class="tbl"><table><thead><tr><th>Usuario</th><th>IP</th><th>Entró</th><th>Última actividad</th><th>Navegador</th><th></th></tr></thead><tbody id="con"></tbody></table></div></div>
<div class="card"><h2>Usuarios</h2><div class="tbl"><table><thead><tr><th>Usuario</th><th>Rol</th><th>Estado</th><th>Último acceso</th><th>Accesos</th><th>CSV subidos</th><th>Creado</th><th></th></tr></thead><tbody id="usr"></tbody></table></div>
<h2 style="margin-top:18px">Nuevo usuario</h2><form class="row" onsubmit="return nuevo(this)"><input name="usuario" placeholder="usuario (p. ej. SCANO04)" required pattern="[a-zA-Z0-9._-]{2,32}">
<input name="nombre" placeholder="Nombre y apellido"><select name="rol"><option value="cliente">Cliente (solo consulta)</option><option value="admin">Administrador</option></select>
<input name="clave" placeholder="Contraseña (vacío = generar)" ><button>Crear</button></form>
<p class="muted" style="font-size:12px">La contraseña inicial es provisional: el usuario tendrá que cambiarla la primera vez que entre.</p></div>
<div class="card"><div class="row" style="margin-bottom:10px"><h2 style="margin:0">Registro de actividad <span class="muted" id="nreg"></span></h2><span style="flex:1"></span>
<select id="fu" onchange="filtrar()"><option value="">Todos los usuarios</option></select><select id="fe" onchange="filtrar()"><option value="">Todos los eventos</option></select>
<input id="ft" placeholder="Buscar…" oninput="filtrar()"><a class="btn" href="/api/admin/registro.csv">Descargar CSV</a></div>
<div class="tbl"><table><thead><tr><th>Fecha</th><th>Usuario</th><th>IP</th><th>Evento</th><th>Detalle</th></tr></thead><tbody id="reg"></tbody></table></div></div></div>'''
    return page('Panel admin · MAG Paradas',body,ADMIN_JS)

CLIENTE_JS='''<style>#drop,#file,#folderToggle,#clear{display:none!important}</style>
<script>["dragover","drop"].forEach(t=>window.addEventListener(t,e=>{e.preventDefault();e.stopPropagation()},true));</script>'''
def widget(u):
    adm='<a href="/admin">Panel admin</a> · ' if u['rol']=='admin' else ''
    return f'''<div id="zltUser" style="position:fixed;right:12px;bottom:12px;z-index:99999;background:#1d232b;border:1px solid #cd9b60;border-radius:20px;padding:6px 14px;font:13px 'Segoe UI',Arial,sans-serif;color:#f4f4f4;box-shadow:0 2px 10px #0008">
👤 {html.escape(u["nombre"])} <span style="color:#aeb4bc">({u["rol"]})</span> · {adm}<a href="/cuenta" style="color:#e7bd87">Mi cuenta</a> · <a href="/salir" style="color:#e7bd87">Salir</a></div>
<style>#zltUser a{{color:#e7bd87}}@media print{{#zltUser{{display:none}}}}</style>
<script>setInterval(async()=>{{try{{let r=await fetch('/api/yo',{{cache:'no-store'}});if(r.status==401)location.href='/entrar'}}catch(e){{}}}},60000)</script>'''+('' if u['rol']=='admin' else CLIENTE_JS)

# ---------------------------- servidor ----------------------------
class Handler(BaseHTTPRequestHandler):
    server_version='ZLT'
    sys_version=''
    def ip(self): return self.client_address[0]
    def local(self): return self.ip() in ('127.0.0.1','::1')
    def send(self,payload,mime,code=200,headers=()):
        self.send_response(code);self.send_header('Content-Type',mime);self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','SAMEORIGIN');self.send_header('X-Content-Type-Options','nosniff')
        for k,v in headers: self.send_header(k,v)
        self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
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
    def cookie_hdr(self,tok,max_age=SESION_MAX):
        return ('Set-Cookie',f'{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}')

    # ----------------------------- GET -----------------------------
    def do_GET(self):
        url=urlsplit(self.path); p=url.path
        if not USERS:                                   # primer arranque: crear administrador
            if p=='/primer-arranque' and self.local(): return self.send(setup_page(),'text/html; charset=utf-8')
            if self.local(): return self.go('/primer-arranque')
            return self.send(page('Sin configurar','<div class="login card">El administrador todavía no ha creado los usuarios. Vuelve a intentarlo más tarde.</div>'),'text/html; charset=utf-8',503)
        if p=='/entrar':
            sig=parse_qs(url.query).get('siguiente',['/'])[0]
            return self.send(login_page(siguiente=sig if sig.startswith('/') and not sig.startswith('//') else '/'),'text/html; charset=utf-8')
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
        if p=='/api/yo': return self.js({'ok':True,'usuario':u['usuario'],'nombre':u['nombre'],'rol':u['rol']})
        if p=='/cuenta': return self.send(cuenta_page(u,obligatorio=u.get('cambiar_clave')),'text/html; charset=utf-8')
        if p=='/api/files':
            sig=parse_qs(url.query).get('sig',[None])[0]
            try: body=collect(sig)
            except Exception as e: body={'ok':False,'error':str(e)}
            return self.js(body)
        if p in ('/','/index.html'):
            raw=HTML.read_text(encoding='utf-8'); i=raw.rfind('</body>')
            raw=raw[:i]+widget(u)+raw[i:] if i>=0 else raw+widget(u)
            return self.send(raw.encode('utf-8'),'text/html; charset=utf-8')
        if p.startswith('/admin') or p.startswith('/api/admin/'):
            if u['rol']!='admin':
                return self.js({'ok':False,'error':'Solo administradores'},403) if p.startswith('/api/') else self.send(page('Sin permiso',topbar(u)+'<div class="login card">Esta página es solo para administradores.</div>'),'text/html; charset=utf-8',403)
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
                    con.append({'id':sid(tok),'usuario':s['usuario'],'nombre':USERS[s['usuario']]['nombre'],'ip':s.get('ip',''),'desde':_fecha(s['creada']),'visto':t-s['visto'],'navegador':s.get('ua',''),'yo':tok==mi_tok})
            us=[{k:v for k,v in dict(d,usuario=n,online=n in vivos).items() if k not in ('salt','hash')} for n,d in sorted(USERS.items())]
        reg=log_tail(2000)
        rh=[r for r in reg if r['fecha'].startswith(hoy)]
        return {'ok':True,'version':version_info(),'usuarios':us,'conectados':sorted(con,key=lambda c:c['visto']),'registro':reg,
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
        t,u=self.user()
        if not u: return self.js({'ok':False,'error':'Sesión caducada: recarga la página y vuelve a entrar'},401)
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
        if p=='/api/upload': return self.upload(u)
        if p=='/api/admin/accion':
            if u['rol']!='admin': return self.js({'ok':False,'error':'Solo administradores'},403)
            if self.headers.get('X-ZLT')!='1': return self.js({'ok':False,'error':'petición no válida'},400)
            return self.js(self.accion(u,self.body_json()))
        self.send_error(404)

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
    return {'iniciado':_fecha(INICIO),'programa':_fecha(_mt(SELF)),'app':_fecha(_mt(HTML)),'puerto':PORT}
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
    print('=== MAG Paradas - SERVIDOR EN RED ===')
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
