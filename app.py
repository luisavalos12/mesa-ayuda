import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from functools import wraps

import csv
import io
import json
import urllib.request
import smtplib
from email.message import EmailMessage
from flask import Flask, render_template, request, redirect, url_for, flash, session, abort, Response, send_from_directory
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired


app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.secret_key = os.environ.get("SECRET_KEY", "solo-para-desarrollo")
app.config["CSRF"] = True       # las pruebas lo apagan, salvo la prueba de CSRF
MAX_INTENTOS = 5                # intentos fallidos antes de bloquear la cuenta
MINUTOS_BLOQUEO = 15
DB = "tickets.db"
CARPETA_ADJUNTOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "adjuntos")
EXTENSIONES = {"png", "jpg", "jpeg", "gif", "pdf", "txt", "log"}
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024   # 5 MB por envío
ESTADOS = ["Abierto", "En proceso", "Resuelto", "Cerrado"]
CATEGORIAS = ["Hardware", "Software", "Red", "Cuentas y accesos", "Otro"]
PRIORIDADES = ["Baja", "Media", "Alta"]
DEPARTAMENTOS = ["Ventas", "Contabilidad", "Recursos Humanos", "Operaciones", "TI", "Otro"]
NIVELES = ["Nivel 1", "Nivel 2"]
DISPONIBILIDAD = ["Disponible", "No disponible", "Ausente"]
POR_PAGINA = 5
ICONOS = ["🙂", "😎", "🐱", "🐶", "🐢", "🦊", "🐼", "🚀", "🎧", "💻", "⚽", "🌵"]


def conectar():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def ahora():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def enviar_correo(destino, asunto, cuerpo):
    """Manda un correo con Gmail. Si no hay credenciales o falla, la app sigue normal."""
    usuario = os.environ.get("MAIL_USER")
    clave = os.environ.get("MAIL_PASS")
    if not usuario or not clave or not destino:
        return False
    msg = EmailMessage()
    msg["From"] = f"Mesa de Ayuda TI <{usuario}>"
    msg["To"] = destino
    msg["Subject"] = asunto
    msg.set_content(cuerpo)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as smtp:
            smtp.login(usuario, clave)
            smtp.send_message(msg)
        return True
    except Exception as e:
        print("No se pudo enviar el correo:", e)
        return False

    
SLA_HORAS = {"Alta": 8, "Media": 24, "Baja": 72}

def limite_sla(ticket):
    creado = datetime.strptime(ticket["creado"], "%Y-%m-%d %H:%M")
    return creado + timedelta(hours=SLA_HORAS[ticket["prioridad"]])

def esta_vencido(ticket):
    if ticket["estado"] in ("Resuelto", "Cerrado"):
        return False
    return datetime.now() > limite_sla(ticket)
PALABRAS_ALTA = ["urgente", "todos", "nadie", "caido", "caído", "sin internet", "sin acceso", "bloqueado", "no puedo trabajar", "sistema caido", "no funciona"]
PALABRAS_MEDIA = ["lento", "a veces", "error", "falla", "no abre", "se traba", "wifi", "contraseña"]


def sugerir_prioridad(titulo, descripcion):
    texto = (titulo + " " + descripcion).lower()
    for palabra in PALABRAS_ALTA:
        if palabra in texto:
            return "Alta", "Detecté: " + palabra
    for palabra in PALABRAS_MEDIA:
        if palabra in texto:
            return "Media", "Detecté: " + palabra
    return "Baja", "No detecté urgencia"


