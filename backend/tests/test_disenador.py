"""Cola del diseñador 3D (api/datos/disenador.py): permisos, reparto, reintentos, archivos y votos."""
import hashlib
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from api.datos import disenador as d
from database import conexion

RUTA = "/api/disenador/v1"
TOKEN = "token-del-trabajador-para-pruebas-0123456789"
NODO = {"Authorization": f"Bearer {TOKEN}"}
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50
FICHA = {"nombre": "trebuchet", "partes": [{"nombre": "base", "forma": "caja", "ancho": 1.0}]}


@pytest.fixture(autouse=True)
def activa(monkeypatch):
    """Fixture: publica las rutas del diseñador con un trabajador de prueba y las retira al final."""
    from main import app
    antes = list(app.router.routes)
    puestas = any(getattr(r, "path", "").startswith(RUTA) for r in app.routes)
    if not puestas:
        app.include_router(d.router)
        app.openapi_schema = None
    monkeypatch.setenv("AMATISTA_DISENADOR_NODOS", "github:" + hashlib.sha256(TOKEN.encode()).hexdigest() + ",casa:" + "0" * 64)
    for v in ("AMATISTA_DISENADOR_POR_DIA", "AMATISTA_DISENADOR_GITHUB", "AMATISTA_DISENADOR_GITHUB_TOKEN"):
        monkeypatch.delenv(v, raising=False)
    d._preparar.cache_clear()
    yield
    if not puestas:
        app.router.routes = antes
        app.openapi_schema = None


@pytest.fixture()
def admin(crear_cuenta):
    """Fixture: cabeceras de un administrador."""
    return crear_cuenta(rol="admin")[1]


def pedir(cliente, admin, encargo="un trebuchet"):
    """Crea un pedido y devuelve su id."""
    r = cliente.post(f"{RUTA}/pedidos", headers=admin, json={"encargo": encargo})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def tomar(cliente):
    """El pedido que recibe el trabajador."""
    return cliente.post(f"{RUTA}/nodo/tomar", headers=NODO).json()["pedido"]


def entregar(cliente, pedido_id, **cambios):
    """Sube la imagen y cierra el pedido con una ficha nueva."""
    assert cliente.put(f"{RUTA}/nodo/pedidos/{pedido_id}/imagen", headers=NODO, content=PNG).status_code == 200
    return cliente.post(f"{RUTA}/nodo/pedidos/{pedido_id}", headers=NODO,
                        json={"estado": "listo", "ficha_id": "trebuchet", "origen": "nueva", "ficha": FICHA, "resultado": {"piezas": 1}, **cambios})


def estado_ficha(ficha_id="trebuchet"):
    """Estado de la ficha guardada."""
    with Session(d._preparar(conexion.motor())) as db:
        return db.scalar(select(d.FICHAS.c.estado).where(d.FICHAS.c.id == ficha_id))


def test_solo_el_equipo_pide_y_solo_los_trabajadores_toman(cliente, crear_cuenta, admin):
    """Un alumno o profesor no entra, un administrador no es trabajador y un trabajador no es administrador."""
    for rol in ("alumno", "profesor"):
        cabeceras = crear_cuenta(rol=rol)[1]
        assert cliente.post(f"{RUTA}/pedidos", headers=cabeceras, json={"encargo": "una silla"}).status_code == 403
        assert cliente.get(f"{RUTA}/pedidos", headers=cabeceras).status_code == 403
    assert cliente.get(f"{RUTA}/pedidos").status_code == 401
    for cabeceras in ({}, admin, {"Authorization": "Bearer "}, {"Authorization": "Bearer otro"}):
        assert cliente.post(f"{RUTA}/nodo/tomar", headers=cabeceras).status_code == 401
    assert cliente.get(f"{RUTA}/pedidos", headers=NODO).status_code == 401


