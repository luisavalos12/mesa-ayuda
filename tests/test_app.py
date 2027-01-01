"""Pruebas automáticas de la Mesa de Ayuda TI. Se corren con: python -m pytest"""
import io
import os
import sys

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("GEMINI_API_KEY", None)  # las pruebas no llaman a Gemini
os.environ.pop("MAIL_USER", None)       # ni mandan correos
import app as mesa


@pytest.fixture
def cliente(tmp_path):
    """Base de datos nueva y vacía para cada prueba."""
    mesa.DB = str(tmp_path / "prueba.db")
    mesa.CARPETA_ADJUNTOS = str(tmp_path / "adjuntos")
    mesa.app.config["TESTING"] = True
    mesa.app.config["CSRF"] = False   # se prueba aparte en test_post_sin_token_se_rechaza
    mesa.crear_tabla()
    with mesa.conectar() as con:
        for usuario, nombre, rol in [("ana", "Ana", "usuario"), ("beto", "Beto", "usuario"),
                                     ("mario", "Mario", "tecnico"), ("lucia", "Lucia", "tecnico"),
                                     ("admin", "Admin", "admin")]:
            con.execute(
                "INSERT INTO usuarios (usuario, nombre, password_hash, rol) VALUES (?, ?, ?, ?)",
                (usuario, nombre, generate_password_hash("clave123"), rol),
            )
    return mesa.app.test_client()


def entrar(cliente, usuario):
    return cliente.post("/login", data={"usuario": usuario, "password": "clave123"})


def crear_ticket(cliente, titulo="Outlook no sincroniza", descripcion="No llegan correos nuevos", categoria="Software"):
    return cliente.post("/nuevo", data={"titulo": titulo, "descripcion": descripcion,
                                        "categoria": categoria, "prioridad": "Media"})


def ticket(ticket_id=1):
    with mesa.conectar() as con:
        return con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()


def cambiar_estado(cliente, estado, ticket_id=1):
    return cliente.post(f"/ticket/{ticket_id}/actualizar",
                        data={"estado": estado, "asignado": ticket(ticket_id)["asignado"]})


# --- Sesión y permisos ---

def test_sin_sesion_manda_al_login(cliente):
    respuesta = cliente.get("/")
    assert respuesta.status_code == 302
    assert "/login" in respuesta.headers["Location"]


def test_contrasena_incorrecta(cliente):
    respuesta = cliente.post("/login", data={"usuario": "ana", "password": "mala"}, follow_redirects=True)
    assert "incorrectos" in respuesta.get_data(as_text=True)


def test_usuario_no_ve_desempeno(cliente):
    entrar(cliente, "ana")
    assert cliente.get("/desempeno").status_code == 403


