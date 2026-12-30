"""Diseñador de objetos 3D: la cola de pedidos (sql/postgresql/003_disenador.sql).

Alguien del equipo pide un objeto; un **trabajador** (GitHub Actions o una computadora
del equipo) lo recoge, busca o escribe su ficha, lo dibuja con Blender y devuelve el
resultado. La API nunca llama al trabajador para darle datos: es él quien pregunta, así
que no hay que abrir puertos. Solo se activa con AMATISTA_DISENADOR=1.

Equipo (admin):
- GET  /api/disenador/v1/estado ................. cuántos hay en cada estado y los que quedan hoy.
- POST /api/disenador/v1/pedidos ................ {encargo}.
- GET  /api/disenador/v1/pedidos ................ los últimos.
- GET  /api/disenador/v1/pedidos/{id} ........... uno.
- GET  /api/disenador/v1/pedidos/{id}/{tipo} .... imagen (PNG) o blend.
- POST /api/disenador/v1/pedidos/{id}/voto ...... {valor: 1 buena | 2 con fallos | 3 no parece, nota}.
                                                  Si la ficha es nueva, 1 la aprueba y 3 la rechaza.

Trabajadores (Authorization: Bearer <token>):
- POST /api/disenador/v1/nodo/tomar ............. el siguiente pedido, o null.
- GET  /api/disenador/v1/nodo/fichas/{id} ....... ficha guardada de un pedido anterior, o null.
- PUT  /api/disenador/v1/nodo/pedidos/{id}/{tipo}
- POST /api/disenador/v1/nodo/pedidos/{id} ...... resultado final.

Variables de entorno:
- AMATISTA_DISENADOR_NODOS ........ nombre:sha256_del_token,…
- AMATISTA_DISENADOR_POR_DIA ...... pedidos por cuenta en 24 horas: 20.
- AMATISTA_DISENADOR_GITHUB ....... dueño/repositorio@rama, para despertar a GitHub Actions con cada pedido.
- AMATISTA_DISENADOR_GITHUB_TOKEN . token que solo puede lanzar Actions en ese repositorio.
  Sin estas dos el pedido espera a que un trabajador pregunte.
"""
import hashlib
import json
import logging
import os
import re
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import (JSON, Boolean, Column, Date, DateTime, ForeignKey, Integer, LargeBinary, MetaData, String, Table,
                        func, select, update)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from api.comun import error_bd
from api.dependencias import requiere_rol
from api.limites import limitar
from database.conexion import motor
from database.modelos import Usuario
from seguridad import hash_token

log = logging.getLogger("amatista.disenador")
router = APIRouter(prefix="/api/disenador/v1", tags=["disenador"])

INTENTOS = 3  # veces que se vuelve a pedir una ficha con fallos antes de darla por perdida
ATASCADO = timedelta(minutes=45)  # sin resultado en este tiempo, el pedido vuelve a la cola
NOMBRE_NODO = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
FIRMAS = {"imagen": (b"\x89PNG\r\n\x1a\n",), "blend": (b"BLENDER", b"\x28\xb5\x2f\xfd")}  # .blend suelto o comprimido
TIPOS = {"imagen": "image/png", "blend": "application/octet-stream"}
TANDA = "pedidos"
Tipo = Literal["imagen", "blend"]

# --- Tablas: viven en su propio esquema, aparte de las de los alumnos ------------------

_JSON = JSON().with_variant(JSONB(), "postgresql")
_HORA = DateTime(timezone=True)
_meta = MetaData(schema="disenador")
FICHAS = Table("fichas", _meta, Column("tipo", String, primary_key=True), Column("id", String, primary_key=True), Column("nombre", String, nullable=False),
               Column("estado", String, nullable=False), Column("origen", String, nullable=False), Column("datos", _JSON, nullable=False),
               Column("huella", String, nullable=False), Column("actualizada", _HORA))
TANDAS = Table("tandas", _meta, Column("id", String, primary_key=True), Column("fecha", Date, nullable=False), Column("titulo", String, nullable=False),
               Column("escala", String, nullable=False), Column("a_ciegas", Boolean, nullable=False), Column("fuente", String, nullable=False))
VOTOS = Table("votos", _meta, Column("tanda", String, ForeignKey("disenador.tandas.id"), primary_key=True), Column("clave", String, primary_key=True),
              Column("valor", String, nullable=False), Column("objeto", String), Column("condicion", String), Column("nota", String),
              Column("votado", _HORA), Column("datos", _JSON, nullable=False))