def test_circuito_completo_y_aprobar_con_el_voto(cliente, admin):
    """Pedir, tomar, entregar, ver y votar; un voto «buena» aprueba la ficha nueva."""
    pedido_id = pedir(cliente, admin, "  un   trebuchet ")
    assert tomar(cliente) == {"id": pedido_id, "encargo": "un trebuchet", "intento": 1}
    assert tomar(cliente) is None  # nadie más se lleva el mismo
    assert cliente.post(f"{RUTA}/pedidos/{pedido_id}/voto", headers=admin, json={"valor": 1}).status_code == 409
    assert entregar(cliente, pedido_id).json() == {"estado": "listo"}
    leido = cliente.get(f"{RUTA}/pedidos/{pedido_id}", headers=admin).json()
    assert leido["estado"] == "listo" and leido["archivos"] == ["imagen"] and leido["voto"] is None
    imagen = cliente.get(f"{RUTA}/pedidos/{pedido_id}/imagen", headers=admin)
    assert imagen.content == PNG and imagen.headers["content-type"] == "image/png" and imagen.headers["cache-control"] == "no-store"
    assert cliente.get(f"{RUTA}/pedidos/{pedido_id}/blend", headers=admin).status_code == 404
    assert cliente.get(f"{RUTA}/pedidos/{pedido_id}/imagen").status_code == 401
    assert estado_ficha() == "provisional"
    assert cliente.get(f"{RUTA}/nodo/fichas/trebuchet", headers=NODO).json()["ficha"] == {"datos": FICHA, "estado": "provisional"}
    for valor, queda in ((3, "rechazada"), (2, "provisional"), (1, "aprobada")):  # el voto se puede cambiar
        r = cliente.post(f"{RUTA}/pedidos/{pedido_id}/voto", headers=admin, json={"valor": valor, "nota": "x"}).json()
        assert r["voto"] == {"valor": valor, "nota": "x"} and r["ficha"] == queda == estado_ficha()
    assert cliente.get(f"{RUTA}/estado", headers=admin).json()["pedidos"]["listo"] == 1


def test_una_ficha_rechazada_no_se_reutiliza_y_una_aprobada_no_se_pisa(cliente, admin):
    """La rechazada se vuelve a escribir; la aprobada se queda aunque llegue otra."""
    a = pedir(cliente, admin); tomar(cliente); entregar(cliente, a)
    cliente.post(f"{RUTA}/pedidos/{a}/voto", headers=admin, json={"valor": 3})
    assert cliente.get(f"{RUTA}/nodo/fichas/trebuchet", headers=NODO).json()["ficha"] is None
    b = pedir(cliente, admin); tomar(cliente); entregar(cliente, b, ficha={**FICHA, "idea": "otra"})
    # Votar el dibujo viejo no decide sobre la ficha nueva.
    assert cliente.post(f"{RUTA}/pedidos/{a}/voto", headers=admin, json={"valor": 1}).json()["ficha"] is None
    cliente.post(f"{RUTA}/pedidos/{b}/voto", headers=admin, json={"valor": 1})
    c = pedir(cliente, admin); tomar(cliente); entregar(cliente, c, ficha={**FICHA, "idea": "tercera"})
    assert estado_ficha() == "aprobada"
    assert cliente.get(f"{RUTA}/nodo/fichas/trebuchet", headers=NODO).json()["ficha"]["datos"]["idea"] == "otra"


def test_reintenta_tres_veces_y_luego_falla(cliente, admin):
    """Una ficha con fallos vuelve a la cola; a la tercera el pedido queda fallido con su motivo."""
    pedido_id = pedir(cliente, admin, "un coliseo")
    for intento, queda in ((1, "pendiente"), (2, "pendiente"), (3, "fallido")):
        assert tomar(cliente)["intento"] == intento
        r = cliente.post(f"{RUTA}/nodo/pedidos/{pedido_id}", headers=NODO, json={"estado": "fallido", "motivo": "ficha con fallos", "reintentar": True})
        assert r.json() == {"estado": queda}
    assert tomar(cliente) is None
    assert cliente.get(f"{RUTA}/pedidos/{pedido_id}", headers=admin).json()["motivo"] == "ficha con fallos"
    otro = pedir(cliente, admin, "un encargo imposible"); tomar(cliente)
    assert cliente.post(f"{RUTA}/nodo/pedidos/{otro}", headers=NODO, json={"estado": "fallido", "motivo": "no"}).json() == {"estado": "fallido"}


