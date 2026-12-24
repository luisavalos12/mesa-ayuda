# Mesa de Ayuda TI

[![Pruebas](https://github.com/luisavalos12/mesa-ayuda/actions/workflows/pruebas.yml/badge.svg)](https://github.com/luisavalos12/mesa-ayuda/actions/workflows/pruebas.yml)

Sistema web de gestión de tickets para soporte técnico (Helpdesk N1), hecho con **Python, Flask y SQLite**.

Proyecto personal desarrollado durante el bootcamp de Helpdesk IT y Redes de Generation México (2026) para practicar el ciclo de vida de un incidente: registro, priorización, asignación, seguimiento, SLA y cierre.

**Demo en línea:** https://luisavalos.pythonanywhere.com

![Lista de tickets](docs/lista.png)

## Funcionalidades

### Roles
| Rol | Qué puede hacer |
|---|---|
| **Admin (maestro)** | Todo lo del técnico, más **reasignar tickets**, la vista de **Desempeño por técnico**, registrar, editar y eliminar usuarios, y levantar tickets a nombre de otro usuario. No recibe tickets |
| **Técnico** | Recibe tickets automáticamente; ver, filtrar, editar, **escalar**, cerrar y eliminar tickets; cambiar su estatus (Disponible, No disponible o Ausente); exportar a CSV; levantar tickets solo a su nombre |
| **Usuario de departamento** | Pantalla sencilla con "Nuevo ticket" y "Mis tickets" (paginado de 5 en 5); solo ve sus propios tickets y califica la atención al cerrarse |

Cada rol tiene su propio menú: el técnico y el admin entran directo a la tabla de tickets, y las opciones extra están en el desplegable "Más opciones".

### Tickets
- Alta de tickets con título, descripción, categoría y prioridad (requiere iniciar sesión)
- El ticket queda a nombre del usuario en sesión; solo el admin puede registrarlo a nombre de otra persona
- Folio automático (MAT-001, MAT-002…)
- Estados: Abierto → En proceso → Resuelto → Cerrado
- Categorías: Hardware, Software, Red, Cuentas y accesos, Otro
- **Asignación automática:** cada ticket nuevo se asigna al técnico **Disponible** con menos tickets pendientes; si nadie está disponible, queda "Sin asignar"
- Cada técnico cambia su estatus desde el menú (Disponible, No disponible o Ausente) y solo los disponibles reciben tickets
- **Reasignación automática:** si un técnico se pone Ausente, sus tickets pendientes pasan a otro técnico disponible; y cuando alguien vuelve a estar Disponible, toma los tickets que estaban "Sin asignar". Todo queda en la bitácora
- Solo el admin puede reasignar; al elegir técnico ve el estatus de cada uno
- Aviso por correo al técnico cuando se le asigna un ticket
- **Aviso por correo al usuario** cuando su ticket cambia de estado o cuando alguien más le agrega un comentario
- **Campanita de avisos** en el menú: muestra cuántos avisos sin leer tienes (ticket asignado, cambio de estado, comentario nuevo); al abrir uno te lleva al ticket y se marca como leído
- **Escalamiento** desde el propio ticket a Nivel 2 o a otro departamento, con motivo obligatorio que queda en la bitácora
- Cada ticket muestra su área y nivel de soporte (Nivel 1 por defecto)
- Edición y eliminación de tickets
- **Adjuntos:** capturas o archivos (imagen, PDF, txt o log, máximo 5 MB) al crear el ticket o después; las imágenes se ven en miniatura y solo los ve quien tiene acceso al ticket
- Bitácora de comentarios firmada con el usuario en sesión
- Registro automático de cada cambio de estado o asignación

### Tablero y seguimiento
- **Tarjetas clicables** con totales por estado y por prioridad: al dar clic filtran la tabla
- Clic en cualquier fila de la tabla para abrir el detalle del ticket
- Filtros por estado, prioridad y categoría, y búsqueda por título
- Orden por fecha o por prioridad
- **SLA por prioridad:** Alta 8 h, Media 24 h, Baja 72 h
- Marca y alerta de tickets vencidos
- Exportación de tickets a CSV

### Encuesta de satisfacción
- Cuando un ticket queda Resuelto o Cerrado, el usuario que lo levantó lo califica de **1 a 5 estrellas** con un comentario opcional
- Solo se califica una vez y la calificación queda en la bitácora
- El admin ve el **promedio de satisfacción por técnico** en Desempeño

### Base de conocimiento (técnicos y admin)
- Solo la ven y la editan técnicos y admin; el admin también puede eliminar artículos
- Artículos con título, categoría y pasos de solución; búsqueda por texto y categoría
- El técnico guarda la solución de un ticket resuelto como artículo con un clic
- Cada ticket muestra los **artículos parecidos** (por palabras clave y categoría)
- Botón **"Sugerir solución con Gemini"**: la IA propone pasos usando los artículos parecidos y los deja en la bitácora

### Desempeño por técnico (admin)
- Tarjetas y **gráficas con Chart.js:** tickets por estado (dona), por prioridad (barras), por categoría (barras horizontales) y pendientes contra resueltos por técnico
- Buscador de técnico por nombre o apellido, con sugerencias mientras escribes y sin importar mayúsculas ni acentos
- Columna de **satisfacción promedio** de cada técnico
- **Exportación a CSV** del desempeño general o de un solo técnico

### Sugerencia de prioridad con IA (Gemini)
- Al crear un ticket, la app manda el título y la descripción a la **API de Gemini**, que sugiere Alta, Media o Baja y explica el motivo
- La sugerencia se guarda en el ticket, así que solo se consulta una vez
- **Respaldo con reglas:** si no hay llave o la API no responde, analiza palabras clave ("urgente", "sin internet", "bloqueado", "lento", "error"…)
- El técnico puede aplicar la sugerencia con un clic

### Usuarios y seguridad
- Inicio y cierre de sesión; todas las páginas, incluido el alta de tickets, requieren sesión y están protegidas por rol
- Contraseñas guardadas como hash (Werkzeug), nunca en texto plano
- Registro con nombre, apellidos, correo, rol y departamento
- Usuario de acceso generado automáticamente (ej. `luis.ga`) sin duplicados
- **Icono de perfil:** cada usuario elige el suyo desde el menú entre 12 opciones; se ve en el menú, en Usuarios y en la bitácora
- **Bloqueo de cuenta** por 15 minutos después de 5 intentos fallidos de inicio de sesión
- **Protección CSRF:** cada formulario lleva un token secreto de la sesión y el servidor rechaza los envíos sin él
- Validación de formularios y protección contra redirecciones externas
- Recuperación de contraseña por correo con enlace temporal

## Capturas

| Inicio de sesión | Nuevo ticket |
|---|---|
| ![Login](docs/login.png) | ![Nuevo ticket](docs/nuevo.png) |

| Detalle con sugerencia IA | Mis tickets (usuario) |
|---|---|
| ![Detalle](docs/detalle.png) | ![Mis tickets](docs/mis_tickets.png) |

| Gestión de usuarios (admin) |
|---|
| ![Usuarios](docs/usuarios.png) |

## Tecnologías

- Python 3
- Flask (rutas, sesiones y roles)
- Werkzeug (hash de contraseñas)
- SQLite (base de datos)
- HTML, Jinja2 y Bootstrap 5 (interfaz)
- Chart.js (gráficas del tablero)
- API de Gemini (sugerencia de prioridad y de solución con IA)
- pytest y GitHub Actions (pruebas automáticas)
- PyInstaller (ejecutable para Windows)
- Ubuntu Server, Gunicorn, Nginx, systemd y Cloudflare Tunnel (despliegue)
- Git y GitHub (control de versiones)

## Cómo ejecutarlo

### Opción 1: ejecutable para Windows

Descarga `dist/MesaAyudaTI.exe`, ábrelo y entra a la dirección local que muestra la consola (puerto 5000).

### Opción 2: desde el código

```bash
git clone https://github.com/luisavalos12/mesa-ayuda.git
cd mesa-ayuda
python -m venv venv
venv\Scripts\activate        # En Windows
# source venv/bin/activate   # En Linux o Mac
pip install -r requirements.txt
```

Crea la primera cuenta (la contraseña no se ve al escribir):

```bash
python crear_usuario.py
```

Conviértela en admin (maestro):

```bash
python hacer_maestro.py
```

Inicia la aplicación:

```bash
python app.py
```

Abre en el navegador la dirección local que muestra la terminal (puerto 5000). Desde el admin puedes registrar técnicos y usuarios de departamento. La base de datos `tickets.db` se crea sola la primera vez.

> Para producción, define la variable de entorno `SECRET_KEY` con un valor propio. Para la sugerencia con IA, define `GEMINI_API_KEY` con una llave de Google AI Studio (opcional; sin ella se usan las reglas). La llave nunca va en el código.

### Pruebas automáticas

```bash
pip install pytest
python -m pytest
```

Son 23 pruebas (sesión y permisos, asignación, disponibilidad, encuesta, base de conocimiento, nombres, iconos, seguridad, adjuntos y avisos) que usan una base de datos temporal. GitHub Actions las corre solo en cada push.

### Opción 3: servidor Linux propio (producción)

También lo despliego en un servidor **Ubuntu Server 26.04 LTS** que administro yo mismo (máquina virtual en VirtualBox), publicado en internet con **Cloudflare Tunnel**.

```
Internet → Cloudflare Tunnel → Nginx (puerto 80) → Gunicorn (127.0.0.1:8000) → Flask + SQLite
```

**Qué configuré:**

- Acceso remoto por **SSH con llave ed25519**
- Disco ampliado con **LVM** (`lvextend`)
- Sistema actualizado con `apt` y zona horaria `America/Mexico_City`
- **Gunicorn** como servicio de **systemd** (`mesa-ayuda.service`), con arranque automático, reinicio si falla y `SECRET_KEY` propia en una variable de entorno
- **Nginx** como proxy inverso en el puerto 80
- **cloudflared** como servicio (`tunel-mesa.service`) para publicar la app sin abrir puertos en el router
- **Respaldo automático** de `tickets.db` con `cron` todos los días a las 9 p. m. y al encender el servidor; guarda los últimos 14 días

**Comandos útiles:**

```bash
systemctl status mesa-ayuda     # Estado de la app
systemctl status tunel-mesa     # Estado del túnel
journalctl -u mesa-ayuda -f     # Ver registros en vivo
sudo nginx -t                   # Revisar la configuración de Nginx
ls -lh ~/respaldos              # Ver respaldos de la base de datos
```

**Actualizar la app en el servidor:**

```bash
cd ~/mesa-ayuda
git pull
sudo systemctl restart mesa-ayuda
```

> El túnel rápido de Cloudflare genera una dirección `trycloudflare.com` nueva cada vez que arranca, así que es para demostraciones. Para una dirección fija se necesita un túnel con nombre y un dominio propio.

### Opción 4: PythonAnywhere

La demo en línea corre en PythonAnywhere (plan gratuito) con configuración WSGI manual. Para actualizarla: `git pull` en una consola Bash y **Reload** en la pestaña Web.

## Estructura

```
mesa-ayuda/
├── app.py                  # Rutas, roles, SLA, IA (Gemini), gráficas y lógica
├── crear_usuario.py        # Alta de la primera cuenta desde la terminal
├── hacer_maestro.py        # Convierte una cuenta en admin (maestro)
├── MesaAyudaTI.spec        # Configuración de PyInstaller
├── requirements.txt        # Dependencias
├── LICENSE                 # Derechos de autor
├── tests/test_app.py       # Pruebas automáticas (pytest)
├── .github/workflows/      # GitHub Actions corre las pruebas en cada push
├── dist/MesaAyudaTI.exe    # Ejecutable para Windows
├── templates/
│   ├── _menu.html          # Menú superior según el rol, con campanita de avisos
│   ├── login.html          # Inicio de sesión
│   ├── index.html          # Tarjetas, filtros y tabla de tickets
│   ├── desempeno.html      # Desempeño por técnico, gráficas y CSV (admin)
│   ├── nuevo.html          # Alta de tickets
│   ├── detalle.html        # Detalle, estado, escalar, IA, encuesta, artículos y bitácora
│   ├── conocimiento.html   # Base de conocimiento
│   ├── editar.html         # Edición de tickets
│   ├── mis_tickets.html    # Vista del usuario de departamento (paginada)
│   ├── olvide.html         # Solicitar recuperación de contraseña
│   ├── restablecer.html    # Nueva contraseña desde el enlace del correo
│   ├── registro.html       # Alta de usuarios (admin)
│   ├── usuarios.html       # Lista de usuarios con estatus de técnicos (admin)
│   └── editar_usuario.html # Edición de usuarios (admin)
├── adjuntos/               # Archivos de los tickets (no se sube a GitHub)
└── docs/                   # Capturas
```

## Próximas mejoras

- [x] Inicio de sesión y roles
- [x] Tablero con totales por estado y prioridad
- [x] Control de SLA y tickets vencidos
- [x] Filtros y búsqueda
- [x] Sugerencia de prioridad
- [x] Exportar a CSV
- [x] Gráficas por estado, prioridad y categoría
- [x] Despliegue en servidor Linux propio
- [x] Notificaciones por correo
- [x] Recuperación de contraseña por correo
- [x] Gráficas de desempeño por técnico
- [x] Menú por rol y escalamiento de tickets
- [x] Exportar desempeño por técnico a CSV
- [x] Asignación automática según disponibilidad del técnico
- [x] Sugerencia de prioridad con IA (Gemini)
- [x] Reasignación automática por disponibilidad
- [x] Encuesta de satisfacción
- [x] Base de conocimiento con sugerencia de solución (Gemini)
- [x] Pruebas automáticas con GitHub Actions
- [x] Iconos de perfil
- [x] Bloqueo por intentos fallidos y protección CSRF
- [x] Adjuntos en tickets
- [x] Campanita de avisos

## Autor y licencia

**Luis Jorge García Avalos** · Soporte TI y Redes  
LinkedIn: https://www.linkedin.com/in/luis-avalos1204

© 2026 Luis Jorge García Avalos. Todos los derechos reservados. Puedes consultar el código y probar la demo, pero no copiarlo, modificarlo ni usarlo sin permiso del autor; consulta el archivo [LICENSE](LICENSE).