PEDIDOS = Table("pedidos", _meta, Column("id", String, primary_key=True), Column("usuario_id", String, nullable=False), Column("encargo", String, nullable=False),
                Column("estado", String, nullable=False), Column("intentos", Integer, nullable=False), Column("creado", _HORA, nullable=False),
                Column("tomado", _HORA), Column("terminado", _HORA), Column("trabajador", String), Column("ficha_id", String), Column("origen", String),
                Column("resultado", _JSON, nullable=False), Column("motivo", String))
ARCHIVOS = Table("archivos", _meta, Column("pedido_id", String, ForeignKey("disenador.pedidos.id"), primary_key=True), Column("tipo", String, primary_key=True),
                 Column("contenido", LargeBinary, nullable=False))


def ahora() -> datetime:
    """Hora actual en UTC, con zona."""
    return datetime.now(timezone.utc)


@lru_cache(maxsize=4)
def _preparar(base):
    """El motor de la API; en SQLite (desarrollo y pruebas), sin esquemas y con las tablas creadas."""
    if base.dialect.name != "sqlite":
        return base
    base = base.execution_options(schema_translate_map={"disenador": None})
    _meta.create_all(base)
    return base


def db_disenador():
    """Dependencia: sesión sobre el esquema del diseñador. Un error de base sale con folio y sin detalles."""
    db = Session(_preparar(motor()))
    try:
        yield db
    except SQLAlchemyError as error:
        db.rollback()
        raise error_bd(error, "/api/disenador/v1")
    finally:
        db.close()