def sugerir_con_ia(titulo, descripcion):
    """Pide a Gemini la prioridad. Si no hay llave o falla, regresa None y se usan las reglas."""
    llave = os.environ.get("GEMINI_API_KEY")
    if not llave:
        return None
    modelo = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    instrucciones = (
        "Eres técnico de mesa de ayuda nivel 1. Clasifica la prioridad del ticket como Alta, Media o Baja. "
        "Alta: afecta a muchas personas, detiene el trabajo o hay riesgo de seguridad. "
        "Media: afecta a una persona pero hay forma de seguir trabajando, o algo falla a ratos. "
        "Baja: dudas, peticiones o detalles menores. "
        'Responde solo JSON: {"prioridad": "Alta|Media|Baja", "motivo": "frase corta en español, máximo 15 palabras"}.\n\n'
        f"Título: {titulo}\nDescripción: {descripcion}"
    )
    cuerpo = json.dumps({
        "contents": [{"parts": [{"text": instrucciones}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }).encode("utf-8")
    peticion = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
        data=cuerpo,
        headers={"Content-Type": "application/json", "x-goog-api-key": llave},
    )
    try:
        with urllib.request.urlopen(peticion, timeout=10) as respuesta:
            datos = json.loads(respuesta.read())
        texto = datos["candidates"][0]["content"]["parts"][0]["text"]
        resultado = json.loads(texto)
        prioridad = str(resultado.get("prioridad", "")).capitalize()
        if prioridad not in PRIORIDADES:
            return None
        return prioridad, str(resultado.get("motivo", "")).strip()[:120]
    except Exception as e:
        print("No se pudo usar la IA:", e)
        return None


PALABRAS_VACIAS = {"para", "como", "pero", "este", "esta", "tiene", "tengo", "puedo", "cuando", "desde",
                   "sobre", "porque", "donde", "favor", "hola", "ayuda", "problema", "ticket"}


def palabras_clave(texto):
    """Palabras de más de 3 letras, sin acentos ni palabras vacías."""
    palabras = "".join(c if c.isalnum() else " " for c in limpiar(texto)).split()
    return {p for p in palabras if len(p) > 3 and p not in PALABRAS_VACIAS}


def articulos_relacionados(con, titulo, descripcion, categoria, limite=3):
    """Artículos de la base de conocimiento más parecidos al ticket."""
    claves = palabras_clave(titulo + " " + descripcion)
    resultado = []
    for a in con.execute("SELECT * FROM articulos").fetchall():
        puntos = len(claves & palabras_clave(a["titulo"] + " " + a["solucion"]))
        if a["categoria"] == categoria:
            puntos += 1
        if puntos >= 2:
            resultado.append((puntos, a))
    resultado.sort(key=lambda x: (-x[0], -x[1]["id"]))
    return [a for _, a in resultado[:limite]]


def sugerir_solucion_ia(ticket, articulos):
    """Pide a Gemini pasos para resolver el ticket, usando los artículos parecidos."""
    llave = os.environ.get("GEMINI_API_KEY")
    if not llave:
        return None
    modelo = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    contexto = "\n\n".join(f"Artículo: {a['titulo']}\nSolución: {a['solucion']}" for a in articulos) or "No hay artículos parecidos."
    instrucciones = (
        "Eres técnico de mesa de ayuda nivel 1. Propón cómo resolver el ticket en máximo 5 pasos cortos y numerados, "
        "en español y sin formato markdown. Si algún artículo de la base de conocimiento aplica, úsalo primero. "
        "Si hace falta, termina con cuándo escalar a nivel 2.\n\n"
        f"Base de conocimiento:\n{contexto}\n\n"
        f"Ticket: {ticket['titulo']}\nCategoría: {ticket['categoria']}\nDescripción: {ticket['descripcion']}"
    )
    cuerpo = json.dumps({
        "contents": [{"parts": [{"text": instrucciones}]}],
        "generationConfig": {"temperature": 0.2},
    }).encode("utf-8")
    peticion = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
        data=cuerpo,
        headers={"Content-Type": "application/json", "x-goog-api-key": llave},
    )
    try:
        with urllib.request.urlopen(peticion, timeout=15) as respuesta:
            datos = json.loads(respuesta.read())
        return datos["candidates"][0]["content"]["parts"][0]["text"].strip()[:1500]
    except Exception as e:
        print("No se pudo usar la IA:", e)
        return None


def sugerencia_ticket(ticket):
    """Usa la sugerencia guardada de Gemini; si no hay, las reglas."""
    if ticket["ia_prioridad"]:
        return ticket["ia_prioridad"], "Gemini: " + ticket["ia_motivo"]
    return sugerir_prioridad(ticket["titulo"], ticket["descripcion"])


def guardar_sugerencia_ia(con, ticket_id, titulo, descripcion):
    resultado = sugerir_con_ia(titulo, descripcion)
    if resultado:
        con.execute("UPDATE tickets SET ia_prioridad = ?, ia_motivo = ? WHERE id = ?", (resultado[0], resultado[1], ticket_id))
    return resultado



def formato_nombre(texto):
    """Primera letra de cada palabra en mayúscula: 'sandra lópez' -> 'Sandra López'."""
    return " ".join(p[0].upper() + p[1:] for p in texto.split())


def normalizar_nombres(con):
    """Corrige nombres guardados en minúsculas y los tickets que los usan."""
    for u in con.execute("SELECT id, nombre, apellidos FROM usuarios").fetchall():
        nombre = formato_nombre(u["nombre"])
        apellidos = formato_nombre(u["apellidos"])
        if nombre != u["nombre"] or apellidos != u["apellidos"]:
            con.execute("UPDATE usuarios SET nombre = ?, apellidos = ? WHERE id = ?", (nombre, apellidos, u["id"]))
        # Mismo nombre escrito distinto (luis / Luis) se junta en uno solo
        con.execute("UPDATE tickets SET usuario = ? WHERE lower(usuario) = lower(?) AND usuario != ?", (nombre, nombre, nombre))
        con.execute("UPDATE tickets SET asignado = ? WHERE lower(asignado) = lower(?) AND asignado != ?", (nombre, nombre, nombre))
        con.execute("UPDATE comentarios SET autor = ? WHERE lower(autor) = lower(?) AND autor != ?", (nombre, nombre, nombre))
        con.execute("UPDATE articulos SET autor = ? WHERE lower(autor) = lower(?) AND autor != ?", (nombre, nombre, nombre))


def crear_tabla():
    with conectar() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titulo TEXT NOT NULL,
                descripcion TEXT NOT NULL,
                usuario TEXT NOT NULL,
                categoria TEXT NOT NULL,
                prioridad TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'Abierto',
                asignado TEXT NOT NULL DEFAULT 'Sin asignar',
                creado TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS comentarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                autor TEXT NOT NULL,
                texto TEXT NOT NULL,
                creado TEXT NOT NULL,
                FOREIGN KEY (ticket_id) REFERENCES tickets(id)
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario TEXT NOT NULL UNIQUE,
                nombre TEXT NOT NULL,
                apellidos TEXT NOT NULL DEFAULT '',
                correo TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS notificaciones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario TEXT NOT NULL,
                ticket_id INTEGER,
                texto TEXT NOT NULL,
                leida INTEGER NOT NULL DEFAULT 0,
                creado TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS adjuntos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                nombre TEXT NOT NULL,
                archivo TEXT NOT NULL,
                autor TEXT NOT NULL,
                creado TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS articulos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titulo TEXT NOT NULL,
                categoria TEXT NOT NULL,
                solucion TEXT NOT NULL,
                autor TEXT NOT NULL,
                ticket_id INTEGER,
                creado TEXT NOT NULL
            )
        """)
        columnas = [c["name"] for c in con.execute("PRAGMA table_info(tickets)")]
        if "asignado" not in columnas:
            con.execute("ALTER TABLE tickets ADD COLUMN asignado TEXT NOT NULL DEFAULT 'Sin asignar'")
        if "area" not in columnas:
            con.execute("ALTER TABLE tickets ADD COLUMN area TEXT NOT NULL DEFAULT 'TI'")
        if "nivel" not in columnas:
            con.execute("ALTER TABLE tickets ADD COLUMN nivel TEXT NOT NULL DEFAULT 'Nivel 1'")
        if "ia_prioridad" not in columnas:
            con.execute("ALTER TABLE tickets ADD COLUMN ia_prioridad TEXT NOT NULL DEFAULT ''")
        if "ia_motivo" not in columnas:
            con.execute("ALTER TABLE tickets ADD COLUMN ia_motivo TEXT NOT NULL DEFAULT ''")
        if "calificacion" not in columnas:
            con.execute("ALTER TABLE tickets ADD COLUMN calificacion INTEGER NOT NULL DEFAULT 0")
        if "opinion" not in columnas:
            con.execute("ALTER TABLE tickets ADD COLUMN opinion TEXT NOT NULL DEFAULT ''")
    columnas_usuarios = [c["name"] for c in con.execute("PRAGMA table_info(usuarios)")]
    if "rol" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN rol TEXT NOT NULL DEFAULT 'tecnico'")
    if "departamento" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN departamento TEXT NOT NULL DEFAULT 'TI'")
    if "apellidos" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN apellidos TEXT NOT NULL DEFAULT ''")
    if "correo" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN correo TEXT NOT NULL DEFAULT ''")
    if "disponibilidad" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN disponibilidad TEXT NOT NULL DEFAULT 'Disponible'")
    if "intentos" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN intentos INTEGER NOT NULL DEFAULT 0")
    if "bloqueado_hasta" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN bloqueado_hasta TEXT NOT NULL DEFAULT ''")
    if "icono" not in columnas_usuarios:
        con.execute("ALTER TABLE usuarios ADD COLUMN icono TEXT NOT NULL DEFAULT '🙂'")
    normalizar_nombres(con)
    con.commit()   


def login_requerido(vista):
    """Si no hay sesión iniciada, manda al login."""
    @wraps(vista)
    def envoltura(*args, **kwargs):
        if "usuario_id" not in session:
            return redirect(url_for("login", siguiente=request.path))
        return vista(*args, **kwargs)
    return envoltura


def lista_tecnicos():
    """Técnicos que pueden recibir tickets (los admins no reciben)."""
    with conectar() as con:
        filas = con.execute("SELECT nombre FROM usuarios WHERE rol = 'tecnico' ORDER BY nombre").fetchall()
    return ["Sin asignar"] + [f["nombre"] for f in filas]


def tecnicos_con_estatus():
    """Técnicos con su disponibilidad, para el selector de reasignar."""
    with conectar() as con:
        filas = con.execute("SELECT nombre, disponibilidad FROM usuarios WHERE rol = 'tecnico' ORDER BY nombre").fetchall()
    return [{"nombre": "Sin asignar", "disponibilidad": ""}] + [dict(f) for f in filas]


def elegir_tecnico(con):
    """Técnico Disponible con menos tickets pendientes (Abierto o En proceso)."""
    fila = con.execute(
        "SELECT u.nombre, "
        "(SELECT COUNT(*) FROM tickets t WHERE t.asignado = u.nombre AND t.estado IN ('Abierto', 'En proceso')) AS carga "
        "FROM usuarios u WHERE u.rol = 'tecnico' AND u.disponibilidad = 'Disponible' "
        "ORDER BY carga, u.nombre LIMIT 1"
    ).fetchone()
    return fila["nombre"] if fila else "Sin asignar"


def notificar(con, nombre, ticket_id, texto):
    """Agrega un aviso a la campanita de una persona."""
    if not nombre or nombre == "Sin asignar":
        return
    con.execute(
        "INSERT INTO notificaciones (usuario, ticket_id, texto, creado) VALUES (?, ?, ?, ?)",
        (nombre, ticket_id, texto, ahora()),
    )


def avisar_asignacion(con, ticket_id, asignado):
    """Avisa al técnico (campanita y correo) cuando se le asigna un ticket."""
    if asignado == "Sin asignar":
        return
    titulo = con.execute("SELECT titulo FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if titulo and asignado != session.get("nombre"):
        notificar(con, asignado, ticket_id, f"Se te asignó MAT-{str(ticket_id).zfill(3)}: {titulo['titulo']}")
    tecnico = con.execute("SELECT correo FROM usuarios WHERE nombre = ?", (asignado,)).fetchone()
    ticket = con.execute("SELECT titulo, prioridad FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if not tecnico or not ticket:
        return
    folio = "MAT-" + str(ticket_id).zfill(3)
    enlace = url_for("detalle", ticket_id=ticket_id, _external=True)
    enviar_correo(
        tecnico["correo"],
        f"Nuevo ticket asignado: {folio}",
        f"Hola, {asignado}:\n\n"
        f"Se te asignó el ticket {folio}: {ticket['titulo']}\n"
        f"Prioridad: {ticket['prioridad']}\n\n"
        f"Ábrelo aquí: {enlace}",
    )


def repartir_tickets(con, tecnico, estatus):
    """Si el técnico queda Ausente, reparte sus pendientes.
    Si queda Disponible, toma los tickets que estaban Sin asignar."""
    if estatus == "Ausente":
        filas = con.execute(
            "SELECT id FROM tickets WHERE asignado = ? AND estado IN ('Abierto', 'En proceso') ORDER BY id",
            (tecnico,),
        ).fetchall()
    elif estatus == "Disponible":
        filas = con.execute(
            "SELECT id FROM tickets WHERE asignado = 'Sin asignar' AND estado IN ('Abierto', 'En proceso') ORDER BY id"
        ).fetchall()
    else:
        return 0
    for fila in filas:
        nuevo = elegir_tecnico(con)
        con.execute("UPDATE tickets SET asignado = ? WHERE id = ?", (nuevo, fila["id"]))
        if estatus == "Ausente":
            texto = f"Reasignado de {tecnico} a {nuevo} porque {tecnico} está Ausente."
        else:
            texto = f"Asignado a {nuevo} porque ya hay técnicos disponibles."
        con.execute(
            "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
            (fila["id"], "Sistema", texto, ahora()),
        )
        avisar_asignacion(con, fila["id"], nuevo)
    return len(filas)


def avisar_usuario(con, ticket_id, asunto, mensaje):
    """Avisa al usuario que levantó el ticket (campanita y correo)."""
    ticket = con.execute("SELECT usuario, titulo FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if not ticket:
        return
    notificar(con, ticket["usuario"], ticket_id, f"MAT-{str(ticket_id).zfill(3)}: {asunto}")
    dueno = con.execute("SELECT correo FROM usuarios WHERE nombre = ?", (ticket["usuario"],)).fetchone()
    if not dueno:
        return
    folio = "MAT-" + str(ticket_id).zfill(3)
    enlace = url_for("detalle", ticket_id=ticket_id, _external=True)
    enviar_correo(
        dueno["correo"],
        f"{folio}: {asunto}",
        f"Hola, {ticket['usuario']}:\n\n"
        f"Tu ticket {folio} ({ticket['titulo']}) tiene novedades.\n\n"
        f"{mensaje}\n\n"
        f"Míralo aquí: {enlace}",
    )


@app.context_processor
def datos_menu():
    """Le pasa al menú el icono del usuario y la disponibilidad del técnico en sesión."""
    if "usuario_id" not in session:
        return {}
    with conectar() as con:
        fila = con.execute("SELECT disponibilidad, icono FROM usuarios WHERE id = ?", (session.get("usuario_id"),)).fetchone()
        avisos = con.execute(
            "SELECT * FROM notificaciones WHERE usuario = ? ORDER BY id DESC LIMIT 8", (session.get("nombre"),)
        ).fetchall()
        sin_leer = con.execute(
            "SELECT COUNT(*) FROM notificaciones WHERE usuario = ? AND leida = 0", (session.get("nombre"),)
        ).fetchone()[0]
    datos = {"mi_icono": fila["icono"] if fila else "🙂", "opciones_iconos": ICONOS}
    datos["mis_avisos"] = avisos
    datos["avisos_sin_leer"] = sin_leer
    if session.get("rol") == "tecnico":
        datos["mi_disponibilidad"] = fila["disponibilidad"] if fila else "Disponible"
        datos["opciones_disponibilidad"] = DISPONIBILIDAD
    return datos


@app.route("/icono", methods=["POST"])
@login_requerido
def cambiar_icono():
    icono = request.form.get("icono", "")
    if icono not in ICONOS:
        flash("Icono no válido.")
    else:
        with conectar() as con:
            con.execute("UPDATE usuarios SET icono = ? WHERE id = ?", (icono, session["usuario_id"]))
    siguiente = request.form.get("siguiente", "")
    if not siguiente.startswith("/") or siguiente.startswith("//"):
        siguiente = url_for("inicio")
    return redirect(siguiente)


@app.route("/disponibilidad", methods=["POST"])
@login_requerido
def cambiar_disponibilidad():
    if session.get("rol") != "tecnico":
        abort(403)
    valor = request.form.get("disponibilidad", "")
    if valor not in DISPONIBILIDAD:
        flash("Estatus no válido.")
    else:
        with conectar() as con:
            con.execute("UPDATE usuarios SET disponibilidad = ? WHERE id = ?", (valor, session["usuario_id"]))
            movidos = repartir_tickets(con, session["nombre"], valor)
        mensaje = "Tu estatus ahora es: " + valor + "."
        if movidos:
            mensaje += f" Se reasignaron {movidos} ticket(s)."
        flash(mensaje)
    siguiente = request.form.get("siguiente", "")
    if not siguiente.startswith("/") or siguiente.startswith("//"):
        siguiente = url_for("inicio")
    return redirect(siguiente)


crear_tabla()


# --- Adjuntos ---

def guardar_adjunto(con, ticket_id, archivo):
    """Guarda una captura o archivo del ticket. Regresa un mensaje de error o None."""
    if not archivo or not archivo.filename:
        return None
    nombre = secure_filename(archivo.filename) or "archivo"
    extension = nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""
    if extension not in EXTENSIONES:
        return "Tipo de archivo no permitido. Usa imagen (png, jpg, gif), pdf, txt o log."
    os.makedirs(CARPETA_ADJUNTOS, exist_ok=True)
    guardado = f"{ticket_id}_{secrets.token_hex(4)}_{nombre}"
    archivo.save(os.path.join(CARPETA_ADJUNTOS, guardado))
    con.execute(
        "INSERT INTO adjuntos (ticket_id, nombre, archivo, autor, creado) VALUES (?, ?, ?, ?, ?)",
        (ticket_id, nombre, guardado, session["nombre"], ahora()),
    )
    con.execute(
        "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
        (ticket_id, session["nombre"], f"📎 Adjuntó {nombre}", ahora()),
    )
    return None


@app.errorhandler(413)
def archivo_muy_grande(error):
    flash("El archivo pesa más de 5 MB.")
    return redirect(request.referrer or url_for("inicio"))


# --- Protección CSRF ---
# Cada sesión tiene un token secreto. Todos los formularios POST lo llevan escondido
# y el servidor rechaza cualquier POST que no traiga el mismo token.

def token_csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@app.before_request
def revisar_csrf():
    if request.path.startswith("/api/"):
        return  # la API usa token propio, no formularios
    if request.method == "POST" and app.config.get("CSRF"):
        enviado = request.form.get("csrf_token", "")
        if not enviado or not secrets.compare_digest(enviado, session.get("csrf", "")):
            abort(400, "La página expiró. Recárgala e inténtalo de nuevo.")


@app.after_request
def agregar_token_a_formularios(respuesta):
    """Mete el token escondido en cada <form method="post"> de las páginas HTML."""
    if respuesta.mimetype == "text/html" and not respuesta.direct_passthrough:
        html = respuesta.get_data(as_text=True)
        if re.search(r'<form[^>]*method=["\']post["\']', html, re.IGNORECASE):
            campo = '<input type="hidden" name="csrf_token" value="' + token_csrf() + '">'
            html = re.sub(r'(<form[^>]*method=["\']post["\'][^>]*>)', r"\1" + campo, html, flags=re.IGNORECASE)
            respuesta.set_data(html)
    return respuesta


@app.route("/ticket/<int:ticket_id>/adjuntar", methods=["POST"])
@login_requerido
def adjuntar(ticket_id):
    with conectar() as con:
        ticket = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        if session.get("rol") == "usuario" and ticket["usuario"] != session["nombre"]:
            abort(403)
        if not request.files.get("adjunto") or not request.files["adjunto"].filename:
            flash("Elige un archivo para adjuntar.")
        else:
            error = guardar_adjunto(con, ticket_id, request.files["adjunto"])
            flash(error or "Archivo adjuntado.")
    return redirect(url_for("detalle", ticket_id=ticket_id))


@app.route("/adjunto/<int:adjunto_id>")
@login_requerido
def ver_adjunto(adjunto_id):
    with conectar() as con:
        a = con.execute(
            "SELECT a.archivo, a.nombre, t.usuario FROM adjuntos a JOIN tickets t ON t.id = a.ticket_id WHERE a.id = ?",
            (adjunto_id,),
        ).fetchone()
    if a is None:
        abort(404)
    if session.get("rol") == "usuario" and a["usuario"] != session["nombre"]:
        abort(403)
    return send_from_directory(CARPETA_ADJUNTOS, a["archivo"], download_name=a["nombre"])


@app.route("/aviso/<int:aviso_id>")
@login_requerido
def abrir_aviso(aviso_id):
    with conectar() as con:
        aviso = con.execute(
            "SELECT * FROM notificaciones WHERE id = ? AND usuario = ?", (aviso_id, session["nombre"])
        ).fetchone()
        if aviso is None:
            abort(404)
        con.execute("UPDATE notificaciones SET leida = 1 WHERE id = ?", (aviso_id,))
    if aviso["ticket_id"]:
        return redirect(url_for("detalle", ticket_id=aviso["ticket_id"]))
    return redirect(url_for("inicio"))


@app.route("/avisos/leidos", methods=["POST"])
@login_requerido
def avisos_leidos():
    with conectar() as con:
        con.execute("UPDATE notificaciones SET leida = 1 WHERE usuario = ?", (session["nombre"],))
    siguiente = request.form.get("siguiente", "")
    if not siguiente.startswith("/") or siguiente.startswith("//"):
        siguiente = url_for("inicio")
    return redirect(siguiente)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        with conectar() as con:
            u = con.execute(
                "SELECT * FROM usuarios WHERE usuario = ?", (request.form["usuario"],)
            ).fetchone()
        ahora_dt = datetime.now()
        if u and u["bloqueado_hasta"] and ahora_dt < datetime.strptime(u["bloqueado_hasta"], "%Y-%m-%d %H:%M:%S"):
            faltan = datetime.strptime(u["bloqueado_hasta"], "%Y-%m-%d %H:%M:%S") - ahora_dt
            minutos = int(faltan.total_seconds() // 60) + 1
            flash(f"Cuenta bloqueada por demasiados intentos. Intenta de nuevo en {minutos} minuto(s).")
            return render_template("login.html")
        if u and check_password_hash(u["password_hash"], request.form["password"]):
            with conectar() as con:
                con.execute("UPDATE usuarios SET intentos = 0, bloqueado_hasta = '' WHERE id = ?", (u["id"],))
            session.clear()
            session["usuario_id"] = u["id"]
            session["nombre"] = u["nombre"]
            session["rol"] = u["rol"]
            session["departamento"] = u["departamento"]

            siguiente = request.args.get("siguiente", "")
            # Solo redirige a rutas internas de la app
            if not siguiente.startswith("/") or siguiente.startswith("//"):
                siguiente = url_for("inicio")
            return redirect(siguiente)
        if u:
            intentos = u["intentos"] + 1
            with conectar() as con:
                if intentos >= MAX_INTENTOS:
                    hasta = (ahora_dt + timedelta(minutes=MINUTOS_BLOQUEO)).strftime("%Y-%m-%d %H:%M:%S")
                    con.execute("UPDATE usuarios SET intentos = 0, bloqueado_hasta = ? WHERE id = ?", (hasta, u["id"]))
                    flash(f"Demasiados intentos. La cuenta quedó bloqueada {MINUTOS_BLOQUEO} minutos.")
                    return render_template("login.html")
                con.execute("UPDATE usuarios SET intentos = ? WHERE id = ?", (intentos, u["id"]))
        flash("Usuario o contraseña incorrectos.")
    return render_template("login.html")

def serializador():
    return URLSafeTimedSerializer(app.secret_key, salt="recuperar-contrasena")


@app.route("/olvide", methods=["GET", "POST"])
def olvide():
    enviado = False
    if request.method == "POST":
        correo = request.form.get("correo", "").strip()
        with conectar() as con:
            u = con.execute("SELECT * FROM usuarios WHERE correo = ?", (correo,)).fetchone()
        if u:
            token = serializador().dumps({"id": u["id"], "h": u["password_hash"][-12:]})
            enlace = url_for("restablecer", token=token, _external=True)
            enviar_correo(
                u["correo"],
                "Recupera tu contraseña - Mesa de Ayuda TI",
                f"Hola, {u['nombre']}:\n\n"
                f"Para crear una contraseña nueva entra aquí (vence en 30 minutos):\n{enlace}\n\n"
                f"Si no lo pediste, ignora este correo.",
            )
        enviado = True  # Mismo mensaje exista o no el correo
    return render_template("olvide.html", enviado=enviado)


@app.route("/restablecer/<token>", methods=["GET", "POST"])
def restablecer(token):
    try:
        datos = serializador().loads(token, max_age=1800)
    except SignatureExpired:
        flash("El enlace ya venció. Pide uno nuevo.")
        return redirect(url_for("olvide"))
    except BadSignature:
        flash("El enlace no es válido.")
        return redirect(url_for("olvide"))
    with conectar() as con:
        u = con.execute("SELECT * FROM usuarios WHERE id = ?", (datos["id"],)).fetchone()
        if u is None or u["password_hash"][-12:] != datos["h"]:
            flash("Este enlace ya se usó. Pide uno nuevo.")
            return redirect(url_for("olvide"))
        if request.method == "POST":
            nueva = request.form.get("password", "")
            confirmar = request.form.get("confirmar", "")
            if len(nueva) < 8:
                flash("La contraseña debe tener al menos 8 caracteres.")
            elif nueva != confirmar:
                flash("Las contraseñas no coinciden.")
            else:
                con.execute("UPDATE usuarios SET password_hash = ? WHERE id = ?",
                            (generate_password_hash(nueva), u["id"]))
                flash("Contraseña cambiada. Ya puedes entrar.")
                return redirect(url_for("login"))
    return render_template("restablecer.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_requerido
def inicio():
    if session.get("rol") == "usuario":
     return redirect(url_for("mis_tickets"))
    estado = request.args.get("estado", "")
    prioridad = request.args.get("prioridad", "")
    categoria = request.args.get("categoria", "")
    q = request.args.get("q", "").strip()
    orden = request.args.get("orden", "fecha")
    if orden not in ("fecha", "prioridad"):
        orden = "fecha"

    condiciones = []
    parametros = []
    if estado in ESTADOS:
        condiciones.append("estado = ?")
        parametros.append(estado)
    if prioridad in PRIORIDADES:
        condiciones.append("prioridad = ?")
        parametros.append(prioridad)
    if categoria in CATEGORIAS:
        condiciones.append("categoria = ?")
        parametros.append(categoria)
    if q:
        condiciones.append("titulo LIKE ?")
        parametros.append(f"%{q}%")
    sql = "SELECT * FROM tickets"
    if condiciones:
        sql += " WHERE " + " AND ".join(condiciones)
    if orden == "prioridad":
        sql += " ORDER BY CASE prioridad WHEN 'Alta' THEN 1 WHEN 'Media' THEN 2 ELSE 3 END, id DESC"
    else:
        sql += " ORDER BY id DESC"

    with conectar() as con:
     tickets = con.execute(sql, parametros).fetchall()
     tickets = [dict(fila) for fila in tickets]
     for t in tickets:
         t["limite"] = limite_sla(t).strftime("%Y-%m-%d %H:%M")
         t["vencido"] = esta_vencido(t)
         sugerencia, motivo = sugerencia_ticket(t)
         t["sugerencia"] = sugerencia
         t["motivo"] = motivo
     total_vencidos = sum(1 for t in tickets if t["vencido"])
    return render_template(
        "index.html",
        totales_estado=datos_desempeno()[0],
        totales_prioridad=datos_desempeno()[1],
        total=sum(datos_desempeno()[0].values()),
        tickets=tickets,
        estados=ESTADOS,
        prioridades=PRIORIDADES,
        categorias=CATEGORIAS,
        estado=estado,
        prioridad=prioridad,
        categoria=categoria,
        q=q,
        orden=orden,
        total_vencidos=total_vencidos,
    )



def datos_desempeno(tecnico=""):
    """Totales para la vista de desempeño. Si llega un técnico, solo cuenta sus tickets."""
    filtro, params = "", []
    if tecnico:
        filtro, params = " WHERE asignado = ?", [tecnico]
    with conectar() as con:
        filas_estado = con.execute("SELECT estado, COUNT(*) AS n FROM tickets" + filtro + " GROUP BY estado", params).fetchall()
        filas_prioridad = con.execute("SELECT prioridad, COUNT(*) AS n FROM tickets" + filtro + " GROUP BY prioridad", params).fetchall()
        filas_categoria = con.execute("SELECT categoria, COUNT(*) AS n FROM tickets" + filtro + " GROUP BY categoria", params).fetchall()
        filas_tecnico = con.execute(
            "SELECT asignado, "
            "SUM(CASE WHEN estado IN ('Abierto', 'En proceso') THEN 1 ELSE 0 END) AS pendientes, "
            "SUM(CASE WHEN estado IN ('Resuelto', 'Cerrado') THEN 1 ELSE 0 END) AS resueltos, "
            "COUNT(*) AS total, "
            "ROUND(AVG(NULLIF(calificacion, 0)), 1) AS satisfaccion "
            "FROM tickets" + filtro + " GROUP BY asignado ORDER BY resueltos DESC, asignado", params
        ).fetchall()
    totales_estado = {e: 0 for e in ESTADOS}
    for f in filas_estado:
        totales_estado[f["estado"]] = f["n"]
    totales_prioridad = {p: 0 for p in PRIORIDADES}
    for f in filas_prioridad:
        totales_prioridad[f["prioridad"]] = f["n"]
    totales_categoria = {c: 0 for c in CATEGORIAS}
    for f in filas_categoria:
        totales_categoria[f["categoria"]] = f["n"]
    tecnicos = []
    for f in filas_tecnico:
        porcentaje = round(f["resueltos"] * 100 / f["total"]) if f["total"] else 0
        tecnicos.append({"nombre": f["asignado"], "pendientes": f["pendientes"],
                         "resueltos": f["resueltos"], "total": f["total"], "porcentaje": porcentaje,
                         "satisfaccion": f["satisfaccion"]})
    return totales_estado, totales_prioridad, totales_categoria, tecnicos


def tecnicos_con_apellido():
    """Lista de (nombre, "nombre apellidos") de técnicos y admins."""
    with conectar() as con:
        filas = con.execute("SELECT nombre, apellidos FROM usuarios WHERE rol IN ('tecnico', 'admin') ORDER BY nombre").fetchall()
    return [(f["nombre"], (f["nombre"] + " " + f["apellidos"]).strip()) for f in filas]


def buscar_tecnico(texto):
    """Encuentra al técnico por nombre o apellido, sin importar mayúsculas ni acentos."""
    texto = limpiar(texto)
    if not texto:
        return ""
    opciones = [("Sin asignar", "Sin asignar")] + tecnicos_con_apellido()
    for nombre, completo in opciones:
        if texto in (limpiar(nombre), limpiar(completo)):
            return nombre
    for nombre, completo in opciones:
        if texto in limpiar(completo):
            return nombre
    return ""


@app.route("/desempeno")
@login_requerido
def desempeno():
    if session.get("rol") != "admin":
        abort(403)
    tecnico = buscar_tecnico(request.args.get("tecnico", ""))
    totales_estado, totales_prioridad, totales_categoria, tecnicos = datos_desempeno(tecnico)
    return render_template(
        "desempeno.html",
        tecnico=tecnico,
        busqueda=request.args.get("tecnico", ""),
        lista=[c for _, c in tecnicos_con_apellido()],
        estados=ESTADOS,
        prioridades=PRIORIDADES,
        categorias=CATEGORIAS,
        totales_estado=totales_estado,
        totales_prioridad=totales_prioridad,
        totales_categoria=totales_categoria,
        total=sum(totales_estado.values()),
        tecnicos=tecnicos,
    )


@app.route("/desempeno/exportar")
@login_requerido
def exportar_desempeno():
    if session.get("rol") != "admin":
        abort(403)
    tecnico = buscar_tecnico(request.args.get("tecnico", ""))
    _, _, _, tecnicos = datos_desempeno(tecnico)
    salida = io.StringIO()
    escritor = csv.writer(salida)
    escritor.writerow(["Tecnico", "Pendientes", "Resueltos", "Total", "Avance %"])
    for t in tecnicos:
        escritor.writerow([t["nombre"], t["pendientes"], t["resueltos"], t["total"], t["porcentaje"]])
    if tecnico:
        with conectar() as con:
            filas = con.execute("SELECT * FROM tickets WHERE asignado = ? ORDER BY id DESC", (tecnico,)).fetchall()
        escritor.writerow([])
        escritor.writerow(["Folio", "Titulo", "Categoria", "Prioridad", "Estado", "Area", "Nivel", "Creado"])
        for f in filas:
            escritor.writerow(["MAT-" + str(f["id"]).zfill(3), f["titulo"], f["categoria"], f["prioridad"],
                               f["estado"], f["area"], f["nivel"], f["creado"]])
    nombre = "desempeno_" + (limpiar(tecnico).replace(" ", "_") if tecnico else "general") + ".csv"
    return Response(salida.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=" + nombre})


@app.route("/ticket/<int:ticket_id>/escalar", methods=["POST"])
@login_requerido
def escalar(ticket_id):
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    destino = request.form.get("destino", "")
    motivo = request.form.get("motivo", "").strip()
    if destino not in NIVELES + DEPARTAMENTOS or not motivo:
        flash("Elige a dónde lo escalas y escribe el motivo.")
        return redirect(url_for("detalle", ticket_id=ticket_id))
    with conectar() as con:
        ticket = con.execute("SELECT id FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        if destino in NIVELES:
            con.execute("UPDATE tickets SET nivel = ? WHERE id = ?", (destino, ticket_id))
        else:
            con.execute("UPDATE tickets SET area = ? WHERE id = ?", (destino, ticket_id))
        con.execute(
            "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
            (ticket_id, f"Sistema ({session['nombre']})", f"Escalado a {destino}. Motivo: {motivo}", ahora()),
        )
    flash("Ticket escalado a " + destino + ".")
    return redirect(url_for("detalle", ticket_id=ticket_id))


@app.route("/ticket/<int:ticket_id>/calificar", methods=["POST"])
@login_requerido
def calificar(ticket_id):
    """El usuario que levantó el ticket califica la atención (1 a 5 estrellas)."""
    estrellas = request.form.get("calificacion", "")
    opinion = request.form.get("opinion", "").strip()
    with conectar() as con:
        ticket = con.execute("SELECT usuario, estado, calificacion FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        if ticket["usuario"] != session["nombre"]:
            abort(403)
        if ticket["estado"] not in ("Resuelto", "Cerrado") or ticket["calificacion"]:
            flash("Este ticket no se puede calificar.")
        elif estrellas not in ("1", "2", "3", "4", "5"):
            flash("Elige de 1 a 5 estrellas.")
        else:
            con.execute("UPDATE tickets SET calificacion = ?, opinion = ? WHERE id = ?", (int(estrellas), opinion, ticket_id))
            texto = "Calificación: " + "★" * int(estrellas) + "☆" * (5 - int(estrellas))
            if opinion:
                texto += " · " + opinion
            con.execute(
                "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
                (ticket_id, session["nombre"], texto, ahora()),
            )
            flash("¡Gracias por calificar la atención!")
    return redirect(url_for("detalle", ticket_id=ticket_id))


@app.route("/nuevo", methods=["GET", "POST"])
@login_requerido
def nuevo():
    # Solo usuarios con sesión pueden crear tickets
    if request.method == "POST":
        titulo = request.form.get("titulo", "").strip()
        descripcion = request.form.get("descripcion", "").strip()
        # Solo el admin puede registrar un ticket a nombre de otro usuario
        if session.get("rol") == "admin":
            usuario = request.form.get("usuario", "").strip()
        else:
            usuario = session["nombre"]
        categoria = request.form.get("categoria", "")
        prioridad = request.form.get("prioridad", "")
        if not titulo or not descripcion or not usuario:
            flash("Faltan datos: título, descripción y usuario son obligatorios.")
            return redirect(url_for("nuevo"))
        if categoria not in CATEGORIAS or prioridad not in PRIORIDADES:
            flash("Categoría o prioridad no válida.")
            return redirect(url_for("nuevo"))
        with conectar() as con:
            asignado = elegir_tecnico(con)
            cursor = con.execute(
                "INSERT INTO tickets (titulo, descripcion, usuario, categoria, prioridad, asignado, creado) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (titulo, descripcion, usuario, categoria, prioridad, asignado, ahora()),
            )
            ticket_id = cursor.lastrowid
            guardar_sugerencia_ia(con, ticket_id, titulo, descripcion)
            if asignado == "Sin asignar":
                texto = "No había técnicos disponibles; el ticket quedó sin asignar."
            else:
                texto = f"Asignado automáticamente a {asignado}."
            con.execute(
                "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
                (ticket_id, "Sistema", texto, ahora()),
            )
            avisar_asignacion(con, ticket_id, asignado)
            error = guardar_adjunto(con, ticket_id, request.files.get("adjunto"))
        if error:
            flash("El ticket se creó, pero el archivo no se adjuntó. " + error)
        if session.get("rol") == "usuario":
            flash("Ticket creado. Ya lo tiene un técnico." if asignado != "Sin asignar" else "Ticket creado. En breve un técnico lo tomará.")
            return redirect(url_for("mis_tickets"))
        return redirect(url_for("inicio"))
    return render_template("nuevo.html")



@app.route("/api/tickets", methods=["POST"])
def api_crear_ticket():
    """Crea un ticket desde otro sistema (por ejemplo, el Monitor de Red).
    Pide el encabezado Authorization: Bearer <MONITOR_TOKEN>."""
    token = os.environ.get("MONITOR_TOKEN", "")
    enviado = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not token or not secrets.compare_digest(enviado, token):
        return {"error": "Token no válido."}, 401
    datos = request.get_json(silent=True) or {}
    titulo = str(datos.get("titulo", "")).strip()[:200]
    descripcion = str(datos.get("descripcion", "")).strip()[:2000]
    categoria = datos.get("categoria", "Red")
    prioridad = datos.get("prioridad", "Alta")
    if not titulo or not descripcion:
        return {"error": "Faltan título y descripción."}, 400
    if categoria not in CATEGORIAS or prioridad not in PRIORIDADES:
        return {"error": "Categoría o prioridad no válida."}, 400
    with conectar() as con:
        # Si ya hay un ticket abierto con el mismo título, no se duplica
        existente = con.execute(
            "SELECT id, asignado FROM tickets WHERE titulo = ? AND estado IN ('Abierto', 'En proceso')",
            (titulo,),
        ).fetchone()
        if existente:
            return {"id": existente["id"], "asignado": existente["asignado"], "nuevo": False}, 200
        asignado = elegir_tecnico(con)
        cursor = con.execute(
            "INSERT INTO tickets (titulo, descripcion, usuario, categoria, prioridad, asignado, creado) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (titulo, descripcion, "Monitor de Red", categoria, prioridad, asignado, ahora()),
        )
        ticket_id = cursor.lastrowid
        texto = ("Creado automáticamente por el Monitor de Red. "
                 + ("No había técnicos disponibles; el ticket quedó sin asignar." if asignado == "Sin asignar"
                    else f"Asignado automáticamente a {asignado}."))
        con.execute(
            "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
            (ticket_id, "Sistema", texto, ahora()),
        )
        avisar_asignacion(con, ticket_id, asignado)
    return {"id": ticket_id, "asignado": asignado, "nuevo": True}, 201


@app.route("/ticket/<int:ticket_id>")
@login_requerido
def detalle(ticket_id):
    with conectar() as con:
        ticket = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        if session.get("rol") == "usuario" and ticket["usuario"] != session["nombre"]:
            abort(403)
        comentarios = con.execute(
            "SELECT * FROM comentarios WHERE ticket_id = ? ORDER BY id", (ticket_id,)
        ).fetchall()
        iconos = {f["nombre"]: f["icono"] for f in con.execute("SELECT nombre, icono FROM usuarios")}
        adjuntos = con.execute("SELECT * FROM adjuntos WHERE ticket_id = ? ORDER BY id", (ticket_id,)).fetchall()
        relacionados = []
        if session.get("rol") in ("tecnico", "admin"):
            relacionados = articulos_relacionados(con, ticket["titulo"], ticket["descripcion"], ticket["categoria"])
        # Tickets viejos: se le pregunta a la IA una sola vez y se guarda
        if not ticket["ia_prioridad"] and session.get("rol") == "tecnico":
            if guardar_sugerencia_ia(con, ticket_id, ticket["titulo"], ticket["descripcion"]):
                ticket = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    sugerencia, motivo = sugerencia_ticket(ticket)
    return render_template(
        "detalle.html",
        ticket=ticket,
        comentarios=comentarios,
        estados=ESTADOS,
        tecnicos=tecnicos_con_estatus(),
        niveles=NIVELES,
        departamentos=DEPARTAMENTOS,
        sugerencia=sugerencia, motivo=motivo,
        relacionados=relacionados,
        categorias=CATEGORIAS,
        iconos=iconos,
        adjuntos=adjuntos,
    )


@app.route("/ticket/<int:ticket_id>/actualizar", methods=["POST"])
@login_requerido
def actualizar(ticket_id):
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    estado = request.form.get("estado", "")
    asignado = request.form.get("asignado", "")
    with conectar() as con:
        anterior = con.execute(
            "SELECT estado, asignado FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
        if anterior is None:
            abort(404)
        # Solo el admin puede reasignar; el técnico solo cambia el estado
        if session.get("rol") != "admin":
            asignado = anterior["asignado"]
        if estado not in ESTADOS or (asignado not in lista_tecnicos() and asignado != anterior["asignado"]):
            flash("Estado o técnico no válido.")
            return redirect(url_for("detalle", ticket_id=ticket_id))                     
        con.execute(
            "UPDATE tickets SET estado = ?, asignado = ? WHERE id = ?",
            (estado, asignado, ticket_id),
        )
        cambios = []
        if anterior["estado"] != estado:
            cambios.append(f"Estado: {anterior['estado']} → {estado}")
            avisar_usuario(con, ticket_id, f"ahora está {estado}", f"Estado: {anterior['estado']} → {estado}")
        if anterior["asignado"] != asignado:
            cambios.append(f"Asignado a: {asignado}")
            avisar_asignacion(con, ticket_id, asignado)
        if cambios:
            con.execute(
                "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
                (ticket_id, f"Sistema ({session['nombre']})", " | ".join(cambios), ahora()),
            )
    return redirect(url_for("detalle", ticket_id=ticket_id))
@app.route("/ticket/<int:ticket_id>/editar", methods=["GET", "POST"])
@login_requerido
def editar(ticket_id):
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    with conectar() as con:
        ticket = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        if request.method == "POST":
            titulo = request.form.get("titulo", "").strip()
            descripcion = request.form.get("descripcion", "").strip()
            categoria = request.form.get("categoria", "")
            prioridad = request.form.get("prioridad", "")
            if not titulo or not descripcion:
                flash("Faltan datos: título y descripción son obligatorios.")
                return redirect(url_for("editar", ticket_id=ticket_id))
            if categoria not in CATEGORIAS or prioridad not in PRIORIDADES:
                flash("Categoría o prioridad no válida.")
                return redirect(url_for("editar", ticket_id=ticket_id))
            con.execute(
                "UPDATE tickets SET titulo = ?, descripcion = ?, categoria = ?, prioridad = ? WHERE id = ?",
                (titulo, descripcion, categoria, prioridad, ticket_id),
            )
            return redirect(url_for("detalle", ticket_id=ticket_id))
        return render_template(
            "editar.html",
            ticket=ticket,
            categorias=CATEGORIAS,
            prioridades=PRIORIDADES,
        )

@app.route("/ticket/<int:ticket_id>/comentar", methods=["POST"])
@login_requerido
def comentar(ticket_id):
    texto = request.form.get("texto", "").strip()
    if not texto:
        flash("El comentario no puede estar vacío.")
        return redirect(url_for("detalle", ticket_id=ticket_id))
    with conectar() as con:
        existe = con.execute(
            "SELECT id, usuario, asignado FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
        if existe is None:
            abort(404)
        if session.get("rol") == "usuario" and existe["usuario"] != session["nombre"]:
            abort(403)
        con.execute(
            "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
            (ticket_id, session["nombre"], texto, ahora()),
        )
        # Si comenta alguien más, se le avisa al dueño del ticket
        if existe["usuario"] != session["nombre"]:
            avisar_usuario(con, ticket_id, "nuevo comentario", f"{session['nombre']} escribió:\n{texto}")
        # Si comenta el dueño, se le avisa al técnico asignado
        elif existe["asignado"] != session["nombre"]:
            notificar(con, existe["asignado"], ticket_id,
                      f"MAT-{str(ticket_id).zfill(3)}: {session['nombre']} comentó")
    return redirect(url_for("detalle", ticket_id=ticket_id))



@app.route("/ticket/<int:ticket_id>/sugerir_solucion", methods=["POST"])
@login_requerido
def sugerir_solucion(ticket_id):
    """Gemini propone pasos para resolver el ticket y se guardan en la bitácora."""
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    with conectar() as con:
        ticket = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        relacionados = articulos_relacionados(con, ticket["titulo"], ticket["descripcion"], ticket["categoria"])
        texto = sugerir_solucion_ia(ticket, relacionados)
        if texto:
            con.execute(
                "INSERT INTO comentarios (ticket_id, autor, texto, creado) VALUES (?, ?, ?, ?)",
                (ticket_id, "Gemini (sugerencia)", texto, ahora()),
            )
            flash("Gemini dejó una propuesta de solución en la bitácora.")
        else:
            flash("No se pudo consultar a Gemini. Revisa la llave GEMINI_API_KEY.")
    return redirect(url_for("detalle", ticket_id=ticket_id))


@app.route("/conocimiento")
@login_requerido
def conocimiento():
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    q = request.args.get("q", "").strip()
    categoria = request.args.get("categoria", "")
    consulta, params = "SELECT * FROM articulos WHERE 1 = 1", []
    if q:
        consulta += " AND (titulo LIKE ? OR solucion LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]
    if categoria in CATEGORIAS:
        consulta += " AND categoria = ?"
        params.append(categoria)
    with conectar() as con:
        articulos = con.execute(consulta + " ORDER BY id DESC", params).fetchall()
    return render_template("conocimiento.html", articulos=articulos, q=q,
                           categoria=categoria, categorias=CATEGORIAS)


@app.route("/conocimiento/nuevo", methods=["POST"])
@login_requerido
def nuevo_articulo():
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    titulo = request.form.get("titulo", "").strip()
    categoria = request.form.get("categoria", "")
    solucion = request.form.get("solucion", "").strip()
    ticket_id = request.form.get("ticket_id", type=int)
    if not titulo or not solucion or categoria not in CATEGORIAS:
        flash("Faltan datos: título, categoría y solución son obligatorios.")
    else:
        with conectar() as con:
            con.execute(
                "INSERT INTO articulos (titulo, categoria, solucion, autor, ticket_id, creado) VALUES (?, ?, ?, ?, ?, ?)",
                (titulo, categoria, solucion, session["nombre"], ticket_id, ahora()),
            )
        flash("Artículo guardado en la base de conocimiento.")
    if ticket_id:
        return redirect(url_for("detalle", ticket_id=ticket_id))
    return redirect(url_for("conocimiento"))


@app.route("/conocimiento/<int:articulo_id>/editar", methods=["POST"])
@login_requerido
def editar_articulo(articulo_id):
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    titulo = request.form.get("titulo", "").strip()
    categoria = request.form.get("categoria", "")
    solucion = request.form.get("solucion", "").strip()
    if not titulo or not solucion or categoria not in CATEGORIAS:
        flash("Faltan datos: título, categoría y solución son obligatorios.")
        return redirect(url_for("conocimiento"))
    with conectar() as con:
        existe = con.execute("SELECT id FROM articulos WHERE id = ?", (articulo_id,)).fetchone()
        if existe is None:
            abort(404)
        con.execute(
            "UPDATE articulos SET titulo = ?, categoria = ?, solucion = ? WHERE id = ?",
            (titulo, categoria, solucion, articulo_id),
        )
    flash("Artículo actualizado.")
    return redirect(url_for("conocimiento"))


@app.route("/conocimiento/<int:articulo_id>/eliminar", methods=["POST"])
@login_requerido
def eliminar_articulo(articulo_id):
    if session.get("rol") != "admin":
        abort(403)
    with conectar() as con:
        con.execute("DELETE FROM articulos WHERE id = ?", (articulo_id,))
    flash("Artículo eliminado.")
    return redirect(url_for("conocimiento"))


@app.route("/ticket/<int:ticket_id>/eliminar", methods=["POST"])
@login_requerido
def eliminar(ticket_id):
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    with conectar() as con:
        ticket = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        for a in con.execute("SELECT archivo FROM adjuntos WHERE ticket_id = ?", (ticket_id,)).fetchall():
            ruta = os.path.join(CARPETA_ADJUNTOS, a["archivo"])
            if os.path.exists(ruta):
                os.remove(ruta)
        con.execute("DELETE FROM adjuntos WHERE ticket_id = ?", (ticket_id,))
        con.execute("DELETE FROM notificaciones WHERE ticket_id = ?", (ticket_id,))
        con.execute("DELETE FROM comentarios WHERE ticket_id = ?", (ticket_id,))
        con.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))
    flash("Ticket eliminado.")
    return redirect(url_for("inicio"))
def limpiar(texto):
    texto = texto.lower().strip()
    for a, b in [("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ñ", "n")]:
        texto = texto.replace(a, b)
    return texto


def generar_usuario(nombre, apellidos, departamento, con):
    partes = apellidos.split()
    primer = limpiar(partes[0]) if partes else ""
    segundo = limpiar(partes[1]) if len(partes) > 1 else ""
    n = limpiar(nombre.split()[0]) if nombre.split() else ""
    depto = limpiar(departamento)
    variantes = []
    if primer:
        variantes.append(n + "." + primer[:2])
    if primer:
        variantes.append(n[:1] + "." + primer + segundo[:1])
    variantes.append(n + "." + depto)
    for v in variantes:
        fila = con.execute("SELECT id FROM usuarios WHERE usuario = ?", (v,)).fetchone()
        if not fila:
            return v
    base = variantes[-1]
    i = 1
    while True:
        cand = base + str(i)
        fila = con.execute("SELECT id FROM usuarios WHERE usuario = ?", (cand,)).fetchone()
        if not fila:
            return cand
        i = i + 1
@app.route("/registro", methods=["GET", "POST"])
@login_requerido
def registro(): 
    if session.get("rol") != "admin":
        abort(403)
    if request.method == "POST":
        nombre = formato_nombre(request.form.get("nombre", ""))
        apellidos = formato_nombre(request.form.get("apellidos", ""))
        correo = request.form.get("correo", "").strip()
        password = request.form.get("password", "")
        rol = request.form.get("rol", "tecnico")
        departamento = request.form.get("departamento", "TI")

        if not nombre or not apellidos or not correo or not password:
            flash("Faltan datos: nombre, apellidos, correo y contraseña son obligatorios.")
            return redirect(url_for("registro"))
        if "@" not in correo:
            flash("Escribe un correo válido.")
            return redirect(url_for("registro"))   
        if rol not in ("admin", "tecnico", "usuario") or departamento not in DEPARTAMENTOS:
           flash("Rol o departamento no válido.")
           return redirect(url_for("registro"))

        with conectar() as con:
            usuario = generar_usuario(nombre, apellidos, departamento, con)
            con.execute(
                "INSERT INTO usuarios (usuario, nombre, apellidos, correo, password_hash, rol, departamento) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (usuario, nombre, apellidos, correo, generate_password_hash(password), rol, departamento)
            )
        flash("Usuario registrado. Su usuario es " + usuario + ".")
        return redirect(url_for("inicio"))
    return render_template("registro.html", departamentos=DEPARTAMENTOS)
@app.route("/mis_tickets")
@login_requerido
def mis_tickets():
    pagina = request.args.get("pagina", 1, type=int)
    with conectar() as con:
        total = con.execute("SELECT COUNT(*) FROM tickets WHERE usuario = ?", (session["nombre"],)).fetchone()[0]
        paginas = max(1, (total + POR_PAGINA - 1) // POR_PAGINA)
        pagina = min(max(1, pagina), paginas)
        filas = con.execute(
            "SELECT * FROM tickets WHERE usuario = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (session["nombre"], POR_PAGINA, (pagina - 1) * POR_PAGINA),
        ).fetchall()
    tickets = [dict(f) for f in filas]
    for t in tickets:
        t["limite"] = limite_sla(t).strftime("%Y-%m-%d %H:%M")
        t["vencido"] = esta_vencido(t)
    return render_template("mis_tickets.html", tickets=tickets, pagina=pagina, paginas=paginas, total=total)


@app.route("/ticket/<int:ticket_id>/aplicar_sugerencia", methods=["POST"])
@login_requerido
def aplicar_sugerencia(ticket_id):
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    with conectar() as con:
        ticket = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if ticket is None:
            abort(404)
        sugerencia, motivo = sugerencia_ticket(ticket)
        con.execute("UPDATE tickets SET prioridad = ? WHERE id = ?", (sugerencia, ticket_id))
    flash("Prioridad actualizada a " + sugerencia + " según la IA.")
    return redirect(url_for("detalle", ticket_id=ticket_id))
@app.route("/exportar")
@login_requerido
def exportar():
    if session.get("rol") not in ("tecnico", "admin"):
        abort(403)
    with conectar() as con:
        filas = con.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
    salida = io.StringIO()
    escritor = csv.writer(salida)
    escritor.writerow(["Folio", "Titulo", "Usuario", "Categoria", "Prioridad", "Estado", "Asignado", "Creado"])
    for f in filas:
        escritor.writerow(["MAT-" + str(f["id"]).zfill(3), f["titulo"], f["usuario"], f["categoria"], f["prioridad"], f["estado"], f["asignado"], f["creado"]])
    return Response(salida.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=tickets.csv"})
@app.route("/usuarios")
@login_requerido
def usuarios():
    if session.get("rol") != "admin":
        abort(403)
    with conectar() as con:
        lista = con.execute("SELECT id, usuario, nombre, apellidos, correo, rol, departamento, disponibilidad, icono FROM usuarios ORDER BY nombre").fetchall()
    return render_template("usuarios.html", usuarios=lista)

@app.route("/usuario/<int:user_id>/editar", methods=["GET", "POST"])
@login_requerido
def editar_usuario(user_id):
    if session.get("rol") != "admin":
        abort(403)
    with conectar() as con:
        u = con.execute("SELECT * FROM usuarios WHERE id = ?", (user_id,)).fetchone()
        if u is None:
            abort(404)
        if request.method == "POST":
            nombre = formato_nombre(request.form.get("nombre", ""))
            apellidos = formato_nombre(request.form.get("apellidos", ""))
            correo = request.form.get("correo", "").strip()
            rol = request.form.get("rol", "tecnico")
            departamento = request.form.get("departamento", "TI")
            password = request.form.get("password", "")
            if not nombre or not apellidos or not correo:
               flash("Faltan datos: nombre, apellidos y correo son obligatorios.")
               return redirect(url_for("editar_usuario", user_id=user_id))
            if "@" not in correo:
                flash("Escribe un correo válido.")
                return redirect(url_for("editar_usuario", user_id=user_id))
            if rol not in ("admin", "tecnico", "usuario") or departamento not in DEPARTAMENTOS:
                flash("Rol o departamento no válido.")
                return redirect(url_for("editar_usuario", user_id=user_id))
            if password:
               con.execute("UPDATE usuarios SET nombre = ?, apellidos = ?, correo = ?, rol = ?, departamento = ?, password_hash = ? WHERE id = ?", (nombre, apellidos, correo, rol, departamento, generate_password_hash(password), user_id))
            else:
                con.execute("UPDATE usuarios SET nombre = ?, apellidos = ?, correo = ?, rol = ?, departamento = ? WHERE id = ?", (nombre, apellidos, correo, rol, departamento, user_id))
            flash("Usuario actualizado.")
            return redirect(url_for("usuarios"))
    return render_template("editar_usuario.html", u=u, departamentos=DEPARTAMENTOS)

@app.route("/usuario/<int:user_id>/eliminar", methods=["POST"])
@login_requerido
def eliminar_usuario(user_id):
    if session.get("rol") != "admin":
        abort(403)
    with conectar() as con:
        u = con.execute("SELECT * FROM usuarios WHERE id = ?", (user_id,)).fetchone()
        if u is None:
            abort(404)
        if u["nombre"] == session.get("nombre"):
            flash("No puedes eliminarte a ti mismo.")
            return redirect(url_for("usuarios"))
        con.execute("DELETE FROM usuarios WHERE id = ?", (user_id,))
    flash("Usuario eliminado.")
    return redirect(url_for("usuarios"))
if __name__ == "__main__":
    app.run(debug=True)