def test_un_pedido_a_medias_vuelve_a_la_cola(cliente, admin):
    """Si el trabajador se corta, el pedido se rescata; el resultado tardío ya no se acepta de otro."""
    pedido_id = pedir(cliente, admin); tomar(cliente)
    with Session(d._preparar(conexion.motor())) as db:
        db.execute(update(d.PEDIDOS).values(tomado=d.ahora() - d.ATASCADO - timedelta(minutes=1)))
        db.commit()
    assert tomar(cliente) == {"id": pedido_id, "encargo": "un trebuchet", "intento": 2}
    entregar(cliente, pedido_id)
    assert entregar_otra_vez(cliente, pedido_id) == 409


def entregar_otra_vez(cliente, pedido_id):
    """Estado HTTP al cerrar un pedido que ya está cerrado."""
    return cliente.post(f"{RUTA}/nodo/pedidos/{pedido_id}", headers=NODO, json={"estado": "fallido"}).status_code


def test_archivos_y_resultados_que_no_valen(cliente, admin):
    """Se rechaza lo que no es una imagen, un tipo desconocido, un resultado sin imagen y una ficha que falta."""
    pedido_id = pedir(cliente, admin); tomar(cliente)
    subir = lambda tipo, contenido: cliente.put(f"{RUTA}/nodo/pedidos/{pedido_id}/{tipo}", headers=NODO, content=contenido).status_code
    assert subir("imagen", b"<svg onload=alert(1)>") == 422 and subir("guion", PNG) == 422
    cuerpo = {"estado": "listo", "ficha_id": "trebuchet", "origen": "nueva", "ficha": FICHA}
    cerrar = lambda c: cliente.post(f"{RUTA}/nodo/pedidos/{pedido_id}", headers=NODO, json=c).status_code
    assert cerrar(cuerpo) == 422  # sin imagen
    assert subir("imagen", PNG) == 200 and subir("blend", b"\x28\xb5\x2f\xfdresto") == 200
    assert cerrar({**cuerpo, "ficha": None}) == 422 and cerrar({**cuerpo, "ficha_id": "../x"}) == 422
    assert cerrar(cuerpo) == 200


def test_limites_del_encargo(cliente, admin, monkeypatch):
    """Encargos vacíos o enormes fuera, el repetido devuelve el mismo pedido y hay un tope diario."""
    mal = lambda e: cliente.post(f"{RUTA}/pedidos", headers=admin, json={"encargo": e}).status_code
    assert mal("") == 422 and mal("...  !!") == 422 and mal("a" * 161) == 422
    monkeypatch.setenv("AMATISTA_DISENADOR_POR_DIA", "2")
    assert pedir(cliente, admin, "una silla") == pedir(cliente, admin, "una silla")
    pedir(cliente, admin, "una mesa")
    assert mal("una lámpara") == 429


def test_despierta_a_github_sin_mandar_el_encargo(cliente, admin, monkeypatch):
    """Con token configurado se lanza el flujo; si GitHub falla, el pedido queda igualmente en la cola."""
    vistas = []

    def falsa(peticion, timeout):
        """Guarda la petición y simula que GitHub no responde."""
        vistas.append(peticion)
        raise OSError("sin red")

    monkeypatch.setattr(d.urllib.request, "urlopen", falsa)
    pedir(cliente, admin, "una silla")
    assert not vistas
    monkeypatch.setenv("AMATISTA_DISENADOR_GITHUB", "duena/repo@main")
    monkeypatch.setenv("AMATISTA_DISENADOR_GITHUB_TOKEN", "secreto")
    pedir(cliente, admin, "una mesa")
    assert vistas[0].full_url == "https://api.github.com/repos/duena/repo/actions/workflows/nube.yml/dispatches"
    assert vistas[0].data == b'{"ref": "main"}'
    assert tomar(cliente)["encargo"] == "una silla"


def test_apagado_por_defecto(monkeypatch):
    """Sin AMATISTA_DISENADOR=1 las rutas no se publican."""
    from api import registro
    datos = next(a for a in registro.APIS if a.nombre == "datos")
    monkeypatch.delenv("AMATISTA_DISENADOR", raising=False)
    assert d.router not in datos.routers()
    monkeypatch.setenv("AMATISTA_DISENADOR", "1")
    assert d.router in datos.routers()