def huella(datos: dict) -> str:
    """La misma huella que motor_montaje/supabase_fichas.py: sha256 del JSON con las claves ordenadas."""
    return hashlib.sha256(json.dumps(datos, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def por_dia() -> int:
    """Pedidos por cuenta en 24 h (AMATISTA_DISENADOR_POR_DIA, mínimo 1)."""
    try:
        return max(1, int(os.getenv("AMATISTA_DISENADOR_POR_DIA", "20")))
    except ValueError:
        return 20


def _hoy(db: Session, usuario_id: str) -> int:
    """Pedidos de la cuenta en las últimas 24 h."""
    return db.scalar(select(func.count()).select_from(PEDIDOS).where(PEDIDOS.c.usuario_id == usuario_id, PEDIDOS.c.creado >= ahora() - timedelta(hours=24))) or 0


def _pedido(db: Session, pedido_id: str):
    """La fila del pedido, o 404."""
    fila = db.execute(select(PEDIDOS).where(PEDIDOS.c.id == pedido_id)).mappings().first()
    if fila is None:
        raise HTTPException(status_code=404, detail="No encontramos ese pedido.")
    return fila


def _publico(db: Session, filas) -> List[dict]:
    """Pedidos para la web, con su voto y los archivos que hay."""
    ids = [f["id"] for f in filas]
    votos = {v.clave: {"valor": int(v.valor), "nota": v.nota} for v in db.execute(select(VOTOS).where(VOTOS.c.tanda == TANDA, VOTOS.c.clave.in_(ids)))}
    archivos: Dict[str, list] = {}
    for a in db.execute(select(ARCHIVOS.c.pedido_id, ARCHIVOS.c.tipo).where(ARCHIVOS.c.pedido_id.in_(ids))):
        archivos.setdefault(a.pedido_id, []).append(a.tipo)
    campos = ("id", "encargo", "estado", "intentos", "creado", "terminado", "ficha_id", "origen", "resultado", "motivo")
    return [{**{c: f[c] for c in campos}, "voto": votos.get(f["id"]), "archivos": sorted(archivos.get(f["id"], []))} for f in filas]


# --- Despertar a GitHub Actions -------------------------------------------------------


def despertar() -> None:
    """Lanza el trabajador en GitHub Actions. Si falla, el pedido sigue en la cola: solo queda en el registro."""
    destino, token = os.getenv("AMATISTA_DISENADOR_GITHUB", "").strip(), os.getenv("AMATISTA_DISENADOR_GITHUB_TOKEN", "").strip()
    encaja = re.fullmatch(r"([\w.-]+/[\w.-]+)@([\w./-]+)", destino)
    if not encaja or not token:
        return
    peticion = urllib.request.Request(
        f"https://api.github.com/repos/{encaja[1]}/actions/workflows/nube.yml/dispatches", json.dumps({"ref": encaja[2]}).encode(),
        {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "Content-Type": "application/json", "User-Agent": "amatista-api"})
    try:
        urllib.request.urlopen(peticion, timeout=15).close()
    except OSError as error:
        log.warning("GitHub Actions no se despertó: %s", getattr(error, "code", error.__class__.__name__))


# --- Equipo ---------------------------------------------------------------------------


class Encargo(BaseModel):
    """Lo que se pide: «un trebuchet con cuatro ruedas»."""
    encargo: str = Field(min_length=3, max_length=160)


class Voto(BaseModel):
    """Voto de una persona sobre un pedido terminado."""
    valor: Literal[1, 2, 3]
    nota: Optional[str] = Field(default=None, max_length=600)


@router.get("/estado")
def estado(usuario: Usuario = Depends(requiere_rol("admin")), db: Session = Depends(db_disenador)):
    """GET /estado: la cola de un vistazo."""
    cuenta = dict(db.execute(select(PEDIDOS.c.estado, func.count()).group_by(PEDIDOS.c.estado)).all())
    return {"pedidos": {e: cuenta.get(e, 0) for e in ("pendiente", "en_curso", "listo", "fallido")}, "por_dia": por_dia(), "quedan_hoy": max(0, por_dia() - _hoy(db, usuario.id))}


@router.post("/pedidos", status_code=201, dependencies=[Depends(limitar(10, por="cuenta"))])
def pedir(datos: Encargo, tareas: BackgroundTasks, usuario: Usuario = Depends(requiere_rol("admin")), db: Session = Depends(db_disenador)):
    """POST /pedidos: apunta el encargo. Si el mismo ya está esperando, devuelve ese."""
    encargo = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", datos.encargo)).strip()
    if len(re.findall(r"[^\W\d_]", encargo)) < 3:
        raise HTTPException(status_code=422, detail="Escribe qué objeto quieres, por ejemplo «una silla de madera».")
    igual = db.execute(select(PEDIDOS).where(PEDIDOS.c.usuario_id == usuario.id, PEDIDOS.c.encargo == encargo, PEDIDOS.c.estado.in_(("pendiente", "en_curso")))).mappings().first()
    if igual is None:
        if _hoy(db, usuario.id) >= por_dia():
            raise HTTPException(status_code=429, detail=f"Ya hiciste tus {por_dia()} pedidos de hoy.")
        pedido_id = f"ped-{uuid.uuid4().hex[:20]}"
        db.execute(PEDIDOS.insert().values(id=pedido_id, usuario_id=usuario.id, encargo=encargo, estado="pendiente", intentos=0, creado=ahora(), resultado={}))
        db.commit()
        igual = _pedido(db, pedido_id)
        tareas.add_task(despertar)
    return _publico(db, [igual])[0]


@router.get("/pedidos")
def listar(limite: int = 30, _: Usuario = Depends(requiere_rol("admin")), db: Session = Depends(db_disenador)):
    """GET /pedidos: los últimos, del más nuevo al más viejo."""
    return {"pedidos": _publico(db, db.execute(select(PEDIDOS).order_by(PEDIDOS.c.creado.desc()).limit(max(1, min(limite, 100)))).mappings().all())}


@router.get("/pedidos/{pedido_id}")
def leer(pedido_id: str, _: Usuario = Depends(requiere_rol("admin")), db: Session = Depends(db_disenador)):
    """GET /pedidos/{id}."""
    return _publico(db, [_pedido(db, pedido_id)])[0]


@router.get("/pedidos/{pedido_id}/{tipo}")
def descargar(pedido_id: str, tipo: Tipo, _: Usuario = Depends(requiere_rol("admin")), db: Session = Depends(db_disenador)):
    """GET /pedidos/{id}/imagen o /blend."""
    contenido = db.scalar(select(ARCHIVOS.c.contenido).where(ARCHIVOS.c.pedido_id == pedido_id, ARCHIVOS.c.tipo == tipo))
    if contenido is None:
        raise HTTPException(status_code=404, detail="Ese pedido todavía no tiene ese archivo.")
    nombre = "imagen.png" if tipo == "imagen" else "objeto.blend"
    return Response(bytes(contenido), media_type=TIPOS[tipo], headers={"Content-Disposition": f'{"inline" if tipo == "imagen" else "attachment"}; filename="{nombre}"'})


@router.post("/pedidos/{pedido_id}/voto")
def votar(pedido_id: str, datos: Voto, _: Usuario = Depends(requiere_rol("admin")), db: Session = Depends(db_disenador)):
    """POST /pedidos/{id}/voto: guarda el voto (se puede cambiar) y decide sobre la ficha si era nueva."""
    pedido = _pedido(db, pedido_id)
    if pedido["estado"] != "listo":
        raise HTTPException(status_code=409, detail="Ese pedido todavía no está listo.")
    if db.scalar(select(TANDAS.c.id).where(TANDAS.c.id == TANDA)) is None:
        db.execute(TANDAS.insert().values(id=TANDA, fecha=ahora().date(), titulo="Pedidos hechos desde la API", escala="1 = buena, 2 = se reconoce con fallos, 3 = no parece el objeto",
                                          a_ciegas=False, fuente="api/disenador/v1"))
    valores = {"valor": str(datos.valor), "objeto": pedido["ficha_id"], "condicion": pedido["origen"], "nota": (datos.nota or "").strip() or None, "votado": ahora(), "datos": {"encargo": pedido["encargo"]}}
    esta = (VOTOS.c.tanda == TANDA) & (VOTOS.c.clave == pedido_id)
    if db.execute(update(VOTOS).where(esta).values(**valores)).rowcount == 0:
        db.execute(VOTOS.insert().values(tanda=TANDA, clave=pedido_id, **valores))
    ficha = None
    if pedido["origen"] in ("nueva", "guardada"):
        # Solo cuenta si la ficha sigue siendo la que se dibujó.
        esta = (FICHAS.c.tipo == "objeto") & (FICHAS.c.id == pedido["ficha_id"]) & (FICHAS.c.huella == (pedido["resultado"] or {}).get("huella"))
        ficha = {1: "aprobada", 2: "provisional", 3: "rechazada"}[datos.valor]
        if db.execute(update(FICHAS).where(esta).values(estado=ficha, actualizada=ahora())).rowcount == 0:
            ficha = None
    db.commit()
    return {**_publico(db, [_pedido(db, pedido_id)])[0], "ficha": ficha}


# --- Trabajadores ---------------------------------------------------------------------


def nodo_actual(request: Request) -> str:
    """Dependencia: nombre del trabajador por el SHA-256 de su token (401 si no está en AMATISTA_DISENADOR_NODOS)."""
    autorizacion = request.headers.get("authorization", "")
    token = autorizacion[7:].strip() if autorizacion.lower().startswith("bearer ") else ""
    for par in os.getenv("AMATISTA_DISENADOR_NODOS", "").split(","):
        nombre, _, esperada = par.strip().partition(":")
        if token and NOMBRE_NODO.match(nombre) and re.fullmatch(r"[0-9a-f]{64}", esperada) and hash_token(token) == esperada:
            return nombre
    raise HTTPException(status_code=401, detail="Trabajador no autorizado.")


def _mio(db: Session, pedido_id: str, nodo: str):
    """El pedido, si este trabajador lo tiene en curso; 409 si ya no es suyo."""
    pedido = _pedido(db, pedido_id)
    if pedido["estado"] != "en_curso" or pedido["trabajador"] != nodo:
        raise HTTPException(status_code=409, detail="Ese pedido ya no es de este trabajador.")
    return pedido


@router.post("/nodo/tomar")
def tomar(nodo: str = Depends(nodo_actual), db: Session = Depends(db_disenador)):
    """POST /nodo/tomar: entrega el pedido más antiguo. Antes rescata los que se quedaron a medias."""
    viejos = (PEDIDOS.c.estado == "en_curso") & (PEDIDOS.c.tomado < ahora() - ATASCADO)
    db.execute(update(PEDIDOS).where(viejos, PEDIDOS.c.intentos >= INTENTOS).values(estado="fallido", terminado=ahora(), motivo="El trabajador se cortó varias veces."))
    db.execute(update(PEDIDOS).where(viejos, PEDIDOS.c.intentos < INTENTOS).values(estado="pendiente", trabajador=None))
    # skip_locked: dos trabajadores a la vez nunca se llevan el mismo (SQLite lo ignora).
    fila = db.execute(select(PEDIDOS).where(PEDIDOS.c.estado == "pendiente").order_by(PEDIDOS.c.creado).limit(1).with_for_update(skip_locked=True)).mappings().first()
    if fila is not None:
        db.execute(update(PEDIDOS).where(PEDIDOS.c.id == fila["id"]).values(estado="en_curso", tomado=ahora(), trabajador=nodo, intentos=PEDIDOS.c.intentos + 1))
    db.commit()
    return {"pedido": {"id": fila["id"], "encargo": fila["encargo"], "intento": fila["intentos"] + 1} if fila else None}


@router.get("/nodo/fichas/{ficha_id}")
def ficha_guardada(ficha_id: str, _: str = Depends(nodo_actual), db: Session = Depends(db_disenador)):
    """GET /nodo/fichas/{id}: la ficha de un objeto ya pedido, si nadie la rechazó."""
    fila = db.execute(select(FICHAS).where(FICHAS.c.tipo == "objeto", FICHAS.c.id == ficha_id, FICHAS.c.estado != "rechazada")).mappings().first()
    return {"ficha": {"datos": fila["datos"], "estado": fila["estado"]} if fila else None}


@router.put("/nodo/pedidos/{pedido_id}/{tipo}")
def subir(pedido_id: str, tipo: Tipo, contenido: bytes = Body(media_type="application/octet-stream"), nodo: str = Depends(nodo_actual), db: Session = Depends(db_disenador)):
    """PUT /nodo/pedidos/{id}/imagen o /blend: guarda el archivo (el tamaño lo limita AMATISTA_MAX_CUERPO)."""
    _mio(db, pedido_id, nodo)
    if not contenido.startswith(FIRMAS[tipo]):
        raise HTTPException(status_code=422, detail="El archivo no es del tipo que dice.")
    if db.execute(update(ARCHIVOS).where(ARCHIVOS.c.pedido_id == pedido_id, ARCHIVOS.c.tipo == tipo).values(contenido=contenido)).rowcount == 0:
        db.execute(ARCHIVOS.insert().values(pedido_id=pedido_id, tipo=tipo, contenido=contenido))
    db.commit()
    return {"bytes": len(contenido)}


class Resultado(BaseModel):
    """Lo que devuelve el trabajador al acabar."""
    estado: Literal["listo", "fallido"]
    ficha_id: Optional[str] = Field(default=None, max_length=200, pattern=r"^\w+$")
    origen: Optional[Literal["biblioteca", "nueva", "guardada"]] = None
    ficha: Optional[dict] = None  # solo si es nueva
    resultado: dict = Field(default_factory=dict)  # piezas, segundos, tokens…
    motivo: Optional[str] = Field(default=None, max_length=1000)
    reintentar: bool = False


@router.post("/nodo/pedidos/{pedido_id}")
def terminar(pedido_id: str, datos: Resultado, nodo: str = Depends(nodo_actual), db: Session = Depends(db_disenador)):
    """POST /nodo/pedidos/{id}: cierra el pedido, o lo devuelve a la cola si falló y le quedan intentos."""
    pedido = _mio(db, pedido_id, nodo)
    resultado = dict(datos.resultado)
    if datos.estado == "fallido":
        otra = datos.reintentar and pedido["intentos"] < INTENTOS
        valores = {"estado": "pendiente" if otra else "fallido", "motivo": datos.motivo, "terminado": None if otra else ahora(), "resultado": resultado}
    else:
        if not datos.ficha_id or not datos.origen or (datos.origen == "nueva") != (datos.ficha is not None):
            raise HTTPException(status_code=422, detail="Falta la ficha del pedido.")
        if db.scalar(select(ARCHIVOS.c.tipo).where(ARCHIVOS.c.pedido_id == pedido_id, ARCHIVOS.c.tipo == "imagen")) is None:
            raise HTTPException(status_code=422, detail="Falta la imagen del pedido.")
        esta = (FICHAS.c.tipo == "objeto") & (FICHAS.c.id == datos.ficha_id)
        if datos.origen == "nueva":
            resultado["huella"] = huella(datos.ficha)
            valores = {"nombre": str(datos.ficha.get("nombre") or datos.ficha_id)[:200], "estado": "provisional", "origen": "gemini, por un pedido", "datos": datos.ficha, "huella": resultado["huella"], "actualizada": ahora()}
            anterior = db.scalar(select(FICHAS.c.estado).where(esta))
            if anterior is None:
                db.execute(FICHAS.insert().values(tipo="objeto", id=datos.ficha_id, **valores))
            elif anterior != "aprobada":  # lo que una persona aprobó no se pisa
                db.execute(update(FICHAS).where(esta).values(**valores))
        elif datos.origen == "guardada":
            resultado["huella"] = db.scalar(select(FICHAS.c.huella).where(esta))
        valores = {"estado": "listo", "terminado": ahora(), "ficha_id": datos.ficha_id, "origen": datos.origen, "resultado": resultado, "motivo": None}
    db.execute(update(PEDIDOS).where(PEDIDOS.c.id == pedido_id).values(**valores))
    db.commit()
    return {"estado": valores["estado"]}