def test_usuario_no_ve_ticket_ajeno(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    cliente.get("/logout")
    entrar(cliente, "beto")
    assert cliente.get("/ticket/1").status_code == 403


# --- Tickets y asignación ---

def test_ticket_se_asigna_a_un_tecnico(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    assert ticket()["asignado"] in ("Mario", "Lucia")
    assert ticket()["usuario"] == "Ana"


def test_reparte_carga_entre_tecnicos(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    crear_ticket(cliente, titulo="Impresora atascada")
    assert {ticket(1)["asignado"], ticket(2)["asignado"]} == {"Mario", "Lucia"}


def test_ausente_reparte_sus_tickets(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    dueno = ticket()["asignado"]
    otro = "Lucia" if dueno == "Mario" else "Mario"
    cliente.get("/logout")
    entrar(cliente, dueno.lower())
    cliente.post("/disponibilidad", data={"disponibilidad": "Ausente"})
    assert ticket()["asignado"] == otro


def test_sin_tecnicos_queda_sin_asignar_y_se_toma_al_volver(cliente):
    with mesa.conectar() as con:
        con.execute("UPDATE usuarios SET disponibilidad = 'Ausente' WHERE rol = 'tecnico'")
    entrar(cliente, "ana")
    crear_ticket(cliente)
    assert ticket()["asignado"] == "Sin asignar"
    cliente.get("/logout")
    entrar(cliente, "mario")
    cliente.post("/disponibilidad", data={"disponibilidad": "Disponible"})
    assert ticket()["asignado"] == "Mario"


def test_prioridad_por_reglas():
    prioridad, _ = mesa.sugerir_prioridad("Todo bien", "Solo una duda sobre el fondo de pantalla")
    assert prioridad == "Baja"


# --- Encuesta de satisfacción ---

def test_calificar_ticket_resuelto(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    cliente.get("/logout")
    entrar(cliente, "admin")
    cambiar_estado(cliente, "Resuelto")
    cliente.get("/logout")
    entrar(cliente, "ana")
    cliente.post("/ticket/1/calificar", data={"calificacion": "4", "opinion": "Rápido"})
    assert ticket()["calificacion"] == 4


def test_no_se_califica_ticket_abierto(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    cliente.post("/ticket/1/calificar", data={"calificacion": "5"})
    assert ticket()["calificacion"] == 0


# --- Base de conocimiento ---

def test_articulo_aparece_en_ticket_parecido(cliente):
    entrar(cliente, "mario")
    cliente.post("/conocimiento/nuevo", data={"titulo": "Outlook no sincroniza correo",
                                              "categoria": "Software",
                                              "solucion": "Reparar el perfil de Outlook"})
    crear_ticket(cliente, titulo="Outlook sin correos", descripcion="Outlook no sincroniza")
    assert "Reparar el perfil de Outlook" in cliente.get("/ticket/1").get_data(as_text=True)


def test_usuario_no_crea_articulos(cliente):
    entrar(cliente, "ana")
    respuesta = cliente.post("/conocimiento/nuevo", data={"titulo": "x", "categoria": "Otro", "solucion": "y"})
    assert respuesta.status_code == 403


def test_usuario_no_ve_base_de_conocimiento(cliente):
    entrar(cliente, "ana")
    assert cliente.get("/conocimiento").status_code == 403


def test_tecnico_edita_articulo(cliente):
    entrar(cliente, "mario")
    cliente.post("/conocimiento/nuevo", data={"titulo": "VPN no conecta", "categoria": "Red",
                                              "solucion": "Reiniciar el cliente"})
    cliente.post("/conocimiento/1/editar", data={"titulo": "VPN no conecta", "categoria": "Red",
                                                 "solucion": "Actualizar el cliente de VPN"})
    assert "Actualizar el cliente de VPN" in cliente.get("/conocimiento").get_data(as_text=True)


# --- Nombres ---

def test_nombres_en_minusculas_se_corrigen(cliente):
    with mesa.conectar() as con:
        con.execute("UPDATE usuarios SET nombre = 'mario' WHERE usuario = 'mario'")
        con.execute("INSERT INTO tickets (titulo, descripcion, usuario, categoria, prioridad, asignado, creado) "
                    "VALUES ('x', 'y', 'Ana', 'Otro', 'Baja', 'mario', '2026-12-23 10:00')")
    mesa.crear_tabla()
    assert ticket()["asignado"] == "Mario"
    entrar(cliente, "admin")
    cliente.post("/registro", data={"nombre": "sandra", "apellidos": "lópez ruiz", "correo": "s@x.com",
                                    "password": "clave123", "rol": "usuario", "departamento": "Ventas"})
    with mesa.conectar() as con:
        u = con.execute("SELECT nombre, apellidos FROM usuarios WHERE correo = 's@x.com'").fetchone()
    assert (u["nombre"], u["apellidos"]) == ("Sandra", "López Ruiz")


# --- Iconos de perfil ---

def test_usuario_cambia_su_icono(cliente):
    entrar(cliente, "ana")
    cliente.post("/icono", data={"icono": "🐢"})
    assert "🐢" in cliente.get("/mis_tickets").get_data(as_text=True)
    cliente.post("/icono", data={"icono": "no-valido"})
    with mesa.conectar() as con:
        assert con.execute("SELECT icono FROM usuarios WHERE usuario = 'ana'").fetchone()["icono"] == "🐢"

# --- Seguridad ---

def test_bloqueo_tras_5_intentos(cliente):
    for _ in range(5):
        cliente.post("/login", data={"usuario": "ana", "password": "mala"})
    respuesta = entrar(cliente, "ana")   # ahora con la contraseña correcta
    assert "bloqueada" in respuesta.get_data(as_text=True)
    assert cliente.get("/").status_code == 302   # sigue sin sesión


def test_post_sin_token_se_rechaza(cliente):
    mesa.app.config["CSRF"] = True
    assert cliente.post("/login", data={"usuario": "ana", "password": "clave123"}).status_code == 400
    pagina = cliente.get("/login").get_data(as_text=True)
    token = pagina.split('name="csrf_token" value="')[1].split('"')[0]
    respuesta = cliente.post("/login", data={"usuario": "ana", "password": "clave123", "csrf_token": token})
    assert respuesta.status_code == 302

# --- Adjuntos ---

def test_adjuntar_y_ver_captura(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    cliente.post("/ticket/1/adjuntar", data={"adjunto": (io.BytesIO(b"error 0x0001"), "error.txt")},
                 content_type="multipart/form-data")
    respuesta = cliente.get("/adjunto/1")
    assert respuesta.status_code == 200 and respuesta.data == b"error 0x0001"
    cliente.get("/logout")
    entrar(cliente, "beto")
    assert cliente.get("/adjunto/1").status_code == 403


def test_no_se_aceptan_ejecutables(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    cliente.post("/ticket/1/adjuntar", data={"adjunto": (io.BytesIO(b"MZ"), "virus.exe")},
                 content_type="multipart/form-data")
    with mesa.conectar() as con:
        assert con.execute("SELECT COUNT(*) FROM adjuntos").fetchone()[0] == 0

# --- Campanita de avisos ---

def avisos(nombre):
    with mesa.conectar() as con:
        return con.execute("SELECT * FROM notificaciones WHERE usuario = ? ORDER BY id", (nombre,)).fetchall()


def test_tecnico_recibe_aviso_al_asignarle_ticket(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    tecnico = ticket()["asignado"]
    assert len(avisos(tecnico)) == 1 and "MAT-001" in avisos(tecnico)[0]["texto"]


def test_usuario_recibe_aviso_y_lo_marca_leido(cliente):
    entrar(cliente, "ana")
    crear_ticket(cliente)
    tecnico = ticket()["asignado"]
    cliente.get("/logout")
    entrar(cliente, tecnico.lower())
    cambiar_estado(cliente, "En proceso")
    cliente.get("/logout")
    entrar(cliente, "ana")
    aviso = avisos("Ana")[0]
    assert aviso["leida"] == 0
    assert cliente.get(f"/aviso/{aviso['id']}").status_code == 302
    assert avisos("Ana")[0]["leida"] == 1
    cliente.get("/logout")
    entrar(cliente, "beto")
    assert cliente.get(f"/aviso/{aviso['id']}").status_code == 404



# --- API para el Monitor de Red ---

def api_ticket(cliente, token="clave-monitor", **datos):
    cuerpo = {"titulo": "Caído: Servidor web", "descripcion": "No responde por HTTP"}
    cuerpo.update(datos)
    return cliente.post("/api/tickets", json=cuerpo, headers={"Authorization": f"Bearer {token}"})


def test_api_sin_token_se_rechaza(cliente, monkeypatch):
    monkeypatch.setenv("MONITOR_TOKEN", "clave-monitor")
    r = api_ticket(cliente, token="otra")
    assert r.status_code == 401
    assert ticket() is None


def test_api_crea_ticket_y_no_duplica(cliente, monkeypatch):
    monkeypatch.setenv("MONITOR_TOKEN", "clave-monitor")
    mesa.app.config["CSRF"] = True   # la API no usa formularios, no debe pedir csrf
    r = api_ticket(cliente)
    assert r.status_code == 201 and r.get_json()["nuevo"]
    t = ticket(1)
    assert t["usuario"] == "Monitor de Red" and t["categoria"] == "Red" and t["prioridad"] == "Alta"
    assert t["asignado"] in ("Mario", "Lucia")
    r = api_ticket(cliente)
    assert r.status_code == 200 and r.get_json() == {"id": 1, "asignado": t["asignado"], "nuevo": False}
    