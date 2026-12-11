"""PostgreSQL (Supabase): esquema propio con search_path, sin abrir conexiones reales."""
import pytest

from database import conexion


class CursorFalso:
    def __init__(self, registro):
        self.registro = registro

    def execute(self, sql):
        self.registro.append(sql)

    def close(self):
        self.registro.append("close")


class ConexionFalsa:
    def __init__(self):
        self.registro = []

    def cursor(self):
        return CursorFalso(self.registro)

    def commit(self):
        self.registro.append("commit")


@pytest.mark.parametrize("valor, esperado", [("", None), ("amatista", "amatista"), ("Amatista", "amatista"), (" app_1 ", "app_1")])
def test_esquema_postgresql_valido(monkeypatch, valor, esperado):
    monkeypatch.setenv("DB_ESQUEMA", valor)
    assert conexion.esquema_postgresql() == esperado


@pytest.mark.parametrize("valor", ["1amatista", "amatista;drop", 'ama"tista', "a b", "a" * 64])
def test_esquema_postgresql_rechaza_nombres_peligrosos(monkeypatch, valor):
    monkeypatch.setenv("DB_ESQUEMA", valor)
    with pytest.raises(RuntimeError, match="DB_ESQUEMA"):
        conexion.esquema_postgresql()


def test_search_path_se_fija_y_confirma_en_cada_conexion(monkeypatch):
    escuchas = []
    monkeypatch.setattr(conexion.event, "listen", lambda motor, nombre, fn, **kw: escuchas.append((nombre, fn, kw)))
    conexion.fijar_search_path(object(), "amatista")
    nombre, funcion, opciones = escuchas[0]
    assert nombre == "connect" and opciones == {"insert": True}

    falsa = ConexionFalsa()
    funcion(falsa, None)
    # El COMMIT va después del SET: si no, el ROLLBACK de SQLAlchemy lo desharía.
    assert falsa.registro == ['SET search_path TO "amatista"', "close", "commit"]


def test_motor_postgresql_usa_el_esquema(monkeypatch):
    monkeypatch.setenv("DB_ESQUEMA", "amatista")
    fijados = []
    monkeypatch.setattr(conexion, "fijar_search_path", lambda motor, esquema: fijados.append(esquema))
    motor = conexion.crear_motor_url("postgresql+psycopg://u:p@localhost:5432/postgres")
    assert motor.dialect.name == "postgresql"
    assert motor.pool._pre_ping is True
    assert fijados == ["amatista"]


def test_motor_postgresql_sin_esquema_no_lo_fija(monkeypatch):
    monkeypatch.delenv("DB_ESQUEMA", raising=False)
    fijados = []
    monkeypatch.setattr(conexion, "fijar_search_path", lambda motor, esquema: fijados.append(esquema))
    conexion.crear_motor_url("postgresql+psycopg://u:p@localhost:5432/postgres")
    assert fijados == []


def test_database_url_postgresql_ignora_oracle(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/postgres")
    monkeypatch.delenv("DB_USER", raising=False)
    monkeypatch.delenv("DB_ESQUEMA", raising=False)
    assert conexion.crear_motor().dialect.name == "postgresql"
